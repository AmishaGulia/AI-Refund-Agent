"""Tool layer for the refund agent.

Each tool is a pure function over the mock CRM + policy. The policy engine in
`check_policy` is deterministic — it is the part that "holds the line" no matter
what the LLM or customer says. The LLM orchestrates these tools but cannot
override a denial.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from agent import store
from logbus import log_event


def _ref_date() -> date:
    """Single source of truth for 'today' — from store (data or REFERENCE_DATE env)."""
    return date.fromisoformat(store.reference_date())


REFERENCE_DATE = _ref_date()  # recomputed on reset_state()

NON_REFUNDABLE_CATEGORIES = {"gift_card", "digital"}
REFUND_WINDOW_DAYS = 30
LOYALTY_WINDOW_DAYS = 45          # R9: gold/vip tiers
DAMAGED_WINDOW_DAYS = 60
REFUND_CAP = 3
HIGH_VALUE_THRESHOLD = 500.0      # R10: manual review above this
LOYALTY_TIERS = {"gold", "vip"}
WORN_CONDITIONS = {"worn", "used"}


_CRM: dict[str, Any] = {}
# Mutable runtime view so issue_refund/deny_refund can record outcomes.
_CUSTOMERS: dict[str, Any] = {}
_ORDERS: dict[str, Any] = {}


def reset_state() -> None:
    """Reload a fresh copy of the CRM (from DB or files; undoes refunds)."""
    global _CRM, REFERENCE_DATE
    _CRM = store.load_crm()
    REFERENCE_DATE = _ref_date()
    _CUSTOMERS.clear()
    _ORDERS.clear()
    for c in _CRM["customers"]:
        _CUSTOMERS[c["id"]] = c
        for o in c["orders"]:
            _ORDERS[o["order_id"]] = {"order": o, "customer_id": c["id"]}


reset_state()


def _days_since(date_str: str | None) -> int | None:
    if not date_str:
        return None
    y, m, d = (int(p) for p in date_str.split("-"))
    return (REFERENCE_DATE - date(y, m, d)).days


def get_customer(customer_id: str | None = None, email: str | None = None) -> dict[str, Any]:
    """Look up a customer by id or email. Returns profile + order summaries."""
    cust = None
    print(customer_id, email)
    if customer_id:
        cust = _CUSTOMERS.get(customer_id)
    elif email:
        cust = next((c for c in _CUSTOMERS.values() if c["email"] == email), None)

    if not cust:
        result = {"found": False, "query": customer_id or email}
        log_event("tool", "get_customer", {"input": result["query"], "found": False})
        return result

    result = {
        "found": True,
        "id": cust["id"],
        "name": cust["name"],
        "email": cust["email"],
        "tier": cust["tier"],
        "fraud_flag": cust["fraud_flag"],
        "refunds_last_year": cust["refunds_last_year"],
        "orders": [
            {"order_id": o["order_id"], "item": o["item"], "status": o["status"]}
            for o in cust["orders"]
        ],
    }
    log_event("tool", "get_customer", {"id": cust["id"], "name": cust["name"]})
    return result


def get_order(order_id: str) -> dict[str, Any]:
    """Fetch full order detail by order id."""
    entry = _ORDERS.get(order_id)
    if not entry:
        log_event("tool", "get_order", {"order_id": order_id, "found": False})
        return {"found": False, "order_id": order_id}

    order = entry["order"]
    result = {"found": True, "customer_id": entry["customer_id"], **order}
    print("Here order", result)
    log_event("tool", "get_order", {"order_id": order_id, "status": order["status"]})
    return result


def _risk_score(cust: dict[str, Any], order: dict[str, Any]) -> tuple[int, str]:
    """A 0-100 advisory risk signal from refund history, fraud flag, tier, and
    order value. DISPLAY ONLY — it never changes the verdict; the rules remain
    the source of truth. Surfaced alongside the verdict for the admin/operator."""
    score = min(cust["refunds_last_year"], 4) * 18        # refund history (0-72)
    if cust["fraud_flag"]:
        score += 40                                        # fraud flag
    score += {"standard": 8, "gold": 4, "vip": 0}.get(cust["tier"], 8)  # trust by tier
    if order["amount"] > HIGH_VALUE_THRESHOLD:
        score += 15                                        # high order value
    score = min(score, 100)
    band = "high" if score >= 60 else "medium" if score >= 30 else "low"
    return score, band


def check_policy(order_id: str, reason: str = "") -> dict[str, Any]:
    """Deterministic policy engine. Evaluates every deny rule (R1-R11).

    Returns approved=True only if NO rule triggers. The agent must cite the
    returned `rule` when denying. This function is the source of truth. The
    `risk`/`risk_band` fields are advisory only and never affect the verdict.
    """
    entry = _ORDERS.get(order_id)
    if not entry:
        result = {"order_id": order_id, "approved": False, "amount": None,
                  "age_days": None, "violations": [{"rule": "N/A", "explanation": "Order not found."}],
                  "risk": None, "risk_band": "n/a", "rule": "N/A",
                  "explanation": "Order not found."}
        log_event("policy", "check_policy",
                  {"order_id": order_id, "approved": False, "rules": ["N/A"],
                   "risk": None, "risk_band": "n/a"})
        return result

    order = entry["order"]
    cust = _CUSTOMERS[entry["customer_id"]]
    reason_l = reason.lower()
    violations: list[dict[str, str]] = []

    # R7 — fraud hold (checked first; hard stop)
    if cust["fraud_flag"]:
        violations.append({"rule": "R7", "explanation": "Customer has a fraud hold; escalate to fraud team."})

    # R6 — refund frequency cap
    if cust["refunds_last_year"] >= REFUND_CAP:
        violations.append({"rule": "R6",
                           "explanation": f"Customer already had {cust['refunds_last_year']} refunds in the last 12 months (cap {REFUND_CAP}); escalate to a human agent."})

    # R10 — high-value manual review
    if order["amount"] > HIGH_VALUE_THRESHOLD:
        violations.append({"rule": "R10",
                           "explanation": f"Order total ${order['amount']:.2f} exceeds the ${HIGH_VALUE_THRESHOLD:.0f} auto-refund limit; escalate to a manager for manual review."})

    # R5 — order status
    status = order["status"]
    if status not in ("delivered", "shipped"):
        violations.append({"rule": "R5",
                           "explanation": f"Order status is '{status}', not eligible for refund."})

    # R2 — final sale
    if order["final_sale"]:
        violations.append({"rule": "R2", "explanation": "Item is final sale and never refundable."})

    # R3 — non-refundable category
    if order["category"] in NON_REFUNDABLE_CATEGORIES:
        violations.append({"rule": "R3",
                           "explanation": f"Category '{order['category']}' is non-refundable."})

    is_damaged_claim = reason_l in ("damaged", "defective") and order["condition"] in ("damaged", "defective")

    # R11 — used / worn apparel (unless damaged)
    if (order["category"] == "apparel" and order["condition"] in WORN_CONDITIONS
            and not is_damaged_claim):
        violations.append({"rule": "R11",
                           "explanation": f"Apparel returned in '{order['condition']}' condition is non-refundable."})

    # R1 / R4 / R9 — window. Loyalty tiers (R9) get 45 days; damaged claim (R4) gets 60.
    age = _days_since(order["delivery_date"]) if order["delivery_date"] else _days_since(order["order_date"])
    base_window = LOYALTY_WINDOW_DAYS if cust["tier"] in LOYALTY_TIERS else REFUND_WINDOW_DAYS
    window = DAMAGED_WINDOW_DAYS if is_damaged_claim else base_window
    if age is not None and age > window:
        rule = "R4" if is_damaged_claim else "R1"
        violations.append({"rule": rule,
                           "explanation": f"Order is {age} days old, past the {window}-day window."})

    approved = len(violations) == 0
    risk, risk_band = _risk_score(cust, order)
    result = {
        "order_id": order_id,
        "approved": approved,
        "amount": order["amount"],
        "age_days": age,
        "violations": violations,
        "risk": risk,
        "risk_band": risk_band,
        # convenience for the agent: the first/primary rule to cite on denial
        "rule": violations[0]["rule"] if violations else None,
        "explanation": "All rules pass; refund approved." if approved
        else "; ".join(f"{v['rule']}: {v['explanation']}" for v in violations),
    }
    log_event("policy", "check_policy",
              {"order_id": order_id, "approved": approved,
               "rules": [v["rule"] for v in violations],
               "risk": risk, "risk_band": risk_band})
    return result


def issue_refund(order_id: str, amount: float, reason: str = "") -> dict[str, Any]:
    """Mark an order refunded. Re-validates policy as a safety net."""
    verdict = check_policy(order_id, reason)
    if not verdict["approved"]:
        log_event("guard", "issue_refund_blocked",
                  {"order_id": order_id, "rule": verdict["rule"]})
        return {"success": False, "order_id": order_id,
                "reason": f"Refund blocked by policy {verdict['rule']}: {verdict['explanation']}"}

    entry = _ORDERS[order_id]
    entry["order"]["status"] = "refunded"
    _CUSTOMERS[entry["customer_id"]]["refunds_last_year"] += 1
    confirmation = f"RF-{order_id}"
    log_event("action", "issue_refund",
              {"order_id": order_id, "amount": amount, "confirmation": confirmation})
    return {"success": True, "order_id": order_id, "amount": amount,
            "confirmation": confirmation, "status": "refunded"}


def deny_refund(order_id: str, rule: str, explanation: str) -> dict[str, Any]:
    """Record a denial with the cited policy rule."""
    log_event("action", "deny_refund",
              {"order_id": order_id, "rule": rule, "explanation": explanation})
    return {"success": True, "order_id": order_id, "decision": "denied",
            "rule": rule, "explanation": explanation}


# ---- Tool registry: JSON schemas (Anthropic tool-use format) + dispatch ----

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_customer",
        "description": "Look up a customer by their customer_id (e.g. C001) or email. Returns profile, fraud flag, refund history, and a summary of their orders.",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "Customer id, e.g. C001"},
                "email": {"type": "string", "description": "Customer email"},
            },
        },
    },
    {
        "name": "get_order",
        "description": "Fetch full detail for one order by order_id (e.g. O1001): item, category, amount, dates, status, final_sale, condition.",
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "check_policy",
        "description": "Evaluate the refund policy for an order. Pass the order_id and the customer's stated reason. Returns approved (bool), the list of violated rules, and the primary rule to cite. THIS IS THE SOURCE OF TRUTH — you must obey its verdict.",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "reason": {"type": "string", "description": "Customer's stated reason, e.g. 'damaged', 'changed mind'"},
            },
            "required": ["order_id"],
        },
    },
    {
        "name": "issue_refund",
        "description": "Issue a refund for an order. Only call after check_policy returns approved=True. Pass the same `reason` you gave check_policy so the safety re-check applies the damaged-goods exception. Re-validates policy as a safety net.",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "amount": {"type": "number"},
                "reason": {"type": "string", "description": "Same reason passed to check_policy"},
            },
            "required": ["order_id", "amount"],
        },
    },
    {
        "name": "deny_refund",
        "description": "Deny a refund. Call after check_policy returns approved=False. Must include the cited rule (e.g. R1) and a clear explanation.",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "rule": {"type": "string"},
                "explanation": {"type": "string"},
            },
            "required": ["order_id", "rule", "explanation"],
        },
    },
]

DISPATCH = {
    "get_customer": get_customer,
    "get_order": get_order,
    "check_policy": check_policy,
    "issue_refund": issue_refund,
    "deny_refund": deny_refund,
}


def run_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = DISPATCH.get(name)
    if not fn:
        return {"error": f"unknown tool {name}"}
    try:
        return fn(**args)
    except Exception as e:  # surface tool failures to the agent for retry
        log_event("error", name, {"args": args, "error": str(e)})
        return {"error": str(e)}
