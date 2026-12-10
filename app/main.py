"""Backend + оркестратор: HTTP-граница чата.

    uvicorn app.main:app --host 127.0.0.1 --port 8000

  POST /api/session                      {"user": "anna"} → открыть сессию
  POST /api/chat                         {"session_id", "message"} → SSE-поток хода
  POST /api/cards/{pending_id}/decision  подтверждение карточки (с контрактов)

События SSE хода: plan / card / reply / error / done. Текстовое и кнопочное
решения по карточке проходят общий кодовый путь без вызова LLM.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager, suppress
from typing import Literal

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from app import cards, orchestrator, permissions, sessions
from core import config


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.setup_model()
    yield


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class SessionRequest(BaseModel):
    user: str


class ChatRequest(BaseModel):
    session_id: str
    message: str


class DecisionRequest(BaseModel):
    session_id: str
    answer: Literal["yes", "no"]


@app.get("/api/health")
async def health() -> dict:
    return {"status": "ok"}


@app.post("/api/session")
async def open_session(request: SessionRequest):
    try:
        session = await sessions.open_session(request.user)
    except KeyError as e:
        return JSONResponse({"error": str(e).strip("'")}, status_code=400)
    return {
        "session_id": session.session_id,
        "name": session.user.name,
        "role": session.user.role,
        "visible_tools": permissions.visible_tools(session.allowlist, session.pool.tool_names()),
    }


@app.post("/api/chat")
async def chat(request: ChatRequest):
    session = sessions.get(request.session_id)
    if session is None:
        return JSONResponse({"error": "неизвестная сессия"}, status_code=404)

    async def stream():
        queue: asyncio.Queue[dict] = asyncio.Queue()

        async def emit(event: dict) -> None:
            await queue.put(event)

        async def run() -> None:
            try:
                await orchestrator.run_turn(session, request.message, emit)
                await queue.put({"type": "done"})
            except Exception as e:  # noqa: BLE001 — неожиданный сбой становится SSE error
                await queue.put({"type": "error", "detail": str(e)[:160]})

        task = asyncio.create_task(run())
        try:
            while True:
                event = await queue.get()
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                if event["type"] in {"error", "done"}:
                    break
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/api/cards/{pending_id}/decision")
async def decide_card(pending_id: str, request: DecisionRequest):
    session = sessions.get(request.session_id)
    if session is None:
        return JSONResponse({"error": "неизвестная сессия"}, status_code=404)
    card = cards.get(session, pending_id)
    if card is None:
        return JSONResponse({"error": "карточка не найдена"}, status_code=404)
    text = await orchestrator.decide_request(session, card, request.answer)
    return {"text": text}
