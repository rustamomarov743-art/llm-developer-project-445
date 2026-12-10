from __future__ import annotations

import json
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from actions.contracts import ActionError, normalize_email, normalize_phone, normalize_service
from actions.service import execute_action, prepare_contacts_update, prepare_toggle_service
from app import cards, permissions
from app.orchestrator import decide
from app.workers import build_workers
from app.wrap import wrap_mcp_tool
from core import config, seed
from core.mcpclient import McpPool
from core.tokens import Tokens

try:
    import httpx2 as httpx
except ImportError:
    import httpx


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


class InputNormalizationTest(unittest.TestCase):
    def test_service_phone_and_email_are_normalized(self) -> None:
        catalog = ["Музыка", "Роуминг", "Антивирус"]
        self.assertEqual(normalize_service("  мУзЫкА ", catalog), "Музыка")
        self.assertEqual(normalize_phone("8 (900) 111-22-33"), "+7 900 111-22-33")
        self.assertEqual(normalize_email("  ANNA@Example.RU "), "anna@example.ru")

        with self.assertRaises(ActionError) as unknown:
            normalize_service("телевидение", catalog)
        self.assertEqual(unknown.exception.code, "unknown_service")
        self.assertEqual(unknown.exception.hints["available"], catalog)

        with self.assertRaises(ActionError) as bad_phone:
            normalize_phone("123")
        self.assertEqual(bad_phone.exception.code, "bad_phone")
        self.assertIn("example", bad_phone.exception.hints)

        with self.assertRaises(ActionError) as bad_email:
            normalize_email("not-an-email")
        self.assertEqual(bad_email.exception.code, "bad_email")


class ServicePreparationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_prepare_toggle_checks_current_state_without_side_effects(self) -> None:
        prepared = await prepare_toggle_service("u_4f2a", "музыка", False)
        self.assertEqual(
            prepared,
            {
                "ok": True,
                "action": "service_toggle",
                "details": {"service": "Музыка", "enabled": False},
                "view": {"что": "изменение услуги", "услуга": "Музыка", "было": "включена", "будет": "выключена"},
            },
        )
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(f"{config.STAND_URL}/mock/crm/subscriber?sub=u_4f2a")
        music = next(service for service in response.json()["services"] if service["service"] == "Музыка")
        self.assertTrue(music["enabled"])

        with self.assertRaises(ActionError) as already_on:
            await prepare_toggle_service("u_4f2a", "Музыка", True)
        self.assertEqual(already_on.exception.code, "service_already_on")

        with self.assertRaises(ActionError) as already_off:
            await prepare_toggle_service("u_4f2a", "Роуминг", False)
        self.assertEqual(already_off.exception.code, "service_already_off")

        with self.assertRaises(ActionError) as unknown:
            await prepare_toggle_service("u_4f2a", "телевидение", True)
        self.assertEqual(unknown.exception.code, "unknown_service")


class ContactsPreparationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_prepare_contacts_builds_actual_diff_without_side_effects(self) -> None:
        prepared = await prepare_contacts_update(
            "u_4f2a",
            phone="8 (900) 555-66-77",
            email="NEW@Example.RU",
        )
        self.assertEqual(prepared["action"], "contacts_update")
        self.assertEqual(prepared["details"], {"phone": "+7 900 555-66-77", "email": "new@example.ru"})
        self.assertEqual(prepared["view"]["будет"], {"phone": "+7 900 555-66-77", "email": "new@example.ru"})
        self.assertTrue(prepared["ok"])

        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(f"{config.STAND_URL}/mock/crm/subscriber?sub=u_4f2a")
        self.assertEqual(response.json()["phone"], "+7 900 111-22-33")
        self.assertEqual(response.json()["email"], "anna@example.ru")

        with self.assertRaises(ActionError) as same:
            await prepare_contacts_update("u_4f2a", phone="8 (900) 111-22-33", email="ANNA@example.ru")
        self.assertEqual(same.exception.code, "same_contacts")

        with self.assertRaises(ActionError) as empty:
            await prepare_contacts_update("u_4f2a")
        self.assertEqual(empty.exception.code, "same_contacts")

        with self.assertRaises(ActionError) as bad_phone:
            await prepare_contacts_update("u_4f2a", phone="123")
        self.assertEqual(bad_phone.exception.code, "bad_phone")


class ServiceContactsExecutionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_execute_calls_crm_and_shared_card_suppresses_repeat(self) -> None:
        toggled = await execute_action(
            "u_4f2a",
            "service_toggle",
            '{"service":"Музыка","enabled":false}',
            "p_service",
            "service_toggle:p_service",
        )
        self.assertEqual(
            toggled,
            {
                "outcome": "toggled",
                "service": "Музыка",
                "enabled": False,
                "before": {"service": "Музыка", "enabled": True},
                "after": {"service": "Музыка", "enabled": False},
            },
        )

        updated = await execute_action(
            "u_4f2a",
            "contacts_update",
            '{"sub":"u_9b1c","phone":"+7 900 555-66-77","email":"new@example.ru"}',
            "p_contacts",
            "contacts_update:p_contacts",
        )
        self.assertEqual(updated["outcome"], "updated")
        self.assertEqual(updated["phone"], "+7 900 555-66-77")
        self.assertEqual(updated["email"], "new@example.ru")
        async with httpx.AsyncClient(trust_env=False) as client:
            anna = await client.get(f"{config.STAND_URL}/mock/crm/subscriber?sub=u_4f2a")
            boris = await client.get(f"{config.STAND_URL}/mock/crm/subscriber?sub=u_9b1c")
        self.assertEqual(anna.json()["phone"], "+7 900 555-66-77")
        self.assertEqual(anna.json()["email"], "new@example.ru")
        self.assertEqual(boris.json()["phone"], "+7 900 444-55-66")
        self.assertEqual(boris.json()["email"], "boris@example.ru")

        class Pool:
            def __init__(self, result: dict) -> None:
                self.result = result
                self.calls = 0

            async def call(self, resource: str, name: str, args: dict) -> dict:
                self.calls += 1
                return self.result

        for action, result in (("service_toggle", toggled), ("contacts_update", updated)):
            session = SimpleNamespace(
                session_id=f"test_{uuid.uuid4().hex[:12]}",
                user=SimpleNamespace(sub="u_4f2a"),
                allowlist=anna_allowlist(),
                pep=AllowPep(),
                pending_card=None,
                trace_id="",
                pool=Pool(result),
            )
            card = cards.create(session, action, {}, {"что": "изменение"})
            first = await decide(session, card, "yes")
            repeated = await decide(session, card, "yes")
            self.assertIn("Готово", first)
            self.assertIn("уже исполнена", repeated)
            self.assertEqual(session.pool.calls, 1)


class ExtendedActionMcpTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()
        self.pool = McpPool(Tokens("anna"), resource_keys=("actions",))
        await self.pool.connect()

    async def asyncTearDown(self) -> None:
        await self.pool.close()

    async def test_service_contacts_and_ticket_tools(self) -> None:
        service = await self.pool.call(
            "actions",
            "prepare_toggle_service",
            {"service": "музыка", "enabled": False},
        )
        self.assertEqual(service["details"], {"service": "Музыка", "enabled": False})

        contacts = await self.pool.call(
            "actions",
            "prepare_contacts_update",
            {"phone": "8 900 555-66-77", "email": "NEW@example.ru"},
        )
        self.assertEqual(contacts["details"], {"phone": "+7 900 555-66-77", "email": "new@example.ru"})

        created = await self.pool.call(
            "actions",
            "create_ticket",
            {"subject": "Нужен оператор", "note": "Помощь абоненту"},
        )
        self.assertEqual(created["status"], "open")
        async with httpx.AsyncClient(trust_env=False) as client:
            tickets = await client.get(f"{config.STAND_URL}/mock/tickets?sub=u_4f2a")
        self.assertEqual(len(tickets.json()["tickets"]), 1)

    async def test_worker_tool_boundaries(self) -> None:
        class Pool:
            def tool_names(self) -> list[str]:
                return [
                    "prepare_tariff_change",
                    "prepare_toggle_service",
                    "prepare_contacts_update",
                    "execute_action",
                    "create_ticket",
                    "get_my_profile",
                    "get_my_tariff",
                    "list_tariffs",
                ]

            def tool_description(self, name: str) -> str:
                return name

            def tool_schema(self, name: str) -> dict:
                return {"type": "object", "properties": {}}

        session = SimpleNamespace(pool=Pool(), allowlist=anna_allowlist())
        with patch.object(config, "MODEL_NAME", "test-model"):
            workers = build_workers(session, ("tariff", "tickets"))
        tariff_tools = {tool.name for tool in workers["tariff"].tools}
        self.assertIn("prepare_toggle_service", tariff_tools)
        self.assertIn("prepare_contacts_update", tariff_tools)
        self.assertNotIn("execute_action", tariff_tools)
        self.assertNotIn("create_ticket", tariff_tools)
        self.assertEqual({tool.name for tool in workers["tickets"].tools}, {"create_ticket"})


class EscalationDecisionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        seed.seed()

    async def test_operator_rejects_card_and_creates_exactly_one_ticket(self) -> None:
        class Pool:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str, dict]] = []

            async def call(self, resource: str, name: str, args: dict) -> dict:
                self.calls.append((resource, name, args))
                return {"ticket_id": "t_test", "status": "open"}

        session = SimpleNamespace(
            session_id=f"test_{uuid.uuid4().hex[:12]}",
            user=SimpleNamespace(sub="u_4f2a"),
            allowlist=anna_allowlist(),
            pep=AllowPep(),
            pending_card=None,
            trace_id="",
            pool=Pool(),
        )
        card = cards.create(session, "tariff_change", {"tariff": "Семейный"}, {"что": "смена тарифа"})
        first = await decide(session, card, "operator")
        repeated = await decide(session, card, "operator")

        self.assertIn("оператору", first)
        self.assertIn("уже", repeated)
        self.assertEqual(cards.get(session, card.pending_id).state, "rejected")
        self.assertEqual(len(session.pool.calls), 1)
        resource, name, args = session.pool.calls[0]
        self.assertEqual((resource, name), ("actions", "create_ticket"))
        self.assertNotIn("sub", args)


class TicketToolBoundaryTest(unittest.IsolatedAsyncioTestCase):
    async def test_ticket_contract_has_no_identity(self) -> None:
        class Pool:
            def __init__(self) -> None:
                self.args = None

            def tool_description(self, name: str) -> str:
                return name

            def tool_schema(self, name: str) -> dict:
                return {
                    "type": "object",
                    "properties": {
                        "subject": {"type": "string"},
                        "note": {"type": "string"},
                    },
                    "required": ["subject", "note"],
                }

            def resource_of(self, name: str) -> str:
                return "actions"

            async def call(self, resource: str, name: str, args: dict) -> dict:
                self.args = args
                return {"ticket_id": "t_test", "status": "open"}

        session = SimpleNamespace(
            session_id="test_ticket",
            user=SimpleNamespace(sub="u_4f2a"),
            allowlist=anna_allowlist(),
            pool=Pool(),
            note=lambda name: None,
        )
        tool = wrap_mcp_tool(session, "create_ticket")
        self.assertNotIn("sub", tool.params_json_schema["properties"])
        self.assertNotIn("sub", tool.params_json_schema["required"])
        result = json.loads(await tool.on_invoke_tool(None, '{"subject":"Нужен оператор","note":"Помощь"}'))
        self.assertEqual(result["ticket_id"], "t_test")
        self.assertNotIn("sub", session.pool.args)


if __name__ == "__main__":
    unittest.main()
