"""Append-only аудит действий и безопасные метаданные без текста переписки."""
from __future__ import annotations

import json

from core import db

OUTCOMES = frozenset({
    "executed",
    "duplicate_suppressed",
    "rejected_by_user",
    "rejected_by_contract",
    "expired",
    "escalated",
    "denied",
    "guardrail_unsafe",
    "guardrail_degraded",
    "token_refreshed",
    "server_limit",
    "budget_exhausted",
    "error",
})

REDACTED = "[redacted]"
TRUNCATED = "[truncated]"
MAX_VALUE_LENGTH = 120
REDACTED_KEYS = frozenset({"query", "subject", "note", "phone", "email"})


def safe_args(value):
    if isinstance(value, dict):
        safe = {}
        for key, item in value.items():
            if key in REDACTED_KEYS:
                safe[key] = REDACTED
            elif key == "details_json" and isinstance(item, str):
                try:
                    safe[key] = safe_args(json.loads(item))
                except (TypeError, ValueError):
                    safe[key] = REDACTED
            else:
                safe[key] = safe_args(item)
        return safe
    if isinstance(value, list):
        return [safe_args(item) for item in value]
    if isinstance(value, tuple):
        return [safe_args(item) for item in value]
    if isinstance(value, str) and len(value) > MAX_VALUE_LENGTH:
        return value[:MAX_VALUE_LENGTH] + TRUNCATED
    return value


def append(
    who: str,
    what: str,
    outcome: str,
    *,
    trace_id: str | None = None,
    session_id: str | None = None,
    args: dict | None = None,
    before=None,
    after=None,
    idempotency_key: str | None = None,
    detail: str | None = None,
) -> None:
    if outcome not in OUTCOMES:
        raise ValueError(f"Неизвестный исход аудита: {outcome}")
    db.execute(
        "insert into audit_log"
        "(trace_id, session_id, who, what, outcome, args, before, after, idempotency_key, detail)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            trace_id,
            session_id,
            who,
            what,
            outcome,
            _json(safe_args(args)) if args is not None else None,
            _json(before) if before is not None else None,
            _json(after) if after is not None else None,
            idempotency_key,
            detail,
        ),
    )


def tail(n: int = 20, who: str | None = None) -> list[dict]:
    if who is None:
        return db.fetchall("select * from audit_log order by ts desc, id desc limit %s", (n,))
    return db.fetchall(
        "select * from audit_log where who = %s order by ts desc, id desc limit %s",
        (who, n),
    )


def trace(trace_id: str) -> list[dict]:
    return db.fetchall("select * from audit_log where trace_id = %s order by ts, id", (trace_id,))


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)
