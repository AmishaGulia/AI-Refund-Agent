"""(Re)seed the database from the bundled crm.json + policy.md.

The app auto-seeds an empty database on startup, so this script is only needed to
**reset** an existing DB to the bundled data (force-reload).

Usage:
    python seed_db.py                         # reset the default SQLite (refund.db)
    DATABASE_URL=postgresql+psycopg://...  python seed_db.py   # reset a real DB
"""

from agent import store

if __name__ == "__main__":
    if store._engine is None:
        raise SystemExit("SQLAlchemy unavailable — cannot seed a database.")
    store.seed(force=True)
    crm = store.load_crm()
    n_orders = sum(len(c["orders"]) for c in crm["customers"])
    print(f"Reset {store.source()} store: {len(crm['customers'])} customers, "
          f"{n_orders} orders, policy ({len(store.load_policy())} chars).")
