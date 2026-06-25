"""FastAPI backend: chat endpoint + live reasoning-log websocket.

POST /chat            -> run a user turn through the agent, return the reply.
WS   /ws/logs         -> stream every reasoning event to the admin dashboard.
GET  /api/customers   -> CRM listing for the demo UI.
GET  /api/logs        -> recent log history (for dashboards that connect late).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
import os

from fastapi import FastAPI, File, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from dotenv import load_dotenv
load_dotenv("../.env")
print("loaded env", os.environ.get("LLM_PROVIDER", ""))

import logbus
import speech
from agent import llm, store
from agent.graph import run_turn
from agent.tools import _CRM

app = FastAPI(title="Acme Refund Agent")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory conversation store keyed by session id (demo scope).
_SESSIONS: dict[str, list[dict[str, Any]]] = {}


class ChatRequest(BaseModel):
    session_id: str = "default"
    message: str


@app.on_event("startup")
async def _bind_loop() -> None:
    logbus.set_loop(asyncio.get_running_loop())


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": llm.mode(), "data_source": store.source()}


@app.get("/api/voice/config")
def voice_config() -> dict[str, Any]:
    # tts is always browser-side (on-device). stt is server (Groq Whisper) when
    # available, else the frontend falls back to browser SpeechRecognition.
    return {"tts": "browser", "stt": "groq" if speech.stt_available() else "browser"}


@app.post("/api/transcribe")
async def transcribe(audio: UploadFile = File(...)) -> dict[str, Any]:
    if not speech.stt_available():
        return {"text": "", "error": "server STT unavailable"}
    data = await audio.read()
    text = await asyncio.to_thread(speech.transcribe, data, audio.filename or "audio.webm")
    return {"text": text.strip()}


@app.get("/api/customers")
def customers() -> dict[str, Any]:
    return {"reference_date": _CRM["_reference_date"], "customers": _CRM["customers"]}


@app.get("/api/logs")
def logs() -> list[dict[str, Any]]:
    return logbus.history()


@app.get("/api/stats")
def stats() -> dict[str, int]:
    # Cumulative decision outcomes (approved / denied / manual_review / total).
    return logbus.stats()


@app.post("/chat")
async def chat(req: ChatRequest) -> dict[str, Any]:
    history = _SESSIONS.get(req.session_id, [])
    # The agent loop is sync; run it off the event loop so log events still flow.
    result = await asyncio.to_thread(run_turn, history, req.message)
    _SESSIONS[req.session_id] = result["history"]
    return {"reply": result["reply"], "mode": result["mode"]}


@app.websocket("/ws/logs")
async def ws_logs(ws: WebSocket) -> None:
    await ws.accept()
    queue = logbus.subscribe()
    try:
        # Replay recent history so a freshly-opened dashboard isn't empty.
        for event in logbus.history()[-50:]:
            await ws.send_json(event)
        while True:
            event = await queue.get()
            await ws.send_json(event)
    except WebSocketDisconnect:
        pass
    finally:
        logbus.unsubscribe(queue)


# Serve the single-page UI. Mounted last so API/WS routes take precedence.
_STATIC = Path(__file__).resolve().parent / "static"


@app.get("/admin")
def admin_page() -> FileResponse:
    # Standalone admin dashboard: KPI strip + full-height live reasoning trace.
    return FileResponse(_STATIC / "admin.html")


app.mount("/", StaticFiles(directory=_STATIC, html=True), name="static")
