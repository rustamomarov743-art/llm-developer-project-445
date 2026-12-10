"""Обёртки MCP-инструментов: субъект из сессии и один журналируемый вызов."""
from __future__ import annotations

import copy
import json
import time
from datetime import datetime, timezone

from agents import FunctionTool
from agents.run_context import RunContextWrapper
from mcp.shared.exceptions import MCPError

from app import audit, cards, permissions
from app.sessions import Session, pep_of
from app.tooling import call_tool, log_tool
from core import config


def wrap_mcp_tool(
    session: Session,
    name: str,
    *,
    trace_id: str = "",
    guard_state: dict | None = None,
) -> FunctionTool:
    trace_id = trace_id or getattr(session, "trace_id", "")
    turn_guard_state = guard_state if guard_state is not None else getattr(session, "guard_state", {"ok": True})

    async def invoke(ctx: RunContextWrapper, input_json: str) -> str:
        started_at = datetime.now(timezone.utc)
        started = time.perf_counter()
        try:
            args = json.loads(input_json) if input_json and input_json.strip() else {}
            if not isinstance(args, dict):
                raise ValueError("аргументы должны быть JSON-объектом")
        except (TypeError, ValueError):
            log_tool(
                trace_id=trace_id,
                tool=name,
                args=None,
                outcome="bad_arguments",
                latency_ms=int((time.perf_counter() - started) * 1000),
                started_at=started_at,
            )
            return json.dumps(
                {"error": "bad_arguments", "detail": "аргументы — не JSON; повтори вызов по схеме"},
                ensure_ascii=False,
            )
        decision = permissions.admit(session.allowlist, name, args)
        if not decision.allowed:
            log_tool(
                trace_id=trace_id,
                tool=name,
                args=args,
                outcome="denied",
                latency_ms=int((time.perf_counter() - started) * 1000),
                started_at=started_at,
            )
            audit.append(
                session.allowlist.sub,
                name,
                "denied",
                trace_id=trace_id,
                session_id=session.session_id,
                args={"tool": name},
                detail=decision.reason,
            )
            return json.dumps({"error": "denied", "reason": decision.reason}, ensure_ascii=False)
        session.note(name)
        prepared_card = None

        async def authorize_prepare(result: dict) -> str | None:
            nonlocal prepared_card
            if not result.get("ok"):
                return None
            candidate = cards.new(session, result["action"], result["details"], result["view"])
            decision = await pep_of(session).prepare(
                candidate,
                trace_id=trace_id,
                guard_state=turn_guard_state,
            )
            if not decision.allowed:
                result.clear()
                result.update({"error": "denied", "reason": decision.reason})
                return decision.reason
            prepared_card = cards.persist(session, candidate)
            return None

        try:
            result = await call_tool(
                session,
                session.pool.resource_of(name),
                name,
                args,
                trace_id=trace_id,
                on_result=authorize_prepare if name.startswith("prepare_") else None,
            )
        except MCPError as e:
            data = e.data if isinstance(e.data, dict) else {}
            return json.dumps(
                {"error": getattr(e, "message", "tool_failed")[:60], **data},
                ensure_ascii=False,
            )
        if prepared_card is not None:
            result = {
                "card_created": True,
                "card": prepared_card.public_view(config.CARD_TTL_SEC),
                "next": "перескажи карточку и спроси подтверждение «да/нет»",
            }
        if name == "create_ticket" and result.get("ticket_id"):
            audit.append(
                session.allowlist.sub,
                "create_ticket",
                "escalated",
                trace_id=trace_id,
                session_id=session.session_id,
                args={"ticket_id": result["ticket_id"]},
            )
        return json.dumps(result, ensure_ascii=False)

    schema = copy.deepcopy(session.pool.tool_schema(name))
    return FunctionTool(
        name=name,
        description=session.pool.tool_description(name),
        params_json_schema=schema,
        on_invoke_tool=invoke,
    )


def wrap_tools(
    session: Session,
    names: list[str],
    *,
    trace_id: str = "",
    guard_state: dict | None = None,
) -> list[FunctionTool]:
    known = set(session.pool.tool_names())
    visible = set(permissions.visible_tools(session.allowlist, list(known)))
    return [
        wrap_mcp_tool(session, n, trace_id=trace_id, guard_state=guard_state)
        for n in names
        if n in visible
    ]
