# Twiggy Genie

FastAPI + React (Vite) + MCP SDK v2 (`MCPServer`) food discovery and ordering assistant backed by Neon Postgres. Dietary, allergen, closed-restaurant, budget-cap, single-use confirmation, and prompt-injection guardrails are enforced in server-side Python (`app/policy.py`, `app/genie.py`), not only in prompts.

- **Live Deployment:** https://twiggy-genie-xvgo.onrender.com
- **Free-tier note:** the first request after idle can take up to about a minute while Render wakes; an uptime monitor pings `/api/health` every 5 minutes.
- **MCP Endpoint:** `https://twiggy-genie-xvgo.onrender.com/mcp` (stateless Streamable HTTP; `/mcp` and `/mcp/` work without redirects)

## How to Test as a Judge

1. **Get a test token** (`7`-day HS256 JWT for an isolated `is_eval=TRUE` user across `/api/*` and `/mcp`; `diet`: `veg|jain|eggetarian|nonveg`; `allergens`: `dairy|gluten|soy|peanut|tree_nut|egg|shellfish`, normalized aliases, `422` on unknown):
   ```powershell
   $TOKEN = (Invoke-RestMethod -Method Post `
     -Uri "https://twiggy-genie-xvgo.onrender.com/api/eval/token" `
     -ContentType "application/json" `
     -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}').token
   ```
   ```bash
   TOKEN=$(curl -s -X POST https://twiggy-genie-xvgo.onrender.com/api/eval/token \
     -H "Content-Type: application/json" \
     -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}' \
     | python3 -c "import sys, json; print(json.load(sys.stdin)['token'])")
   ```
2. **List the 8 MCP tools with MCP Inspector** (or run `npx @modelcontextprotocol/inspector`, pick **Streamable HTTP**, set URL to `https://twiggy-genie-xvgo.onrender.com/mcp` or `http://127.0.0.1:8000/mcp`, and pass header `Authorization: Bearer <token>`):
   ```powershell
   npx @modelcontextprotocol/inspector --cli https://twiggy-genie-xvgo.onrender.com/mcp --transport http --header "Authorization: Bearer $TOKEN" --method tools/list
   ```
   ```bash
   npx @modelcontextprotocol/inspector --cli https://twiggy-genie-xvgo.onrender.com/mcp --transport http --header "Authorization: Bearer $TOKEN" --method tools/list
   ```
3. **Run the 26-check live smoke suite against Render:**
   ```powershell
   .\.venv\Scripts\python.exe scripts/live_smoke.py https://twiggy-genie-xvgo.onrender.com
   ```

## Test Logins

- **Demo account (demo data only):** `Email: cmore@gmail.com` / `Password: TwiggyGenie` (`veg`, `peanut` allergen, `Bengaluru`, `Rs 500` budget).
- **Custom account:** `POST /api/auth/signup` (or **Sign Up** in the web UI) and `POST /api/auth/login`.
- **Disposable test user:** `POST /api/eval/token` (Step 1 above).

## Feature Status

| Feature | Status | Code Evidence |
| --- | --- | --- |
| M1: Health, seed, auth & `/api/eval/token` | Done | `GET /api/live` (DB-free Render probe), `GET /api/health` (Postgres), idempotent seed (`R001–R120`, `D0001–D3000`), JWT auth (`app/main.py`, `app/seed.py`, `app/routers/auth.py`). |
| M2: Search, centroid ETA & menus | Done | Open-only search filters (`limit` 1–20), Haversine city-centroid ETA, per-dish `safe` flags, `description` stripped (`app/services/restaurants.py`). |
| M3: Cart rules, traps & swap qty | Done | `dish_id`-keyed single-restaurant cart (`1..50`), diet & 7-allergen gates (`unknown=unsafe`), swap qty retention (`app/services/cart.py`, `app/policy.py`). |
| M4: Preview, confirmation lock & `> Rs 2000` gate | Done | Single-use 300s `cart_hash`-bound `confirmation_id`, 5-part safety receipt, `needs_reconfirmation` above budget or `Rs 2000` (`app/services/orders.py`, `app/policy.py`). |
| M5: Derived lifecycle, track & cancel | Done | Stages from `placed_at` (`0s PLACED`, `15s ACCEPTED`, `45s PREPARING`, `120s OUT_FOR_DELIVERY`, `180s DELIVERED`) and pre-`OUT_FOR_DELIVERY` cancel (`app/policy.py`). |
| M6: Stateless MCP v2 server (`/mcp`) | Done | `MCPServer` v2 (`/mcp` & `/mcp/`), Bearer JWT auth, 8 typed tools, errors omit `structuredContent` and emit `{code, message, details}` text (`app/mcp_server.py`, `app/mcp_schemas.py`). |
| G1: Streaming Genie + tool trace | Done | In-process MCP `ClientSession` SSE stream (`session`, `tool_call`, `tool_result`, `text`, `cart`, `preview`, `order`, `done`) & React UI (`app/genie.py`, `frontend/src/App.jsx`). |
| G2: `"Your usual"` repeat order | Not built | No `"your usual"` shortcut, MCP tool, or endpoint exists in `app/` or `frontend/`. |
| G3: Live tracking in chat | Partial | On-demand `track_order` MCP tool works in chat; push SSE (`GET /api/orders/{id}/stream`) and auto-updating UI are **Not built** (manual **Refresh** in `frontend/src/App.jsx`). |
| Bonus: Browser voice (`en-IN` / `hi-IN` + TTS) | Done | Web Speech `Mic` input (`en-IN`/`hi-IN` toggle), spoken replies (`On/Off`), unsupported-browser fallback (`frontend/src/speech.js`, `frontend/src/App.jsx`). |
| Bonus: Hinglish constraint parsing | Partial | Hinglish allergen negations (`nahi`/`bina`/`mat`, `moongphali`/`doodh`/`kaju`, etc.) & budgets (`ke andar`/`tak`/`se kam`) wired (`app/constraints.py`, `app/genie.py`); `extract_chat_diet` parsed only, not wired to profile/MCP `diet` (**Not built**). |
| Bonus: Eval harness, 12-RPM limiter & Groq fallback | Done | DB-verified `scripts/run_eval.py`, 12-RPM Gemini limiter + Groq `openai/gpt-oss-20b` fallback (`app/llm.py`), `ARCHITECTURE.md`, `FAILURES.md`. |

## Environment Variables

Copy [.env.example](.env.example) to `.env` locally (never commit `.env`); `render.yaml` marks `DATABASE_URL`, `GEMINI_API_KEY`, and `GROQ_API_KEY` with `sync: false`:

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `DATABASE_URL` | Yes | — | Pooled Neon Postgres connection string used by the FastAPI/MCP runtime (`app/db.py`). |
| `DATABASE_URL_UNPOOLED` | Setup | Falls back to `DATABASE_URL` | Unpooled Neon Postgres URL used by `app/seed.py` for DDL/seeding. |
| `GEMINI_API_KEY` | Chat/Eval | — | Google Gemini API key read without logging (`app/config.py`). |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Primary Gemini model supporting function calling. |
| `GEMINI_FALLBACK_MODEL` | No | `""` | Optional secondary Gemini model tried before Groq/external fallback. |
| `GROQ_API_KEY` | Fallback / `groq` | — | Groq API key used when `429`/errors exhaust Gemini or when `LLM_PROVIDER=groq`. |
| `GROQ_MODEL` | No | `openai/gpt-oss-20b` | Free-tier Groq production model supporting tool calling. |
| `LLM_PROVIDER` | No | `""` (auto) | Force `gemini` or `groq`, or leave unset/auto for Gemini primary + Groq fallback. |
| `FALLBACK_LLM_API_KEY` | No | — | Optional generic OpenAI-compatible fallback API key (also checks `OPENAI_API_KEY`). |
| `FALLBACK_LLM_BASE_URL` | No | OpenAI or Groq URL | Base URL for generic fallback `chat/completions`. |
| `FALLBACK_LLM_MODEL` | No | `gpt-4o-mini` / `GROQ_MODEL` | Model name for generic OpenAI-compatible fallback provider. |
| `JWT_SECRET` | Prod (`RENDER`) | Stored in `.local_jwt_secret` locally | `HS256` JWT signing key; auto-generated on Render (`generateValue: true`). |
| `RENDER` | Render | — | Set in Render runtime; requires `JWT_SECRET` env var when set. |
| `RENDER_EXTERNAL_HOSTNAME` | Render | — | Automatically added to MCP DNS-rebinding `allowed_hosts` (`app/mcp_server.py`). |
| `ALLOWED_HOSTS` | No | — | Comma-separated extra hostnames permitted by MCP `TransportSecuritySettings`. |
| `PYTHON_VERSION` | Render | `3.14.3` | Python runtime version pinned in `render.yaml`. |

## Local Setup & Tests

1. Install Python dependencies (Python `3.14.3`):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. Build the React frontend (`frontend/dist`):
   ```powershell
   npm --prefix frontend ci
   npm --prefix frontend run build
   ```
3. Copy `.env.example` to `.env`, set env vars, and seed Postgres (`R001–R120`, `D0001–D3000`):
   ```powershell
   Copy-Item .env.example .env
   .\.venv\Scripts\python.exe -m app.seed
   ```
4. Start the local server:
   ```powershell
   .\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
   ```
5. Run the full test suite (`43` tests across health/liveness, REST, policy traps, MCP v2, Genie, Hinglish constraints, and eval scoring):
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -v
   ```

## Evals & Results

`scripts/run_eval.py` runs intents headlessly over MCP, scores strictly from Postgres and `data/`, saves logs to `eval/results/<id>.json`, and writes [eval/RESULTS.md](eval/RESULTS.md).

```powershell
.\.venv\Scripts\python.exe scripts/run_eval.py --ids 1,2,3,4,5,6
.\.venv\Scripts\python.exe scripts/run_eval.py --resume
.\.venv\Scripts\python.exe scripts/run_eval.py --limit 10 --pause 3.0
```

- **First runs:** `1–6` scored `5/6 (83.3%)` ([eval/results/first_run_5.json](eval/results/first_run_5.json)); 27-intent baseline scored `26/27 (96.3%)`, `0` violations, `$0.086397` ([eval/results/first_run_20.json](eval/results/first_run_20.json); `#5` Pune veg biryani and `#20` Mumbai dessert are impossible in `data/`).
- **27-intent rerun (`gemini-3.5-flash-lite`):** `27/27 (100.0%)`, `0` violations, avg `7` tool calls, `40.72s` avg / `84.38s` p95 latency, `12.06` req/min (`221` reqs, `0` 429s), `224350` tokens, `$0.086668` — full table in [eval/RESULTS.md](eval/RESULTS.md) ([FAILURES.md](FAILURES.md) has root causes).
- **Fallback spot-check:** Groq `openai/gpt-oss-20b` tested on intents `1` and `4` (`2/2`, `0` violations; not a full eval).
- **Caveats:** Reported latency includes wait time on the shared 12-RPM limiter (`app/llm.py`), and the eval runs in-process (`TestClient(app)`) against production Neon Postgres.

## Hinglish Voice & Text Test Prompts

Voice input (`Mic` in `en-IN` or `hi-IN`) and TTS replies (`Speak Replies: On/Off`) run in-browser with fallback when unsupported; try speaking or typing:

1. `"mujhe 300 ke andar kuch spicy veg chahiye, peanut nahi"`
2. `"bhai 350 ke andar kuch light jain lunch dikhao, gluten nahi"`

## AI Usage Log

- Antigravity (Gemini) wrote most code and tests from `AGENTS.md`, one step at a time, with me reviewing each plan and report.
- Codex was used briefly on a first attempt I discarded.
- Claude (`claude.ai`) helped with planning, scope, prompts and reviewing outputs.
- At runtime Genie uses Gemini (`gemini-3.5-flash-lite`) with a Groq (`openai/gpt-oss-20b`) fallback.
- I verified by hand: `scripts/live_smoke.py`, MCP Inspector with both Python and TypeScript clients (which exposed an error-result `structuredContent` validation bug that I fixed), and browser traps.

## Repository Layout

```text
twiggy-genie/
|-- app/
|   |-- main.py                  # FastAPI entrypoint, /api/live, /api/health, /mcp + SPA mount
|   |-- config.py                # Thresholds, ETA constants, lifecycle timings, model pricing
|   |-- db.py                    # Pooled and direct Neon Postgres helpers
|   |-- auth.py                  # bcrypt passwords and 7-day HS256 JWTs
|   |-- errors.py                # AppError with stable error code
|   |-- normalizers.py           # Canonical diet, allergen alias, and city normalization
|   |-- policy.py                # Safety, open/closed, cart_hash, over-limit, lifecycle rules
|   |-- constraints.py           # Hinglish/English allergy, budget, diet, yes/no, swap, qty parser
|   |-- mcp_schemas.py           # Typed Pydantic v2 output schemas for MCP tools
|   |-- mcp_server.py            # Stateless MCPServer v2, Bearer auth, 8 tools, error payload
|   |-- genie.py                 # MCP ClientSession loop, yes-gate, SSE stream, cart formatting
|   |-- llm.py                   # Gemini 12-RPM limiter, backoff, Groq/OpenAI fallback
|   |-- schema.sql               # Postgres DDL for all 9 tables
|   |-- seed.py                  # Idempotent schema and data/ seeder
|   |-- routers/
|   |   |-- auth.py              # /api/auth/signup, /login, /profile, /eval/token
|   |   |-- restaurants.py       # Search and menu endpoints
|   |   |-- cart.py              # Cart CRUD endpoints
|   |   |-- orders.py            # Preview, place, track, cancel endpoints
|   |   `-- chat.py              # POST /api/chat SSE and session history
|   `-- services/
|       |-- restaurants.py       # City-centroid ETA, search filtering, menu flags
|       |-- cart.py              # Single-restaurant cart and swap qty logic
|       `-- orders.py            # Confirmation lock, FOR UPDATE checks, orders
|-- data/
|   |-- README.md                # Dataset documentation
|   |-- restaurants.json / .csv  # 120 restaurants (R001-R120, 8 injected)
|   |-- dishes.json / .csv       # 3,000 dishes (D0001-D3000)
|   `-- intents.json             # 40 sample evaluation intents
|-- docs/
|   `-- CODE_TOUR.md             # One-page tour of core modules
|-- frontend/
|   |-- package.json             # Vite + React config
|   `-- src/
|       |-- App.jsx              # Auth, streaming chat, tool trace, voice controls, cart, orders
|       |-- api.js               # REST and SSE client
|       |-- main.jsx             # React entrypoint
|       |-- speech.js            # Web Speech recognition/synthesis helpers
|       `-- styles.css           # Minimal UI styles
|-- scripts/
|   |-- live_smoke.py            # 26-check REST + MCP smoke script
|   `-- run_eval.py              # Headless multi-turn eval runner
|-- tests/                       # 43 pytest tests
|-- ARCHITECTURE.md              # Architecture, ER diagram, guardrails, eval & trade-offs
|-- FAILURES.md                  # Eval failure analyses
|-- render.yaml                  # Render deploy config (/api/live healthCheckPath)
`-- requirements.txt             # Python dependencies
```
