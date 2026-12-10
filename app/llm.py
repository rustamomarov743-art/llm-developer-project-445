"""Сборка агентов и журналируемые отдельные запуски SDK."""
from __future__ import annotations

import time
from datetime import datetime, timezone

from agents import Agent, AgentOutputSchema, ModelSettings, Runner
from agents.items import ToolCallItem, ToolCallOutputItem

from app import audit
from core import config, db


def build_agent(name: str, instructions: str, tools: list | None = None, output_type: type | None = None) -> Agent:
    schema = AgentOutputSchema(output_type, strict_json_schema=False) if output_type else None
    return Agent(
        name=name,
        instructions=instructions,
        tools=tools or [],
        model=config.MODEL_NAME or config.setup_model(),
        model_settings=ModelSettings(temperature=0.1),
        output_type=schema,
    )


async def run_logged(
    agent: Agent,
    request,
    *,
    trace_id: str = "",
    who: str | None = None,
    session_id: str | None = None,
    runner=None,
):
    started_at = datetime.now(timezone.utc)
    started = time.perf_counter()
    result = None
    error = None
    try:
        result = await (runner or Runner.run)(agent, request)
        return result
    except Exception as e:
        error = e
        raise
    finally:
        latency_ms = int((time.perf_counter() - started) * 1000)
        input_tokens, output_tokens = _usage(result)
        db.execute(
            "insert into llm_calls"
            "(ts, trace_id, agent, model, input_tokens, output_tokens, latency_ms)"
            " values (%s, %s, %s, %s, %s, %s, %s)",
            (started_at, trace_id, agent.name, _model_name(agent), input_tokens, output_tokens, latency_ms),
        )
        if error is not None and who is not None:
            audit.append(
                who,
                agent.name,
                "error",
                trace_id=trace_id,
                session_id=session_id,
                args={"agent": agent.name},
                detail="agent_failed",
            )


async def run_agent(
    agent: Agent,
    task: str,
    *,
    trace_id: str = "",
    who: str | None = None,
    session_id: str | None = None,
) -> dict:
    started = time.perf_counter()
    result = await run_logged(
        agent,
        task,
        trace_id=trace_id,
        who=who,
        session_id=session_id,
        runner=Runner.run,
    )
    calls: dict[str, dict] = {}
    tools: list[dict] = []
    for item in result.new_items:
        if isinstance(item, ToolCallItem):
            raw = item.raw_item
            call_id = getattr(raw, "call_id", "")
            record = {
                "call_id": call_id,
                "name": getattr(raw, "name", ""),
                "arguments": getattr(raw, "arguments", ""),
            }
            calls[call_id] = record
            tools.append(record)
        elif isinstance(item, ToolCallOutputItem):
            raw = item.raw_item
            call_id = raw.get("call_id", "") if isinstance(raw, dict) else getattr(raw, "call_id", "")
            if call_id in calls:
                calls[call_id]["output"] = item.output
    return {
        "report": str(result.final_output),
        "tools": tools,
        "seconds": time.perf_counter() - started,
    }


def _usage(result) -> tuple[int | None, int | None]:
    usage = getattr(getattr(result, "context_wrapper", None), "usage", None)
    if isinstance(usage, dict):
        return usage.get("input_tokens"), usage.get("output_tokens")
    return getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None)


def _model_name(agent: Agent) -> str | None:
    if isinstance(agent.model, str):
        return agent.model
    return getattr(agent.model, "model", None) or config.MODEL_NAME or None
