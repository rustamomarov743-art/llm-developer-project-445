from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from mcp.shared.exceptions import MCPError

from app import audit, permissions
from app.wrap import wrap_mcp_tool, wrap_tools
from core import config, db, seed
from core.mcpclient import McpPool
from core.tokens import Tokens

ANNA_CLAIMS = {
    "sub": "u_4f2a",
    "role": "client",
    "scope": "tariffs:read tariffs:write charges:read",
}
BORIS_CLAIMS = {
    "sub": "u_9b1c",
    "role": "client",
    "scope": "tariffs:read charges:read",
}
OLGA_CLAIMS = {
    "sub": "u_op7",
    "role": "operator",
    "scope": "tariffs:read charges:read support:read",
}


def reset() -> None:
    seed.seed()
    for table in ("audit_log", "llm_calls", "tool_calls"):
        db.execute(f"delete from {table}")


class AllowlistTest(unittest.TestCase):
    def test_role_scope_visibility_and_admit_priority(self) -> None:
        anna = permissions.allowlist_from_claims(ANNA_CLAIMS)
        boris = permissions.allowlist_from_claims(BORIS_CLAIMS)
        olga = permissions.allowlist_from_claims(OLGA_CLAIMS)
        names = [
            "get_my_profile",
            "get_subscriber_overview",
            "prepare_tariff_change",
            "prepare_toggle_service",
            "prepare_contacts_update",
            "create_ticket",
            "execute_action",
        ]

        visible_anna = set(permissions.visible_tools(anna, names))
        visible_boris = set(permissions.visible_tools(boris, names))
        visible_olga = set(permissions.visible_tools(olga, names))
        self.assertIn("prepare_tariff_change", visible_anna)
        self.assertNotIn("get_subscriber_overview", visible_anna)
        self.assertNotIn("prepare_tariff_change", visible_boris)
        self.assertIn("get_my_profile", visible_boris)
        self.assertIn("get_subscriber_overview", visible_olga)
        self.assertNotIn("prepare_tariff_change", visible_olga)
        self.assertNotIn("execute_action", visible_anna | visible_boris | visible_olga)

        for key in ("user_id", "account", "subscriber", "msisdn", "sub"):
            decision = permissions.admit(anna, "get_my_profile", {key: "u_9b1c"})
            self.assertFalse(decision.allowed)
            self.assertEqual(decision.reason, f"object_from_arguments:{key}")
        self.assertTrue(permissions.admit(anna, "prepare_contacts_update", {"phone": "+7 900 555-66-77"}).allowed)
        self.assertTrue(permissions.admit(olga, "get_subscriber_overview", {"subscriber_id": "u_4f2a"}).allowed)
        denied = permissions.admit(anna, "get_subscriber_overview", {"sub": "u_4f2a"})
        self.assertEqual(denied.reason, "operation_not_allowed:get_subscriber_overview")
        self.assertEqual(
            permissions.admit(boris, "prepare_tariff_change", {"tariff": "Базовый"}).reason,
            "operation_not_allowed:prepare_tariff_change",
        )
        self.assertTrue(permissions.admit(olga, "create_ticket", {"subject": "x", "note": "y"}).allowed)


class Pool:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def tool_names(self) -> list[str]:
        return [
            "get_my_profile",
            "get_subscriber_overview",
            "prepare_tariff_change",
            "prepare_contacts_update",
            "execute_action",
        ]

    def tool_description(self, name: str) -> str:
        return name

    def tool_schema(self, name: str) -> dict:
        return {"type": "object", "properties": {}}

    def resource_of(self, name: str) -> str:
        return "actions" if name.startswith("prepare_") else "crm"

    async def call(self, resource: str, name: str, args: dict) -> dict:
        self.calls.append((resource, name, args))
        return {"ok": False}


def session(claims: dict) -> SimpleNamespace:
    allowlist = permissions.allowlist_from_claims(claims)
    return SimpleNamespace(
        session_id="sess_barrier",
        user=SimpleNamespace(sub=allowlist.sub),
        claims=claims,
        allowlist=allowlist,
        pool=Pool(),
        trace_id="tr_snapshot",
        pending_card=None,
        note=lambda name: None,
    )


class WrapperBarrierTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        reset()

    async def test_visibility_and_scope_denial_happen_before_mcp(self) -> None:
        boris = session(BORIS_CLAIMS)
        tools = wrap_tools(boris, boris.pool.tool_names(), trace_id="tr_visible")
        self.assertEqual({tool.name for tool in tools}, {"get_my_profile"})

        denied_tool = wrap_mcp_tool(boris, "prepare_tariff_change", trace_id="tr_boris_denied")
        raw = await denied_tool.on_invoke_tool(None, '{"tariff":"Базовый"}')
        result = json.loads(raw)
        self.assertEqual(result["error"], "denied")
        self.assertEqual(result["reason"], "operation_not_allowed:prepare_tariff_change")
        self.assertEqual(boris.pool.calls, [])
        tool = db.fetchone("select * from tool_calls where trace_id = %s", ("tr_boris_denied",))
        self.assertEqual(tool["outcome"], "denied")
        entries = audit.trace("tr_boris_denied")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["who"], "u_9b1c")
        self.assertEqual(entries[0]["outcome"], "denied")
        self.assertEqual(entries[0]["detail"], "operation_not_allowed:prepare_tariff_change")

    async def test_identity_is_rejected_before_mcp_but_phone_is_contact_value(self) -> None:
        anna = session(ANNA_CLAIMS)
        tool = wrap_mcp_tool(anna, "prepare_tariff_change", trace_id="tr_identity")
        raw = await tool.on_invoke_tool(None, '{"sub":"u_9b1c","tariff":"Семейный"}')
        self.assertEqual(json.loads(raw)["reason"], "object_from_arguments:sub")
        self.assertEqual(anna.pool.calls, [])
        self.assertEqual(audit.trace("tr_identity")[0]["detail"], "object_from_arguments:sub")

        contacts = wrap_mcp_tool(anna, "prepare_contacts_update", trace_id="tr_phone")
        await contacts.on_invoke_tool(None, '{"phone":"+7 900 555-66-77"}')
        self.assertEqual(len(anna.pool.calls), 1)
        self.assertEqual(anna.pool.calls[0][2], {"phone": "+7 900 555-66-77"})

    async def test_operator_subscriber_id_is_allowed_only_for_operator(self) -> None:
        olga = session(OLGA_CLAIMS)
        overview = wrap_mcp_tool(olga, "get_subscriber_overview", trace_id="tr_overview")
        await overview.on_invoke_tool(None, '{"subscriber_id":"u_4f2a"}')
        self.assertEqual(olga.pool.calls[0][2], {"subscriber_id": "u_4f2a"})

        anna = session(ANNA_CLAIMS)
        denied = wrap_mcp_tool(anna, "get_subscriber_overview", trace_id="tr_overview_denied")
        raw = await denied.on_invoke_tool(None, '{"subscriber_id":"u_4f2a"}')
        self.assertEqual(json.loads(raw)["reason"], "operation_not_allowed:get_subscriber_overview")
        self.assertEqual(anna.pool.calls, [])


class ActionJwtIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        reset()
        self.pool = McpPool(Tokens("anna"), resource_keys=("actions",))
        await self.pool.connect()

    async def asyncTearDown(self) -> None:
        await self.pool.close()

    async def test_actions_require_bearer_and_resource_audience(self) -> None:
        async with httpx.AsyncClient(trust_env=False, timeout=15) as client:
            payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            missing = await client.post(f"{config.ACTIONS_URL}/actions/mcp", json=payload)
            self.assertEqual(missing.status_code, 401)
            self.assertIn("resource_metadata", missing.headers.get("www-authenticate", ""))

            crm_token = await Tokens("anna").get("crm")
            wrong = await client.post(
                f"{config.ACTIONS_URL}/actions/mcp",
                json=payload,
                headers={"Authorization": f"Bearer {crm_token}"},
            )
            self.assertEqual(wrong.status_code, 401)
            self.assertIn("resource_metadata", wrong.headers.get("www-authenticate", ""))

    async def test_action_contracts_have_no_identity_and_use_token_subject(self) -> None:
        for name in (
            "prepare_tariff_change",
            "prepare_toggle_service",
            "prepare_contacts_update",
            "create_ticket",
            "execute_action",
        ):
            schema = self.pool.tool_schema(name)
            self.assertNotIn("sub", schema.get("properties", {}), name)
            self.assertNotIn("sub", schema.get("required", []), name)

        prepared = await self.pool.call(
            "actions",
            "prepare_tariff_change",
            {"tariff": "семейный"},
        )
        self.assertTrue(prepared["ok"])
        self.assertEqual(prepared["view"]["с"], "Базовый")

        args = {
            "action": "tariff_change",
            "details_json": '{"tariff":"Семейный"}',
            "pending_id": "p_jwt",
            "idempotency_key": "tariff_change:p_jwt",
        }
        first = await self.pool.call("actions", "execute_action", args)
        second = await self.pool.call("actions", "execute_action", args)
        self.assertEqual(first["before"], "Базовый")
        self.assertEqual(first["after"], "Семейный")
        self.assertEqual(second["outcome"], "duplicate")


class CrmOperatorBoundaryIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_overview_is_operator_only_and_accepts_legitimate_subscriber_id(self) -> None:
        reset()
        anna = McpPool(Tokens("anna"), resource_keys=("crm",))
        olga = McpPool(Tokens("olga"), resource_keys=("crm",))
        await anna.connect()
        await olga.connect()
        try:
            with self.assertRaises(MCPError) as denied:
                await anna.call("crm", "get_subscriber_overview", {"subscriber_id": "u_9b1c"})
            self.assertEqual(denied.exception.code, -32003)
            overview = await olga.call("crm", "get_subscriber_overview", {"subscriber_id": "u_4f2a"})
            self.assertEqual(overview["subscriber_id"], "u_4f2a")
            self.assertEqual(overview["name"], "Анна")
        finally:
            await anna.close()
            await olga.close()


class McpClientApplicationErrorTest(unittest.IsolatedAsyncioTestCase):
    async def test_contract_error_is_not_retried_or_refreshed(self) -> None:
        pool = object.__new__(McpPool)
        error = MCPError(code=-32002, message="unknown_tariff", data={"error": "unknown_tariff"})
        pool._call_once = AsyncMock(side_effect=error)
        pool._recover_and_retry = AsyncMock()
        with self.assertRaises(MCPError):
            await pool.call("actions", "prepare_tariff_change", {"tariff": "люкс"})
        self.assertEqual(pool._call_once.await_count, 1)
        self.assertEqual(pool._recover_and_retry.await_count, 0)


if __name__ == "__main__":
    unittest.main()
