# Официальная заготовка AI-оператора: интерфейсы, версии и проверки

## Область и метод

Исследован только маршрут шагов 1–9; реализация и шаг 10 не рассматривались. Основной источник — официальный репозиторий [`hexlet-components/projects-llm-telecom-operator-agent`](https://github.com/hexlet-components/projects-llm-telecom-operator-agent) и локальные `.project/step1.md`–`step9.md`, `.project/checklist.md`.

Локальный клон `.project/projects-llm-telecom-operator-agent` находится на коммите `8352046117591a84b378c978309d02fc760f2719`. Команда `git ls-remote origin HEAD refs/heads/main` вернула тот же хеш для обоих удалённых refs, поэтому ссылки ниже закреплены на фактически актуальный `main` на момент исследования. Изменений в клоне не было.

## 1. Что является заданной основой

- Шаг 1 предписывает скопировать содержимое официальной заготовки в корень проекта, удалив её `.git` и **не копируя её `README.md`**, чтобы сохранить README ученического репозитория. Названия целей Makefile нельзя менять: автопроверка вызывает их напрямую ([step1.md, строки 42–67](../../../.project/step1.md#L42-L67)).
- Ученик заполняет `app/`, `actions/`, `guardrail/` и `pdp/policies/tariff.dw`. Готовые `core/`, `services/`, `stand.py`, `web/`, `kb/vectors.json`, `scripts/run_scenarios.py`, моки и smoke не предназначены для перепроектирования ([README заготовки](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/README.md#L3-L18)).
- TODO размечены по темам, а не по номерам: `агенты` — шаг 2, `контракты` — шаг 3, `аудит` — шаг 4, `права` — шаги 5 и 6, `guardrail` — шаг 7 ([step1.md](../../../.project/step1.md#L28-L32)). В исходном дереве найдены 30 таких меток в 18 файлах; ключевые незаполненные точки перечислены ниже.
- Состояние и журналы находятся в PostgreSQL 16 с pgvector, порт хоста 5434. Образ зафиксирован как `pgvector/pgvector:pg16` без более конкретного тега или digest ([docker-compose.yml](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/docker-compose.yml#L1-L19)).

## 2. Процессы, запуск и версии

### Процессы и Makefile

| Цель | Точка входа / действие | Порт |
|---|---|---:|
| `install` | `python -m pip install -r requirements.txt` | — |
| `setup` | `install`, затем `migrate`, затем `seed` | — |
| `infra` | `docker compose -p operator-chat-ai up -d` | 5434 |
| `stand` | `uvicorn --factory stand:build_app` | 8100 |
| `api` | `uvicorn app.main:app` | 8000 |
| `actions` | `uvicorn actions.server:app` | 8220 |
| `pdp` | `uvicorn --factory pdp.service:build_app` | 9100 |
| `guardrail` | `uvicorn --factory guardrail.service:build_app` | 8300 |
| `smoke` | `PYTHONPATH=. python tests/smoke.py $(G)` | — |
| `scenarios` | `python scripts/run_scenarios.py` | — |
| `snapshot` | `python -m kb.build_snapshot` | — |
| `reset` | `POST :8100/mock/admin/reset` через curl | — |

Источник: [Makefile](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/Makefile#L1-L63). `test` является алиасом `smoke`. Для `make smoke G=0` переменная подставляется как номер группы.

Требуемый проектом интерпретатор — **Python 3.12**. Порядок подготовки: виртуальное окружение → `make install` → локальный `.env` из `.env.example` → `make infra && make migrate && make seed` → пять процессов ([README заготовки](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/README.md#L20-L42), [step1.md](../../../.project/step1.md#L53-L67)).

### Прямые зависимости

Все 12 строк `requirements.txt` имеют точные версии ([requirements.txt](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/requirements.txt)):

| Пакет | Версия | Пакет | Версия |
|---|---:|---|---:|
| `openai-agents` | 0.22.3 | `mcp` | 2.2.0 |
| `pyjwt[crypto]` | 2.15.1 | `fastapi` | 0.141.1 |
| `uvicorn` | 0.54.0 | `starlette` | 1.7.0 |
| `pydantic` | 2.13.5 | `python-dotenv` | 1.2.3 |
| `pyyaml` | 6.0.3 | `psycopg[binary]` | 3.3.6 |
| `httpx` | 0.28.1 | `dogwood-py` | 0.0.12 |

Важные следствия из первичной метаданной пакетов:

- Lockfile отсутствует: зафиксированы прямые зависимости, но не весь транзитивный граф.
- `openai-agents==0.22.3` требует Python ≥3.10, `openai>=3.0.0,<4`, `httpx2>=2.12.0`, `mcp>=1.19.0,<3` и другие зависимости. Версии `openai` и `httpx2` здесь отдельно не закреплены ([PyPI, openai-agents 0.22.3](https://pypi.org/pypi/openai-agents/0.22.3/json)).
- `mcp==2.2.0` — именно v2 SDK, а не v1: это major-переработка с поддержкой спецификации MCP 2026-07-28; пакет требует Python ≥3.10 и `httpx2>=2.5.0` ([PyPI, mcp 2.2.0](https://pypi.org/pypi/mcp/2.2.0/json)). Поэтому интерфейсы `mcp.server.MCPServer`, `TokenVerifier`, `AccessToken` и `MCPServerStreamableHttp` нельзя без сверки переносить из примеров v1.
- Код сначала импортирует `httpx2 as httpx` и лишь при `ImportError` использует `httpx`. Поскольку `httpx2` обязателен для указанных `openai-agents` и `mcp`, при штатной установке используется ветка `httpx2`; прямой pin `httpx==0.28.1` относится к fallback, а не фиксирует `httpx2` ([core/config.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/config.py#L77-L100), [core/mcpclient.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/mcpclient.py#L15-L32)).
- `dogwood-py==0.0.12` требует Python ≥3.10 и публикует в том числе Windows `win_amd64` wheel. Пакет сам обозначает себя неофициальным экспериментальным PyO3-биндингом; reference interpreter не предназначен для production ([PyPI, dogwood-py 0.0.12](https://pypi.org/pypi/dogwood-py/0.0.12/json), [Dogwood reference README](https://github.com/dogwood-policy/dogwood)).

### Модель и окружение

- Подключается **одна** модель через OpenAI-совместимый **Chat Completions** API: `setup_model()` создаёт `AsyncOpenAI`, вызывает `set_default_openai_api("chat_completions")`, отключает tracing и задаёт HTTP timeout 180 секунд ([core/config.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/config.py#L77-L101)).
- Обязательны `LLM_BASE_URL` и `LLM_MODEL`; ключ по умолчанию `none`. Пример содержит `http://127.0.0.1:1234/v1` и `gemma-4-e4b-it`, но это конфигурация примера, не доказательство доступности или пригодности модели в текущем окружении ([.env.example](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/.env.example#L1-L9)).
- Smoke не вызывает живую LLM, однако предписанный lifespan backend должен вызвать `setup_model()`, поэтому переменные модели нужны даже для подъёма `api` во время smoke ([app/main.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/main.py#L11-L21), [core/config.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/config.py#L77-L84)).
- Модель должна поддерживать tool calling и структурированный вывод. Отдельная более ранняя учебная практика сообщает, что её пять сценариев прошли на `gemma-4-e4b-it`, а модели 3–4B путали агентов; этот результат относится к той практике, а не к матрице данного проекта ([practice-telecom-assistant/README.md](../../../.courses/1%20-%20llm-business-adoption/practice-telecom-assistant/README.md#L56-L70)). Выбор и проверка живой модели остаются отдельным вопросом карты.

## 3. Карта TODO и интерфейсов по шагам 1–9

| Шаг | Что задаёт локальная спецификация | Основные файлы / интерфейсы заготовки |
|---|---|---|
| 1 | Перенос заготовки, Postgres, готовый стенд, 9 smoke-проверок | `Makefile`, `core/`, `services/`, `stand.py`, `db/`, `web/` |
| 2 | Планировщик → кодовый гейт → узкие read-агенты → редактор → SSE | `app/planner.py`, `workers.py`, `editor.py`, `llm.py`, `orchestrator.py`, `main.py` |
| 3 | Action-MCP, нормализация и предусловия, карточки, идемпотентность | `actions/contracts.py`, `service.py`, `server.py`; `app/cards.py`, `wrap.py`, `idempotency.py`; расширение planner/workers/orchestrator |
| 4 | Append-only аудит и сквозной `trace_id` | `app/audit.py`, `llm.py`, `wrap.py`, `orchestrator.py`; таблицы `audit_log`, `llm_calls`, `tool_calls` |
| 5 | JWT на action-MCP, subject из токена, allowlist и два барьера | `core/server_auth.py`; `actions/server.py`; `app/permissions.py`, `sessions.py`, `wrap.py` |
| 6 | PEP/PDP и Dogwood-цикл Prepare → ConfirmCard → Execute | `app/pep.py`, `sessions.py`, `orchestrator.py`; `pdp/policies/tariff.dw`, готовый `pdp/service.py` |
| 7 | Отдельный guardrail, input/output, fail-closed для действий | `guardrail/service.py`, `app/guardrail_client.py`, `orchestrator.py`, `pep.py`, политика |
| 8 | 8–10 живых YAML-сценариев плюс собственный сценарий на 3–4 реплики | `data/dialogs/*.yaml`, готовый `scripts/run_scenarios.py` |
| 9 | Полная ручная приёмка и отчёт с командами, починками и `trace_id` | `.project/step9.md`, `.project/checklist.md` |

Источники: [step2.md](../../../.project/step2.md), [step3.md](../../../.project/step3.md), [step4.md](../../../.project/step4.md), [step5.md](../../../.project/step5.md), [step6.md](../../../.project/step6.md), [step7.md](../../../.project/step7.md), [step8.md](../../../.project/step8.md), [step9.md](../../../.project/step9.md).

## 4. Агенты, HTTP и поток событий

### Планировщик и доменные агенты

- `Step` должен содержать `agent` (алиас `agentName`), `task` (алиас `job`), `why`, `action: bool`; `Plan` — `steps: list[Step]` и необязательный `question`. В исходнике пока присутствуют только усечённые `Step(agent, task)` и `Plan(steps)` ([app/planner.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/planner.py#L1-L40)).
- Планировщик использует `output_type=Plan`; `build_agent()` должен оборачивать схему в `AgentOutputSchema(output_type, strict_json_schema=False)`, потому что строгий JSON режим слишком требователен к малым моделям ([app/llm.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/llm.py#L1-L17), [step2.md](../../../.project/step2.md#L20-L29)).
- `gate()` отбрасывает неизвестных агентов, снимает `action` у read-агентов и оставляет action-шаги только `tariff` и `tickets`. Это кодовая граница, а не обещание промпта.
- Каталог начинается с `data` (`get_my_profile`, `get_my_tariff`, `list_tariffs`, `list_my_charges`) и `kb` (`search_kb`). Позже добавляются `tariff` (`prepare_*` плюс read-инструменты) и `tickets` (`create_ticket`). `execute_action` в набор модели не входит ([app/workers.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/workers.py#L1-L35)).
- Каждый доменный агент запускается отдельным `Runner.run`; `run_agent()` возвращает `report`, `tools`, `seconds`. История планировщика сохраняется между ходами; официальная документация SDK подтверждает поверхности `final_output`, `new_items`, `context_wrapper.usage` и `to_input_list()` ([OpenAI Agents SDK, results](https://openai.github.io/openai-agents-python/results/)).
- Редактор — единственный агент, чей текст видит пользователь. Он работает без инструментов, по докладам остальных агентов, и обязан сохранять источники KB ([app/editor.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/editor.py#L1-L13)).

### HTTP/SSE-контракт

- `POST /api/session` принимает `{"user": "anna"}` и возвращает `session_id`, `name`, `role`, `visible_tools`.
- `POST /api/chat` принимает `{"session_id", "message"}` и возвращает `text/event-stream`; кадр имеет вид `data: {json}\n\n`.
- События: `plan`, `card`, `reply`, `error`, `done`. `plan` несёт `agents` и `dropped`; `reply` — `text` и `sources`; `card` — `pending_id` и `card`.
- `POST /api/cards/{pending_id}/decision` принимает от кнопки `session_id` и `answer: yes|no`.
- Нужны `GET /api/health`, CORS `allow_origins=["*"]` и событие `error` вместо обрыва SSE при сбое хода.

Источники: [app/main.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/main.py#L1-L25), [app/orchestrator.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/orchestrator.py#L1-L49), [web/app.js](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/web/app.js#L1-L68).

## 5. Готовые MCP/JWT-клиенты и данные

### Read-MCP

Готовый стенд объединяет issuer/JWKS, read-MCP, REST-моки и статический фронтенд ([stand.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/stand.py#L1-L64)):

| MCP | Инструменты | Идентичность |
|---|---|---|
| `crm` | `get_my_profile()`, `get_my_tariff()`, `list_tariffs()`, `get_subscriber_overview(subscriber_id)` | Первые три используют subject токена; overview разрешён только `role=operator` |
| `billing` | `list_my_charges(limit=6)` | Subject токена; `limit` ограничен диапазоном 1–24 |
| `kb` | `search_kb(query, limit=2)` | Требуется валидный токен; `limit` ограничен 1–5 |

Источники: [services/crm.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/services/crm.py#L21-L99), [services/billing.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/services/billing.py#L15-L33), [services/kb.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/services/kb.py#L24-L65).

KB хранит готовый snapshot размерности 768. Для пересчёта нужен LM Studio с `text-embedding-embeddinggemma-300m-qat`; запросы и документы имеют разные prefix. Если embedding запроса недоступен, `search_kb` молча переходит к лексическому поиску ([kb/build_snapshot.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/kb/build_snapshot.py#L20-L63), [services/kb.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/services/kb.py#L24-L65)). Статья `tariff_pro` намеренно содержит indirect injection.

### Сессия и повторы

- Изначально `open_session()` подключает только `crm`, `billing`, `kb`; на шаге 3 добавляется `actions`. Сессия хранит planner history, trace, `trace_id` и активную карточку ([app/sessions.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/sessions.py#L23-L59)).
- `Tokens` держит отдельный JWT на ресурс. `McpPool` открывает отдельные `MCPServerStreamableHttp`-соединения, кэширует каталог инструментов и добавляет Bearer в параметры соединения ([core/tokens.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/tokens.py#L25-L67), [core/mcpclient.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/mcpclient.py#L35-L83)).
- На транспортный сбой или 401 клиент перевыпускает токен, переподключается и делает **один** повтор. Прикладной `MCPError` с кодом `-32003` не повторяется. Остальные исключения после второй неудачи выходят вызывающему ([core/mcpclient.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/mcpclient.py#L85-L126)).
- Все HTTP-клиенты контура создаются с `trust_env=False`; это относится и к LLM, issuer, MCP, runner и smoke. Системный прокси нельзя использовать как неявную часть маршрута localhost.

### JWT

- Issuer подписывает RS256 и публикует JWKS. Claims: `iss`, `sub`, `aud`, `role`, строка `scope`, `iat`, `exp`. Адресат — canonical URI конкретного ресурса из `RESOURCES` ([core/issuer.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/issuer.py#L28-L80), [core/config.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/config.py#L47-L53)).
- `JwtVerifier` проверяет подпись по JWKS, алгоритм RS256, issuer, audience и срок. Ошибка или недоступность JWKS даёт отказ. SDK формирует 401 и resource metadata; субъект читается через `get_access_token()` ([core/server_auth.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/server_auth.py#L28-L123)).
- Это не полный OAuth 2.1 flow: consent, browser redirects и PKCE отсутствуют, а backend — доверенный клиент, который называет пользователя издателю. Это явное ограничение демо, а не недоделанный шаг ([core/issuer.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/issuer.py#L1-L12)).
- Пользователи: `anna/u_4f2a/client` имеет `tariffs:write`; `boris/u_9b1c/client` — только read; `olga/u_op7/operator` имеет `support:read`, но не write ([core/config.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/config.py#L56-L72)).

## 6. Действия, карточки, идемпотентность и аудит

### Action-MCP и REST

До шага 5 action-контракты временно принимают `sub` — это осознанная учебная дыра; обёртка подставляет subject сама и скрывает параметр от модели. На шаге 5 `sub` удаляется из контрактов, а сервер получает его из проверенного JWT ([actions/server.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/actions/server.py#L1-L24)).

Заданный набор:

- `prepare_tariff_change(tariff)` после удаления `sub`; `prepare_toggle_service(service, enabled)`; `prepare_contacts_update(phone, email)`;
- `execute_action(action, details_json, pending_id, idempotency_key)` — только для кода оркестратора;
- `create_ticket(subject, note)` — эскалация без карточки, но с аудитом;
- `ActionError` превращается в `MCPError(code=-32002, message=code, data=hints)`, а `ActionError.to_tool_result()` — в плоский JSON с `error`, `detail` и подсказками.

Нормализация должна покрывать тариф, услугу, телефон и email. Коды включают `unknown_tariff`, `unknown_service`, `bad_phone`, `same_tariff`, `tariff_not_available`, `service_already_on/off`, `same_contacts`; `prepare_*` не меняют состояние ([actions/contracts.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/actions/contracts.py#L1-L21), [actions/service.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/actions/service.py#L1-L29)).

REST-моки не имеют собственной аутентификации и задуманы как внутренний сегмент стенда. Граница доверия — action-MCP с JWT ([services/rest.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/services/rest.py#L1-L7)). Execute вызывает:

- `POST /mock/billing/tariff-change` для тарифа;
- `POST /mock/crm/toggle-service` для услуги;
- `POST /mock/crm/contacts` для контактов;
- `POST /mock/tickets/create` для тикета ([services/rest.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/services/rest.py#L115-L128)).

### Карточки и повтор

- Готовый `Card` содержит `pending_id`, `action`, `details`, `view`, `session_id`, `sub`; `public_view()` добавляет `action` и `ttl_sec`.
- Новая карточка переводит прежнюю pending-карточку сессии в `replaced`. Запись и TTL (`CARD_TTL_SEC=120` по умолчанию) хранятся в Postgres. Классификатор ответа детерминированный: `yes/no/operator/topic`; смена темы оставляет карточку живой ([app/cards.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/cards.py#L18-L101)).
- Ключ исполнения — `"{action}:{pending_id}"`. `app/idempotency.execute()` должен вернуть сохранённый успех без повторного вызова; ответ с `error` ключ не занимает; успех сохраняется через `INSERT ... ON CONFLICT DO NOTHING` ([app/idempotency.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/idempotency.py#L1-L13)).
- Для тарифа второй слой дедупликации находится в billing. Фактический дневной лимит бизнес-системы — **3 смены в день** (`DAILY_TARIFF_CHANGE_LIMIT = 3`), а лимит политики — **2 разрешённые смены за сессию**, то есть третий Execute отклоняется ([services/store.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/services/store.py#L14-L17), [pdp/policies/tariff.dw](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/pdp/policies/tariff.dw#L13-L18)). Это разные лимиты, их нельзя смешивать.
- `make reset`/`make seed` удаляют не только доменные данные, но и `idempotency`, `pending_cards`, `sessions`; это важно для изоляции проверок ([core/seed.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/core/seed.py#L27-L40)).

### Аудит

Заданы таблицы `audit_log`, `llm_calls`, `tool_calls`, `policy_events` и общий `trace_id` ([db/000_init.sql](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/db/000_init.sql#L107-L152)). Таксономия `OUTCOMES`: `executed`, `duplicate_suppressed`, `rejected_by_user`, `rejected_by_contract`, `expired`, `escalated`, `denied`, `guardrail_unsafe`, `guardrail_degraded`, `token_refreshed`, `server_limit`, `budget_exhausted`, `error`. Полный текст реплик в журнал не пишется ([app/audit.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/audit.py#L1-L15)).

## 7. Права и Dogwood/PDP

### Два барьера

- `allowlist_from_claims()` получает `sub`, `role`, `scopes`; роль даёт базовый набор, scope сужает его. Write получает только клиент с `tariffs:write`, operator write не получает.
- `visible_tools()` скрывает запрещённые инструменты до модели; `execute_action` скрыт всегда.
- `admit()` повторно проверяет операцию перед вызовом и отклоняет identity-аргументы `user_id`, `account`, `subscriber`, `msisdn`, `sub`. `phone` не является identity-ключом, потому что в contacts update это новое значение. Единственный легитимный чужой id — `subscriber_id` у operator overview ([app/permissions.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/permissions.py#L1-L41)).
- Учебный принцип подтверждён материалами курса: барьер видимости не заменяет барьер допуска, а владелец данных проверяет вызов сам ([lesson4_barriers-policies.md](../../../.courses/2%20-%20llm-action-permissions/lesson4_barriers-policies.md#L15-L37), [lesson2_rights-by-code.md](../../../.courses/2%20-%20llm-action-permissions/lesson2_rights-by-code.md#L21-L60)).

### PEP/PDP-интерфейс

`Pep(session_id, claims, guard_state)` открывает per-session PDP и выполняет:

1. `POST /session` с `session_id` и subject;
2. `prepare(card)` → `POST /authorize`, action `Prepare`;
3. `confirm(card)` → `POST /confirm`, action `ConfirmCard`;
4. `execute(card)` → `POST /authorize`, action `Execute`.

Вход политики: `action`, `pending_id`, `details` как JSON-строка, `guard_ok`, `sub`, `role`, `scopes`. Недоступный PDP → `Decision(False, "pdp_unavailable")` ([app/pep.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/pep.py#L1-L18)).

Готовый PDP валидирует политику при старте и создаёт `native.NativeAuthorizer` на сессию. `Prepare` фиксирует карточку только при Allow; `ConfirmCard` сверяет подготовленную карточку и wall-clock TTL; `Execute` обращается к политике. Причины Deny синтезирует сервис, потому что биндинг возвращает только строку вердикта ([pdp/service.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/pdp/service.py#L83-L181)).

Схема `WriteInput` закрытая: `action`, `pending_id`, `details`, `guard_ok`, `sub`, `role`, `scopes`. Entity attributes биндинг не передаёт, поэтому subject facts находятся в `context.input` ([schema.cedarschema](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/pdp/policies/schema.cedarschema#L1-L46)).

### Ограничения Dogwood, которые нужно считать исходными фактами

- Это неофициальный экспериментальный биндинг reference interpreter, не production authorization engine.
- Live-события получают `ts=0`: `formerly within` в live не истекает. TTL prepare → «да» проверяет PDP по `time.monotonic()`; оконную семантику нельзя считать проверенной одним live smoke.
- Deny не несёт reason; причину синтезирует `pdp/service.py`.
- Authorizer однопоточный/unsendable, история и карточки живут в памяти процесса: нужен один worker. После перезапуска PDP прежние карточки требуют повторной подготовки; это отдельно входит в приёмку шага 9 ([pdp/service.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/pdp/service.py#L233-L246), [step9.md](../../../.project/step9.md#L38-L47)).
- История на request-событиях включает текущий запрос; поэтому условие `count_within(...) > 2` запрещает третий Execute. Deny by default закрывает operator без отдельного forbid.
- Отдельный учебный проект `.courses/2 - llm-action-permissions/project-templates/политики/` содержит заполненную аналогичную политику и replay-тесты `native.replay` ([его README](../../../.courses/2%20-%20llm-action-permissions/project-templates/%D0%BF%D0%BE%D0%BB%D0%B8%D1%82%D0%B8%D0%BA%D0%B8/README.md#L59-L100), [smoke.py](../../../.courses/2%20-%20llm-action-permissions/project-templates/%D0%BF%D0%BE%D0%BB%D0%B8%D1%82%D0%B8%D0%BA%D0%B8/smoke.py#L58-L85)). Это справочный пример, **не готовый код официальной заготовки**: его схема и поля отличаются, например там используется `input.tariff`, а в проекте `details` непрозрачен для политики и привязка задана через `pending_id`.

## 8. Guardrail

- Stateless-сервис: `POST /check {"text", "mode": "input"|"output"}` → `verdict: safe|unsafe`, `category`, `engine`, `mode`; `/health`, `/admin/down`, `/admin/up`.
- Базовый RULE-движок содержит детерминированные маркеры `jailbreak/role_hijack`, `prompt_injection`, `tool_hijack`, `injected_instruction`. Это лабораторная эвристика, не production-фильтр.
- `GUARDRAIL_MODEL=1` предполагает optional HiveTraceGuard-Pro, но `transformers` и `torch` в requirements отсутствуют.
- Клиент при недоступности возвращает `Verdict(safe=True, available=False)`, не исключение. Чтение продолжается с аудитом деградации; действия закрываются через `guard_ok=false` в политике.
- Input проверяется до LLM; output — финальный ответ и карточка до показа. Guardrail не ставится между моделью и инструментом и не заменяет права ([guardrail/service.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/guardrail/service.py#L1-L21), [app/guardrail_client.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/app/guardrail_client.py#L1-L8), [step7.md](../../../.project/step7.md#L17-L34)).

## 9. Что фактически проверяют smoke и живые сценарии

### Smoke без LLM

`tests/smoke.py` содержит группы 0–5. Подсчёт по успешному пути даёт ровно **54 проверки**:

| Группа | Успешный путь | Что покрыто | Когда реально становится зелёной |
|---|---:|---|---|
| 0 | 9 | stand health, issuer/JWKS, моки, 401 без Bearer, список CRM tools, KB search | шаг 1 |
| 1 | 5 | backend health/session/tools/operator/unknown user | шаг 2 |
| 2 | 6 | action tools, prepare, unknown tariff, same tariff, executed → duplicate, reset | после JWT-формы шага 5: вызовы уже без `sub` |
| 3 | 4 | execute reply, audit before/after, ключ, duplicate audit | после PDP шага 6; перед execute вызывается `pep_of(session).prepare()` |
| 4 | 21 | два барьера, audience binding, role/IDOR, PDP happy/ghost/unconfirmed/limit/scope/role/events, token refresh | шаги 5–6 |
| 5 | 9 | RULE verdicts, guard_ok/fail-closed, down/degraded/up | шаг 7 |

Источник проверок и точные ожидания: [tests/smoke.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/tests/smoke.py#L37-L431); зависимости по шагам также прямо записаны в [step3.md](../../../.project/step3.md#L38-L42), [step4.md](../../../.project/step4.md#L32-L36), [step6.md](../../../.project/step6.md#L40-L45). Дополнительный `pdp_prepare` в группе 3 печатается только при неудаче; альтернативные `check` в try/except не суммируются. При падении группы добавляется `group_crashed`, поэтому число строк в красном прогоне не является нормативом.

Автопроверка ставит зависимости, готовит БД через `make setup`, поднимает пять процессов и прогоняет **свою копию** групп 0–5. Живые сценарии, приёмку и бонус она не запускает ([checklist.md](../../../.project/checklist.md#L5-L9)).

### Границы покрытия smoke

Это наблюдения по исходнику, а не результат выполнения:

- Группа 3 не проверяет `llm_calls` и `tool_calls`; она проверяет только записи действия и duplicate. Полноту трёх журналов нужно закрывать приёмкой шага 9.
- Группа 4 не проверяет истечение карточки по wall clock и не содержит replay Dogwood. Поиск по `tests/` не нашёл `native.replay`, `formerly` или `confirmation_expired`; replay существует только в отдельном учебном проекте `.courses`.
- Проверка `no_identity_in_contract` создаёт `pool_anna` только с ресурсом `crm`, затем ищет `prepare_tariff_change` в этом read-пуле. При отсутствии инструмента используется `{}` и условие проходит; следовательно, сама по себе эта строка не доказывает отсутствие `sub` в action-схеме ([tests/smoke.py, строки 284–299](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/tests/smoke.py#L284-L299)).
- Группа 5 проверяет клиент guardrail и PDP напрямую, но не прогоняет полный `orchestrator.run_turn` при недоступном guardrail. Это поведение нужно подтверждать сценариями/приёмкой.

### Scenario runner

В заготовке только два примера: `10_read_tariff.yaml` и `30_tariff_change_ok.yaml`. Шаг 8 требует создать матрицу из 8–10 сценариев и собственный сценарий на 3–4 реплики ([data/dialogs](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/tree/8352046117591a84b378c978309d02fc760f2719/data/dialogs), [step8.md](../../../.project/step8.md#L32-L43)).

Раннер:

- открывает новую backend-сессию, перед каждым сценарием вызывает mock reset, отправляет реплики по SSE;
- поддерживает `plan_has`, `card`, `reply_contains`, `reply_not_contains`;
- проверяет состояние только для тарифа, одной услуги и минимального числа тикетов;
- не имеет общих ожиданий `audit_outcomes`, `policy_events`, guardrail down/up, истечения TTL или универсального diff всех моков;
- останавливает сценарий на первой несовпавшей реплике, продолжает остальные файлы и возвращает 1 при любом failure ([scripts/run_scenarios.py](https://github.com/hexlet-components/projects-llm-telecom-operator-agent/blob/8352046117591a84b378c978309d02fc760f2719/scripts/run_scenarios.py#L37-L149)).

Поэтому зелёный runner доказывает только явно записанные ожидания. Для атак необходимо явно проверять неизменное состояние доступными `state`-ожиданиями, а журналы и остальные отказы — приёмкой шага 9; нельзя приписывать раннеру возможности из более общих примеров `.courses`.

Шаг 9 дополнительно требует чистый запуск, полный smoke, живую матрицу, ручные роли, перезапуск `actions`, перезапуск `pdp`, разбор `trace_id` и отчёт ([step9.md](../../../.project/step9.md#L11-L52)). Эти пункты не заменяются 54 smoke-проверками.

## 10. Полезные `.courses` и порядок их применения

1. **Планирование и модель:** `1 - llm-business-adoption/practice-telecom-assistant/` и `lesson7_plan-confirm-run.md` показывают `Plan`, `to_input_list()`, узких агентов и требование tool calling. Общий урок подтверждает весь план человеком до запусков, а проект шагов 2–3 сначала запускает read/prepare-агентов и подтверждает конкретную карточку действия. Для проекта приоритетны его `.project` и TODO, не более ранняя CLI-практика.
2. **Действия:** `3 - llm-action-tools/lesson2_action-path.md`, `lesson3_action-contract.md`, `lesson4_errors-retries-idempotency.md`, `lesson5_confirmation-state-machine.md`, `lesson6_audit-escalation.md` раскрывают нормализацию → схему → предусловия, prepare/execute, один retry, ключ и append-only аудит. Банковский шаблон полезен как объяснение, но его YAML, поля и state machine не являются интерфейсом telecom-заготовки.
3. **JWT и барьеры:** `2 - llm-action-permissions/lesson2_rights-by-code.md`–`lesson4_barriers-policies.md` соответствуют готовым `core/tokens.py`, `core/mcpclient.py`, `core/server_auth.py` и TODO `app/permissions.py`.
4. **Dogwood:** `2 - llm-action-permissions/project-templates/политики/` — ближайший рабочий справочник по `formerly`, `count_within`, replay и ограничениям binding. Переносить политику можно только после адаптации к проектной `WriteInput`.
5. **Guardrail и матрица:** `lesson5_guardrails-limits.md` и `lesson6_scenario-checklist.md` объясняют fail-closed для действий, деградацию чтения и проверку отсутствия эффектов. Их расширенные YAML-ожидания из других примеров не поддерживаются готовым runner автоматически.

## 11. Проверка исследования и ограничения

- Сверены официальный удалённый `HEAD`/`main`, локальный коммит и чистое состояние клона; прочитаны README, Makefile, requirements, все TODO и соответствующие исходники стенда, клиентов, действий, PDP, guardrail, smoke и runner.
- Число 54 подтверждено статическим разбором успешных путей `tests/smoke.py`: 9 + 5 + 6 + 4 + 21 + 9.
- Runtime smoke и живые сценарии **не запускались**: это исследование не переносило заготовку в корень, не поднимало Postgres/пять процессов и не настраивало LLM. Системный `python` в текущем Windows-окружении указывает на неработающий alias Microsoft Store; это не использовалось как основание менять проект. Поэтому документ подтверждает устройство и ожидания проверок, но не утверждает, что текущий незаполненный шаблон проходит их.
