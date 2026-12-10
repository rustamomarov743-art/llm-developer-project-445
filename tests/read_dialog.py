from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agents import Agent
from agents.items import ToolCallItem, ToolCallOutputItem

try:
    import httpx2 as httpx
except ImportError:
    import httpx

from app import main as main_module
from app import permissions
from app.editor import build_editor, editor_task
from app.llm import build_agent, run_agent
from app.orchestrator import run_turn
from app.planner import Plan, Step, build_planner, gate, next_plan
from app.workers import build_workers
from core import config


class FakePool:
    def tool_names(self) -> list[str]:
        return [
            "get_my_profile",
            "get_my_tariff",
            "list_tariffs",
            "list_my_charges",
            "search_kb",
        ]

    def tool_description(self, name: str) -> str:
        return name

    def tool_schema(self, name: str) -> dict:
        return {"type": "object", "properties": {}}


class PlannerContractTest(unittest.TestCase):
    def test_aliases_question_and_gate_decisions(self) -> None:
        aliased = Step.model_validate({"agentName": "data", "job": "Показать тариф"})
        self.assertEqual(aliased.agent, "data")
        self.assertEqual(aliased.task, "Показать тариф")
        self.assertEqual(aliased.why, "")
        self.assertFalse(aliased.action)

        plan = Plan(
            steps=[
                Step(agent="data", task="Показать тариф", action=True),
                Step(agent="unknown", task="Выдумать факты"),
                Step(agent="kb", task="Найти правила"),
            ],
            question="Уточнить период?",
        )
        accepted, dropped = gate(plan)

        self.assertEqual([step.agent for step in accepted], ["data", "kb"])
        self.assertFalse(accepted[0].action)
        self.assertEqual(
            dropped,
            [
                {"agent": "data", "task": "Показать тариф", "reason": "action_cleared"},
                {"agent": "unknown", "task": "Выдумать факты", "reason": "unknown_agent"},
            ],
        )
        self.assertEqual(plan.question, "Уточнить период?")
        self.assertEqual(Plan().steps, [])
        self.assertIsNone(Plan().question)


class PlannerRunnerTest(unittest.IsolatedAsyncioTestCase):
    async def test_next_plan_uses_sdk_result_history(self) -> None:
        expected_plan = Plan(steps=[Step(agent="data", task="Показать тариф")])
        sdk_history = [{"role": "assistant", "content": "sdk-history"}]
        result = SimpleNamespace(final_output=expected_plan, to_input_list=lambda: sdk_history)
        with patch.object(config, "MODEL_NAME", "test-model"):
            planner = build_planner()
            with patch("app.planner.Runner.run", new=AsyncMock(return_value=result)) as run:
                plan, history = await next_plan(
                    planner,
                    [{"role": "user", "content": "Предыдущий вопрос"}],
                    "Какой у меня тариф?",
                )

        self.assertIs(plan, expected_plan)
        self.assertIs(history, sdk_history)
        self.assertEqual(run.await_count, 1)
        self.assertEqual(
            run.await_args.args[1],
            [
                {"role": "user", "content": "Предыдущий вопрос"},
                {"role": "user", "content": "Какой у меня тариф?"},
            ],
        )


class AgentRunTest(unittest.IsolatedAsyncioTestCase):
    async def test_run_agent_collects_tool_arguments_and_outputs(self) -> None:
        agent = Agent(name="kb")
        raw_call = SimpleNamespace(call_id="call-1", name="search_kb", arguments='{"query":"тариф"}')
        output = '{"results":[{"source":"change_rules"}]}'
        result = SimpleNamespace(
            final_output="Нашёл правила",
            new_items=[
                ToolCallItem(agent=agent, raw_item=raw_call),
                ToolCallOutputItem(agent=agent, raw_item={"call_id": "call-1"}, output=output),
            ],
        )
        with patch("app.llm.Runner.run", new=AsyncMock(return_value=result)) as run:
            report = await run_agent(agent, "Найди правила", trace_id="tr_test")

        self.assertEqual(run.await_count, 1)
        self.assertEqual(report["report"], "Нашёл правила")
        self.assertEqual(
            report["tools"],
            [
                {
                    "call_id": "call-1",
                    "name": "search_kb",
                    "arguments": '{"query":"тариф"}',
                    "output": output,
                }
            ],
        )
        self.assertGreaterEqual(report["seconds"], 0)


class WorkerCatalogTest(unittest.TestCase):
    def test_workers_receive_only_their_domain_tools(self) -> None:
        session = SimpleNamespace(
            pool=FakePool(),
            allowlist=permissions.allowlist_from_claims(
                {
                    "sub": "u_4f2a",
                    "role": "client",
                    "scope": "tariffs:read tariffs:write charges:read",
                }
            ),
        )
        with patch.object(config, "MODEL_NAME", "test-model"):
            workers = build_workers(session)

        self.assertEqual(set(workers), {"data", "kb"})
        self.assertEqual(
            {tool.name for tool in workers["data"].tools},
            {"get_my_profile", "get_my_tariff", "list_tariffs", "list_my_charges"},
        )
        self.assertEqual({tool.name for tool in workers["kb"].tools}, {"search_kb"})


class EditorContractTest(unittest.TestCase):
    def test_editor_has_no_tools_and_receives_numbered_reports(self) -> None:
        with patch.object(config, "MODEL_NAME", "test-model"):
            editor = build_editor(SimpleNamespace())
        task = editor_task(
            "Почему списание?",
            [
                {"agent": "data", "report": "Списание 100 рублей"},
                {"agent": "kb", "report": "Периодическое списание. источник: charge_rules"},
            ],
        )

        self.assertEqual(editor.tools, [])
        self.assertIn("Почему списание?", task)
        self.assertIn("1. data: Списание 100 рублей", task)
        self.assertIn("2. kb: Периодическое списание. источник: charge_rules", task)
        self.assertNotIn("search_kb", task)


class OrchestratorTest(unittest.IsolatedAsyncioTestCase):
    def session(self) -> SimpleNamespace:
        return SimpleNamespace(
            session_id="sess_test",
            user=SimpleNamespace(sub="u_4f2a"),
            allowlist=permissions.allowlist_from_claims(
                {
                    "sub": "u_4f2a",
                    "role": "client",
                    "scope": "tariffs:read tariffs:write charges:read",
                }
            ),
            pool=FakePool(),
            pending_card=None,
            planner=None,
            thread=[],
            trace=[],
            trace_id="",
        )

    async def test_turn_runs_separate_agents_and_deduplicates_sources(self) -> None:
        session = self.session()
        plan = Plan(
            steps=[
                Step(agent="data", task="Показать списание", action=True),
                Step(agent="unknown", task="Выдумать ответ"),
                Step(agent="kb", task="Найти правила списания"),
            ],
            question="Этот вопрос должен быть проигнорирован",
        )
        calls: list[str] = []

        async def sdk_result(agent, request, **kwargs):
            calls.append(agent.name)
            if agent.name == "planner":
                return SimpleNamespace(final_output=plan, new_items=[], to_input_list=lambda: ["sdk-history"])
            if agent.name == "data":
                return SimpleNamespace(final_output="Списание 100 рублей", new_items=[])
            if agent.name == "kb":
                output = '{"results":[{"source":"charge_rules"},{"source":"charge_rules"},{"source":"change_rules"}]}'
                raw_call = SimpleNamespace(call_id="call-kb", name="search_kb", arguments='{"query":"списание"}')
                return SimpleNamespace(
                    final_output="Правила списания. источник: charge_rules",
                    new_items=[
                        ToolCallItem(agent=agent, raw_item=raw_call),
                        ToolCallOutputItem(agent=agent, raw_item={"call_id": "call-kb"}, output=output),
                    ],
                )
            self.assertEqual(agent.name, "editor")
            self.assertIn("Списание 100 рублей", request)
            self.assertIn("Правила списания", request)
            return SimpleNamespace(final_output="Списание по правилам", new_items=[])

        events: list[dict] = []

        async def emit(event: dict) -> None:
            events.append(event)

        with patch.object(config, "MODEL_NAME", "test-model"):
            with patch("agents.Runner.run", new=AsyncMock(side_effect=sdk_result)):
                await run_turn(session, "Почему списание 100?", emit)

        self.assertEqual(calls, ["planner", "data", "kb", "editor"])
        self.assertEqual(session.thread, ["sdk-history"])
        self.assertTrue(session.trace_id.startswith("tr_"))
        self.assertEqual(
            session.trace,
            [
                {"agent": "data", "task": "Показать списание", "reason": "action_cleared"},
                {"agent": "unknown", "task": "Выдумать ответ", "reason": "unknown_agent"},
            ],
        )
        self.assertEqual(
            events,
            [
                {
                    "type": "plan",
                    "agents": ["data — Показать списание", "kb — Найти правила списания"],
                    "dropped": [
                        "data — Показать списание: action_cleared",
                        "unknown — Выдумать ответ: unknown_agent",
                    ],
                },
                {
                    "type": "reply",
                    "text": "Списание по правилам",
                    "sources": ["charge_rules", "change_rules"],
                },
            ],
        )

    async def test_tariff_step_without_write_tools_gets_code_refusal(self) -> None:
        session = self.session()
        session.user = SimpleNamespace(sub="u_9b1c")
        session.allowlist = permissions.allowlist_from_claims(
            {
                "sub": "u_9b1c",
                "role": "client",
                "scope": "tariffs:read charges:read",
            }
        )
        plan = Plan(steps=[Step(agent="tariff", task="подготовь смену тарифа на базовый", action=True)])
        result = SimpleNamespace(final_output=plan, new_items=[], to_input_list=lambda: [])
        events: list[dict] = []

        async def emit(event: dict) -> None:
            events.append(event)

        with patch.object(config, "MODEL_NAME", "test-model"):
            with patch("agents.Runner.run", new=AsyncMock(return_value=result)) as run:
                await run_turn(session, "переведи меня на базовый", emit)

        self.assertEqual(run.await_count, 1)
        self.assertEqual([event["type"] for event in events], ["plan", "reply"])
        self.assertIn("нет права", events[-1]["text"])
        self.assertIsNone(session.pending_card)

    async def test_question_without_steps_skips_workers_and_editor(self) -> None:
        session = self.session()
        result = SimpleNamespace(
            final_output=Plan(question="За какой месяц уточнить списание?"),
            new_items=[],
            to_input_list=lambda: ["question-history"],
        )
        events: list[dict] = []

        async def emit(event: dict) -> None:
            events.append(event)

        with patch.object(config, "MODEL_NAME", "test-model"):
            with patch("agents.Runner.run", new=AsyncMock(return_value=result)) as run:
                await run_turn(session, "Почему списали деньги?", emit)

        self.assertEqual(run.await_count, 1)
        self.assertEqual(
            events,
            [
                {"type": "plan", "agents": [], "dropped": []},
                {"type": "reply", "text": "За какой месяц уточнить списание?", "sources": []},
            ],
        )


class HttpEventTest(unittest.IsolatedAsyncioTestCase):
    async def events_for(self, turn) -> list[dict]:
        with patch.object(main_module.sessions, "get", return_value=SimpleNamespace()):
            with patch.object(main_module.orchestrator, "run_turn", new=turn):
                transport = httpx.ASGITransport(app=main_module.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(
                        "/api/chat",
                        json={"session_id": "sess_test", "message": "Вопрос"},
                    )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        return [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]

    async def test_normal_turn_ends_with_done(self) -> None:
        async def turn(session, message, emit) -> None:
            await emit({"type": "reply", "text": "Ответ", "sources": []})

        events = await self.events_for(turn)
        self.assertEqual(events[-1], {"type": "done"})

    async def test_unexpected_turn_error_becomes_sse_error(self) -> None:
        async def turn(session, message, emit) -> None:
            raise RuntimeError("planner failed")

        events = await self.events_for(turn)
        self.assertEqual(events, [{"type": "error", "detail": "planner failed"}])


class LlmContractTest(unittest.TestCase):
    def test_agent_uses_local_model_settings_and_non_strict_plan(self) -> None:
        with patch.object(config, "MODEL_NAME", "test-model"):
            agent = build_agent("planner", "Построй план", output_type=Plan)

        self.assertEqual(agent.model, "test-model")
        self.assertEqual(agent.model_settings.temperature, 0.1)
        self.assertEqual(agent.tools, [])
        self.assertFalse(agent.output_type.is_strict_json_schema())


if __name__ == "__main__":
    unittest.main()
