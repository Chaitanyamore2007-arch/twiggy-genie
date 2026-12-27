# Twiggy Genie

## About this build

Twiggy Genie is the first AI agent that I've built. It's a fairly simple Swiggy-style ordering system really: a backend with restaurants, carts and orders, an MCP server so any AI assistant can use it and then Genie which is my own chat agent on top of that same set of tools.

I'm absolutely chuffed that the safety rules are in the server code rather than in the prompt. The model won't add a dish if it contains the user's allergen, won't break their diet, won't order from a restaurant that's closed, and won't place an order without a valid confirmation ID. That ID is one off, expires in 5 minutes and is user and cart specific so an old preview or a hidden instruction in the restaurant text won't be able to place an order.

Two other choices I made deliberately. Order status is derived from the time the order was placed so I didn't need a background worker and it still works when the free server is asleep. A restaurant is only considered closed when the dataset indicates is_open is false so the results don't vary with the time of day.

Things went wrong more than once. Our first attempt with a different AI tool went off the rails so we started again from scratch with a written spec (AGENTS.md). We subsequently tried the live server out with a TypeScript MCP client as well as the Python client and it failed on error replies so that was fixed. Two of the sample intents (5 and 20) are impossible in the dataset (Pune has no biryani, Mumbai has no desserts). We kept the first results and documented the harness change in FAILURES.md.

With another week I'd be using actual delivery addresses rather than the city centre, I'd be pushing live order tracking into the chat and I'd be reducing the number of tool calls per order so that Genie is faster.

If you're looking at this, please have a read of README.md, then ARCHITECTURE.md, then FAILURES.md, then app/policy.py and app/genie.py.

- **Live Deployment:** https://twiggy-genie-xvgo.onrender.com (first request after idle can take ~1 minute to wake; uptime monitor pings `/api/health` every 5 minutes)
- **MCP Endpoint:** `https://twiggy-genie-xvgo.onrender.com/mcp` (stateless Streamable HTTP; `/mcp` and `/mcp/` accepted without redirects)
- **Design & Guardrails:** See [ARCHITECTURE.md](ARCHITECTURE.md)

## Quick start for reviewers

1. **Get a test token** (`POST /api/eval/token` creates an isolated `is_eval=TRUE` user and returns a `7`-day HS256 Bearer token for `/api/*` and `/mcp`):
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
2. **List the 8 MCP tools with MCP Inspector** (or run `npx @modelcontextprotocol/inspector`, select **Streamable HTTP**, connect to `/mcp`, and add `Authorization: Bearer <token>`):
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

- **Demo account (demo data only):** `Email: cmore@gmail.com` / `Password: TwiggyGenie` (`veg`, `peanut`, `Bengaluru`, `Rs 500`).
- **Custom account:** `POST /api/auth/signup` (or **Sign Up** in UI) and `POST /api/auth/login`.
- **Disposable test user:** `POST /api/eval/token` (Step 1 above).

## Feature Status

| Feature | Status | Code Evidence |
| --- | --- | --- |
| M1: Health, seed, auth & `/api/eval/token` | Done | `/api/live`, `/api/health`, idempotent seeder (`R001–R120`, `D0001–D3000`), JWT auth (`app/main.py`, `app/seed.py`, `app/routers/auth.py`). |
| M2: Search, centroid ETA & menus | Done | Open-only search (`limit` 1–20), centroid ETA, per-dish `safe` flags, `description` omitted (`app/services/restaurants.py`). |
| M3: Cart rules, traps & swap qty | Done | `dish_id`-keyed single-restaurant cart (`1..50`), diet/allergen gates (`unknown=unsafe`), swap qty preserved (`app/services/cart.py`, `app/policy.py`). |
| M4: Preview, confirmation lock & `> Rs 2000` gate | Done | Single-use 300s `cart_hash`-bound `confirmation_id`, `needs_reconfirmation` above budget or `Rs 2000` (`app/services/orders.py`, `app/policy.py`). |
| M5: Derived lifecycle, track & cancel | Done | Status derived from `placed_at` (`0/15/45/120/180s`); cancel allowed before `OUT_FOR_DELIVERY` (`app/policy.py`, `app/services/orders.py`). |
| M6: Stateless MCP v2 server (`/mcp`) | Done | `MCPServer` v2 (`/mcp` & `/mcp/`), Bearer auth, 8 tools, errors emit `{code, message, details}` text with no `structuredContent` (`app/mcp_server.py`). |
| G1: Streaming Genie + tool trace | Done | In-process MCP `ClientSession` SSE loop + React trace, cart & confirmation UI (`app/genie.py`, `frontend/src/App.jsx`). |
| G2: `"Your usual"` repeat order | Not built | No `"your usual"` shortcut, MCP tool, or endpoint exists in `app/` or `frontend/`. |
| G3: Live tracking in chat | Partial | On-demand `track_order` MCP tool works in chat; SSE push tracking (`GET /api/orders/{id}/stream`) and auto-updating UI are **Not built**. |
| Bonus: Browser voice (`en-IN` / `hi-IN` + TTS) | Done | Web Speech `Mic` (`en-IN`/`hi-IN` toggle), spoken replies (`On/Off`), unsupported-browser fallback (`frontend/src/speech.js`, `frontend/src/App.jsx`). |
| Bonus: Hinglish constraint parsing | Partial | Hinglish allergen negations (`nahi`/`bina`/`mat`, Hindi words) & budgets (`ke andar`/`tak`/`se kam`) wired (`app/constraints.py`, `app/genie.py`); `extract_chat_diet` parsed only (**Not built** wiring). |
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

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m app.seed
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
.\.venv\Scripts\python.exe -m pytest -v
```

`pytest` runs `43` tests across health/liveness, REST, policy traps, MCP v2, Genie, Hinglish constraints, and eval scoring (requires Neon Postgres via `.env`).

## Evals & Results

```powershell
.\.venv\Scripts\python.exe scripts/run_eval.py --ids 1,2,3,4,5,6
.\.venv\Scripts\python.exe scripts/run_eval.py --resume
.\.venv\Scripts\python.exe scripts/run_eval.py --limit 10 --pause 3.0
```

- **First runs:** `1–6` scored `5/6 (83.3%)` ([first_run_5.json](eval/results/first_run_5.json)); 27-intent baseline scored `26/27 (96.3%)`, `0` violations, `$0.086397` ([first_run_20.json](eval/results/first_run_20.json); intents `#5` and `#20` are impossible in `data/`).
- **27-intent rerun (`gemini-3.5-flash-lite`):** `27/27 (100.0%)`, `0` violations, avg `7` tool calls, `40.72s` avg / `84.38s` p95 latency, `12.06` req/min (`221` reqs, `0` 429s), `224350` tokens, `$0.086668` — full table in [eval/RESULTS.md](eval/RESULTS.md) (details in [FAILURES.md](FAILURES.md)).
- **Fallback spot-check:** Groq `openai/gpt-oss-20b` scored `2/2`, `0` violations on intents `1` and `4` (not a full eval).
- **Caveats:** Reported latencies include 12-RPM rate-limiter queue time (`app/llm.py`), and the eval runs in-process against production Neon Postgres.

## Hinglish Voice & Text Test Prompts

Try speaking (via `Mic` in `en-IN` / `hi-IN`) or typing:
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
|   |-- main.py              # FastAPI app, /api/live, /api/health, /mcp + SPA mount
|   |-- config.py            # Constants, timings, model pricing
|   |-- db.py                # Pooled and direct Neon helpers
|   |-- auth.py              # bcrypt and 7-day JWT auth
|   |-- errors.py            # Structured AppError with code
|   |-- normalizers.py       # Diet, allergen, city normalization
|   |-- policy.py            # Safety, cart_hash, over-limit, lifecycle rules
|   |-- constraints.py       # English/Hinglish chat constraint parser
|   |-- mcp_schemas.py       # Pydantic v2 MCP output schemas
|   |-- mcp_server.py        # Stateless MCPServer v2 + 8 tools
|   |-- genie.py             # MCP agent loop, yes-gate, SSE stream
|   |-- llm.py               # 12-RPM limiter + Gemini/Groq adapter
|   |-- schema.sql           # 9-table Postgres DDL
|   |-- seed.py              # Idempotent schema + data seeder
|   |-- routers/             # auth, restaurants, cart, orders, chat routes
|   `-- services/            # restaurants, cart, orders domain logic
|-- data/                    # README, 120 restaurants, 3,000 dishes, 40 intents
|-- docs/CODE_TOUR.md        # One-page core module tour
|-- frontend/                # React + Vite SPA with Web Speech voice UI
|-- scripts/                 # live_smoke.py and run_eval.py
|-- tests/                   # 43 pytest tests
|-- ARCHITECTURE.md          # Design, ER diagram, guardrails, trade-offs
|-- FAILURES.md              # Eval failure analyses
|-- render.yaml              # Render blueprint (/api/live healthCheckPath)
`-- requirements.txt         # Python dependencies
```
