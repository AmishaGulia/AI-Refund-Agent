"""Pluggable LLM providers behind one tiny interface.

The rest of the app (graph.py, tools.py) speaks a single canonical message
format — Anthropic-style content blocks:

    user      -> {"role": "user", "content": str | [text|tool_result blocks]}
    assistant -> {"role": "assistant", "content": [text|tool_use blocks]}
    complete() -> {"content": [text|tool_use blocks], "stop_reason": str}

Each provider translates that to/from its own wire format. Swapping providers
needs no change anywhere else — only the LLM_PROVIDER env var (or an API key).

Providers:
  anthropic  -> Claude (native tool use)
  openai     -> OpenAI chat.completions (function tools)
  groq       -> Groq, via the OpenAI-compatible endpoint (same adapter)
"""

from __future__ import annotations

import json
import os
from typing import Any

from agent.prompts import system_prompt
from agent.tools import TOOL_SCHEMAS
from logbus import log_event

# Sensible default model per provider; override with LLM_MODEL.
DEFAULT_MODELS = {
    "anthropic": "claude-opus-4-8",
    "openai": "gpt-4o-mini",
    "groq": "llama-3.3-70b-versatile",
}
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
MAX_TOKENS = 2048


def select_provider_name() -> str:
    
    """Resolve the active provider from LLM_PROVIDER, else the first key present."""
    p = os.environ.get("LLM_PROVIDER", "").lower().strip()
    print("Here Custom", p)
    if p in ("anthropic", "openai", "groq", "mock"):
        return p
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    if os.environ.get("GROQ_API_KEY"):
        return "groq"
    return "mock"


def get_provider():
    """Return a live provider, or None to signal the caller to use mock mode."""
    name = select_provider_name()
    if name == "mock":
        return None
    try:
        if name == "anthropic":
            return _AnthropicProvider()
        return _OpenAICompatProvider(name)
    except Exception as e:  # missing SDK / bad key -> fall back to mock
        log_event("info", "provider_init", {"provider": name, "error": str(e), "fallback": "mock"})
        return None


# ------------------------------- Anthropic ---------------------------------

class _AnthropicProvider:
    name = "anthropic"

    def __init__(self) -> None:
        import anthropic
        self.model = os.environ.get("LLM_MODEL", DEFAULT_MODELS["anthropic"])
        self.client = anthropic.Anthropic()

    def complete(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        resp = self.client.messages.create(
            model=self.model, max_tokens=MAX_TOKENS,
            system=system_prompt(), tools=TOOL_SCHEMAS, messages=messages,
        )
        content: list[dict[str, Any]] = []
        for block in resp.content:
            if block.type == "text":
                content.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                content.append({"type": "tool_use", "id": block.id,
                                "name": block.name, "input": block.input})
        log_event("llm", "anthropic_step",
                  {"model": self.model, "stop_reason": resp.stop_reason,
                   "tools": [b["name"] for b in content if b["type"] == "tool_use"]})
        return {"content": content, "stop_reason": resp.stop_reason}


# --------------------- OpenAI-compatible (OpenAI + Groq) -------------------

class _OpenAICompatProvider:
    """Works for OpenAI and Groq — both expose the OpenAI chat.completions API."""

    def __init__(self, name: str) -> None:
        from openai import OpenAI
        self.name = name
        self.model = os.environ.get("LLM_MODEL", DEFAULT_MODELS[name])
        if name == "groq":
            self.client = OpenAI(base_url=GROQ_BASE_URL,
                                 api_key=os.environ["GROQ_API_KEY"])
        else:
            self.client = OpenAI()  # uses OPENAI_API_KEY
        self.tools = [
            {"type": "function",
             "function": {"name": t["name"], "description": t["description"],
                          "parameters": t["input_schema"]}}
            for t in TOOL_SCHEMAS
        ]

    def complete(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        oai_messages = [{"role": "system", "content": system_prompt()}]
        oai_messages += _to_openai_messages(messages)
        resp = self.client.chat.completions.create(
            model=self.model, max_tokens=MAX_TOKENS,
            messages=oai_messages, tools=self.tools, tool_choice="auto",
        )
        msg = resp.choices[0].message
        content: list[dict[str, Any]] = []
        if msg.content:
            content.append({"type": "text", "text": msg.content})
        for tc in (msg.tool_calls or []):
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            content.append({"type": "tool_use", "id": tc.id,
                            "name": tc.function.name, "input": args})
        stop = "tool_use" if msg.tool_calls else "end_turn"
        log_event("llm", f"{self.name}_step",
                  {"model": self.model, "stop_reason": stop,
                   "tools": [b["name"] for b in content if b["type"] == "tool_use"]})
        return {"content": content, "stop_reason": stop}


def _to_openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Canonical (Anthropic-style) -> OpenAI chat messages."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        role, content = msg["role"], msg["content"]
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if role == "assistant":
            text_parts, tool_calls = [], []
            for b in content:
                if b["type"] == "text":
                    text_parts.append(b["text"])
                elif b["type"] == "tool_use":
                    tool_calls.append({"id": b["id"], "type": "function",
                                       "function": {"name": b["name"],
                                                    "arguments": json.dumps(b["input"])}})
            am: dict[str, Any] = {"role": "assistant",
                                  "content": "\n".join(text_parts) or None}
            if tool_calls:
                am["tool_calls"] = tool_calls
            out.append(am)
        else:  # user turn: text blocks + tool_result blocks
            for b in content:
                if b["type"] == "tool_result":
                    out.append({"role": "tool", "tool_call_id": b["tool_use_id"],
                                "content": b["content"]})
                elif b["type"] == "text":
                    out.append({"role": "user", "content": b["text"]})
    return out
