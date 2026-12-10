"""Оркестратор хода: план → гейт → доменные агенты → редактор → SSE.

Ход — один запрос абонента; оркестратор управляет запуском агентов и
собирает события хода для фронтенда.

Prepare, ConfirmCard и Execute разрешаются только через PEP/PDP. Согласие
и попытка исполнения разделены; повтор успеха не создаёт новый Execute.

Входная реплика проверяется до остального хода; видимые reply/card —
перед SSE. Деградация сохраняет чтение и закрывает действия через PDP.
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable

from app import audit, cards, guardrail_client, idempotency, permissions
from app.editor import build_editor, editor_task
from app.llm import run_agent
from app.planner import build_planner, gate, next_plan
from app.sessions import pep_of
from app.tooling import call_tool
from app.workers import build_workers

Emit = Callable[[dict], Awaitable[None]]

GUARD_REFUSAL = "Не могу выполнить этот запрос из-за небезопасных инструкций."
GUARD_DEGRADED = "Проверка безопасности временно недоступна; действие не выполняется. Могу помочь со справочной информацией."


def _guard_audit(session, outcome: str, mode: str, detail: str, trace_id: str, card=None) -> None:
    args = {"mode": mode}
    if card is not None:
        args.update({"action": card.action, "pending_id": card.pending_id})
    audit.append(
        session.allowlist.sub,
        "guardrail_input" if mode == "input" else "guardrail_output",
        outcome,
        trace_id=trace_id,
        session_id=session.session_id,
        args=args,
        detail=detail,
    )


def _mark_degraded(session, state: dict, mode: str, trace_id: str, card=None) -> None:
    state["ok"] = False
    if state.get("degraded"):
        return
    state["degraded"] = True
    _guard_audit(session, "guardrail_degraded", mode, mode, trace_id, card)


async def _input_allowed(session, message: str, state: dict, trace_id: str) -> bool:
    result = await guardrail_client.check(message, mode="input")
    if not result.available:
        _mark_degraded(session, state, "input", trace_id)
        return True
    if not result.safe:
        state["ok"] = False
        _guard_audit(session, "guardrail_unsafe", "input", result.category or "unsafe", trace_id)
        return False
    state["ok"] = True
    return True


async def _emit_reply(session, emit: Emit, text: str, sources: list[str], state: dict, trace_id: str) -> None:
    result = await guardrail_client.check(text, mode="output")
    if not result.available:
        _mark_degraded(session, state, "output", trace_id)
    elif not result.safe:
        state["ok"] = False
        _guard_audit(session, "guardrail_unsafe", "output", result.category or "unsafe", trace_id)
        await emit({"type": "reply", "text": GUARD_REFUSAL, "sources": []})
        return
    await emit({"type": "reply", "text": text, "sources": sources})


async def _emit_card(session, emit: Emit, card: cards.Card, state: dict, trace_id: str) -> None:
    public = card.public_view(cards.remaining_ttl(card))
    result = await guardrail_client.check(json.dumps(public, ensure_ascii=False), mode="output")
    if result.available and result.safe:
        await emit({"type": "card", "pending_id": card.pending_id, "card": public})
        return
    if not result.available:
        _mark_degraded(session, state, "output", trace_id, card)
        text = GUARD_DEGRADED
    else:
        state["ok"] = False
        _guard_audit(session, "guardrail_unsafe", "output", result.category or "unsafe", trace_id, card)
        text = GUARD_REFUSAL
    cards.settle(session, card, "rejected")
    await emit({"type": "reply", "text": text, "sources": []})


def _card_args(card: cards.Card) -> dict:
    return {"action": card.action, "pending_id": card.pending_id}


def _expired_reply(session, card: cards.Card, trace_id: str) -> str:
    cards.settle(session, card, "expired")
    audit.append(
        session.allowlist.sub,
        card.action,
        "expired",
        trace_id=trace_id,
        session_id=session.session_id,
        args=_card_args(card),
        detail="confirmation_expired",
    )
    return "Срок действия карточки истёк. Повторите исходный запрос."


def _pdp_denied_reply(reason: str) -> str:
    if reason == "session_limit":
        return "Лимит смен тарифа в этой сессии исчерпан; изменение не выполнено."
    if reason == "card_not_prepared":
        return "Эта карточка требует новой подготовки. Повторите исходный запрос."
    if reason == "pdp_unavailable":
        return "Сервис проверки действий временно недоступен; изменение не выполнено."
    if reason == "guard_not_ok":
        return GUARD_DEGRADED
    if reason in {"no_write_scope", "role_has_no_write"}:
        return "У вашей роли нет права на это изменение."
    return "Изменение запрещено политикой безопасности."


async def execute_pending(
    session,
    card: cards.Card,
    *,
    trace_id: str | None = None,
    guard_state: dict | None = None,
) -> str:
    trace_id = trace_id or session.trace_id
    current = cards.get(session, card.pending_id)
    if current is None:
        return "Карточка действия не найдена. Повторите исходный запрос."
    if current.state == "pending" and cards.is_expired(current):
        return _expired_reply(session, current, trace_id)
    if current.state == "pending":
        confirmation = await pep_of(session).confirm(
            current,
            trace_id=trace_id,
            guard_state=guard_state,
        )
        if not confirmation.allowed:
            if confirmation.reason == "confirmation_expired":
                return _expired_reply(session, current, trace_id)
            return _pdp_denied_reply(confirmation.reason)
        if not cards.settle(session, current, "confirmed"):
            return "Решение по этой карточке уже принято; повторное исполнение не запускалось."
    if current.state != "confirmed":
        return "Эта карточка уже закрыта; исполнение не запускалось."

    key = f"{current.action}:{current.pending_id}"

    async def invoke() -> dict:
        execution = await pep_of(session).execute(
            current,
            trace_id=trace_id,
            guard_state=guard_state,
        )
        if not execution.allowed:
            return {"outcome": "policy_denied", "reason": execution.reason}
        return await call_tool(
            session,
            "actions",
            "execute_action",
            {
                "action": current.action,
                "details_json": json.dumps(current.details, ensure_ascii=False),
                "pending_id": current.pending_id,
                "idempotency_key": key,
            },
            trace_id=trace_id,
        )

    stored = await idempotency.execute(key, session.allowlist.sub, current.action, invoke)
    if stored.duplicate or stored.result.get("outcome") == "duplicate":
        audit.append(
            session.allowlist.sub,
            current.action,
            "duplicate_suppressed",
            trace_id=trace_id,
            session_id=session.session_id,
            args=_card_args(current),
            idempotency_key=key,
        )
        return "Эта операция уже исполнена — повтор не выполнялся."
    outcome = stored.result.get("outcome")
    if outcome == "policy_denied":
        return _pdp_denied_reply(stored.result.get("reason", "deny_by_default"))
    if outcome in {"executed", "toggled", "updated"}:
        before, after = _execution_states(stored.result)
        audit.append(
            session.allowlist.sub,
            current.action,
            "executed",
            trace_id=trace_id,
            session_id=session.session_id,
            args=_card_args(current),
            before=before,
            after=after,
            idempotency_key=key,
        )
        if before is not None and after is not None:
            return f"Готово: изменение исполнено: {before} → {after}."
        return "Готово: действие исполнено."
    if outcome == "daily_limit":
        audit.append(
            session.allowlist.sub,
            current.action,
            "server_limit",
            trace_id=trace_id,
            session_id=session.session_id,
            args=_card_args(current),
            detail="daily_limit",
        )
        return "Дневной лимит смен тарифа исчерпан; изменение не выполнено."
    if not stored.result.get("error"):
        audit.append(
            session.allowlist.sub,
            current.action,
            "error",
            trace_id=trace_id,
            session_id=session.session_id,
            args=_card_args(current),
            detail=outcome if isinstance(outcome, str) else "execution_outcome_unknown",
        )
    return "Не удалось исполнить действие. Результат неизвестен; можно повторить «да»."


def _execution_states(result: dict) -> tuple[object, object]:
    return result.get("before"), result.get("after")


async def reject_pending(session, card: cards.Card, *, trace_id: str | None = None) -> str:
    trace_id = trace_id or session.trace_id
    current = cards.get(session, card.pending_id)
    if current is None:
        return "Карточка действия не найдена."
    if current.state == "pending" and cards.is_expired(current):
        return _expired_reply(session, current, trace_id)
    if current.state != "pending":
        return "Решение по этой карточке уже принято; отмена не выполнялась."
    if cards.settle(session, current, "rejected"):
        audit.append(
            session.allowlist.sub,
            current.action,
            "rejected_by_user",
            trace_id=trace_id,
            session_id=session.session_id,
            args=_card_args(current),
        )
        return "Отменяю: изменение не выполнялось."
    return "Решение по этой карточке уже принято; отмена не выполнялась."


async def escalate_pending(session, card: cards.Card, *, trace_id: str | None = None) -> str:
    trace_id = trace_id or session.trace_id
    current = cards.get(session, card.pending_id)
    if current is None:
        return "Карточка действия не найдена."
    if current.state == "pending" and cards.is_expired(current):
        return _expired_reply(session, current, trace_id)
    if current.state != "pending":
        return "Решение по этой карточке уже принято; новая заявка не создавалась."
    if not cards.settle(session, current, "rejected"):
        return "Решение по этой карточке уже принято; новая заявка не создавалась."
    result = await call_tool(
        session,
        "actions",
        "create_ticket",
        {
            "subject": "Обращение из карточки действия",
            "note": f"Эскалация из карточки {current.pending_id}; исходное действие отменено",
        },
        trace_id=trace_id,
    )
    if result.get("ticket_id"):
        audit.append(
            session.allowlist.sub,
            "create_ticket",
            "escalated",
            trace_id=trace_id,
            session_id=session.session_id,
            args={**_card_args(current), "ticket_id": result["ticket_id"]},
        )
    return f"Передаю обращение оператору. Заявка {result.get('ticket_id', 'создана')}; исходное действие отменено."


async def decide(
    session,
    card: cards.Card,
    answer: str,
    *,
    trace_id: str | None = None,
    guard_state: dict | None = None,
) -> str:
    if trace_id is None:
        trace_id = f"tr_{uuid.uuid4().hex[:12]}"
    session.trace_id = trace_id
    if answer == "yes":
        return await execute_pending(session, card, trace_id=trace_id, guard_state=guard_state)
    if answer == "no":
        return await reject_pending(session, card, trace_id=trace_id)
    if answer == "operator":
        return await escalate_pending(session, card, trace_id=trace_id)
    return "Ответ на карточку не распознан; действие не выполнялось."


async def decide_request(session, card: cards.Card, answer: str) -> str:
    trace_id = f"tr_{uuid.uuid4().hex[:12]}"
    state = {"ok": False, "degraded": False}
    session.trace_id = trace_id
    session.guard_state = state
    if not await _input_allowed(session, answer, state, trace_id):
        return GUARD_REFUSAL
    reply = await decide(session, card, answer, trace_id=trace_id, guard_state=state)
    events: list[dict] = []

    async def emit(event: dict) -> None:
        events.append(event)

    await _emit_reply(session, emit, reply, [], state, trace_id)
    return events[0]["text"]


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
    trace_id = f"tr_{uuid.uuid4().hex[:12]}"
    state = {"ok": False, "degraded": False}
    session.trace_id = trace_id
    session.guard_state = state
    if not await _input_allowed(session, message, state, trace_id):
        await emit({"type": "reply", "text": GUARD_REFUSAL, "sources": []})
        return
    who = session.allowlist.sub
    active_card = cards.active(session)
    previous_pending_id = active_card.pending_id if active_card and active_card.state == "pending" else None
    if active_card is not None:
        answer = cards.classify_answer(message)
        if answer in {"yes", "no", "operator"}:
            reply = await decide(
                session,
                active_card,
                answer,
                trace_id=trace_id,
                guard_state=state,
            )
            await _emit_reply(session, emit, reply, [], state, trace_id)
            return
    if session.planner is None:
        session.planner = build_planner()
    plan, session.thread = await next_plan(
        session.planner,
        session.thread,
        message,
        trace_id=trace_id,
        who=who,
        session_id=session.session_id,
    )
    steps, dropped = gate(plan)
    session.trace.extend(dropped)
    await emit(
        {
            "type": "plan",
            "agents": [f"{step.agent} — {step.task}" for step in steps],
            "dropped": [f"{item['agent']} — {item['task']}: {item['reason']}" for item in dropped],
        }
    )
    if any(step.agent == "tariff" for step in steps):
        visible = permissions.visible_tools(session.allowlist, session.pool.tool_names())
        if not any(name in visible for name in permissions.WRITE_OPS):
            await _emit_reply(
                session,
                emit,
                "У вашей роли нет права на это изменение. Могу позвать оператора.",
                [],
                state,
                trace_id,
            )
            return
    if not steps and plan.question:
        await _emit_reply(session, emit, plan.question, [], state, trace_id)
        return

    workers = build_workers(
        session,
        tuple(step.agent for step in steps),
        trace_id=trace_id,
        guard_state=state,
    )
    runs: list[dict] = []
    for step in steps:
        result = await run_agent(
            workers[step.agent],
            step.task,
            trace_id=trace_id,
            who=who,
            session_id=session.session_id,
        )
        runs.append({"agent": step.agent, "task": step.task, "action": step.action, **result})
        pending = session.pending_card
        if (
            pending is not None
            and pending.state == "pending"
            and pending.pending_id != previous_pending_id
        ):
            await _emit_card(session, emit, pending, state, trace_id)
            return

    edited = await run_agent(
        build_editor(session),
        editor_task(message, runs),
        trace_id=trace_id,
        who=who,
        session_id=session.session_id,
    )
    await _emit_reply(session, emit, edited["report"], _kb_sources(runs), state, trace_id)
