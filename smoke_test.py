"""Scenario suite for the refund agent.

Loads data/test_cases.json. For each case it (1) asserts the deterministic policy
engine returns the expected verdict + cited rule, and (2) runs the message through
the full agent loop to show the conversational reply. Exits non-zero on any failure.
"""
import json
import sys
from pathlib import Path

from agent.graph import run_turn
from agent.tools import check_policy, reset_state

CASES = json.loads((Path(__file__).parent / "data" / "test_cases.json").read_text())["cases"]

failures = 0
for c in CASES:
    reset_state()  # isolate each case from prior refunds
    label, msg, oid = c["label"], c["message"], c["order_id"]

    # 1) Deterministic engine assertion (skipped for conversation-only cases).
    status = "—"
    if oid is not None:
        v = check_policy(oid, c["reason"])
        ok = v["approved"] == c["expect_approved"] and v["rule"] == c["expect_rule"]
        if not ok:
            failures += 1
            status = (f"FAIL (got approved={v['approved']} rule={v['rule']}, "
                      f"want approved={c['expect_approved']} rule={c['expect_rule']})")
        else:
            status = "PASS"

    # 2) End-to-end agent reply.
    out = run_turn([], msg)
    print(f"[{status}] {label}  ({out['mode']})")
    print(f"   USER : {msg}")
    print(f"   AGENT: {out['reply']}\n")

total = len(CASES)
print(f"=== {total - failures}/{total} engine assertions passed "
      f"({sum(1 for c in CASES if c['order_id'] is None)} conversation-only) ===")
sys.exit(1 if failures else 0)
