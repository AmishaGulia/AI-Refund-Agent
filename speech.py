"""Speech-to-text via Groq Whisper (free tier, OpenAI-compatible audio API).

TTS is handled fully on-device in the browser (Web Speech `speechSynthesis`),
so there is no server-side TTS dependency or model download.

If GROQ_API_KEY is set, /api/transcribe uses Groq's whisper-large-v3-turbo.
Otherwise STT is reported unavailable and the frontend falls back to the
browser's own on-device SpeechRecognition (where supported).
"""

from __future__ import annotations

import io
import os

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
STT_MODEL = os.environ.get("STT_MODEL", "whisper-large-v3-turbo")

_client = None
if os.environ.get("GROQ_API_KEY"):
    try:
        from openai import OpenAI

        _client = OpenAI(base_url=GROQ_BASE_URL, api_key=os.environ["GROQ_API_KEY"])
    except Exception:  # pragma: no cover - missing SDK
        _client = None


def stt_available() -> bool:
    return _client is not None


def transcribe(audio_bytes: bytes, filename: str = "audio.webm") -> str:
    if _client is None:
        raise RuntimeError("server STT unavailable")
    buf = io.BytesIO(audio_bytes)
    buf.name = filename
    resp = _client.audio.transcriptions.create(
        model=STT_MODEL, file=buf, response_format="text",
    )
    return resp if isinstance(resp, str) else getattr(resp, "text", "")
