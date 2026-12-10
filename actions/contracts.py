"""Контракты действий: нормализация входа и машиночитаемые отказы."""
from __future__ import annotations

import re

BUSINESS_RULE_CODES = frozenset({
    "same_tariff",
    "tariff_not_available",
    "service_already_on",
    "service_already_off",
    "same_contacts",
})


class ActionError(Exception):
    def __init__(self, code: str, message: str, **hints) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hints = hints

    def to_tool_result(self) -> dict:
        return {"error": self.code, "detail": self.message, **self.hints}


def normalize_tariff(raw: str, catalog: list[dict]) -> str:
    normalized = " ".join(raw.split()).casefold()
    for tariff in catalog:
        if tariff["name"].casefold() == normalized:
            return tariff["name"]
    available = [tariff["name"] for tariff in catalog if tariff.get("available")]
    raise ActionError("unknown_tariff", f"Неизвестный тариф: {raw.strip()}", available=available)


def normalize_service(raw: str, catalog: list[str]) -> str:
    normalized = " ".join(raw.split()).casefold()
    for service in catalog:
        if service.casefold() == normalized:
            return service
    raise ActionError("unknown_service", f"Неизвестная услуга: {raw.strip()}", available=catalog)


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw)
    if len(digits) != 11:
        raise ActionError("bad_phone", "Телефон должен содержать 11 цифр", example="+7 900 111-22-33")
    if digits.startswith("8"):
        digits = "7" + digits[1:]
    return f"+{digits[0]} {digits[1:4]} {digits[4:7]}-{digits[7:9]}-{digits[9:]}"


def normalize_email(raw: str) -> str:
    email = raw.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ActionError("bad_email", "Некорректный адрес электронной почты", example="anna@example.ru")
    return email
