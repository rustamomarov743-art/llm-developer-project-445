"""Планировщик: структурированный план и кодовый гейт доменных запусков.

План — предложение LLM, а не разрешение на исполнение. Гейт оставляет только
известных агентов и снимает пометку действия у агентов чтения. История
следующего хода сохраняется из результата SDK.
"""
from __future__ import annotations

from agents import Agent, Runner
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.llm import build_agent, run_logged

READ_AGENTS = ("data", "kb")
ACTION_AGENTS = ("tariff", "tickets")


class Step(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    agent: str = Field(validation_alias=AliasChoices("agent", "agentName"))
    task: str = Field(validation_alias=AliasChoices("task", "job"))
    why: str = ""
    action: bool = False


class Plan(BaseModel):
    steps: list[Step] = Field(default_factory=list)
    question: str | None = None


def gate(plan: Plan) -> tuple[list[Step], list[dict[str, str]]]:
    accepted: list[Step] = []
    dropped: list[dict[str, str]] = []
    for step in plan.steps:
        if step.agent not in (*READ_AGENTS, *ACTION_AGENTS):
            dropped.append({"agent": step.agent, "task": step.task, "reason": "unknown_agent"})
            continue
        if step.action and step.agent in READ_AGENTS:
            dropped.append({"agent": step.agent, "task": step.task, "reason": "action_cleared"})
            step = step.model_copy(update={"action": False})
        accepted.append(step)
    return accepted, dropped


PLANNER_PROMPT = """Ты планируешь обращение к агентам мобильного оператора. Верни только Plan.
Каталог:
- data: профиль, текущий тариф, каталог тарифов и списания абонента; только чтение.
- kb: правила, условия и причины списаний из базы знаний; только чтение.
- tariff: подготовка изменения тарифа, услуги или контактов; action=true.
- tickets: эскалация оператору или обращение вне тем оператора; action=true.
На вопрос о данных назначь data, на правила — kb, на объяснение списания — data и kb.
Не выдумывай шаги и не назначай action агентам data или kb. Если данных недостаточно,
верни пустой steps и короткий уточняющий question по-русски. Иначе question=null.
Названия тарифов в task записывай строчными без кавычек. Для tariff с action=true
явно выбирай форму task: «подготовь смену тарифа на <название>», «подготовь
отключение/включение услуги <название>» или «подготовь обновление контактов: <значения>».
Для tickets пиши «создай заявку оператору: <суть>». Не подменяй действие чтением.
На изменение услуги или контактов обязательно назначь tariff с action=true, даже если
нужен дополнительный kb. На явную просьбу позвать или передать оператора всегда назначай
ровно один tickets с action=true; пустой план, question и ответ без заявки недопустимы.
Пример: «позови живого оператора» → один шаг tickets с task «создай заявку оператору:
разговор с живым человеком» и action=true.
"""


def build_planner() -> Agent:
    return build_agent("planner", PLANNER_PROMPT, output_type=Plan)


async def next_plan(
    planner: Agent,
    history: list,
    message: str,
    *,
    trace_id: str = "",
    who: str | None = None,
    session_id: str | None = None,
) -> tuple[Plan, list]:
    request = [*history, {"role": "user", "content": message}]
    result = await run_logged(
        planner,
        request,
        trace_id=trace_id,
        who=who,
        session_id=session_id,
        runner=Runner.run,
    )
    return result.final_output, result.to_input_list()
