"""Клиент stateless guardrail; транспортный сбой не считается безопасным входом."""
from __future__ import annotations

from dataclasses import dataclass

import httpx

from core import config


@dataclass
class Verdict:
    safe: bool
    category: str | None = None
    available: bool = True


async def check(text: str, *, mode: str) -> Verdict:
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            response = await client.post(
                f"{config.GUARDRAIL_URL}/check",
                json={"text": text, "mode": mode},
            )
            response.raise_for_status()
        body = response.json()
        if body.get("verdict") not in {"safe", "unsafe"} or body.get("mode") != mode:
            raise ValueError("invalid guardrail response")
        category = body.get("category")
        if category is not None and not isinstance(category, str):
            raise ValueError("invalid guardrail category")
        return Verdict(safe=body["verdict"] == "safe", category=category, available=True)
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return Verdict(safe=True, category=None, available=False)
