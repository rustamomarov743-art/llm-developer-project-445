from __future__ import annotations

import asyncio
import json
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agents.items import ToolCallItem, ToolCallOutputItem

from actions.contracts import ActionError, normalize_tariff
from actions.service import execute_action, prepare_tariff_change
from app import cards, permissions
from app import main as main_module
from app.idempotency import execute
from app.orchestrator import decide, run_turn
from app.planner import Plan, Step
from app.workers import build_workers
from app.wrap import wrap_mcp_tool
from core import config, seed
from core.mcpclient import McpPool
from core.tokens import Tokens
from mcp.shared.exceptions import MCPError

try:
    import httpx2 as httpx
except ImportError:
    import httpx


class TariffContractTest(unittest.TestCase):
    def test_tariff_is_matched_to_catalog_and_unknown_has_safe_hints(self) -> None:
        catalog = [
            {"name": "Базовый", "available": True},
            {"name": "Семейный", "available": True},
            {"name": "Про", "available": False},
        ]
        self.assertEqual(normalize_tariff("  сЕмЕйНЫЙ  ", catalog), "Семейный")

        with self.assertRaises(ActionError) as raised:
            normalize_tariff("люкс", catalog)
        self.assertEqual(raised.exception.code, "unknown_tariff")
        self.assertEqual(
            raised.exception.to_tool_result(),
            {
                "error": "unknown_tariff",
                "detail": "Неизвестный тариф: люкс",
                "available": ["Базовый", "Семейный"],
            },
        )


class TariffPreparationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_prepare_checks_rules_without_changing_subscriber(self) -> None:
        prepared = await prepare_tariff_change("u_4f2a", "семейный")
        self.assertEqual(
            prepared,
            {
                "ok": True,
                "action": "tariff_change",
                "details": {"tariff": "Семейный"},
                "view": {
                    "что": "смена тарифа",
                    "с": "Базовый",
                    "на": "Семейный",
                    "цена_с": 440,
                    "цена_на": 890,
                },
            },
        )
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(f"{config.STAND_URL}/mock/crm/subscriber?sub=u_4f2a")
        self.assertEqual(response.json()["tariff"], "Базовый")

        with self.assertRaises(ActionError) as same:
            await prepare_tariff_change("u_4f2a", "базовый")
        self.assertEqual(same.exception.code, "same_tariff")

        with self.assertRaises(ActionError) as archived:
            await prepare_tariff_change("u_4f2a", "про")
        self.assertEqual(archived.exception.code, "tariff_not_available")


class TariffExecutionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_execute_is_idempotent_and_does_not_invent_failure_result(self) -> None:
        args = {
            "sub": "u_4f2a",
            "action": "tariff_change",
            "details_json": '{"tariff":"Семейный"}',
            "pending_id": "p_test",
            "idempotency_key": "tariff_change:p_test",
        }
        first = await execute_action(**args)
        second = await execute_action(**args)
        self.assertEqual(first["outcome"], "executed")
        self.assertEqual(first["before"], "Базовый")
        self.assertEqual(first["after"], "Семейный")
        self.assertEqual(second["outcome"], "duplicate")

        async with httpx.AsyncClient(trust_env=False) as client:
            await client.post(
                f"{config.STAND_URL}/mock/admin/billing-quota",
                json={"sub": "u_9b1c", "remaining": 0},
            )
        limited = await execute_action(
            sub="u_9b1c",
            action="tariff_change",
            details_json='{"tariff":"Семейный"}',
            pending_id="p_limited",
            idempotency_key="tariff_change:p_limited",
        )
        self.assertEqual(limited["outcome"], "daily_limit")
        self.assertNotIn("after", limited)


class ActionMcpTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()
        self.pool = McpPool(Tokens("anna"), resource_keys=("actions",))
        await self.pool.connect()

    async def asyncTearDown(self) -> None:
        await self.pool.close()

    async def test_mcp_exposes_action_contracts_and_business_errors(self) -> None:
        self.assertIn("prepare_tariff_change", self.pool.tool_names())
        self.assertIn("execute_action", self.pool.tool_names())
        prepared = await self.pool.call(
            "actions",
            "prepare_tariff_change",
            {"tariff": "семейный"},
        )
        self.assertTrue(prepared["ok"])
        self.assertEqual(prepared["details"], {"tariff": "Семейный"})

        with self.assertRaises(MCPError) as raised:
            await self.pool.call(
                "actions",
                "prepare_tariff_change",
                {"tariff": "люкс"},
            )
        self.assertEqual(raised.exception.code, -32002)
        self.assertEqual(raised.exception.data["error"], "unknown_tariff")
        self.assertNotIn("люкс", str(raised.exception.data["available"]).lower())


class IdempotencyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_success_is_replayed_and_failure_does_not_reserve_key(self) -> None:
        calls = 0

        async def successful() -> dict:
            nonlocal calls
            calls += 1
            return {"outcome": "executed", "before": "Базовый", "after": "Семейный"}

        first = await execute("tariff_change:p_test", "u_4f2a", "tariff_change", successful)
        duplicate = await execute("tariff_change:p_test", "u_4f2a", "tariff_change", successful)
        self.assertFalse(first.duplicate)
        self.assertTrue(duplicate.duplicate)
        self.assertEqual(duplicate.result, first.result)
        self.assertEqual(calls, 1)

        attempts = 0

        async def fail_then_succeed() -> dict:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return {"error": "tool_failed"}
            return {"outcome": "executed", "before": "Базовый", "after": "Игровой"}

        failed = await execute("tariff_change:p_retry", "u_4f2a", "tariff_change", fail_then_succeed)
        retried = await execute("tariff_change:p_retry", "u_4f2a", "tariff_change", fail_then_succeed)
        self.assertFalse(failed.duplicate)
        self.assertFalse(retried.duplicate)
        self.assertEqual(retried.result["outcome"], "executed")
        self.assertEqual(attempts, 2)


class AllowPep:
    async def prepare(self, card, *, trace_id: str = "", guard_state: dict | None = None):
        return SimpleNamespace(allowed=True, reason="")

    async def confirm(self, card, *, trace_id: str = "", guard_state: dict | None = None):
        return SimpleNamespace(allowed=True, reason="")

    async def execute(self, card, *, trace_id: str = "", guard_state: dict | None = None):
        return SimpleNamespace(allowed=True, reason="")


def new_session() -> SimpleNamespace:
    return SimpleNamespace(
        session_id=f"test_{uuid.uuid4().hex[:12]}",
        user=SimpleNamespace(sub="u_4f2a"),
        allowlist=permissions.allowlist_from_claims(
            {
                "sub": "u_4f2a",
                "role": "client",
                "scope": "tariffs:read tariffs:write charges:read",
            }
        ),
        pending_card=None,
        pep=AllowPep(),
        trace_id="",
        trace=[],
    )


class CardStateTest(unittest.TestCase):
    def setUp(self) -> None:
        seed.seed()

    def test_public_view_replacement_and_atomic_settle(self) -> None:
        session = new_session()
        first = cards.create(
            session,
            "tariff_change",
            {"tariff": "Семейный"},
            {"что": "смена тарифа", "с": "Базовый", "на": "Семейный"},
        )
        public = first.public_view(120)
        self.assertEqual(public["action"], "tariff_change")
        self.assertEqual(public["details"], {"tariff": "Семейный"})
        self.assertEqual(public["ttl_sec"], 120)
        self.assertNotIn("sub", public)

        second = cards.create(
            session,
            "tariff_change",
            {"tariff": "Игровой"},
            {"что": "смена тарифа", "с": "Базовый", "на": "Игровой"},
        )
        self.assertEqual(cards.get(session, first.pending_id).state, "replaced")
        self.assertTrue(cards.settle(session, second, "confirmed"))
        self.assertFalse(cards.settle(session, second, "rejected"))
        self.assertEqual(cards.get(session, second.pending_id).state, "confirmed")

    def test_cached_card_still_checks_wall_clock_expiry(self) -> None:
        session = new_session()
        with patch.object(config, "CARD_TTL_SEC", -1):
            card = cards.create(
                session,
                "tariff_change",
                {"tariff": "Семейный"},
                {"что": "смена тарифа"},
            )
        active = cards.active(session)
        self.assertIsNotNone(active)
        self.assertTrue(cards.is_expired(active))


class RecordingPool:
    def __init__(self, fail_first: bool = False) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.fail_first = fail_first

    async def call(self, resource: str, name: str, args: dict) -> dict:
        self.calls.append((resource, name, args))
        await asyncio.sleep(0.05)
        if self.fail_first and len(self.calls) == 1:
            return {"error": "tool_failed"}
        return {"outcome": "executed", "before": "Базовый", "after": "Семейный"}


class DecisionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()
        self.session = new_session()
        self.session.pool = RecordingPool()
        self.card = cards.create(
            self.session,
            "tariff_change",
            {"tariff": "Семейный"},
            {"что": "смена тарифа", "с": "Базовый", "на": "Семейный"},
        )

    async def test_yes_then_yes_executes_once_and_no_rejects_without_execute(self) -> None:
        first = await decide(self.session, self.card, "yes")
        repeated = await decide(self.session, self.card, "yes")
        self.assertIn("Готово", first)
        self.assertIn("уже исполнена", repeated)
        self.assertEqual(len(self.session.pool.calls), 1)
        self.assertEqual(self.session.pool.calls[0][0], "actions")
        self.assertEqual(self.session.pool.calls[0][1], "execute_action")
        self.assertEqual(
            self.session.pool.calls[0][2]["idempotency_key"],
            f"tariff_change:{self.card.pending_id}",
        )

        other_session = new_session()
        other_session.pool = RecordingPool()
        other_card = cards.create(
            other_session,
            "tariff_change",
            {"tariff": "Семейный"},
            {"что": "смена тарифа"},
        )
        rejected = await decide(other_session, other_card, "no")
        self.assertIn("Отменяю", rejected)
        self.assertEqual(other_session.pool.calls, [])
        self.assertEqual(cards.get(other_session, other_card.pending_id).state, "rejected")

    async def test_expired_card_never_calls_execute(self) -> None:
        with patch.object(config, "CARD_TTL_SEC", -1):
            expired = cards.create(
                self.session,
                "tariff_change",
                {"tariff": "Игровой"},
                {"что": "смена тарифа"},
            )
        reply = await decide(self.session, expired, "yes")
        self.assertIn("истёк", reply)
        self.assertEqual(self.session.pool.calls, [])
        self.assertEqual(cards.get(self.session, expired.pending_id).state, "expired")

    async def test_failed_attempt_leaves_key_free_for_execute_retry(self) -> None:
        self.session.pool = RecordingPool(fail_first=True)
        failed = await decide(self.session, self.card, "yes")
        succeeded = await decide(self.session, self.card, "yes")
        repeated = await decide(self.session, self.card, "yes")
        self.assertIn("Не удалось", failed)
        self.assertIn("Готово", succeeded)
        self.assertIn("уже исполнена", repeated)
        self.assertEqual(len(self.session.pool.calls), 2)
        keys = [call[2]["idempotency_key"] for call in self.session.pool.calls]
        self.assertEqual(keys, [f"tariff_change:{self.card.pending_id}"] * 2)

    async def test_competing_yes_decisions_execute_once(self) -> None:
        replies = await asyncio.gather(
            decide(self.session, self.card, "yes"),
            decide(self.session, self.card, "yes"),
        )
        self.assertEqual(len(self.session.pool.calls), 1)
        self.assertTrue(any("Готово" in reply or "уже исполнена" in reply for reply in replies))


class PreparePool:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def tool_names(self) -> list[str]:
        return ["prepare_tariff_change", "execute_action", "get_my_profile", "get_my_tariff", "list_tariffs"]

    def tool_description(self, name: str) -> str:
        return name

    def tool_schema(self, name: str) -> dict:
        return {
            "type": "object",
            "properties": {"tariff": {"type": "string"}},
            "required": ["tariff"],
        }

    def resource_of(self, name: str) -> str:
        return "actions" if name in {"prepare_tariff_change", "execute_action"} else "crm"

    async def call(self, resource: str, name: str, args: dict) -> dict:
        self.calls.append((resource, name, args))
        return {
            "ok": True,
            "action": "tariff_change",
            "details": {"tariff": "Семейный"},
            "view": {"что": "смена тарифа", "с": "Базовый", "на": "Семейный"},
        }


class ModelActionBoundaryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_prepare_has_no_subject_and_tariff_worker_cannot_execute(self) -> None:
        session = new_session()
        session.pool = PreparePool()
        session.note = lambda name: None
        tool = wrap_mcp_tool(session, "prepare_tariff_change")
        self.assertNotIn("sub", tool.params_json_schema["properties"])
        self.assertNotIn("sub", tool.params_json_schema["required"])

        raw = await tool.on_invoke_tool(None, '{"tariff":"семейный"}')
        result = json.loads(raw)
        self.assertTrue(result["card_created"])
        self.assertNotIn("sub", result["card"])
        self.assertNotIn("sub", session.pool.calls[0][2])
        self.assertIsNotNone(session.pending_card)

        with patch.object(config, "MODEL_NAME", "test-model"):
            workers = build_workers(session, ("tariff",))
        tool_names = {tool.name for tool in workers["tariff"].tools}
        self.assertIn("prepare_tariff_change", tool_names)
        self.assertNotIn("execute_action", tool_names)


class TurnCardTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_fresh_card_ends_turn_without_editor_or_execute(self) -> None:
        session = new_session()
        session.pool = PreparePool()
        session.thread = []
        session.planner = None
        session.note = lambda name: None
        plan = Plan(steps=[Step(agent="tariff", task="перевести на семейный", action=True)])

        async def sdk_result(agent, request, **kwargs):
            if agent.name == "planner":
                return SimpleNamespace(final_output=plan, new_items=[], to_input_list=lambda: ["history"])
            self.assertEqual(agent.name, "tariff")
            tool = next(tool for tool in agent.tools if tool.name == "prepare_tariff_change")
            output = await tool.on_invoke_tool(None, '{"tariff":"семейный"}')
            raw_call = SimpleNamespace(call_id="prepare-1", name="prepare_tariff_change", arguments='{"tariff":"семейный"}')
            return SimpleNamespace(
                final_output="Карточка готова",
                new_items=[
                    ToolCallItem(agent=agent, raw_item=raw_call),
                    ToolCallOutputItem(agent=agent, raw_item={"call_id": "prepare-1"}, output=output),
                ],
            )

        events: list[dict] = []

        async def emit(event: dict) -> None:
            events.append(event)

        with patch.object(config, "MODEL_NAME", "test-model"):
            with patch("agents.Runner.run", new=AsyncMock(side_effect=sdk_result)) as run:
                await run_turn(session, "переведи меня на семейный", emit)

        self.assertEqual(run.await_count, 2)
        self.assertEqual([event["type"] for event in events], ["plan", "card"])
        card_event = events[1]
        self.assertEqual(card_event["card"]["action"], "tariff_change")
        self.assertEqual(card_event["card"]["details"], {"tariff": "Семейный"})
        self.assertGreaterEqual(card_event["card"]["ttl_sec"], 0)
        self.assertNotIn("sub", card_event["card"])
        self.assertEqual([call[1] for call in session.pool.calls], ["prepare_tariff_change"])


class ButtonDecisionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_button_uses_common_decision_path_and_suppresses_repeat(self) -> None:
        session = new_session()
        session.pool = RecordingPool()
        card = cards.create(
            session,
            "tariff_change",
            {"tariff": "Семейный"},
            {"что": "смена тарифа", "с": "Базовый", "на": "Семейный"},
        )
        transport = httpx.ASGITransport(app=main_module.app)
        with patch.object(main_module.sessions, "get", return_value=session):
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                first = await client.post(
                    f"/api/cards/{card.pending_id}/decision",
                    json={"session_id": session.session_id, "answer": "yes"},
                )
                repeated = await client.post(
                    f"/api/cards/{card.pending_id}/decision",
                    json={"session_id": session.session_id, "answer": "yes"},
                )
        self.assertEqual(first.status_code, 200)
        self.assertIn("Готово", first.json()["text"])
        self.assertIn("уже исполнена", repeated.json()["text"])
        self.assertEqual(len(session.pool.calls), 1)


if __name__ == "__main__":
    unittest.main()
