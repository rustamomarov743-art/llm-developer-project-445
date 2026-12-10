"""Сохранённые карточки действий и кодовый автомат их состояний."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from core import config, db

YES = ("да", "ага", "давай", "конечно", "подтверждаю", "подтверди", "верно", "угу", "продолжай")
NO = ("нет", "не надо", "отмена", "отменить", "откажись", "не нужно", "стоп")
OPERATOR = ("оператор", "человека", "живой человек", "поддержку", "менеджера", "специалиста")


@dataclass
class Card:
    pending_id: str
    action: str
    details: dict
    view: dict
    session_id: str
    sub: str
    expires_at: datetime | None = None
    state: str = "pending"

    def public_view(self, ttl_sec: int) -> dict:
        return {**self.view, "action": self.action, "details": self.details, "ttl_sec": ttl_sec}


def new(session, action: str, details: dict, view: dict) -> Card:
    pending_id = f"p_{uuid.uuid4().hex[:8]}"
    expires = datetime.now(timezone.utc) + timedelta(seconds=config.CARD_TTL_SEC)
    return Card(pending_id, action, details, view, session.session_id, session.allowlist.sub, expires)


def persist(session, card: Card) -> Card:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "update pending_cards set state = 'replaced'"
            " where session_id = %s and state = 'pending'",
            (session.session_id,),
        )
        cur.execute(
            "insert into pending_cards(pending_id, session_id, sub, action, details, card, expires_at)"
            " values (%s, %s, %s, %s, %s, %s, %s)",
            (
                card.pending_id, session.session_id, session.allowlist.sub, card.action,
                _json(card.details), _json(card.view), card.expires_at,
            ),
        )
        conn.commit()
    session.pending_card = card
    return card


def create(session, action: str, details: dict, view: dict) -> Card:
    """Создать единственную pending-карточку сессии, заменив прежнюю."""
    return persist(session, new(session, action, details, view))


def get(session, pending_id: str) -> Card | None:
    row = db.fetchone(
        "select pending_id, action, details, card, sub, state, expires_at from pending_cards"
        " where session_id = %s and pending_id = %s",
        (session.session_id, pending_id),
    )
    return _from_row(session, row) if row else None


def active(session) -> Card | None:
    """Вернуть ожидающую решения или уже подтверждённую карточку сессии."""
    if getattr(session, "pending_card", None) is not None:
        card = get(session, session.pending_card.pending_id)
        if card is not None and card.state in {"pending", "confirmed"}:
            session.pending_card = card
            return card
        session.pending_card = None
    row = db.fetchone(
        "select pending_id, action, details, card, sub, state, expires_at from pending_cards"
        " where session_id = %s and state = 'pending'"
        " order by created_at desc limit 1",
        (session.session_id,),
    )
    if row is None:
        return None
    card = _from_row(session, row)
    session.pending_card = card
    return card


def settle(session, card: Card, state: str) -> bool:
    """Атомарно перевести только pending-карточку; вернуть наличие победителя."""
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "update pending_cards set state = %s"
            " where pending_id = %s and session_id = %s and state = 'pending'",
            (state, card.pending_id, session.session_id),
        )
        changed = cur.rowcount == 1
        conn.commit()
    if changed:
        card.state = state
        if session.pending_card is not None and session.pending_card.pending_id == card.pending_id:
            if state == "confirmed":
                session.pending_card = card
            else:
                session.pending_card = None
    return changed


def is_expired(card: Card) -> bool:
    return (
        card.state == "pending"
        and card.expires_at is not None
        and datetime.now(timezone.utc) >= card.expires_at
    )


def remaining_ttl(card: Card) -> int:
    if card.expires_at is None:
        return config.CARD_TTL_SEC
    return max(0, int(card.expires_at.timestamp() - datetime.now(timezone.utc).timestamp()))


def classify_answer(text: str) -> str:
    """Ответ на карточку: yes / no / operator / topic, без вызова LLM."""
    lowered = text.strip().lower()
    if any(w in lowered for w in YES):
        return "yes"
    if any(w in lowered for w in NO):
        return "no"
    if any(w in lowered for w in OPERATOR):
        return "operator"
    return "topic"


def _from_row(session, row: dict) -> Card:
    return Card(
        pending_id=row["pending_id"],
        action=row["action"],
        details=row["details"],
        view=row["card"],
        session_id=session.session_id,
        sub=row["sub"],
        expires_at=row["expires_at"],
        state=row["state"],
    )


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)
