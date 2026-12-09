"""Идемпотентность исполнения на стороне оркестратора."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from core import db

SUCCESS_OUTCOMES = frozenset({"executed", "duplicate", "toggled", "updated"})


@dataclass
class StoredResult:
    duplicate: bool
    result: dict


async def execute(key: str, sub: str, action: str, fn: Callable[[], Awaitable[dict]]) -> StoredResult:
    with db.connect() as conn, conn.cursor() as cur:
        await asyncio.to_thread(cur.execute, "select pg_advisory_xact_lock(hashtext(%s))", (key,))
        row = cur.execute("select result from idempotency where key = %s", (key,)).fetchone()
        if row is not None:
            conn.commit()
            return StoredResult(duplicate=True, result=row[0])

        result = await fn()
        if result.get("error") or result.get("outcome") not in SUCCESS_OUTCOMES:
            conn.rollback()
            return StoredResult(duplicate=False, result=result)

        cur.execute(
            "insert into idempotency(key, sub, action, result) values (%s, %s, %s, %s)"
            " on conflict (key) do nothing",
            (key, sub, action, json.dumps(result, ensure_ascii=False)),
        )
        conn.commit()
        return StoredResult(duplicate=False, result=result)
