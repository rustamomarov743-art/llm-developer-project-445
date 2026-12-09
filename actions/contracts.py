"""Контракты действий: нормализация входа и машиночитаемые отказы."""
from __future__ import annotations

BUSINESS_RULE_CODES = frozenset({"same_tariff", "tariff_not_available"})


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
