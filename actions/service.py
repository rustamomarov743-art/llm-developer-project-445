"""Смена тарифа поверх REST-моков: предусловия, карточка и исполнение.

Подготовка не меняет данные. Исполнение вызывает только код оркестратора после
явного решения абонента; биллинг дополнительно дедуплицирует запрос по ключу.
Все HTTP-клиенты работают с trust_env=False. Аргумент sub закрывается JWT на шаге прав.
"""
from __future__ import annotations

import json

from actions.contracts import ActionError, normalize_tariff
from core import config

try:
    import httpx2 as httpx
except ImportError:
    import httpx

SERVICE_CATALOG = ["Музыка", "Роуминг", "Антивирус"]


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(trust_env=False, timeout=30)


async def prepare_tariff_change(sub: str, tariff_raw: str) -> dict:
    async with _client() as client:
        subscriber_response = await client.get(f"{config.STAND_URL}/mock/crm/subscriber", params={"sub": sub})
        subscriber_response.raise_for_status()
        catalog_response = await client.get(f"{config.STAND_URL}/mock/crm/tariffs")
        catalog_response.raise_for_status()
    subscriber = subscriber_response.json()
    catalog = catalog_response.json()["tariffs"]
    tariff = normalize_tariff(tariff_raw, catalog)
    target = next(item for item in catalog if item["name"] == tariff)
    if not target["available"]:
        raise ActionError("tariff_not_available", f"Тариф {tariff} недоступен для подключения", tariff=tariff)
    if subscriber["tariff"] == tariff:
        raise ActionError("same_tariff", f"Тариф {tariff} уже подключён", current=tariff)
    current = next(item for item in catalog if item["name"] == subscriber["tariff"])
    return {
        "ok": True,
        "action": "tariff_change",
        "details": {"tariff": tariff},
        "view": {
            "что": "смена тарифа",
            "с": subscriber["tariff"],
            "на": tariff,
            "цена_с": current["price_rub"],
            "цена_на": target["price_rub"],
        },
    }


async def execute_action(
    sub: str,
    action: str,
    details_json: str,
    pending_id: str,
    idempotency_key: str,
) -> dict:
    try:
        details = json.loads(details_json)
    except ValueError as e:
        raise ActionError("bad_arguments", "details_json должен содержать JSON-объект") from e
    if not isinstance(details, dict):
        raise ActionError("bad_arguments", "details_json должен содержать JSON-объект")
    if action != "tariff_change":
        raise ActionError("unknown_action", f"Неизвестное действие: {action}")
    async with _client() as client:
        response = await client.post(
            f"{config.STAND_URL}/mock/billing/tariff-change",
            json={"sub": sub, "tariff": details.get("tariff", ""), "idempotency_key": idempotency_key},
        )
        response.raise_for_status()
    return response.json()
