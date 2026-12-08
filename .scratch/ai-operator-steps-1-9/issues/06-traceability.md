# Спроектировать сквозной след хода

Type: grilling
Status: resolved
Blocked by: 05

## Question

Как по `trace_id` восстановить каждый ход по журналам, не сохраняя текст переписки?

Зафиксировать, какие события и поля попадают в `audit_log`, `llm_calls`, `tool_calls` и `policy_events`, как `trace_id` и `session_id` проходят через оркестратор, обёртки и PEP, где фиксируются `before`/`after`, ключ идемпотентности, токены, задержки и исходы. На конкретном диалоге «переведи на семейный» → «да» → «да» описать ожидаемую хронологию и запрос разбора инцидента, включая `executed` и `duplicate_suppressed`. Учесть отказы и деградации без записи реплик пользователя или модели.

Исходный контекст: [Разграничить JWT, барьеры и политику](05-authorization-boundaries.md).

## Answer

След хода строится без изменения четырёх заданных таблиц и готового PDP. Текст переписки, prompt, доклады агентов и ответы модели в журналы не попадают.

### Идентификаторы и время

- В начале каждого хода общий кодовый путь создаёт новый `trace_id`; решение карточки кнопкой использует тот же путь, что текстовый ответ. `session_id` неизменен внутри диалога.
- `trace_id` явно передаётся в `run_agent`, обёртки инструментов и методы PEP. `session.trace_id` остаётся лишь снимком текущего хода и не заменяет параметры, чтобы перекрывающиеся ходы не смешивали журналы.
- Прозрачный повтор MCP сохраняет идентификаторы. PEP не добавляет `trace_id` в фиксированный контракт PDP: `policy_events` связывается с ходом только через `session_id`, время и операцию.
- Для `llm_calls` и `tool_calls` в `ts` записывается момент начала вызова, хотя INSERT выполняется после завершения. `latency_ms` охватывает весь логический вызов, включая прозрачный повтор MCP. Для `audit_log` и `policy_events` `ts` обозначает момент исхода или решения.
- Один `Runner.run` даёт одну строку `llm_calls`; один вызов обёртки MCP — одну строку `tool_calls`. Внутренние повторы не размножают строки. `token_refreshed` не синтезируется без факта обновления, готовый MCP-клиент ради отдельного аудита не меняется.

### Контракт журналов

| Журнал | Что фиксируется |
|---|---|
| `llm_calls` | Каждый запуск `planner`, `data`, `kb`, `tariff`, `tickets`, `editor`: `trace_id`, каноническое имя агента, фактическая модель, `input_tokens`, `output_tokens`, `latency_ms`. При сбое сохраняются доступные токены либо `NULL`, но не фиктивные нули; ошибка дополнительно видна в `audit_log`. |
| `tool_calls` | Каждое обращение к MCP, включая вызванный кодом `execute_action`: `trace_id`, `tool`, безопасный JSON `args`, `outcome`, `latency_ms`. Исходы: `ok`, `bad_arguments`, `denied`, `rejected_by_contract`, `error`. |
| `audit_log` | `who` = проверенный `sub`; `what` = машинное имя операции или этапа; `outcome` = значение из заданных `OUTCOMES`; `detail` = короткая машинная причина без переписки. `args` содержит безопасные метаданные вроде `action` и `pending_id`. |
| `policy_events` | Только готовые поля `session_id`, `sub`, `action`, `decision`, `reason`. Прямой ссылки на `trace_id` нет. |

`before` и `after` заполняются только по фактически подтверждённому результату изменения. Ключ `"{action}:{pending_id}"` сохраняется у `executed` и `duplicate_suppressed`; у повтора `before`/`after` не дублируются. Неуспешная попытка не получает выдуманные состояния или занятый ключ.

Успешная подготовка не вводит новый исход `prepared`: она видна по `tool_calls.ok` и `policy_events.Prepare Allow`, а отдельной строки `audit_log` и вызова редактора у карточки нет. `rejected_by_user`, `expired`, `escalated`, `executed`, `duplicate_suppressed`, `server_limit`, `error` записываются в `audit_log`; у `escalated` дополнительно остаётся `tool_calls.create_ticket`.

### Отказы и деградации

| Ситуация | Обязательный след |
|---|---|
| Deny от `admit` | `tool_calls.denied` + `audit_log.denied`; MCP и PDP не вызываются |
| Deny от PDP на `Prepare` | `policy_events` + `audit_log.denied` + `tool_calls.denied`; живой карточки нет |
| Deny от PDP на `ConfirmCard`/`Execute` | `policy_events` + `audit_log.denied`; MCP не вызывается |
| `pdp_unavailable` | PEP пишет `audit_log.denied` с этой причиной; `policy_events` нет, потому что решения не было |
| Ошибка контракта или бизнес-правила | `tool_calls.rejected_by_contract` + `audit_log.rejected_by_contract`; модель может продолжить ход |
| Неожиданный сбой инструмента | `tool_calls.error` + `audit_log.error` |
| Неожиданный сбой агента | Строка `llm_calls` с доступными данными + `audit_log.error`, затем SSE `error` |
| `guardrail_unsafe`/`guardrail_degraded` | `audit_log` с текущим `trace_id` и безопасными метаданными; границы проверок определяет следующий тикет |

PEP получает `trace_id`, но не передаёт его в PDP. Именно PEP единообразно пишет аудит своих Deny и `pdp_unavailable`, поэтому вызывающий код не дублирует эти записи. Для `admit`, ошибок инструментов и остальных исходов аудит пишет соответствующая обёртка или оркестратор.

Если после повторов MCP результат REST неизвестен, записываются `tool_calls.error`, `audit_log.error` с `detail=execution_outcome_unknown` и SSE `error`. `executed` и `after` без подтверждённого результата не создаются.

### Безопасные аргументы

- `tool_calls.args` остаётся валидным JSON: обрезаются значения и добавляется маркер усечения, а не режется сериализованная JSON-строка.
- Свободный текст `query`, `subject`, `note` и контактные значения `phone`, `email` заменяются на `[redacted]`. Тариф, услуга, `pending_id`, `action` и машинные коды остаются доступными для разбора.
- Сырые реплики, prompt, доклады агентов и ответы модели не попадают ни в `args`, ни в `detail`. Это не отменяет обязательные бизнес-состояния `before`/`after` у доказанного исполнения.

### Эталон «переведи на семейный» → «да» → «да»

1. **Ход A, новый `trace_id`:** `llm_calls.planner` → `llm_calls.tariff` → `tool_calls.prepare_tariff_change(ok)` → `policy_events.Prepare Allow` → SSE `card`. Аудита успешной подготовки и вызова редактора нет.
2. **Ход B, новый `trace_id`:** логические решения `ConfirmCard Allow` → `Execute Allow` → `tool_calls.execute_action(ok)` → `audit_log.executed` с `before`, `after`, `pending_id` и ключом `tariff_change:<pending_id>`. LLM не вызывается.
3. **Ход C, новый `trace_id`:** только `audit_log.duplicate_suppressed` с теми же `pending_id` и ключом. Новых LLM-, PDP-, MCP- и REST-вызовов нет.

Все три хода связаны одним `session_id`. Особенность готового PDP: каждый `ConfirmCard`, дошедший до `_authorize`, физически пишется в `policy_events` дважды — в `pdp/service.py:116` и `pdp/service.py:152`. Запрос показывает обе строки, но это одно логическое решение, а не два подтверждения. Ранние `card_not_prepared` и `confirmation_expired` дают одну строку. Число подтверждений по физическим строкам не подсчитывается.

### Запрос разбора инцидента

Разбор и отчёт передают оба идентификатора: `trace_id` и `session_id`. Второй необходим для `policy_events`, особенно когда успешная подготовка не имеет строки `audit_log`. Ниже запрос в форме параметров psycopg:

```sql
WITH traced AS (
    SELECT ts, id, 'llm_calls'::text AS source, agent AS event,
           NULL::text AS outcome,
           jsonb_build_object(
               'model', model,
               'input_tokens', input_tokens,
               'output_tokens', output_tokens,
               'latency_ms', latency_ms
           ) AS data,
           1 AS source_order
    FROM llm_calls
    WHERE trace_id = %(trace_id)s

    UNION ALL

    SELECT ts, id, 'tool_calls'::text, tool, outcome,
           jsonb_build_object('args', args, 'latency_ms', latency_ms),
           2
    FROM tool_calls
    WHERE trace_id = %(trace_id)s

    UNION ALL

    SELECT ts, id, 'audit_log'::text, what, outcome,
           jsonb_build_object(
               'session_id', session_id,
               'who', who,
               'args', args,
               'before', before,
               'after', after,
               'idempotency_key', idempotency_key,
               'detail', detail
           ),
           4
    FROM audit_log
    WHERE trace_id = %(trace_id)s
),
bounds AS (
    SELECT min(ts) AS lo,
           max(
               CASE
                   WHEN source IN ('llm_calls', 'tool_calls') THEN
                       ts + coalesce((data->>'latency_ms')::int, 0)
                            * interval '1 millisecond'
                   ELSE ts
               END
           ) AS hi
    FROM traced
),
policy AS (
    SELECT p.ts, p.id, 'policy_events'::text AS source,
           p.action AS event, p.decision AS outcome,
           jsonb_build_object('sub', p.sub, 'reason', nullif(p.reason, '')) AS data,
           3 AS source_order
    FROM policy_events p
    CROSS JOIN bounds b
    WHERE p.session_id = %(session_id)s
      AND p.ts BETWEEN b.lo AND b.hi
)
SELECT ts, id, source, event, outcome, data, source_order
FROM traced
UNION ALL
SELECT ts, id, source, event, outcome, data, source_order
FROM policy
ORDER BY ts, source_order, id;
```

Границы учитывают окончание вызовов через `latency_ms`, поэтому позднее решение PDP не выпадает из интервала. При равных `ts` источник и `id` дают лишь детерминированный порядок, не наносекундную точность. При перекрывающихся ходах одной сессии временная корреляция `policy_events` может быть неоднозначной: это принятое ограничение готовой схемы, а не скрытая гарантия точной связи.
