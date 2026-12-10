"""Действия абонента поверх REST-моков: предусловия, карточки и исполнение.

Тариф, услуга и контакты используют один формат подготовки и исполнения. Заявка
создаётся без карточки. Подготовка не меняет данные, исполнение доступно только
коду оркестратора. HTTP-клиенты работают с trust_env=False; субъект приходит
из проверенного JWT action-MCP.
"""
from __future__ import annotations

import json

from actions.contracts import ActionError, normalize_email, normalize_phone, normalize_service, normalize_tariff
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


async def prepare_toggle_service(sub: str, service_raw: str, enabled: bool) -> dict:
    async with _client() as client:
        response = await client.get(f"{config.STAND_URL}/mock/crm/subscriber", params={"sub": sub})
        response.raise_for_status()
    subscriber = response.json()
    service = normalize_service(service_raw, SERVICE_CATALOG)
    current = next((item for item in subscriber["services"] if item["service"] == service), None)
    if current is None:
        raise ActionError("unknown_service", f"Услуга {service} не найдена у абонента", available=SERVICE_CATALOG)
    if current["enabled"] == enabled:
        state = "on" if enabled else "off"
        raise ActionError(f"service_already_{state}", f"Услуга {service} уже имеет нужное состояние", service=service)
    return {
        "ok": True,
        "action": "service_toggle",
        "details": {"service": service, "enabled": enabled},
        "view": {
            "что": "изменение услуги",
            "услуга": service,
            "было": "включена" if current["enabled"] else "выключена",
            "будет": "включена" if enabled else "выключена",
        },
    }


async def prepare_contacts_update(sub: str, phone: str | None = None, email: str | None = None) -> dict:
    async with _client() as client:
        response = await client.get(f"{config.STAND_URL}/mock/crm/subscriber", params={"sub": sub})
        response.raise_for_status()
    subscriber = response.json()
    normalized = {
        "phone": normalize_phone(phone) if phone is not None else None,
        "email": normalize_email(email) if email is not None else None,
    }
    details = {
        field: value
        for field, value in normalized.items()
        if value is not None and value != subscriber.get(field)
    }
    if not details:
        raise ActionError("same_contacts", "Новые контактные данные не отличаются от текущих")
    current = {"phone": subscriber.get("phone"), "email": subscriber.get("email")}
    return {
        "ok": True,
        "action": "contacts_update",
        "details": details,
        "view": {"что": "обновление контактов", "было": current, "будет": {**current, **details}},
    }


async def create_ticket(sub: str, subject: str, note: str) -> dict:
    async with _client() as client:
        response = await client.post(
            f"{config.STAND_URL}/mock/tickets/create",
            json={"sub": sub, "subject": subject, "note": note},
        )
        response.raise_for_status()
    return response.json()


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
    if action == "tariff_change":
        endpoint = "/mock/billing/tariff-change"
        payload = {"sub": sub, "tariff": details.get("tariff", ""), "idempotency_key": idempotency_key}
    elif action == "service_toggle":
        endpoint = "/mock/crm/toggle-service"
        payload = {"sub": sub, "service": details.get("service", ""), "enabled": details.get("enabled")}
    elif action == "contacts_update":
        endpoint = "/mock/crm/contacts"
        payload = {
            "sub": sub,
            "phone": details.get("phone"),
            "email": details.get("email"),
        }
    else:
        raise ActionError("unknown_action", f"Неизвестное действие: {action}")
    async with _client() as client:
        before = await _execution_before(client, action, sub, details)
        response = await client.post(f"{config.STAND_URL}{endpoint}", json=payload)
        response.raise_for_status()
    result = response.json()
    if result.get("outcome") not in {"toggled", "updated"} or before is None:
        return result
    if action == "service_toggle":
        after = {"service": result.get("service"), "enabled": result.get("enabled")}
    else:
        after = {field: result.get(field) for field in before}
    return {**result, "before": before, "after": after}


async def _execution_before(client, action: str, sub: str, details: dict) -> dict | None:
    if action not in {"service_toggle", "contacts_update"}:
        return None
    response = await client.get(f"{config.STAND_URL}/mock/crm/subscriber", params={"sub": sub})
    response.raise_for_status()
    subscriber = response.json()
    if action == "service_toggle":
        service = details.get("service")
        current = next((item for item in subscriber["services"] if item["service"] == service), None)
        if current is None:
            return None
        return {"service": service, "enabled": current["enabled"]}
    return {
        field: subscriber.get(field)
        for field in details
        if field in {"phone", "email"}
    }
