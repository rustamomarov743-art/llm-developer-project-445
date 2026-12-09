"""Сборка агентов на модели из окружения и отдельные запуски SDK.

Все агенты используют температуру 0.1, а структурированный вывод — нестрогую
схему для совместимости с локальной моделью.

TODO(аудит): в run_agent — INSERT в llm_calls: trace_id, имя агента,
  модель, токены (result.context_wrapper.usage), латентность.

TODO(failover): если llm_pool.enabled() — запуск через
  llm_pool.run_with_failover, в llm_calls — фактический провайдер.
"""
from __future__ import annotations

import time

from agents import Agent, AgentOutputSchema, ModelSettings, Runner
from agents.items import ToolCallItem, ToolCallOutputItem

from core import config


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


async def run_agent(agent: Agent, task: str, *, trace_id: str = "") -> dict:
    started = time.perf_counter()
    result = await Runner.run(agent, task)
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
