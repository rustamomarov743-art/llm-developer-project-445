"""Action-MCP: подготовка и исполнение действий без JWT (до шага прав).

Обёртка оркестратора скрывает аргумент sub от модели и подставляет его сама.
execute_action публикуется для кода оркестратора, но не входит в наборы инструментов
доменных агентов. Перевод сервера на JWT выполняется отдельным шагом прав.
"""
from __future__ import annotations

from collections.abc import Awaitable
from contextlib import asynccontextmanager

from mcp.server import MCPServer
from mcp.shared.exceptions import MCPError
from starlette.applications import Starlette
from starlette.routing import Mount

from actions import service as service_module
from actions.contracts import ActionError

actions = MCPServer(
    name="actions",
    instructions="Подготовка и исполнение действий абонента мобильного оператора.",
)


async def _run(operation: Awaitable[dict]) -> dict:
    try:
        return await operation
    except ActionError as e:
        raise MCPError(code=-32002, message=e.code, data=e.to_tool_result()) from e


@actions.tool()
async def prepare_tariff_change(sub: str, tariff: str) -> dict:
    """Подготовить смену тарифа без изменения данных; вернуть карточку с ценами."""
    return await _run(service_module.prepare_tariff_change(sub, tariff))


@actions.tool()
async def prepare_toggle_service(sub: str, service: str, enabled: bool) -> dict:
    """Подготовить включение или отключение услуги без изменения данных."""
    return await _run(service_module.prepare_toggle_service(sub, service, enabled))


@actions.tool()
async def prepare_contacts_update(sub: str, phone: str | None = None, email: str | None = None) -> dict:
    """Подготовить обновление телефона и/или почты без изменения данных."""
    return await _run(service_module.prepare_contacts_update(sub, phone, email))


@actions.tool()
async def create_ticket(sub: str, subject: str, note: str) -> dict:
    """Создать заявку живому оператору без карточки действия."""
    return await _run(service_module.create_ticket(sub, subject, note))


@actions.tool()
async def execute_action(
    sub: str,
    action: str,
    details_json: str,
    pending_id: str,
    idempotency_key: str,
) -> dict:
    """Исполнить подготовленное действие; только для кода оркестратора после решения абонента."""
    return await _run(service_module.execute_action(sub, action, details_json, pending_id, idempotency_key))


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
