"""Оркестратор хода: план → гейт → доменные агенты → редактор → SSE.

Ход — один запрос абонента; оркестратор управляет запуском агентов и
собирает события хода для фронтенда.


TODO(аудит) — аудит: audit.append на все исходы пути действия
  (executed с before/after, duplicate_suppressed, rejected_by_user,
  server_limit, escalated).

TODO(права) — права: «да» → PEP: pep.confirm → pep.execute; при Deny —
  человекочитаемый отказ по reason (session_limit, confirmation_expired,
  card_not_prepared, pdp_unavailable).

TODO(guardrail) — guardrail: input-проверка реплики до всего хода (unsafe →
  отказ, запись в аудит); output-проверка ответа и карточки до показа;
  недоступный сервис → session.guard_state["ok"] = False (fail-closed
  для действий), чтение продолжается.
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable

from app import cards, idempotency
from app.editor import build_editor, editor_task
from app.llm import run_agent
from app.planner import build_planner, gate, next_plan
from app.workers import build_workers

Emit = Callable[[dict], Awaitable[None]]


def _expired_reply(session, card: cards.Card) -> str:
    cards.settle(session, card, "expired")
    return "Срок действия карточки истёк. Повторите исходный запрос."


async def execute_pending(session, card: cards.Card) -> str:
    current = cards.get(session, card.pending_id)
    if current is None:
        return "Карточка действия не найдена. Повторите исходный запрос."
    if current.state == "pending" and cards.is_expired(current):
        return _expired_reply(session, current)
    if current.state == "pending" and not cards.settle(session, current, "confirmed"):
        return "Решение по этой карточке уже принято; повторное исполнение не запускалось."
    if current.state != "confirmed":
        return "Эта карточка уже закрыта; исполнение не запускалось."

    key = f"{current.action}:{current.pending_id}"

    async def invoke() -> dict:
        return await session.pool.call(
            "actions",
            "execute_action",
            {
                "sub": session.user.sub,
                "action": current.action,
                "details_json": json.dumps(current.details, ensure_ascii=False),
                "pending_id": current.pending_id,
                "idempotency_key": key,
            },
        )

    stored = await idempotency.execute(key, session.user.sub, current.action, invoke)
    if stored.duplicate or stored.result.get("outcome") == "duplicate":
        return "Эта операция уже исполнена — повтор не выполнялся."
    outcome = stored.result.get("outcome")
    if outcome in {"executed", "toggled", "updated"}:
        before = stored.result.get("before")
        after = stored.result.get("after")
        if before is not None and after is not None:
            return f"Готово: изменение исполнено: {before} → {after}."
        return "Готово: действие исполнено."
    if outcome == "daily_limit":
        return "Дневной лимит смен тарифа исчерпан; изменение не выполнено."
    return "Не удалось исполнить действие. Результат неизвестен; можно повторить «да»."


async def reject_pending(session, card: cards.Card) -> str:
    current = cards.get(session, card.pending_id)
    if current is None:
        return "Карточка действия не найдена."
    if current.state == "pending" and cards.is_expired(current):
        return _expired_reply(session, current)
    if current.state != "pending":
        return "Решение по этой карточке уже принято; отмена не выполнялась."
    if cards.settle(session, current, "rejected"):
        return "Отменяю: изменение не выполнялось."
    return "Решение по этой карточке уже принято; отмена не выполнялась."


async def escalate_pending(session, card: cards.Card) -> str:
    current = cards.get(session, card.pending_id)
    if current is None:
        return "Карточка действия не найдена."
    if current.state == "pending" and cards.is_expired(current):
        return _expired_reply(session, current)
    if current.state != "pending":
        return "Решение по этой карточке уже принято; новая заявка не создавалась."
    if not cards.settle(session, current, "rejected"):
        return "Решение по этой карточке уже принято; новая заявка не создавалась."
    result = await session.pool.call(
        "actions",
        "create_ticket",
        {
            "sub": session.user.sub,
            "subject": "Обращение из карточки действия",
            "note": f"Эскалация из карточки {current.pending_id}; исходное действие отменено",
        },
    )
    return f"Передаю обращение оператору. Заявка {result.get('ticket_id', 'создана')}; исходное действие отменено."


async def decide(session, card: cards.Card, answer: str) -> str:
    session.trace_id = f"tr_{uuid.uuid4().hex[:12]}"
    if answer == "yes":
        return await execute_pending(session, card)
    if answer == "no":
        return await reject_pending(session, card)
    if answer == "operator":
        return await escalate_pending(session, card)
    return "Ответ на карточку не распознан; действие не выполнялось."


def _kb_sources(runs: list[dict]) -> list[str]:
    sources: list[str] = []
    seen: set[str] = set()
    for run in runs:
        for tool in run["tools"]:
            if tool.get("name") != "search_kb":
                continue
            output = tool.get("output", {})
            if isinstance(output, str):
                try:
                    output = json.loads(output)
                except ValueError:
                    continue
            for hit in output.get("results", []):
                source = hit.get("source")
                if source and source not in seen:
                    seen.add(source)
                    sources.append(source)
    return sources


async def run_turn(session, message: str, emit: Emit) -> None:
    session.trace_id = f"tr_{uuid.uuid4().hex[:12]}"
    active_card = cards.active(session)
    previous_pending_id = active_card.pending_id if active_card and active_card.state == "pending" else None
    if active_card is not None:
        answer = cards.classify_answer(message)
        if answer in {"yes", "no", "operator"}:
            reply = await decide(session, active_card, answer)
            await emit({"type": "reply", "text": reply, "sources": []})
            return
    if session.planner is None:
        session.planner = build_planner()
    plan, session.thread = await next_plan(session.planner, session.thread, message)
    steps, dropped = gate(plan)
    session.trace.extend(dropped)
    await emit(
        {
            "type": "plan",
            "agents": [f"{step.agent} — {step.task}" for step in steps],
            "dropped": [f"{item['agent']} — {item['task']}: {item['reason']}" for item in dropped],
        }
    )
    if not steps and plan.question:
        await emit({"type": "reply", "text": plan.question, "sources": []})
        return

    workers = build_workers(session, tuple(step.agent for step in steps))
    runs: list[dict] = []
    for step in steps:
        result = await run_agent(workers[step.agent], step.task, trace_id=session.trace_id)
        runs.append({"agent": step.agent, "task": step.task, "action": step.action, **result})
        pending = session.pending_card
        if (
            pending is not None
            and pending.state == "pending"
            and pending.pending_id != previous_pending_id
        ):
            await emit(
                {
                    "type": "card",
                    "pending_id": pending.pending_id,
                    "card": pending.public_view(cards.remaining_ttl(pending)),
                }
            )
            return

    edited = await run_agent(build_editor(session), editor_task(message, runs), trace_id=session.trace_id)
    await emit({"type": "reply", "text": edited["report"], "sources": _kb_sources(runs)})
