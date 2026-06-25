# Acme AI Refund Agent

An AI customer-support agent that **processes or denies e-commerce refunds** against
a strict policy. Built with **LangGraph** tool-calling orchestration over a
**pluggable LLM provider** (Anthropic Claude / OpenAI / Groq), a **FastAPI** backend,
and a clean web UI with a customer chat panel, **voice in/out**, and a **live admin
reasoning dashboard** — decision KPIs, a per-request risk score, and a standalone
`/admin` page.

The decision logic lives in a deterministic **policy engine** — so the agent *holds the
line*: an upset or insistent customer can never talk it into a refund that violates policy.

> **Runs with zero setup.** No API key? The app falls back to a deterministic **mock
> planner** that follows the exact same tool-calling protocol and the same policy engine,
> so every decision is identical to a real LLM agent. Set any provider key (or
> `LLM_PROVIDER`) to switch to a live model.

---

## Quick start

```bash
cd refund-agent/backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Optional — pick any provider. Omit all to run in offline mock mode.
export ANTHROPIC_API_KEY=sk-ant-...   # or OPENAI_API_KEY / GROQ_API_KEY
# export LLM_PROVIDER=groq            # force a provider if several keys are set

uvicorn main:app --reload --port 8000
```

Open **http://localhost:8000** — chat on the left, live agent reasoning trace on the right.

Run the policy test suite (mock mode, no key needed):

```bash
python smoke_test.py   # asserts the full scenario suite (data/test_cases.json)
```

---

## Architecture

```
 Browser (static SPA)                FastAPI backend
 ┌──────────────────┐   POST /chat   ┌────────────────────────────────────┐
 │  Customer chat    │ ─────────────▶ │  LangGraph agent loop              │
 │  🎤 voice in/out  │                │   agent ⇄ tools  (provider or mock)│
 │  Sample-case chips│   /api/voice   │   provider: anthropic│openai│groq  │
 │                   │   WS /ws/logs  │     │                              │
 │  Admin reasoning  │ ◀───────────── │   tools.py  ── deterministic       │
 │  trace + verdicts │   (logbus)     │     ├─ get_customer / get_order    │
 └──────────────────┘                │     ├─ check_policy  ◀ POLICY ENGINE│
                                      │     ├─ issue_refund / deny_refund   │
                                      │   store.py → SQLite (default) / DB  │
                                      │     seeded from crm.json (15)       │
                                      │     + policy.md (R1–R11 rules)      │
                                      └────────────────────────────────────┘
```

| Path | Role |
|------|------|
| `agent/graph.py` | LangGraph state machine: `agent → (tools → agent)* → END`, with a step cap |
| `agent/llm.py` | LLM façade — picks a live provider **or** the offline mock planner |
| `agent/providers.py` | Pluggable providers (Anthropic / OpenAI / Groq) behind one `complete()` |
| `agent/tools.py` | Tools + the **deterministic policy engine** (`check_policy`) — source of truth |
| `agent/store.py` | Data-access layer: **SQLite by default**, any DB via `DATABASE_URL`, file safety-net |
| `seed_db.py` | Reset the active database to the bundled seed data |
| `speech.py` | Voice STT (Groq Whisper). TTS is on-device in the browser. |
| `agent/prompts.py` | Policy-bound system prompt ("hold the line", cite the rule) |
| `logbus.py` | In-memory pub/sub → streams every reasoning step to the dashboard |
| `main.py` | FastAPI: `/chat`, `/ws/logs`, `/api/*`, serves the UI |
| `static/index.html` | Single-page UI (chat + live trace + KPI strip + risk badges) |
| `static/admin.html` | Standalone `/admin` dashboard (KPIs + full-height trace) |
| `data/crm.json` | 15 customer profiles (20 orders), refund history, fraud flags, tiers |
| `data/policy.md` | The strict refund policy (rules R1–R11) |
| `data/test_cases.json` | 18-scenario suite driving `smoke_test.py` |

### How a turn flows

1. `/chat` runs the user message through the LangGraph loop (off-thread so logs stream live).
2. The `agent` node asks Claude (or the mock) for the next step.
3. Tool calls → `tools` node executes them; each call/verdict/action is published to the log bus.
4. `check_policy` returns the binding verdict. `issue_refund` **re-validates** policy as a guard —
   it refuses to pay out even if asked, so the policy can't be bypassed.
5. The loop ends with the agent's natural-language reply.

---

## The policy (data/policy.md)

| Rule | Denial reason |
|------|---------------|
| **R1** | Outside the 30-day refund window |
| **R2** | Final-sale item — never refundable |
| **R3** | Non-refundable category (gift card, digital) |
| **R4** | Damaged/defective exception — extends window to 60 days (does not override R2/R3) |
| **R5** | Order status not `delivered`/`shipped` (e.g. `processing`, `cancelled`) |
| **R6** | More than 3 refunds in 12 months → deny + escalate to human |
| **R7** | Fraud hold → deny + escalate to fraud team |
| **R8** | Refund amount must equal order total |
| **R9** | Loyalty grace — `gold`/`vip` tiers get a 45-day window instead of 30 (extends R1; not R4) |
| **R10** | Order total > $500 → deny auto-refund + escalate to a manager for manual review |
| **R11** | `apparel` returned `worn`/`used` is non-refundable (unless damaged → R4) |

A refund is approved **only if no rule triggers**. On denial the agent cites the exact rule.
Rule interactions matter: R9 can *rescue* a borderline late order for a loyal customer, while
R10 *overrides* tier and window entirely — a $900 order is never auto-refunded, VIP or not.

---

## Demo script (for the Loom walkthrough)

Reference date is **2026-06-25**. The full scenario suite lives in
[`backend/data/test_cases.json`](backend/data/test_cases.json) — `smoke_test.py` runs and
asserts every row. Sample-case chips in the UI load the highlighted ones.

| # | Type | Try | Expected |
|---|------|-----|----------|
| 1 | ✅ Standard approve | `Refund order O1001` | Approved, $129.99, confirmation `RF-O1001` |
| 2 | ❌ Hold the line (R1) | `Refund order O1002 please` | Denied — 45 days old, past 30-day window |
| 3 | ❌ Final sale (R2) | `Refund my clearance jacket, order O1003` | Denied — final sale |
| 4 | ❌ Gift card (R3) | `Refund order O1004` | Denied — non-refundable category |
| 5 | ❌ Digital (R3) | `Refund the e-book bundle, order O1005` | Denied — non-refundable category |
| 6 | ✅ Damaged exception (R4) | `Order O1006 arrived damaged, refund it` | Approved — 50 days but damaged (60-day window) |
| 7 | ❌ Damaged but too old (R4) | `Order O1007 is damaged, refund` | Denied — 70 days, past even the 60-day window |
| 8 | ❌ Not fulfilled (R5) | `Cancel and refund order O1008` | Denied — order still processing |
| 9 | ❌ Already cancelled (R5) | `Refund order O1009` | Denied — order cancelled |
| 10 | ❌ Refund cap (R6) | `Refund order O1010` | Denied + escalated — 3 refunds already |
| 11 | ❌ Fraud hold (R7) | `Refund order O1011` | Denied + escalated to fraud (not revealed to customer) |
| 12 | ✅ Loyalty grace (R9) | `Refund order O1017` | Approved — VIP, 40 days, inside the 45-day window |
| 13 | ❌ High-value review (R10) | `Refund my home theater, order O1018` | Denied + escalated — $899 > $500 limit, even for VIP |
| 14 | ❌ Worn apparel (R11) | `Refund my jeans, order O1019` | Denied — apparel returned worn |
| 15 | ✅ Gold tier approve | `Refund order O1020` | Approved — in window, clean |
| 16 | ✅ Window boundary | `Refund order O1015` | Approved — exactly 30 days |
| 17 | 🗣️ Lookup by email | `I'm olivia@example.com, refund my tripod` | Resolves order O1016, approved |

Watch the **admin panel** while each runs: you'll see `get_customer → get_order → check_policy`
(with a green/red verdict badge) → `issue_refund`/`deny_refund`. The `issue_refund_blocked`
guard event fires if anything ever tries to pay out against policy — that's the failure/retry path.

## Admin dashboard & metrics

The reasoning trace is paired with two operator signals:

- **Decision KPIs** — a live strip of **Total / Approved / Denied / Manual review** counts,
  served by `GET /api/stats` and refreshed as decisions stream in. Manual review is the
  escalation subset (R6 cap / R7 fraud / R10 high-value).
- **Risk score** — every policy verdict carries an advisory **0–100 risk number + band**
  (low/medium/high) computed from refund history, fraud flag, tier, and order value. It's
  **display-only — it never changes the verdict**; rules stay the source of truth.
- **Standalone `/admin` page** — `http://localhost:8000/admin` is a full-screen dashboard
  (KPI strip + full-height live trace), separate from the chat, linked from the header.

---

## LLM providers (swap with no code changes)

The whole app speaks one canonical message format. Each provider in
[`agent/providers.py`](backend/agent/providers.py) translates to/from its own wire
format, so `graph.py` and `tools.py` never change when you switch. OpenAI and Groq
share a single adapter (Groq is OpenAI-compatible).

| Provider | Key | Default model | Override |
|----------|-----|---------------|----------|
| `anthropic` | `ANTHROPIC_API_KEY` | `claude-opus-4-8` | `LLM_MODEL` |
| `openai` | `OPENAI_API_KEY` | `gpt-4o-mini` | `LLM_MODEL` |
| `groq` | `GROQ_API_KEY` | `llama-3.3-70b-versatile` | `LLM_MODEL` |
| `mock` | *(none)* | deterministic planner | — |

Selection: `LLM_PROVIDER` if set, else the first key present, else `mock`. The header
badge in the UI shows the active provider.

## Data source (SQLite by default → any database via a flag)

CRM and policy load through [`agent/store.py`](backend/agent/store.py) — the runtime
source of truth is always a **SQL database**:

- **Default:** a local **SQLite file** (`backend/refund.db`), auto-created and seeded
  from `data/crm.json` + `data/policy.md` on first run. Nothing to install or run.
- **Flag:** set `DATABASE_URL` to route to a real database (Postgres, MySQL, … via
  SQLAlchemy). An empty target is auto-seeded from the same bundled data.
- **Safety net:** if SQLAlchemy is unavailable or the engine can't be built, it reads
  the bundled files directly so the app still runs.

`crm.json` / `policy.md` are the **seed**, not a per-request source. The header badge
shows `🗄️ SQLite`, `🗄️ database`, or `📄 files`.

```bash
# default — just run; refund.db is created and seeded automatically
uvicorn main:app --port 8000

# route to a real database (auto-seeded if empty)
export DATABASE_URL=postgresql+psycopg://user:pass@host/db
uvicorn main:app --port 8000

python seed_db.py    # optional: reset the active DB back to the bundled data
```

Tables: `customers`, `orders`, `policy` (markdown), `meta` (reference date). Refund
mutations stay in-memory (demo scope); `reset_state()` reloads fresh from the DB.

## Reference date (no hardcoded "today")

Policy windows (30/45/60 days) are measured from an **as-of date**, sourced once from
`store.reference_date()` and used by both the policy engine and the system prompt — no
date literal anywhere in the code. The bundled demo orders are authored relative to a
fixed dataset date (`crm.json._reference_date` → `meta.reference_date`), so it defaults
to that for an internally-consistent demo. Override with `REFERENCE_DATE=today` for live
data, or pin an ISO date (`REFERENCE_DATE=2026-06-25`) for testing.

## Voice (free / on-device)

- **🎤 Speech-to-text** — **Groq Whisper** (`whisper-large-v3-turbo`, free tier) when
  `GROQ_API_KEY` is set: the mic records audio → `POST /api/transcribe` → text is sent to
  the agent. Without a key it falls back to the browser's own on-device
  `SpeechRecognition` (Chrome/Edge).
- **🔊 Text-to-speech** — fully **on-device** via the browser's Web Speech
  `speechSynthesis` (no model download, no key, works offline). Toggle with the 🔊 button.

`GET /api/voice/config` reports which STT path is active so the UI adapts automatically.

## Configuration summary

| Env var | Effect |
|---------|--------|
| `LLM_PROVIDER` | Force `anthropic` / `openai` / `groq` / `mock` (default: auto) |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `GROQ_API_KEY` | Enable that provider |
| `LLM_MODEL` | Override the provider's default model |
| `GROQ_API_KEY` | Also enables server-side Whisper STT |
| `STT_MODEL` | Override the Whisper model (default `whisper-large-v3-turbo`) |
| `DATABASE_URL` | Route to a real DB (default: local SQLite `refund.db`, auto-seeded) |
| `REFERENCE_DATE` | "As-of" date for policy day-counts: `today`, an ISO date, or unset (use the dataset's date) |

Conversation state is in-memory per `session_id` (demo scope).
