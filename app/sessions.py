"""Сессии чата: identity, соединения с MCP, история планировщика.

Одна сессия = один пользователь чата. При открытии сессии backend —
доверенный клиент — выпускает у издателя токены для всех MCP-серверов
(по одному на resource, RFC 8707) и держит открытые соединения.

Сессия подключает read-MCP и action-MCP. Claims проверенного issuer-токена
строят allowlist и определяют субъекта операций, видимые инструменты и аудит.
PEP создаётся лениво функцией pep_of(session); guard_state принадлежит ходу
и передаётся в PDP как guard_ok.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from app import permissions
from core import config, db
from core.mcpclient import McpPool
from core.tokens import Tokens


@dataclass
class Session:
    login: str
    user: config.User
    tokens: Tokens
    pool: McpPool
    claims: dict
    allowlist: permissions.Allowlist
    thread: list = field(default_factory=list)   # история планировщика
    trace: list[str] = field(default_factory=list)
    trace_id: str = ""                           # сквозной id текущего хода
    planner: object | None = None                # собирается лениво на первом ходе
    pending_card: object | None = None           # живая карточка подтверждения
    pep: object | None = None
    guard_state: dict = field(default_factory=lambda: {"ok": True})
    session_id: str = field(default_factory=lambda: f"sess_{uuid.uuid4().hex[:8]}")

    def note(self, tool: str) -> None:
        self.trace.append(tool)


SESSIONS: dict[str, Session] = {}


async def open_session(login: str) -> Session:
    user = config.USERS.get(login)
    if user is None:
        raise KeyError(f"неизвестный пользователь: {login}")

    tokens = Tokens(login)
    claims = await tokens.claims("crm")
    allowlist = permissions.allowlist_from_claims(claims)
    pool = McpPool(tokens, resource_keys=("crm", "billing", "kb", "actions"))
    await pool.connect()

    session = Session(
        login=login,
        user=user,
        tokens=tokens,
        pool=pool,
        claims=claims,
        allowlist=allowlist,
    )
    db.execute(
        "insert into sessions(session_id, login, sub) values (%s, %s, %s)",
        (session.session_id, login, session.allowlist.sub),
    )
    SESSIONS[session.session_id] = session
    return session


def get(session_id: str) -> Session | None:
    return SESSIONS.get(session_id)


def pep_of(session):
    if getattr(session, "pep", None) is None:
        from app.pep import Pep

        guard_state = getattr(session, "guard_state", None)
        if guard_state is None:
            guard_state = {"ok": True}
            session.guard_state = guard_state
        session.pep = Pep(session.session_id, session.claims, guard_state)
    return session.pep
