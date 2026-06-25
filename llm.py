"""LLM abstraction with pluggable providers + an offline mock fallback.

Real mode: whichever provider is configured (anthropic / openai / groq) — see
providers.py. Selected by LLM_PROVIDER or the first API key present.

Mock mode: a deterministic policy-driven planner that emulates the same
tool-calling protocol, so the whole app (agent loop, reasoning logs, UI) runs
end-to-end with no API key. The mock relies on the deterministic policy engine
in tools.py, so its refund decisions are identical to the real agent's.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from agent import providers
from logbus import log_event

_PROVIDER = providers.get_provider()  # None -> mock mode


def mode() -> str:
    return _PROVIDER.name if _PROVIDER else "mock"


def complete(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """One agent step. Returns {content: [blocks], stop_reason}."""
    # print("Now here", _PROVIDER)
    if _PROVIDER:
        return _PROVIDER.complete(messages)
    return _complete_mock(messages)


# ------------------------------- mock planner ------------------------------

def _current_turn(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Scope the mock to the current turn only — the slice from the last typed
    user message onward. Prior turns' facts (e.g. a completed refund) must not
    leak in, or a second request in the same session would short-circuit."""
    start = 0
    for i, msg in enumerate(messages):
        if msg.get("role") == "user" and isinstance(msg.get("content"), str):
            start = i
    return messages[start:]


def _gather_facts(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Reconstruct what the agent learned from standard tool_use/tool_result blocks."""
    id_to_name: dict[str, str] = {}
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if block.get("type") == "tool_use":
                    id_to_name[block["id"]] = block["name"]

    facts: dict[str, Any] = {"customer": None, "order": None, "policy": None,
                             "refund_done": False, "denied": False}
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") != "tool_result":
                continue
            name = id_to_name.get(block.get("tool_use_id"), "")
            try:
                data = json.loads(block.get("content", "{}"))
            except (ValueError, TypeError):
                data = {}
            if name == "get_customer" and data.get("found"):
                facts["customer"] = data
            elif name == "get_order" and data.get("found"):
                facts["order"] = data
            elif name == "check_policy":
                facts["policy"] = data
            elif name == "issue_refund" and data.get("success"):
                facts["refund_done"] = True
            elif name == "deny_refund":
                facts["denied"] = True
    return facts


def _user_text(messages: list[dict[str, Any]]) -> str:
    parts = []
    for msg in messages:
        if msg.get("role") != "user":
            continue
        c = msg.get("content")
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, list):
            for b in c:
                if b.get("type") == "text":
                    parts.append(b["text"])
    return " ".join(parts)


def _tool_block(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"mock_{uuid.uuid4().hex[:8]}",
            "name": name, "input": args}


def _complete_mock(messages: list[dict[str, Any]]) -> dict[str, Any]:
    turn = _current_turn(messages)
    text = _user_text(turn)
    facts = _gather_facts(turn)

    order_id = None
    m = re.search(r"\bO\d{3,}\b", text)
    if m:
        order_id = m.group(0)
    cust_id = None
    m = re.search(r"\bC\d{2,}\b", text)
    if m:
        cust_id = m.group(0)
    email = None
    m = re.search(r"[\w.+-]+@[\w.-]+", text)
    if m:
        email = m.group(0)

    reason = "damaged" if re.search(r"damag|defect|broke", text, re.I) else "changed mind"

    # Step 1: identify the customer (unless we already have an order id directly).
    if not facts["customer"] and not facts["order"] and (cust_id or email) and not order_id:
        return _step([_tool_block("get_customer",
                                  {"customer_id": cust_id} if cust_id else {"email": email})])

    # Resolve an order id: explicit, or first order from the looked-up customer.
    if not order_id and facts["customer"] and facts["customer"]["orders"]:
        order_id = facts["customer"]["orders"][0]["order_id"]

    # Step 2: fetch the order.
    if order_id and not facts["order"]:
        return _step([_tool_block("get_order", {"order_id": order_id})])

    # Step 3: check policy.
    if facts["order"] and not facts["policy"]:
        return _step([_tool_block("check_policy",
                                  {"order_id": facts["order"]["order_id"], "reason": reason})])

    # Step 4: act on the verdict.
    if facts["policy"] and not facts["refund_done"] and not facts["denied"]:
        p = facts["policy"]
        if p["approved"]:
            return _step([_tool_block("issue_refund",
                                      {"order_id": p["order_id"], "amount": p["amount"],
                                       "reason": reason})])
        return _step([_tool_block("deny_refund",
                                  {"order_id": p["order_id"], "rule": p["rule"],
                                   "explanation": p["explanation"]})])

    # Step 5: final reply.
    msg = _final_message(facts)
    log_event("llm", "mock_final", {})
    return {"content": [{"type": "text", "text": msg}], "stop_reason": "end_turn"}


def _step(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    log_event("llm", "mock_step", {"tools": [b["name"] for b in blocks]})
    return {"content": blocks, "stop_reason": "tool_use"}


def _final_message(facts: dict[str, Any]) -> str:
    if not facts["order"] and not facts["customer"]:
        return ("I couldn't find that customer or order. Could you share your "
                "customer ID, email, or order number?")
    p = facts["policy"]
    if facts["refund_done"] and p:
        return (f"Good news — your refund of ${p['amount']:.2f} for order "
                f"{p['order_id']} has been approved and processed. "
                f"Confirmation RF-{p['order_id']}. Anything else I can help with?")
    if facts["denied"] and p:
        cite = p["rule"]
        if cite == "R7":
            return (f"I've reviewed order {p['order_id']}, and it needs manual review "
                    "before I can process any refund. I've escalated it to our team "
                    "who will follow up with you shortly.")
        if cite == "R6":
            return (f"I understand you'd like a refund on order {p['order_id']}, but per "
                    f"policy {cite} you've reached the limit of refunds for this period. "
                    "I've escalated this to a human agent who can review your case.")
        return (f"I'm sorry, but I can't approve a refund for order {p['order_id']}. "
                f"Per our policy ({cite}): {p['explanation']} "
                "I know that's not the answer you were hoping for — let me know if "
                "there's anything else I can do.")
    return "How can I help you with your refund today?"
