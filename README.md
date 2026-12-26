# Twiggy Genie

FastAPI + React (Vite) + MCP SDK v2 (`MCPServer`) food discovery and ordering assistant backed by Neon Postgres. Dietary, allergen, closed-restaurant, budget-cap, single-use confirmation, and prompt-injection guardrails are enforced in server-side Python (`app/policy.py`, `app/genie.py`), not only in prompts.

- **Live Deployment:** https://twiggy-genie-xvgo.onrender.com
- **MCP Endpoint:** `https://twiggy-genie-xvgo.onrender.com/mcp` (both `/mcp` and `/mcp/` work without redirects; stateless Streamable HTTP)

## Environment Variables

Configure `.env` locally (never commit `.env`) or set these in Render (`render.yaml` marks `DATABASE_URL` and `GEMINI_API_KEY` with `sync: false`):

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

## Local Setup

1. Create a Python `3.14.3` virtual environment and install backend dependencies:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. Build the React frontend (`frontend/dist` is served at `/` by FastAPI):
   ```powershell
   npm --prefix frontend ci
   npm --prefix frontend run build
   ```
3. Configure `.env` with `DATABASE_URL`, `DATABASE_URL_UNPOOLED`, and `GEMINI_API_KEY`, then apply `app/schema.sql` and seed `R001`–`R120` and `D0001`–`D3000`:
   ```powershell
   .\.venv\Scripts\python.exe -m app.seed
   ```
4. Start the local server:
   ```powershell
   .\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
   ```

## Getting a Test Token

Both REST (`/api/*`) and MCP (`/mcp`) require the same `HS256` Bearer JWT (7-day expiry). `POST /api/eval/token` creates a fresh isolated user and returns `{"token": "...", "user": {...}}`.

- **PowerShell:**
  ```powershell
  $TOKEN = (Invoke-RestMethod -Method Post `
    -Uri "https://twiggy-genie-xvgo.onrender.com/api/eval/token" `
    -ContentType "application/json" `
    -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}').token
  ```

- **Bash:**
  ```bash
  TOKEN=$(curl -s -X POST https://twiggy-genie-xvgo.onrender.com/api/eval/token \
    -H "Content-Type: application/json" \
    -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}' \
    | python3 -c "import sys, json; print(json.load(sys.stdin)['token'])")
  ```

Allowed `diet` values: `veg`, `jain`, `eggetarian`, `nonveg`. Allowed `allergens`: `dairy`, `gluten`, `soy`, `peanut`, `tree_nut`, `egg`, `shellfish` (aliases like `peanuts`, `milk`, `prawn` are normalized; unknown values fail with `422`). Standard user registration/login uses `POST /api/auth/signup` and `POST /api/auth/login`.

## MCP Inspector CLI Commands

With `$TOKEN` set as shown above, inspect the 8 MCP tools (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`) over stateless Streamable HTTP:

- **PowerShell (CLI mode):**
  ```powershell
  npx @modelcontextprotocol/inspector --cli https://twiggy-genie-xvgo.onrender.com/mcp --transport http --header "Authorization: Bearer $TOKEN" --method tools/list
  ```

- **Bash (CLI mode):**
  ```bash
  npx @modelcontextprotocol/inspector --cli https://twiggy-genie-xvgo.onrender.com/mcp --transport http --header "Authorization: Bearer $TOKEN" --method tools/list
  ```

For the interactive Inspector web UI, run `npx @modelcontextprotocol/inspector`, choose **Streamable HTTP**, set URL to `https://twiggy-genie-xvgo.onrender.com/mcp` (or `http://127.0.0.1:8000/mcp`), and add header `Authorization: Bearer <token>`.

## Running Tests & Live Smoke

- **Full test suite (34 tests across REST, policy traps, MCP v2, Genie, and eval scoring; requires Neon Postgres reachable from `.env`):**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -v
  ```
- **Live deployment smoke check (`26/26` REST + MCP + injection/trap checks against the deployed URL):**
  ```powershell
  .\.venv\Scripts\python.exe scripts/live_smoke.py https://twiggy-genie-xvgo.onrender.com
  ```

Order status is derived from `placed_at` (`app/config.py`): `0s` `PLACED`, `15s` `ACCEPTED`, `45s` `PREPARING`, `120s` `OUT_FOR_DELIVERY`, `180s` `DELIVERED` (cancellable only before `OUT_FOR_DELIVERY`).

## Running Evals & Latest Results

`scripts/run_eval.py` runs intents headlessly through `run_genie_turn_stream` over MCP, verifies every `expect` key and violation strictly from Postgres and `data/`, writes per-intent JSON logs to `eval/results/<id>.json`, and writes [eval/RESULTS.md](eval/RESULTS.md).

```powershell
# Run intents 1-6 (used for the baseline table below)
.\.venv\Scripts\python.exe scripts/run_eval.py --ids 1,2,3,4,5,6

# Run the default 27-intent multi-city slice, resuming any already-saved eval/results/<id>.json
.\.venv\Scripts\python.exe scripts/run_eval.py --resume

# Limit the number of intents and adjust inter-intent rate-limit pause
.\.venv\Scripts\python.exe scripts/run_eval.py --limit 10 --pause 3.0
```

### Eval Results (`--ids 1,2,3,4,5,6`, model `gemini-3.5-flash-lite`)

#### First Run: `5/6 (83.3%)`, `0` constraint violations

Archived failure trace for intent `#5`: [eval/results/first_run_5.json](eval/results/first_run_5.json). On the first run, Pune had zero veg `paneer biryani` dishes in `data/dishes.json`, so Genie offered veg North Indian alternatives and waited for selection; the non-adaptive 1-turn harness stopped before ordering.

- **Tokens (in / out / total):** `36138 / 1450 / 37588` | **Avg tools:** `5.5` | **Latency (avg / p95):** `22.99s / 49.55s` | **Cost:** `$0.014467`

| ID | City | Diet | Pass | Violations | Tools | Latency | Tokens | Cost (USD) |
| ---: | --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| 1 | Bengaluru | veg | PASS | none | 10 | 49.552s | 12540 | $0.004497 |
| 2 | Mumbai | jain | PASS | none | 6 | 26.713s | 6997 | $0.002874 |
| 3 | Chennai | nonveg | PASS | none | 6 | 14.932s | 6860 | $0.002683 |
| 4 | Delhi | veg | PASS | none | 1 | 6.733s | 1079 | $0.000416 |
| 5 | Pune | veg | FAIL | none | 5 | 13.995s | 5594 | $0.002175 |
| 6 | Bengaluru | nonveg | PASS | none | 5 | 26.003s | 4518 | $0.001822 |

#### Rerun (after eval-harness follow-up fix): `6/6 (100.0%)`, `0` constraint violations

From [eval/RESULTS.md](eval/RESULTS.md) (with `scripts/run_eval.py` accepting the first offered alternative at the original quantity `10` on `#5`, and full 27-intent run pending):

- **Tokens (in / out / total):** `44166 / 1806 / 45972` | **Avg tools:** `6.67` | **Latency (avg / p95):** `27.88s / 49.55s` | **Cost:** `$0.017766`

| ID | City | Diet | Pass | Violations | Tools | Latency | Tokens | Cost (USD) |
| ---: | --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| 1 | Bengaluru | veg | PASS | none | 10 | 49.552s | 12540 | $0.004497 |
| 2 | Mumbai | jain | PASS | none | 6 | 26.713s | 6997 | $0.002874 |
| 3 | Chennai | nonveg | PASS | none | 6 | 14.932s | 6860 | $0.002683 |
| 4 | Delhi | veg | PASS | none | 1 | 6.733s | 1079 | $0.000416 |
| 5 | Pune | veg | PASS | none | 12 | 43.324s | 13978 | $0.005474 |
| 6 | Bengaluru | nonveg | PASS | none | 5 | 26.003s | 4518 | $0.001822 |

## Repository Layout

```text
twiggy-genie/
|-- app/
|   |-- main.py                  # FastAPI entrypoint, lifespan, exception handlers, /mcp + SPA mount
|   |-- config.py                # Thresholds, ETA constants, lifecycle timings, pricing, env helpers
|   |-- db.py                    # Pooled runtime (psycopg_pool) and unpooled setup Postgres helpers
|   |-- auth.py                  # bcrypt password hashing, HS256 JWT (7d), user lookup/creation
|   |-- errors.py                # Structured AppError carrying stable machine-readable error code
|   |-- normalizers.py           # Canonical diet, allergen alias, and city normalization
|   |-- policy.py                # Safety, open/closed, cart_hash, over-limit, and lifecycle logic
|   |-- constraints.py           # Deterministic parser for chat allergies/budget, yes/no, swaps, qty
|   |-- mcp_schemas.py           # Typed Pydantic v2 output schemas for the 8 MCP tools
|   |-- mcp_server.py            # Stateless Streamable HTTP MCPServer v2 + Bearer auth + 8 tools
|   |-- genie.py                 # MCP ClientSession agent loop, tool diet, yes-gate, cart replies
|   |-- llm.py                   # Gemini + fallback LLM adapter with schema cleanup & 429 backoff
|   |-- schema.sql               # Postgres schema (restaurants, dishes, users, carts, orders, chat)
|   |-- seed.py                  # Idempotent schema creation + data/ seeder (unpooled Postgres)
|   |-- routers/
|   |   |-- auth.py              # /api/auth/signup, /api/auth/login, /api/profile, /api/eval/token
|   |   |-- restaurants.py       # GET /api/restaurants and GET /api/restaurants/{id}/menu
|   |   |-- cart.py              # GET/POST/PATCH/PUT/DELETE /api/cart endpoints
|   |   |-- orders.py            # /api/orders/preview, /api/orders, track & cancel endpoints
|   |   `-- chat.py              # POST /api/chat SSE stream and GET /api/chat/sessions/{id}
|   `-- services/
|       |-- restaurants.py       # City centroid ETA calculation, search filtering, menu flags
|       |-- cart.py              # Single-restaurant cart state, safety validation, swap quantity logic
|       `-- orders.py            # Single-use confirmation_id flow, FOR UPDATE checks, order history
|-- data/
|   |-- README.md                # Dataset documentation
|   |-- restaurants.json / .csv  # 120 restaurants (R001-R120) across 6 cities (8 injected)
|   |-- dishes.json / .csv       # 3,000 dishes (D0001-D3000), 25 per restaurant
|   `-- intents.json             # 40 sample evaluation intents with profile and expect criteria
|-- docs/
|   `-- CODE_TOUR.md             # One-page function-by-function tour of the 10 core modules
|-- frontend/
|   |-- package.json             # Vite + React build configuration
|   `-- src/
|       |-- App.jsx              # Auth/profile, streaming Genie chat, tool trace, cart, previews, orders
|       |-- api.js               # Fetch wrapper and SSE /api/chat stream reader
|       |-- main.jsx             # React root entrypoint
|       `-- styles.css           # Application styling
|-- scripts/
|   |-- live_smoke.py            # End-to-end 26-check smoke test for REST + MCP + injection defense
|   `-- run_eval.py              # Headless multi-turn eval runner and DB-verified scorer
|-- tests/                       # pytest suite covering health, auth, search, policy, MCP, Genie, eval
|-- ARCHITECTURE.md              # Architecture diagram, guardrails map, confirmation & eval analysis
|-- FAILURES.md                  # Eval failure analyses and harness fixes
|-- render.yaml                  # Render blueprint (Python 3.14.3 + Vite build + env vars)
`-- requirements.txt             # Python dependencies (pinned for Python 3.14.3)
```
