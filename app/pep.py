"""PEP: только PDP разрешает Prepare, ConfirmCard и Execute."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import httpx

from app import audit
from core import config


@dataclass
class Decision:
    allowed: bool
    reason: str = ""


class Pep:
    def __init__(self, session_id: str, claims: dict, guard_state: dict) -> None:
        self.session_id = session_id
        self.claims = claims
        self.guard_state = guard_state
        self._opened = False
        self._open_lock = asyncio.Lock()

    async def _open(self) -> None:
        if self._opened:
            return
        async with self._open_lock:
            if self._opened:
                return
            raw_scopes = self.claims.get("scope", "")
            scopes = raw_scopes.split() if isinstance(raw_scopes, str) else list(raw_scopes)
            async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                response = await client.post(
                    f"{config.PDP_URL}/session",
                    json={
                        "session_id": self.session_id,
                        "subject": {
                            "sub": self.claims["sub"],
                            "role": self.claims["role"],
                            "scopes": scopes,
                        },
                    },
                )
                response.raise_for_status()
            self._opened = True

    def _input(self, card, guard_state: dict | None = None) -> dict:
        raw_scopes = self.claims.get("scope", "")
        scopes = raw_scopes.split() if isinstance(raw_scopes, str) else list(raw_scopes)
        state = self.guard_state if guard_state is None else guard_state
        return {
            "action": card.action,
            "pending_id": card.pending_id,
            "details": json.dumps(card.details, ensure_ascii=False, sort_keys=True),
            "guard_ok": bool(state.get("ok", False)),
            "sub": self.claims["sub"],
            "role": self.claims["role"],
            "scopes": scopes,
        }

    async def _request(self, path: str, payload: dict) -> dict:
        await self._open()
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            response = await client.post(f"{config.PDP_URL}{path}", json=payload)
            if response.status_code == 404:
                self._opened = False
                await self._open()
                response = await client.post(f"{config.PDP_URL}{path}", json=payload)
            response.raise_for_status()
        return response.json()

    async def prepare(self, card, *, trace_id: str = "", guard_state: dict | None = None) -> Decision:
        return await self._decide(
            "/authorize",
            {"session_id": self.session_id, "action": "Prepare", "input": self._input(card, guard_state)},
            card,
            trace_id,
        )

    async def confirm(self, card, *, trace_id: str = "", guard_state: dict | None = None) -> Decision:
        return await self._decide(
            "/confirm",
            {"session_id": self.session_id, "input": self._input(card, guard_state)},
            card,
            trace_id,
        )

    async def execute(self, card, *, trace_id: str = "", guard_state: dict | None = None) -> Decision:
        return await self._decide(
            "/authorize",
            {"session_id": self.session_id, "action": "Execute", "input": self._input(card, guard_state)},
            card,
            trace_id,
        )

    async def _decide(self, path: str, payload: dict, card, trace_id: str) -> Decision:
        try:
            body = await self._request(path, payload)
            if body.get("decision") not in {"Allow", "Deny"}:
                raise ValueError("PDP вернул неизвестное решение")
            decision = Decision(body["decision"] == "Allow", body.get("reason", ""))
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            decision = Decision(False, "pdp_unavailable")
        if not decision.allowed:
            audit.append(
                self.claims["sub"],
                card.action,
                "denied",
                trace_id=trace_id,
                session_id=self.session_id,
                args={"action": card.action, "pending_id": card.pending_id},
                detail=decision.reason,
            )
        return decision
