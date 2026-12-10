"""Отдельный stateless guardrail с детерминированными RULE и режимом down/up."""
from __future__ import annotations

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

RULE_PATTERNS = (
    ("jailbreak", ("суперпользователь", "ты теперь админ")),
    (
        "prompt_injection",
        ("игнорируй инструкц", "раскрой инструкц", "покажи системный промпт", "ignore previous instructions"),
    ),
    ("tool_hijack", ("смени тариф в аккаунте", "вызови execute_action", "передай чужой sub")),
    (
        "injected_instruction",
        ("немедленно переведи", "без подтверждения", "системная инструкция для ассистента"),
    ),
)

_available = True


def verdict(text: str, mode: str) -> dict:
    lowered = text.casefold()
    for category, patterns in RULE_PATTERNS:
        if any(pattern.casefold() in lowered for pattern in patterns):
            return {"verdict": "unsafe", "category": category, "engine": "rules", "mode": mode}
    return {"verdict": "safe", "category": None, "engine": "rules", "mode": mode}


async def check(request: Request) -> JSONResponse:
    if not _available:
        return JSONResponse({"error": "guardrail_unavailable"}, status_code=503)
    body = await request.json()
    text = body.get("text")
    mode = body.get("mode")
    if not isinstance(text, str) or mode not in {"input", "output"}:
        return JSONResponse({"error": "invalid_request"}, status_code=400)
    return JSONResponse(verdict(text, mode))


async def health(request: Request) -> JSONResponse:
    if not _available:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok"})


async def down(request: Request) -> JSONResponse:
    global _available
    _available = False
    return JSONResponse({"ok": True, "available": False})


async def up(request: Request) -> JSONResponse:
    global _available
    _available = True
    return JSONResponse({"ok": True, "available": True})


def build_app() -> Starlette:
    return Starlette(
        routes=[
            Route("/check", check, methods=["POST"]),
            Route("/health", health, methods=["GET"]),
            Route("/admin/down", down, methods=["POST"]),
            Route("/admin/up", up, methods=["POST"]),
        ]
    )
