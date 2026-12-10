"""Единая запись логических MCP-вызовов, включая вызовы из кода оркестратора."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from mcp.shared.exceptions import MCPError

from app import audit
from core import db

CONTRACT_ERROR_CODE = -32002


def log_tool(
    *,
    trace_id: str,
    tool: str,
    args: dict | None,
    outcome: str,
    latency_ms: int,
    started_at: datetime,
) -> None:
    db.execute(
        "insert into tool_calls(ts, trace_id, tool, args, outcome, latency_ms)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            started_at,
            trace_id,
            tool,
            json.dumps(audit.safe_args(args), ensure_ascii=False) if args is not None else None,
            outcome,
            latency_ms,
        ),
    )


async def call_tool(
    session,
    resource: str,
    name: str,
    args: dict,
    *,
    trace_id: str,
    on_result=None,
) -> dict:
    started_at = datetime.now(timezone.utc)
    started = time.perf_counter()
    outcome = "ok"
    audit_outcome = None
    detail = None
    try:
        result = await session.pool.call(resource, name, args)
        if result.get("error"):
            outcome = "error"
            audit_outcome = "error"
            detail = "tool_failed"
        elif on_result is not None:
            denied_reason = await on_result(result)
            if denied_reason:
                outcome = "denied"
                detail = denied_reason
        return result
    except MCPError as e:
        if getattr(e, "code", None) == CONTRACT_ERROR_CODE:
            outcome = "rejected_by_contract"
            data = e.data if isinstance(e.data, dict) else {}
            detail = data.get("error", "rejected_by_contract")
        else:
            outcome = "error"
            detail = "tool_failed"
        audit_outcome = outcome
        raise
    except Exception:
        outcome = "error"
        audit_outcome = "error"
        detail = "tool_failed"
        raise
    finally:
        log_tool(
            trace_id=trace_id,
            tool=name,
            args=args,
            outcome=outcome,
            latency_ms=int((time.perf_counter() - started) * 1000),
            started_at=started_at,
        )
        if audit_outcome is not None:
            audit.append(
                session.allowlist.sub,
                name,
                audit_outcome,
                trace_id=trace_id,
                session_id=session.session_id,
                args={"tool": name},
                detail=detail,
            )
