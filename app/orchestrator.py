"""Оркестратор хода: план → гейт → доменные агенты → редактор → SSE.

Ход — один запрос абонента; оркестратор управляет запуском агентов и
собирает события хода для фронтенда.

TODO(контракты) — карточка действия:
  - в начале хода: cards.active(session) → cards.classify_answer(message):
    «да» → execute_pending, «нет» → settle("rejected") + «отменяю»,
    «оператор» → escalate, смена темы → обычный ход с живой карточкой;
  - после агентов: свежая карточка → событие {"type": "card"} и ход
    завершается (ждём подтверждение);
  - execute_pending(session, card): settle("confirmed"), ключ
    f"{action}:{pending_id}", idempotency.execute → вызов MCP execute_action
    → человекочитаемый ответ (executed / duplicate / daily_limit / отказ).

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

from app.editor import build_editor, editor_task
from app.llm import run_agent
from app.planner import build_planner, gate, next_plan
from app.workers import build_workers

Emit = Callable[[dict], Awaitable[None]]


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

    edited = await run_agent(build_editor(session), editor_task(message, runs), trace_id=session.trace_id)
    await emit({"type": "reply", "text": edited["report"], "sources": _kb_sources(runs)})
