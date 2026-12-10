from __future__ import annotations

import json
import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agents import Agent
from mcp.shared.exceptions import MCPError

from app import audit, cards, permissions
from app.llm import run_agent
from app.orchestrator import decide
from app.wrap import wrap_mcp_tool
from core import db, seed


def reset() -> None:
    seed.seed()
    for table in ("audit_log", "llm_calls", "tool_calls"):
        db.execute(f"delete from {table}")


def anna_allowlist() -> permissions.Allowlist:
    return permissions.allowlist_from_claims(
        {
            "sub": "u_4f2a",
            "role": "client",
            "scope": "tariffs:read tariffs:write charges:read",
        }
    )


class AllowPep:
    async def prepare(self, card, *, trace_id: str = "", guard_state: dict | None = None):
        return SimpleNamespace(allowed=True, reason="")

    async def confirm(self, card, *, trace_id: str = "", guard_state: dict | None = None):
        return SimpleNamespace(allowed=True, reason="")

    async def execute(self, card, *, trace_id: str = "", guard_state: dict | None = None):
        return SimpleNamespace(allowed=True, reason="")


class AuditContractTest(unittest.TestCase):
    def setUp(self) -> None:
        reset()

    def test_safe_args_redacts_free_text_and_truncates_valid_json(self) -> None:
        raw = {
            "query": "секретный поисковый запрос",
            "subject": "секретная тема",
            "note": "секретная заметка",
            "phone": "+7 900 111-22-33",
            "email": "anna@example.ru",
            "tariff": "Семейный",
            "service": "Музыка",
            "details_json": json.dumps(
                {"phone": "+7 900 555-66-77", "email": "new@example.ru", "tariff": "Игровой"}
            ),
            "long": "x" * 500,
        }
        safe = audit.safe_args(raw)
        encoded = json.dumps(safe, ensure_ascii=False)

        for key in ("query", "subject", "note", "phone", "email"):
            self.assertEqual(safe[key], "[redacted]")
        self.assertEqual(safe["details_json"]["phone"], "[redacted]")
        self.assertEqual(safe["details_json"]["email"], "[redacted]")
        self.assertEqual(safe["details_json"]["tariff"], "Игровой")
        self.assertEqual(safe["tariff"], "Семейный")
        self.assertEqual(safe["service"], "Музыка")
        self.assertIn("[truncated]", safe["long"])
        self.assertLess(len(safe["long"]), 200)
        self.assertNotIn("секрет", encoded)
        self.assertNotIn("anna@example.ru", encoded)

    def test_append_tail_and_trace_keep_only_machine_metadata(self) -> None:
        audit.append(
            "u_4f2a",
            "execute_action",
            "error",
            trace_id="tr_audit",
            session_id="sess_audit",
            args={"action": "tariff_change", "note": "не сохранять"},
            detail="execution_outcome_unknown",
        )
        entries = audit.trace("tr_audit")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["who"], "u_4f2a")
        self.assertEqual(entries[0]["session_id"], "sess_audit")
        self.assertEqual(entries[0]["args"]["note"], "[redacted]")
        self.assertEqual(entries[0]["detail"], "execution_outcome_unknown")
        self.assertEqual(audit.tail(who="u_4f2a")[0]["id"], entries[0]["id"])
        with self.assertRaises(ValueError):
            audit.append("u_4f2a", "execute_action", "invented")


class LlmTraceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        reset()

    async def test_one_run_records_tokens_model_and_start_without_prompt_or_report(self) -> None:
        agent = Agent(name="data", model="test-model")
        result = SimpleNamespace(
            final_output="СЕКРЕТНЫЙ ДОКЛАД",
            new_items=[],
            context_wrapper=SimpleNamespace(
                usage=SimpleNamespace(input_tokens=11, output_tokens=7)
            ),
        )
        before = datetime.now(timezone.utc)
        with patch("app.llm.Runner.run", new=AsyncMock(return_value=result)) as run:
            report = await run_agent(agent, "СЕКРЕТНЫЙ PROMPT", trace_id="tr_llm")
        after = datetime.now(timezone.utc)

        self.assertEqual(report["report"], "СЕКРЕТНЫЙ ДОКЛАД")
        self.assertEqual(run.await_count, 1)
        rows = db.fetchall("select * from llm_calls where trace_id = %s", ("tr_llm",))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["agent"], "data")
        self.assertEqual(row["model"], "test-model")
        self.assertEqual(row["input_tokens"], 11)
        self.assertEqual(row["output_tokens"], 7)
        self.assertGreaterEqual(row["latency_ms"], 0)
        self.assertTrue(before <= row["ts"] <= after)
        self.assertNotIn("СЕКРЕТН", json.dumps(rows, default=str, ensure_ascii=False))

    async def test_failed_run_has_one_row_with_null_tokens_and_safe_audit(self) -> None:
        agent = Agent(name="planner", model="test-model")
        with patch("app.llm.Runner.run", new=AsyncMock(side_effect=RuntimeError("СЕКРЕТНЫЙ СБОЙ"))):
            with self.assertRaises(RuntimeError):
                await run_agent(
                    agent,
                    "СЕКРЕТНЫЙ PROMPT",
                    trace_id="tr_llm_error",
                    who="u_4f2a",
                    session_id="sess_llm_error",
                )

        rows = db.fetchall("select * from llm_calls where trace_id = %s", ("tr_llm_error",))
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["input_tokens"])
        self.assertIsNone(rows[0]["output_tokens"])
        entries = audit.trace("tr_llm_error")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["outcome"], "error")
        self.assertEqual(entries[0]["detail"], "agent_failed")
        self.assertNotIn("СЕКРЕТН", json.dumps(entries, default=str, ensure_ascii=False))


class Pool:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = result if result is not None else {"ok": True}
        self.error = error
        self.calls: list[tuple[str, str, dict]] = []

    def tool_description(self, name: str) -> str:
        return name

    def tool_schema(self, name: str) -> dict:
        return {"type": "object", "properties": {}}

    def resource_of(self, name: str) -> str:
        return "actions" if name == "create_ticket" else "kb"

    async def call(self, resource: str, name: str, args: dict) -> dict:
        self.calls.append((resource, name, args))
        if self.error is not None:
            raise self.error
        return self.result


def tool_session(pool: Pool) -> SimpleNamespace:
    return SimpleNamespace(
        session_id="sess_tool",
        user=SimpleNamespace(sub="u_4f2a"),
        allowlist=anna_allowlist(),
        pep=AllowPep(),
        pool=pool,
        trace_id="tr_session_snapshot",
        pending_card=None,
        note=lambda name: None,
    )


class ToolTraceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        reset()

    async def test_tool_uses_explicit_trace_and_redacts_arguments(self) -> None:
        pool = Pool({"results": []})
        session = tool_session(pool)
        tool = wrap_mcp_tool(session, "search_kb", trace_id="tr_tool")
        before = datetime.now(timezone.utc)
        await tool.on_invoke_tool(None, '{"query":"секретный запрос","limit":2}')
        after = datetime.now(timezone.utc)

        rows = db.fetchall("select * from tool_calls where trace_id = %s", ("tr_tool",))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["args"], {"query": "[redacted]", "limit": 2})
        self.assertEqual(rows[0]["outcome"], "ok")
        self.assertTrue(before <= rows[0]["ts"] <= after)
        self.assertEqual(db.fetchall("select * from tool_calls where trace_id = %s", ("tr_session_snapshot",)), [])

    async def test_bad_json_and_contract_and_unexpected_errors_are_distinct(self) -> None:
        session = tool_session(Pool())
        tool = wrap_mcp_tool(session, "search_kb", trace_id="tr_bad_json")
        await tool.on_invoke_tool(None, "{не json")
        row = db.fetchone("select * from tool_calls where trace_id = %s", ("tr_bad_json",))
        self.assertEqual(row["outcome"], "bad_arguments")
        self.assertEqual(session.pool.calls, [])

        contract_error = MCPError(
            code=-32002,
            message="unknown_service",
            data={"error": "unknown_service", "detail": "СЕКРЕТНЫЙ ТЕКСТ"},
        )
        session = tool_session(Pool(error=contract_error))
        tool = wrap_mcp_tool(session, "search_kb", trace_id="tr_contract")
        raw = await tool.on_invoke_tool(None, '{"query":"секрет"}')
        self.assertEqual(json.loads(raw)["error"], "unknown_service")
        row = db.fetchone("select * from tool_calls where trace_id = %s", ("tr_contract",))
        self.assertEqual(row["outcome"], "rejected_by_contract")
        entries = audit.trace("tr_contract")
        self.assertEqual(entries[0]["outcome"], "rejected_by_contract")
        self.assertEqual(entries[0]["detail"], "unknown_service")
        self.assertNotIn("СЕКРЕТН", json.dumps(entries, default=str, ensure_ascii=False))

        session = tool_session(Pool(error=RuntimeError("СЕКРЕТНЫЙ СБОЙ")))
        tool = wrap_mcp_tool(session, "search_kb", trace_id="tr_tool_error")
        with self.assertRaises(RuntimeError):
            await tool.on_invoke_tool(None, '{"query":"секрет"}')
        row = db.fetchone("select * from tool_calls where trace_id = %s", ("tr_tool_error",))
        self.assertEqual(row["outcome"], "error")
        entries = audit.trace("tr_tool_error")
        self.assertEqual(entries[0]["detail"], "tool_failed")
        self.assertNotIn("СЕКРЕТН", json.dumps(entries, default=str, ensure_ascii=False))

    async def test_ordinary_ticket_has_tool_and_escalation_audit_without_note(self) -> None:
        pool = Pool({"ticket_id": "t_test", "status": "open"})
        session = tool_session(pool)
        tool = wrap_mcp_tool(session, "create_ticket", trace_id="tr_ticket")
        await tool.on_invoke_tool(None, '{"subject":"секретная тема","note":"секретная заметка"}')

        row = db.fetchone("select * from tool_calls where trace_id = %s", ("tr_ticket",))
        self.assertEqual(row["outcome"], "ok")
        self.assertEqual(row["args"]["subject"], "[redacted]")
        self.assertEqual(row["args"]["note"], "[redacted]")
        entries = audit.trace("tr_ticket")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["outcome"], "escalated")
        self.assertEqual(entries[0]["args"]["ticket_id"], "t_test")
        self.assertNotIn("секрет", json.dumps(entries, default=str, ensure_ascii=False))


class DecisionPool:
    def __init__(self, result: dict) -> None:
        self.result = result
        self.calls: list[tuple[str, str, dict]] = []

    async def call(self, resource: str, name: str, args: dict) -> dict:
        self.calls.append((resource, name, args))
        return self.result


def decision_session(pool: DecisionPool) -> SimpleNamespace:
    return SimpleNamespace(
        session_id=f"test_{uuid.uuid4().hex[:12]}",
        user=SimpleNamespace(sub="u_4f2a"),
        allowlist=anna_allowlist(),
        pep=AllowPep(),
        pending_card=None,
        trace_id="",
        pool=pool,
    )


class DecisionAuditTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        reset()

    async def test_tariff_execute_and_duplicate_have_separate_traces_and_one_tool_call(self) -> None:
        session = decision_session(
            DecisionPool({"outcome": "executed", "before": "Базовый", "after": "Семейный"})
        )
        card = cards.create(session, "tariff_change", {"tariff": "Семейный"}, {"что": "смена тарифа"})
        await decide(session, card, "yes")
        first_trace = session.trace_id
        await decide(session, card, "yes")
        second_trace = session.trace_id

        self.assertNotEqual(first_trace, second_trace)
        executed = audit.trace(first_trace)[0]
        self.assertEqual(executed["outcome"], "executed")
        self.assertEqual(executed["before"], "Базовый")
        self.assertEqual(executed["after"], "Семейный")
        self.assertEqual(executed["idempotency_key"], f"tariff_change:{card.pending_id}")
        duplicate = audit.trace(second_trace)[0]
        self.assertEqual(duplicate["outcome"], "duplicate_suppressed")
        self.assertEqual(duplicate["idempotency_key"], executed["idempotency_key"])
        self.assertIsNone(duplicate["before"])
        self.assertIsNone(duplicate["after"])
        tools = db.fetchall("select * from tool_calls where trace_id in (%s, %s)", (first_trace, second_trace))
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0]["trace_id"], first_trace)
        self.assertEqual(len(session.pool.calls), 1)

    async def test_service_and_contacts_audit_actual_business_states(self) -> None:
        cases = (
            (
                "service_toggle",
                {"service": "Музыка", "enabled": False},
                {"что": "изменение услуги", "было": "включена", "будет": "выключена"},
                {
                    "outcome": "toggled",
                    "service": "Музыка",
                    "enabled": False,
                    "before": {"service": "Музыка", "enabled": True},
                    "after": {"service": "Музыка", "enabled": False},
                },
                {"service": "Музыка", "enabled": True},
                {"service": "Музыка", "enabled": False},
            ),
            (
                "contacts_update",
                {"phone": "+7 900 555-66-77"},
                {
                    "что": "обновление контактов",
                    "было": {"phone": "+7 900 111-22-33", "email": "anna@example.ru"},
                    "будет": {"phone": "+7 900 555-66-77", "email": "anna@example.ru"},
                },
                {
                    "outcome": "updated",
                    "phone": "+7 900 555-66-77",
                    "email": "anna@example.ru",
                    "before": {"phone": "+7 900 111-22-33"},
                    "after": {"phone": "+7 900 555-66-77"},
                },
                {"phone": "+7 900 111-22-33"},
                {"phone": "+7 900 555-66-77"},
            ),
        )
        for action, details, view, result, before, after in cases:
            with self.subTest(action=action):
                session = decision_session(DecisionPool(result))
                card = cards.create(session, action, details, view)
                await decide(session, card, "yes")
                entry = audit.trace(session.trace_id)[0]
                self.assertEqual(entry["outcome"], "executed")
                self.assertEqual(entry["before"], before)
                self.assertEqual(entry["after"], after)
                self.assertEqual(entry["idempotency_key"], f"{action}:{card.pending_id}")

    async def test_rejection_expiry_and_card_escalation_are_audited(self) -> None:
        session = decision_session(DecisionPool({}))
        rejected = cards.create(session, "tariff_change", {"tariff": "Семейный"}, {"что": "смена тарифа"})
        await decide(session, rejected, "no")
        self.assertEqual(audit.trace(session.trace_id)[0]["outcome"], "rejected_by_user")

        with patch("app.cards.config.CARD_TTL_SEC", -1):
            expired = cards.create(session, "tariff_change", {"tariff": "Игровой"}, {"что": "смена тарифа"})
        await decide(session, expired, "yes")
        self.assertEqual(audit.trace(session.trace_id)[0]["outcome"], "expired")

        session = decision_session(DecisionPool({"ticket_id": "t_card", "status": "open"}))
        card = cards.create(session, "tariff_change", {"tariff": "Семейный"}, {"что": "смена тарифа"})
        await decide(session, card, "operator")
        entry = audit.trace(session.trace_id)[0]
        self.assertEqual(entry["outcome"], "escalated")
        self.assertEqual(cards.get(session, card.pending_id).state, "rejected")
        self.assertEqual(entry["args"]["pending_id"], card.pending_id)
        self.assertEqual([call[1] for call in session.pool.calls], ["create_ticket"])
        tool = db.fetchone("select * from tool_calls where trace_id = %s", (session.trace_id,))
        self.assertEqual(tool["args"]["subject"], "[redacted]")
        self.assertEqual(tool["args"]["note"], "[redacted]")


if __name__ == "__main__":
    unittest.main()
