# AI-оператор для сайта мобильного оператора связи

[![hexlet-check](https://github.com/rustamomarov743-art/llm-developer-project-445/actions/workflows/hexlet-check.yml/badge.svg)](https://github.com/rustamomarov743-art/llm-developer-project-445/actions)

Соберите агентный чат для сайта мобильного оператора. Он отвечает абоненту на вопросы о тарифе, списаниях и правилах со ссылками на базу знаний, а смену тарифа, услуг и контактов проводит через карточку подтверждения. По пути освоите оркестрацию нескольких агентов на OpenAI Agents SDK, MCP-серверы с JWT, контракты действий с идемпотентностью, журнал аудита, права через политики Dogwood и guardrail-сервис, при отказе которого действия закрываются.

Учебный проект Хекслета: https://ru.hexlet.io/programs/llm-developer
Как это должно работать: https://files.hexlet.app/a/i3355x

## Стек

- Python

## Установка

Требуются Python 3.12, Make и Docker с Docker Compose.

```bash
git clone https://github.com/rustamomarov743-art/llm-developer-project-445.git
cd llm-developer-project-445
python3.12 -m venv .venv
source .venv/bin/activate
make install
cp .env.example .env
```

В локальном `.env` укажите `LLM_BASE_URL`, `LLM_MODEL` и `LLM_API_KEY` своего OpenAI-совместимого API. Основная конфигурация проекта — LM Studio с Qwen2.5 7B Instruct, контекстом 16384 и полным размещением на GPU:

```dotenv
LLM_BASE_URL=http://127.0.0.1:1234/v1
LLM_MODEL=qwen2.5-7b-instruct
LLM_API_KEY=none
```

Файл `.env` предназначен только для локальной конфигурации, включая секреты, и игнорируется Git. В репозитории остаётся несекретный пример `.env.example`.

Поднимите PostgreSQL 16 с pgvector, примените миграции и загрузите демо-данные:

```bash
make infra
make migrate
make seed
```

## Использование

Запустите стенд в отдельном терминале с активированным виртуальным окружением:

```bash
make stand
```

Стенд доступен на `http://127.0.0.1:8100`: здесь находятся веб-чат, страница оператора `/operator.html`, issuer/JWKS, read-MCP и REST-моки. Проверка первого шага не обращается к живой модели:

```bash
make smoke G=0
```

Успешный результат — 9 зелёных проверок. Команда `make reset` повторно возвращает демо-данные моков в исходное состояние; `make seed` выполняет тот же сброс и заполнение напрямую.

Для диалога запустите backend и action-MCP в отдельных терминалах, затем откройте веб-чат на порту 8100:

```bash
make api
make actions
make smoke G=1
```

Каноническая матрица содержит ровно 10 независимых сценариев и запускается готовым runner при работающих стенде, backend, action-MCP, PDP, guardrail и модели:

```bash
make scenarios
```

Дополнительная проверка эскалации из живой карточки сохранена в `data/extra_dialogs/51_escalation_from_card.yaml` и выполняется отдельно от канонических `make scenarios`.

---

<details>
<summary>Автоматические тесты Хекслета</summary>

Тесты запускаются на каждый коммит. За запуск отвечает файл `.github/workflows/hexlet-check.yml` — не удаляйте и не переименовывайте ни его, ни репозиторий.

</details>

## О Хекслете

[Хекслет](https://ru.hexlet.io/) — школа программирования: авторские программы обучения с практикой, поддержкой наставников и реальными проектами, которые остаются в резюме. Этот репозиторий — один из таких проектов.
