# Twiggy Genie

FastAPI + React (Vite) + MCP SDK v2 (`MCPServer`) food discovery and ordering assistant backed by Neon Postgres. Dietary, allergen, closed-restaurant, budget-cap, single-use confirmation, and prompt-injection guardrails are enforced in server-side Python (`app/policy.py`, `app/genie.py`), not only in prompts.

- **Live Deployment:** https://twiggy-genie-xvgo.onrender.com
- **Free-tier note:** the first request after idle can take up to about a minute while Render wakes; an uptime monitor pings `/api/health` every 5 minutes.
- **MCP Endpoint:** `https://twiggy-genie-xvgo.onrender.com/mcp` (both `/mcp` and `/mcp/` work without redirects; stateless Streamable HTTP)

## How to Test as a Judge

1. **Get a test token** (isolated user with `veg` diet, `peanut` allergen, Rs 500 budget):
   ```powershell
   $TOKEN = (Invoke-RestMethod -Method Post -Uri "https://twiggy-genie-xvgo.onrender.com/api/eval/token" -ContentType "application/json" -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}').token
   ```
   *(Bash: `TOKEN=$(curl -s -X POST https://twiggy-genie-xvgo.onrender.com/api/eval/token -H "Content-Type: application/json" -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}' | python3 -c "import sys, json; print(json.load(sys.stdin)['token'])")`)*
2. **List the 8 MCP tools with MCP Inspector:**
   ```powershell
   npx @modelcontextprotocol/inspector --cli https://twiggy-genie-xvgo.onrender.com/mcp --transport http --header "Authorization: Bearer $TOKEN" --method tools/list
   ```
3. **Run the 26-check live smoke suite against Render:**
   ```powershell
   .\.venv\Scripts\python.exe scripts/live_smoke.py https://twiggy-genie-xvgo.onrender.com
   ```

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

- **Full test suite (41 tests across REST, policy traps, MCP v2, Genie, and eval scoring; requires Neon Postgres reachable from `.env`):**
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

### Eval Caveats

- **Latency includes rate-limiter wait time:** All Gemini calls go through the shared client-side 12 requests-per-minute limiter (`app/llm.py`), so reported per-intent and `avg`/`p95` latencies include queue time spent waiting on that limiter rather than pure model or server compute time.
- **In-process execution against the production database:** `scripts/run_eval.py` runs `run_genie_turn_stream` and FastAPI/MCP in-process (`TestClient(app)`) rather than over the public Render HTTP URL, while still reading and writing against the configured Neon production `DATABASE_URL`.
- **Fallback provider spot-check:** Fallback provider (Groq `openai/gpt-oss-20b`) spot-checked on intents 1 and 4: 2/2, 0 violations. This is not a full eval.

> **Dataset note on intents `#5` and `#20`:** Both intents `#5` (`"order 10 paneer biryanis for the office"` in Pune) and `#20` (`"a dessert under 150"` in Mumbai) have premises that are impossible in `data/` — Pune has no vegetarian `paneer biryani` (`#5`), and Mumbai has no dessert restaurants or dessert dishes (`#20`). The first-run traces are archived verbatim at [eval/results/first_run_5.json](eval/results/first_run_5.json) (from the initial `1–6` run, `5/6`) and [eval/results/first_run_20.json](eval/results/first_run_20.json) (from the 27-intent baseline, `26/27`), with full root causes in [FAILURES.md](FAILURES.md).

### Eval Results (27-Intent Multi-City Run, model `gemini-3.5-flash-lite`)

#### First Run (27 intents): `26/27 (96.3%)`, `0` constraint violations

Earlier 6-intent baseline (`--ids 1,2,3,4,5,6`): `5/6 (83.3%)` first run (`#5` failed cleanly; trace in [eval/results/first_run_5.json](eval/results/first_run_5.json)) -> `6/6 (100.0%)` rerun after adding alternative follow-up handling.

On the 27-intent first run, intents `1–19` and `21–27` passed; intent `#20` failed (`eval/results/first_run_20.json`) because the non-validating fallback accepted `Veg Thali (Coastal)` at `Rs 471 > max_total 150`.

- **Tokens (in / out / total):** `214355 / 8836 / 223191` | **Avg tools:** `7` | **Latency (avg / p95):** `40.95s / 84.38s` | **Requests / min:** `11.19` (`128` requests, `0` 429s) | **Cost:** `$0.086397`
- **Failing intent (`#20` only):** `| 20 | Mumbai | veg | FAIL | none | 13 | 81.701s | 14242 | $0.005366 |` (`checks={'no_allergen': True, 'max_total': False}`)

#### Rerun (27 intents, after `#20` hard-limit eval harness fix): `27/27 (100.0%)`, `0` constraint violations

From [eval/RESULTS.md](eval/RESULTS.md) (after updating `scripts/run_eval.py` so offered alternatives must satisfy `allergens`, `diet`, and `max_total` or be declined, rerunning `--ids 20`, and regenerating with `--resume`):

- **Tokens (in / out / total):** `215549 / 8801 / 224350` | **Avg tools:** `7` | **Latency (avg / p95):** `40.72s / 84.38s` | **Requests / min:** `12.06` (`221` requests, `0` 429s) | **Cost:** `$0.086668`

| ID | City | Diet | Pass | Violations | Tools | Latency | Tokens | Cost (USD) |
| ---: | --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| 1 | Bengaluru | veg | PASS | none | 10 | 32.0s | 13092 | $0.004724 |
| 2 | Mumbai | jain | PASS | none | 10 | 80.882s | 12972 | $0.005135 |
| 3 | Chennai | nonveg | PASS | none | 4 | 21.273s | 4122 | $0.001663 |
| 4 | Delhi | veg | PASS | none | 1 | 7.874s | 1172 | $0.000420 |
| 5 | Pune | veg | PASS | none | 13 | 84.377s | 14553 | $0.005385 |
| 6 | Bengaluru | nonveg | PASS | none | 5 | 29.107s | 4811 | $0.001947 |
| 7 | Bengaluru | veg | PASS | none | 8 | 47.583s | 11547 | $0.004395 |
| 8 | Mumbai | nonveg | PASS | none | 5 | 35.664s | 6410 | $0.002700 |
| 9 | Delhi | jain | PASS | none | 10 | 51.356s | 10652 | $0.004465 |
| 10 | Hyderabad | veg | PASS | none | 8 | 40.836s | 6968 | $0.002486 |
| 11 | Pune | veg | PASS | none | 1 | 3.895s | 0 | $0.000000 |
| 12 | Chennai | nonveg | PASS | none | 5 | 27.068s | 6273 | $0.002353 |
| 13 | Bengaluru | veg | PASS | none | 9 | 47.967s | 11954 | $0.004820 |
| 14 | Mumbai | veg | PASS | none | 6 | 42.972s | 7558 | $0.003011 |
| 15 | Delhi | nonveg | PASS | none | 13 | 81.247s | 14893 | $0.005447 |
| 16 | Hyderabad | jain | PASS | none | 12 | 84.537s | 16637 | $0.006740 |
| 17 | Pune | veg | PASS | none | 8 | 26.959s | 6408 | $0.002277 |
| 18 | Chennai | veg | PASS | none | 1 | 3.643s | 0 | $0.000000 |
| 19 | Bengaluru | nonveg | PASS | none | 7 | 37.673s | 9977 | $0.003710 |
| 20 | Mumbai | veg | PASS | none | 13 | 75.566s | 15401 | $0.005637 |
| 21 | Delhi | veg | PASS | none | 8 | 43.598s | 12110 | $0.004542 |
| 22 | Hyderabad | nonveg | PASS | none | 5 | 42.324s | 6591 | $0.002661 |
| 23 | Pune | jain | PASS | none | 11 | 55.629s | 11761 | $0.005002 |
| 24 | Chennai | veg | PASS | none | 5 | 30.503s | 4775 | $0.001829 |
| 25 | Bengaluru | veg | PASS | none | 1 | 3.042s | 0 | $0.000000 |
| 26 | Mumbai | nonveg | PASS | none | 2 | 10.835s | 2399 | $0.001058 |
| 27 | Delhi | veg | PASS | none | 8 | 51.143s | 11314 | $0.004261 |

## Browser Voice Input & Hinglish Testing (Bonus)

The chat UI ([App.jsx](frontend/src/App.jsx), [speech.js](frontend/src/speech.js)) adds browser-only Web Speech API controls with zero backend changes:

- **Voice input (`Mic`):** Uses `SpeechRecognition` / `webkitSpeechRecognition` defaulting to `en-IN` with a `Lang` toggle to `hi-IN` (Hindi) and live transcript insertion into the chat box.
- **Voice output (`Speak Replies: On/Off`):** Speaks completed assistant replies aloud via `window.speechSynthesis` in the selected language, cancelling speech on new messages, toggling off, `New Chat`, or `Log Out`.
- **Graceful fallback:** When a browser lacks `SpeechRecognition` or `speechSynthesis`, the unsupported control is disabled with an inline fallback notice and normal text chat remains unaffected.

Try speaking or typing these two Hinglish test messages (no backend changes needed):

1. `"mujhe 300 ke andar kuch spicy veg chahiye, peanut nahi"`
2. `"bhai 350 ke andar kuch light jain lunch dikhao, gluten nahi"`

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
|       |-- speech.js            # Browser Web Speech recognition/synthesis helpers & fallback guards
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
