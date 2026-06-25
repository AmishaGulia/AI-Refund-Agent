"""Data-access layer. The runtime source of truth is a SQL database.

  * Default: a local **SQLite file** (backend/refund.db), auto-created and seeded
    from the bundled data/crm.json + data/policy.md on first run. Zero setup.
  * Flag: set DATABASE_URL to route to a real database (Postgres, MySQL, …) —
    SQLAlchemy handles the dialect. An empty target is auto-seeded too.
  * Last-ditch: if SQLAlchemy is unavailable or the engine can't be built, read
    the bundled files directly so the app still runs.

crm.json / policy.md are the **seed** for the database, not a per-request source.
load_crm() / load_policy() return identical shapes regardless of backend.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_SQLITE = Path(__file__).resolve().parent.parent / "refund.db"
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

_engine = None
_ref_cache: str | None = None  # cached dataset reference date (DB/file lookup)


def _build_schema():
    from sqlalchemy import (Boolean, Column, Float, Integer, MetaData, String,
                            Table, Text)

    md = MetaData()
    customers = Table("customers", md,
        Column("id", String, primary_key=True),
        Column("name", String), Column("email", String), Column("tier", String),
        Column("fraud_flag", Boolean), Column("refunds_last_year", Integer))
    orders = Table("orders", md,
        Column("order_id", String, primary_key=True),
        Column("customer_id", String), Column("item", String), Column("category", String),
        Column("amount", Float), Column("order_date", String), Column("delivery_date", String),
        Column("status", String), Column("final_sale", Boolean), Column("condition", String))
    policy = Table("policy", md,
        Column("id", Integer, primary_key=True, autoincrement=True), Column("content", Text))
    meta_kv = Table("meta", md,
        Column("key", String, primary_key=True), Column("value", String))
    return md, (customers, orders, policy, meta_kv)


def seed(force: bool = False) -> None:
    """Create the schema and load it from the bundled files. Idempotent:
    skips inserts if data already present unless force=True."""
    from sqlalchemy import delete, func, select

    global _ref_cache
    _ref_cache = None  # dataset may change; invalidate cached reference date
    md, (customers, orders, policy, meta_kv) = _tables_md
    md.create_all(_engine)

    with _engine.begin() as conn:
        count = conn.execute(select(func.count()).select_from(customers)).scalar()
        if count and not force:
            return
        if force:
            for t in (orders, customers, policy, meta_kv):
                conn.execute(delete(t))

        crm = json.loads((DATA_DIR / "crm.json").read_text())
        policy_md = (DATA_DIR / "policy.md").read_text()
        conn.execute(meta_kv.insert(), [{"key": "reference_date", "value": crm["_reference_date"]}])
        conn.execute(policy.insert(), [{"content": policy_md}])
        for c in crm["customers"]:
            conn.execute(customers.insert(), [{
                "id": c["id"], "name": c["name"], "email": c["email"], "tier": c["tier"],
                "fraud_flag": c["fraud_flag"], "refunds_last_year": c["refunds_last_year"],
            }])
            for o in c["orders"]:
                conn.execute(orders.insert(), [{"customer_id": c["id"], **o}])


# ---- engine bootstrap: pick URL, build, auto-seed; fall back to files on error ----

try:
    from sqlalchemy import create_engine

    _url = DATABASE_URL or f"sqlite:///{DEFAULT_SQLITE}"
    _engine = create_engine(_url)
    _tables_md = _build_schema()
    seed(force=False)
except Exception as e:  # SQLAlchemy missing / unreachable DB -> file fallback
    print(f"[store] database unavailable ({e}); reading bundled files directly.")
    _engine = None


def source() -> str:
    if _engine is None:
        return "file"
    return "database" if DATABASE_URL else "sqlite"


# --------------------------------- queries ---------------------------------

def load_crm() -> dict[str, Any]:
    if _engine is None:
        return json.loads((DATA_DIR / "crm.json").read_text())

    from sqlalchemy import text
    with _engine.connect() as conn:
        ref = conn.execute(text("SELECT value FROM meta WHERE key = 'reference_date'")).scalar()
        custs = conn.execute(text(
            "SELECT id, name, email, tier, fraud_flag, refunds_last_year FROM customers"
        )).mappings().all()
        orows = conn.execute(text(
            "SELECT order_id, customer_id, item, category, amount, order_date, "
            "delivery_date, status, final_sale, condition FROM orders"
        )).mappings().all()

    by_customer: dict[str, list[dict[str, Any]]] = {}
    for o in orows:
        by_customer.setdefault(o["customer_id"], []).append({
            "order_id": o["order_id"], "item": o["item"], "category": o["category"],
            "amount": float(o["amount"]), "order_date": o["order_date"],
            "delivery_date": o["delivery_date"], "status": o["status"],
            "final_sale": bool(o["final_sale"]), "condition": o["condition"],
        })
    customers = [{
        "id": c["id"], "name": c["name"], "email": c["email"], "tier": c["tier"],
        "fraud_flag": bool(c["fraud_flag"]), "refunds_last_year": int(c["refunds_last_year"]),
        "orders": by_customer.get(c["id"], []),
    } for c in custs]
    return {"_reference_date": ref, "customers": customers}


def load_policy() -> str:
    if _engine is None:
        return (DATA_DIR / "policy.md").read_text()
    from sqlalchemy import text
    with _engine.connect() as conn:
        return conn.execute(text("SELECT content FROM policy ORDER BY id LIMIT 1")).scalar()


def reference_date() -> str:
    """The 'as-of' date all policy day-counts are measured from. Single source
    of truth for the whole app. Resolution order:

      1. REFERENCE_DATE env var: "today" -> the real current date (use this for
         live/production data); an ISO date (YYYY-MM-DD) -> that date.
      2. The dataset's stored reference date (meta.reference_date / crm.json),
         so the bundled demo data stays internally consistent.
    """
    ov = os.environ.get("REFERENCE_DATE", "").strip()
    if ov.lower() == "today":
        return datetime.date.today().isoformat()
    if ov:
        return ov

    # Dataset date: resolved once then cached — it never changes at runtime, and
    # this is called on every agent step via the system prompt.
    global _ref_cache
    if _ref_cache is not None:
        return _ref_cache
    if _engine is not None:
        from sqlalchemy import text
        with _engine.connect() as conn:
            val = conn.execute(
                text("SELECT value FROM meta WHERE key = 'reference_date'")
            ).scalar()
            if val:
                _ref_cache = val
                return _ref_cache
    _ref_cache = json.loads((DATA_DIR / "crm.json").read_text())["_reference_date"]
    return _ref_cache
