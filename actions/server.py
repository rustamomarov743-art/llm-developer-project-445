"""Action-MCP: JWT resource server; субъект берётся только из claims."""
from __future__ import annotations

from collections.abc import Awaitable
from contextlib import asynccontextmanager

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.shared.exceptions import MCPError
from starlette.applications import Starlette
from starlette.routing import Mount

from actions import service as service_module
from actions.contracts import ActionError
from core.config import RESOURCES
from core.server_auth import make_mcp_server

actions = make_mcp_server(
    "actions",
    resource=RESOURCES["actions"],
    instructions="Подготовка и исполнение действий абонента мобильного оператора.",
)


def _subject() -> str:
    access_token = get_access_token()
    assert access_token is not None and access_token.subject is not None
    return access_token.subject


async def _run(operation: Awaitable[dict]) -> dict:
    try:
        return await operation
    except ActionError as e:
        raise MCPError(code=-32002, message=e.code, data=e.to_tool_result()) from e


@actions.tool()
async def prepare_tariff_change(tariff: str) -> dict:
    """Подготовить смену тарифа без изменения данных; вернуть карточку с ценами."""
    return await _run(service_module.prepare_tariff_change(_subject(), tariff))


@actions.tool()
async def prepare_toggle_service(service: str, enabled: bool) -> dict:
    """Подготовить включение или отключение услуги без изменения данных."""
    return await _run(service_module.prepare_toggle_service(_subject(), service, enabled))


@actions.tool()
async def prepare_contacts_update(phone: str | None = None, email: str | None = None) -> dict:
    """Подготовить обновление телефона и/или почты без изменения данных."""
    return await _run(service_module.prepare_contacts_update(_subject(), phone, email))


@actions.tool()
async def create_ticket(subject: str, note: str) -> dict:
    """Создать заявку живому оператору без карточки действия."""
    return await _run(service_module.create_ticket(_subject(), subject, note))


@actions.tool()
async def execute_action(
    action: str,
    details_json: str,
    pending_id: str,
    idempotency_key: str,
) -> dict:
    """Исполнить подготовленное действие; только для кода оркестратора после решения абонента."""
    return await _run(
        service_module.execute_action(
            _subject(),
            action,
            details_json,
            pending_id,
            idempotency_key,
        )
    )


@asynccontextmanager
async def lifespan(app):
    manager = actions.session_manager.run()
    await manager.__aenter__()
    try:
        yield
    finally:
        await manager.__aexit__(None, None, None)


app = Starlette(
    routes=[Mount("/actions", app=actions.streamable_http_app())],
    lifespan=lifespan,
)
