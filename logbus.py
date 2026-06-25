"""In-memory pub/sub for agent reasoning logs.

Every tool call, LLM step, and decision is published here. The FastAPI layer
subscribes per websocket connection to stream a live reasoning trace to the
admin dashboard. Also keeps a bounded history so a dashboard that connects
mid-conversation still sees recent events.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any

_subscribers: set[asyncio.Queue] = set()
_history: deque[dict[str, Any]] = deque(maxlen=200)
_loop: asyncio.AbstractEventLoop | None = None

# Cumulative outcome counters (survive history truncation). manual_review is the
# escalation subset of denials (R6 cap / R7 fraud / R10 high-value).
ESCALATION_RULES = {"R6", "R7", "R10"}
_stats = {"approved": 0, "denied": 0, "manual_review": 0}


def stats() -> dict[str, int]:
    return {**_stats, "total": sum(_stats.values())}


def reset_stats() -> None:
    for k in _stats:
        _stats[k] = 0


def set_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Bind the server event loop so events published from worker threads
    (the agent runs via asyncio.to_thread) reach websocket queues safely."""
    global _loop
    _loop = loop


def subscribe() -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue()
    _subscribers.add(q)
    return q


def unsubscribe(q: asyncio.Queue) -> None:
    _subscribers.discard(q)


def history() -> list[dict[str, Any]]:
    return list(_history)


def log_event(kind: str, name: str, detail: dict[str, Any] | None = None) -> None:
    """Publish a reasoning event. Safe to call from sync (tool) or async code.

    kind: tool | policy | action | llm | guard | error | info
    """
    event = {"ts": time.time(), "kind": kind, "name": name, "detail": detail or {}}
    _history.append(event)
    if kind == "action":
        if name == "issue_refund":
            _stats["approved"] += 1
        elif name == "deny_refund":
            rule = event["detail"].get("rule")
            _stats["manual_review" if rule in ESCALATION_RULES else "denied"] += 1
    for q in list(_subscribers):
        if _loop is not None:
            _loop.call_soon_threadsafe(_deliver, q, event)
        else:
            _deliver(q, event)


def _deliver(q: asyncio.Queue, event: dict[str, Any]) -> None:
    try:
        q.put_nowait(event)
    except asyncio.QueueFull:  # pragma: no cover - drop on slow consumer
        pass
