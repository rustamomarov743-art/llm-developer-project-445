from __future__ import annotations

import json
import re
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from dogwood import native

from app import audit, cards, permissions
from app import pep as pep_module
from app.wrap import wrap_mcp_tool
from core import config, db, seed
from pdp.service import POLICY_FILE, SCHEMA_FILE

ANNA_CLAIMS = {
    "sub": "u_4f2a",
    "role": "client",
    "scope": "tariffs:read tariffs:write charges:read",
}
SUBJECT = {
    "sub": "u_4f2a",
    "role": "client",
    "scopes": ["tariffs:read", "tariffs:write"],
}


def input_text(action: str = "tariff_change", pending_id: str = "p1", **changes) -> str:
    value = {
        "action": action,
        "pending_id": pending_id,
        "details": "{}",
        "guard_ok": True,
        **SUBJECT,
        **changes,
    }
    fields = ", ".join(f"{key}: {json.dumps(item, ensure_ascii=False)}" for key, item in value.items())
    return "input: {" + fields + "}"


def event(ts: int, operation: str, **changes) -> str:
    input_data = input_text(**changes)
    return (
        f"@{ts} scope(principal: Tel::OAuthUser::\"u_4f2a\", resource: Tel::Gateway::\"pdp\") "
        f"request_context({input_data}) "
        f"Tel::Action::\"{operation}\"::request({input_data}, "
        f"callerPrincipal: Tel::OAuthUser::\"u_4f2a\", "
        f"callerResource: Tel::Gateway::\"pdp\", requestId: \"r{ts}\")"
    )


def replay(events: list[str]) -> list[str]:
    output = native.replay(
        POLICY_FILE.read_text(encoding="utf-8"),
        SCHEMA_FILE.read_text(encoding="utf-8"),
        "\n".join(events),
    )
    return re.findall(r": (true|false)$", output, re.M)


class DogwoodReplayTest(unittest.TestCase):
    def test_formerly_windows_close_for_prepare_and_confirm(self) -> None:
        fresh = replay([
            event(0, "Prepare"),
            event(10, "ConfirmCard"),
            event(20, "Execute"),
            event(7400, "Execute"),
        ])
        self.assertEqual(fresh, ["true", "true", "true", "false"])
        late = replay([event(0, "Prepare"), event(4000, "ConfirmCard")])
        self.assertEqual(late, ["true", "false"])

    def test_count_within_includes_current_and_repeated_execute(self) -> None:
        events = [
            event(0, "Prepare", pending_id="p1"),
            event(1, "ConfirmCard", pending_id="p1"),
            event(2, "Execute", pending_id="p1"),
            event(3, "Execute", pending_id="p1"),
            event(4, "Prepare", pending_id="p2"),
            event(5, "ConfirmCard", pending_id="p2"),
            event(6, "Execute", pending_id="p2"),
        ]
        self.assertEqual(replay(events), ["true", "true", "true", "true", "true", "true", "false"])

    def test_service_execute_does_not_consume_tariff_limit(self) -> None:
        events = []
        for index, pending_id in enumerate(("p1", "p2")):
            ts = index * 3
            events.extend([
                event(ts, "Prepare", pending_id=pending_id),
                event(ts + 1, "ConfirmCard", pending_id=pending_id),
                event(ts + 2, "Execute", pending_id=pending_id),
            ])
        events.extend([
            event(6, "Prepare", action="service_toggle", pending_id="svc"),
            event(7, "ConfirmCard", action="service_toggle", pending_id="svc"),
            event(8, "Execute", action="service_toggle", pending_id="svc"),
        ])
        self.assertEqual(replay(events), ["true"] * 9)

    def test_guard_unknown_action_and_mismatched_card_deny_by_default(self) -> None:
        events = [
            event(0, "Prepare", guard_ok=False),
            event(1, "Prepare", action="unknown_action"),
            event(2, "Prepare", pending_id="p1"),
            event(3, "ConfirmCard", action="service_toggle", pending_id="p1"),
            event(4, "Execute", pending_id="missing"),
        ]
        self.assertEqual(replay(events), ["false", "false", "true", "false", "false"])


class PreparePool:
    def __init__(self) -> None:
        self.calls = 0

    def tool_description(self, name: str) -> str:
        return name

    def tool_schema(self, name: str) -> dict:
        return {"type": "object", "properties": {"tariff": {"type": "string"}}}

    def resource_of(self, name: str) -> str:
        return "actions"

    async def call(self, resource: str, name: str, args: dict) -> dict:
        self.calls += 1
        return {
            "ok": True,
            "action": "tariff_change",
            "details": {"tariff": "Семейный"},
            "view": {"что": "смена тарифа", "с": "Базовый", "на": "Семейный"},
        }


def backend_session(session_id: str, guard_ok: bool) -> SimpleNamespace:
    return SimpleNamespace(
        session_id=session_id,
        user=SimpleNamespace(sub="u_4f2a"),
        claims=ANNA_CLAIMS,
        allowlist=permissions.allowlist_from_claims(ANNA_CLAIMS),
        guard_state={"ok": guard_ok},
        pep=None,
        pool=PreparePool(),
        trace_id="tr_snapshot",
        pending_card=None,
        note=lambda name: None,
    )


class PepIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()
        db.execute("delete from audit_log")
        db.execute("delete from tool_calls")
        self.session_id = f"sess_pdp_{uuid.uuid4().hex[:8]}"

    async def test_real_pdp_allows_full_cycle_and_records_policy_events(self) -> None:
        client = pep_module.Pep(self.session_id, ANNA_CLAIMS, {"ok": True})
        card = cards.Card(
            "p_cycle",
            "tariff_change",
            {"tariff": "Семейный"},
            {"что": "смена тарифа"},
            self.session_id,
            "u_4f2a",
        )
        self.assertTrue((await client.prepare(card, trace_id="tr_prepare")).allowed)
        self.assertTrue((await client.confirm(card, trace_id="tr_confirm")).allowed)
        self.assertTrue((await client.execute(card, trace_id="tr_execute")).allowed)
        rows = db.fetchall("select * from policy_events where session_id = %s order by id", (self.session_id,))
        self.assertEqual([row["action"] for row in rows].count("Prepare"), 1)
        self.assertGreaterEqual([row["action"] for row in rows].count("ConfirmCard"), 1)
        self.assertEqual([row["action"] for row in rows].count("Execute"), 1)

    async def test_subject_and_guard_denials_precede_card_state_reasons(self) -> None:
        async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
            async def open_subject(suffix: str, subject: dict) -> str:
                session_id = f"{self.session_id}_{suffix}"
                await client.post(
                    f"{config.PDP_URL}/session",
                    json={"session_id": session_id, "subject": subject},
                )
                return session_id

            anna_id = await open_subject("guard", SUBJECT)
            guarded = await client.post(
                f"{config.PDP_URL}/confirm",
                json={
                    "session_id": anna_id,
                    "input": {
                        "action": "tariff_change",
                        "pending_id": "ghost",
                        "details": "{}",
                        "guard_ok": False,
                        **SUBJECT,
                    },
                },
            )
            self.assertEqual(guarded.json()["reason"], "guard_not_ok")

            olga_subject = {"sub": "u_op7", "role": "operator", "scopes": ["tariffs:read"]}
            olga_id = await open_subject("role", olga_subject)
            role = await client.post(
                f"{config.PDP_URL}/confirm",
                json={
                    "session_id": olga_id,
                    "input": {
                        "action": "tariff_change",
                        "pending_id": "ghost",
                        "details": "{}",
                        "guard_ok": True,
                        **olga_subject,
                    },
                },
            )
            self.assertEqual(role.json()["reason"], "role_has_no_write")

            boris_subject = {"sub": "u_9b1c", "role": "client", "scopes": ["tariffs:read"]}
            boris_id = await open_subject("scope", boris_subject)
            scope = await client.post(
                f"{config.PDP_URL}/authorize",
                json={
                    "session_id": boris_id,
                    "action": "Execute",
                    "input": {
                        "action": "tariff_change",
                        "pending_id": "ghost",
                        "details": "{}",
                        "guard_ok": True,
                        **boris_subject,
                    },
                },
            )
            self.assertEqual(scope.json()["reason"], "no_write_scope")

    async def test_multifield_details_match_after_jsonb_key_reordering(self) -> None:
        client = pep_module.Pep(self.session_id, ANNA_CLAIMS, {"ok": True})
        prepared = cards.Card(
            "p_service",
            "service_toggle",
            {"service": "Музыка", "enabled": False},
            {},
            self.session_id,
            "u_4f2a",
        )
        self.assertTrue((await client.prepare(prepared)).allowed)
        loaded = cards.Card(
            "p_service",
            "service_toggle",
            {"enabled": False, "service": "Музыка"},
            {},
            self.session_id,
            "u_4f2a",
        )
        confirmation = await client.confirm(loaded)
        self.assertTrue(confirmation.allowed, confirmation.reason)
        execution = await client.execute(loaded)
        self.assertTrue(execution.allowed, execution.reason)

    async def test_prepare_allow_and_deny_control_pending_card_and_tool_outcome(self) -> None:
        allowed_session = backend_session(self.session_id, True)
        allowed = wrap_mcp_tool(allowed_session, "prepare_tariff_change", trace_id="tr_prepare_allow")
        raw = await allowed.on_invoke_tool(None, '{"tariff":"семейный"}')
        self.assertTrue(json.loads(raw)["card_created"])
        self.assertEqual(allowed_session.pending_card.state, "pending")

        denied_id = f"{self.session_id}_denied"
        denied_session = backend_session(denied_id, False)
        denied = wrap_mcp_tool(denied_session, "prepare_tariff_change", trace_id="tr_prepare_deny")
        raw = await denied.on_invoke_tool(None, '{"tariff":"семейный"}')
        result = json.loads(raw)
        self.assertEqual(result["error"], "denied")
        self.assertEqual(result["reason"], "guard_not_ok")
        self.assertIsNone(denied_session.pending_card)
        self.assertEqual(db.fetchall("select * from pending_cards where session_id = %s", (denied_id,)), [])
        tool = db.fetchone("select * from tool_calls where trace_id = %s", ("tr_prepare_deny",))
        self.assertEqual(tool["outcome"], "denied")
        entries = audit.trace("tr_prepare_deny")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["outcome"], "denied")
        self.assertEqual(entries[0]["detail"], "guard_not_ok")

    async def test_unavailable_pdp_fails_closed_with_audit_and_no_policy_event(self) -> None:
        client = pep_module.Pep(self.session_id, ANNA_CLAIMS, {"ok": True})
        card = cards.Card(
            "p_unavailable",
            "tariff_change",
            {"tariff": "Семейный"},
            {},
            self.session_id,
            "u_4f2a",
        )
        with patch.object(config, "PDP_URL", "http://127.0.0.1:65534"):
            decision = await client.prepare(card, trace_id="tr_pdp_unavailable")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "pdp_unavailable")
        entries = audit.trace("tr_pdp_unavailable")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["outcome"], "denied")
        self.assertEqual(entries[0]["detail"], "pdp_unavailable")
        self.assertEqual(db.fetchall("select * from policy_events where session_id = %s", (self.session_id,)), [])


if __name__ == "__main__":
    unittest.main()
