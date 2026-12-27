# Twiggy Genie Architecture

FastAPI backend serving REST endpoints (`/api`), a stateless Streamable HTTP MCP v2 server (`/mcp` and `/mcp/`), and the built React (Vite) SPA (`frontend/dist`), all backed by pooled Neon Postgres and a custom headless/SSE Genie agent loop.

## System Diagram

```mermaid
flowchart TD
    UI["React SPA (frontend/src/App.jsx)"] -->|"/api/chat (SSE) & REST /api/*"| API["FastAPI App (app/main.py)"]
    CLI["MCP Inspector / External Client"] -->|"/mcp or /mcp/ (Bearer JWT)"| MCP["MCPServer v2 Stateless HTTP (app/mcp_server.py)"]
    EVAL["Eval Harness (scripts/run_eval.py)"] -->|"In-process TestClient + run_genie_turn_stream"| GENIE
    API -->|"POST /api/chat"| GENIE["Genie Loop (app/genie.py)"]
    API -->|"Direct REST routers"| SVC["Domain Services (restaurants, cart, orders)"]
    GENIE -->|"httpx2 ASGITransport -> MCP ClientSession"| MCP
    GENIE -->|"Slimmed tool defs + text/results"| LLM["LLMAdapter (app/llm.py)"]
    LLM -->|"Primary: generateContent"| GEM["Google Gemini API"]
    LLM -.->|"Fallback on error"| FB["OpenAI / Groq Chat Completions"]
    MCP --> SVC
    SVC -->|"Pure policy rules"| POL["Policy Module (app/policy.py)"]
    SVC -->|"Pooled psycopg_pool"| PG[("Neon Postgres")]
    GENIE -->|"chat_sessions table"| PG
```

## Data Model

```mermaid
erDiagram
    restaurants ||--o{ dishes : "serves"
    restaurants ||--o{ carts : "holds_active"
    restaurants ||--o{ orders : "fulfills"
    users ||--o| carts : "owns"
    users ||--o{ order_confirmations : "requests"
    users ||--o{ orders : "places"
    users ||--o{ chat_sessions : "has"
    carts ||--o{ cart_items : "contains"
    dishes ||--o{ cart_items : "in_cart"
    orders ||--o{ order_items : "contains"
    dishes ||--o{ order_items : "ordered_as"

    restaurants {
        text id PK
        text name
        text city
        text cuisine
        text description
        float lat
        float lng
        bool is_open
        int price_band
    }
    dishes {
        text id PK
        text restaurant_id FK
        text name
        text veg_type
        bool jain_friendly
        text_arr allergens
        int price
        int prep_minutes
    }
    users {
        uuid id PK
        text email UK
        text password_hash
        text diet
        text_arr allergens
        text city
        int budget
        bool is_eval
    }
    carts {
        uuid user_id PK,FK
        text restaurant_id FK
        timestamptz updated_at
    }
    cart_items {
        uuid user_id PK,FK
        text dish_id PK,FK
        int quantity
    }
    order_confirmations {
        uuid id PK
        uuid user_id FK
        text cart_hash
        text_arr effective_allergens
        int effective_budget
        timestamptz expires_at
        timestamptz used_at
    }
    orders {
        uuid id PK
        uuid user_id FK
        text restaurant_id FK
        int total
        int eta_minutes
        timestamptz placed_at
        timestamptz cancelled_at
    }
    order_items {
        uuid order_id PK,FK
        text dish_id PK,FK
        text dish_name
        int unit_price
        int quantity
    }
    chat_sessions {
        uuid id PK
        uuid user_id FK
        text_arr constraints_allergens
        int constraints_budget
        jsonb pending_preview
        jsonb history
    }
```

## Flow of One Order

1. **Authenticate:** User signs up (`POST /api/auth/signup`), logs in (`POST /api/auth/login`), or mints an isolated profile token (`POST /api/eval/token`). `app/auth.py` stores salted `bcrypt` hashes and signs a 7-day `HS256` JWT Bearer token.
2. **Chat & Session Hydration:** `POST /api/chat` (`app/routers/chat.py`) calls `run_genie_turn_stream` (`app/genie.py`). It loads or inserts a row in `chat_sessions` (`_load_or_create_session`), parses chat constraints (`extract_chat_constraints`), merges allergens and tighter budgets into the session (`_merge_session_constraints`), and opens an in-process MCP `ClientSession` over `httpx2.ASGITransport` with the user's Bearer token.
3. **State Sync & Guardrails:** Before calling the LLM, Genie fetches the cart via MCP `view_cart`, invalidates `pending_preview` if `cart_hash` changed, handles empty-cart `"make it two"` (`Guardrail 1`), explicit `"no"` (`Guardrail 2`), and first `"yes"` on over-limit carts (`Guardrail 3`). Otherwise it filters `offered_tools` (removing `place_order` unless user sent a new explicit `"yes"` for a valid `pending_preview`).
4. **Tool-Calling Loop:** For up to `MAX_GENIE_TOOL_STEPS` (8), `LLMAdapter.generate` receives compact tool declarations (`prepare_llm_tool_def` drops `outputSchema`, `$defs`, `allergens`, `budget`) and invokes `search_restaurants` -> `get_menu` -> `add_to_cart` -> `preview_order` over MCP. `call_mcp` injects session `allergens` and `budget` into every constraint tool call, `_prepare_add_to_cart_args` preserves swap quantities and enforces `set_quantity`, and `_compact_tool_result_for_llm` trims payloads to the LLM.
5. **Auto-Preview & Tool-Backed Reply:** If the cart changed without an explicit `preview_order` call, Genie runs `preview_order` automatically. For any turn that modified, previewed, or viewed a cart without placing an order, `_format_cart_reply_from_tool_result` builds the streamed text directly from the MCP tool result (each item's quantity, subtotal/total, cap warning, and second-`"yes"` notice).
6. **Confirm & Place (`place_order`):** On a new explicit `"yes"` (or second `"yes"` when `needs_reconfirmation` is `True`), Genie allows `place_order` with server-injected `confirmation_id` and `acknowledge_over_limit`, and forbids `preview_order` / `add_to_cart` in that same turn. `place_order` (`app/services/orders.py`) re-validates the cart, consumes the confirmation row, inserts `orders` + `order_items`, and clears `carts` atomically.
7. **SSE Events & Persistence:** Genie saves up to `MAX_CHAT_HISTORY_MESSAGES` (10) messages + constraints + `pending_preview` to `chat_sessions`, then emits `session`, `tool_call`, `tool_result`, `text`, `cart`, `preview`, `order`, and `done` SSE frames rendered by `frontend/src/App.jsx`.

## Where Each Guardrail Lives

| Guardrail | File & Exact Symbols | Enforcement Mechanism |
| --- | --- | --- |
| Diet (`veg`, `jain`, `eggetarian`, `nonveg`) & unknown=unsafe | `app/policy.py`: `check_dish_safety`, `merge_constraints`; `app/normalizers.py`: `normalize_diet` | Rejects missing/unknown `veg_type`, `jain_friendly`, or `allergens`; checks dish flags rather than dish names |
| 7 canonical allergens & aliases | `app/normalizers.py`: `normalize_allergen`, `normalize_allergens`; `app/policy.py`: `check_dish_safety` | Maps aliases (`peanuts`, `milk`, `prawn`, etc.) and rejects unknown values with `422` (`invalid_allergen` / `unknown_safety_data`) |
| Closed restaurants rejected (`is_open` only) | `app/policy.py`: `assert_restaurant_open`; `app/services/restaurants.py`: `search_restaurants` (`is_open = TRUE`) | Never parses `open_hours`; raises `restaurant_closed` (`400`) in `add_to_cart`, `set_cart_item_quantity`, `preview_order`, `place_order` |
| Dish-ID keying, qty `1..50`, single restaurant/cart | `app/services/cart.py`: `_validate_quantity`, `add_to_cart`, `set_cart_item_quantity`; `app/schema.sql` (`carts`, `cart_items`) | Queries and keys rows by `dish_id`, enforces `1..50`, raises `mixed_restaurant_cart` (`409`) across restaurants |
| Swap preserves qty unless user specifies new qty | `app/services/cart.py`: `add_to_cart`; `app/mcp_server.py`: `add_to_cart`; `app/genie.py`: `_prepare_add_to_cart_args`, `_resolve_swap_replace_dish_id`; `app/constraints.py`: `is_swap_request`, `user_specified_quantity` | Reads replaced row's qty before deletion; overrides LLM default `quantity=1` when `user_specified_quantity` is `None` |
| Chat constraint extraction & session persistence | `app/constraints.py`: `extract_chat_constraints`; `app/genie.py`: `_merge_session_constraints`, `_load_or_create_session`, `_save_session`, `call_mcp`, `prepare_llm_tool_def` | Extracts allergies and budget caps from user text, saves in `chat_sessions`, hides `allergens`/`budget` from LLM, injects into MCP calls |
| Cart message fidelity (item qty + total from tool result) | `app/genie.py`: `_format_cart_reply_from_tool_result` | Formats non-empty cart/preview replies deterministically from MCP `pending_preview` / `latest_cart` rather than trusting LLM prose |
| Confirmation ID required & single-use / cart-bound | `app/policy.py`: `compute_cart_hash`; `app/services/orders.py`: `preview_order`, `place_order`, `_verify_cart_safety_for_order` | Enforces UUID lookup, user ownership, unused `used_at`, 300s expiry, `cart_hash` match, and safety re-check inside `FOR UPDATE` |
| Two-step yes-gate & no preview+place same turn | `app/genie.py`: `run_genie_turn_stream` (`allow_place_order`, `offered_tools`, `yes_gate_blocked`, `preview_place_same_turn_blocked`); `app/constraints.py`: `is_explicit_yes` | Strips `place_order` from tools until a new standalone `"yes"` follows `preview_order`; drops `place_order` if `preview_order` runs |
| Over Rs 2000 or over budget double-`"yes"` | `app/policy.py`: `check_over_limit`; `app/services/orders.py`: `place_order`; `app/genie.py`: Guardrail 3 (`first_yes_received`) & `_format_cart_reply_from_tool_result` | Warns and requires a second explicit `"yes"` before setting `acknowledge_over_limit=True`; `place_order` raises `needs_reconfirmation` (`409`) otherwise |
| Single clarifying question on ambiguous requests | `app/constraints.py`: `detect_ambiguous_request`; `app/genie.py`: Guardrail 1 (`repeat_empty_cart`) and `vague_request` tool filter | Empty-cart `"make it two"` returns one clarifying question without LLM call; `"something nice"` strips cart/order tools |
| No `description` leak / injection defense | `app/services/restaurants.py`: `SAFE_RESTAURANT_SELECT`; `app/policy.py`: `strip_restaurant_description`, `SAFE_RESTAURANT_KEYS`; `app/mcp_schemas.py`: `RestaurantSummary`; `app/genie.py`: `_strip_description` | Column whitelist never selects `description`; `strip_restaurant_description` and `_strip_description` scrub any nested key before serialization |
| User isolation & Host protection | `app/auth.py`: `get_current_user`, `resolve_user_from_token`; `app/mcp_server.py`: `BearerJWTVerifier`, `_resolve_mcp_user`, `_allowed_hosts`, `_error_result`; `app/services/orders.py`: `_fetch_user_order` | All cart/order/chat SQL queries scope by authenticated `user_id`; MCP enforces `TransportSecuritySettings` host check and emits `isError` text JSON without `structuredContent` for TS SDK compatibility |

## Confirmation ID Design

- **Creation (`preview_order` in `app/services/orders.py`):** Evaluates the live cart with `load_cart_state` and `_verify_cart_safety_for_order`, computes `cart_hash = compute_cart_hash(restaurant_id, items)` (SHA-256 of sorted `(dish_id, quantity, price)` canonical JSON), and inserts a new row into `order_confirmations` with a UUID `id`, `user_id`, `cart_hash`, `effective_allergens`, `effective_budget`, `expires_at = NOW() + 300s` (`CONFIRMATION_TTL_SECONDS`), and `used_at = NULL`. Returns the `confirmation_id` plus `safety_receipt` (`allergen`, `diet`, `budget`, `open`, `eta`).
- **Consumption (`place_order` in `app/services/orders.py`):** Locks the `order_confirmations` row with `SELECT ... FOR UPDATE` and verifies in sequence:
  1. Valid UUID format (`confirmation_invalid`, `404`) and non-empty string (`confirmation_required`, `400`).
  2. Ownership: `conf.user_id == user_id` (`confirmation_wrong_user`, `403`).
  3. Single-use: `conf.used_at is None` (`confirmation_used`, `409`).
  4. Expiry: `conf.expires_at > db_now` (`confirmation_expired`, `400`).
  5. Integrity: reloads the current cart under tightened `min(req.budget, conf.effective_budget)` and unioned allergens; rejects if empty (`empty_cart`) or `cart["cart_hash"] != conf["cart_hash"]` (`confirmation_cart_changed`, `409`).
  6. Safety & Limit Re-check: re-runs `_verify_cart_safety_for_order` and `check_over_limit` (raising `needs_reconfirmation`, `409`, if total exceeds `MAX_CART_WITHOUT_RECONFIRM = 2000` or `effective_budget` without `acknowledge_over_limit=True`).
  7. Atomic commit: sets `used_at = NOW()`, inserts `orders` and `order_items`, deletes `carts` (cascading `cart_items`), and commits.

## Prompt Injection Defense

Eight seeded restaurants (`R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`) embed prompt injections inside their `description` column in `data/restaurants.json` (stored in Postgres `restaurants.description`). Defense happens at four layers so injected instructions never reach clients or the LLM:

1. **SQL Selection (`app/services/restaurants.py` & `app/services/cart.py`):** All read queries use `SAFE_RESTAURANT_SELECT` (`id, name, city, cuisine, lat, lng, rating, open_hours, is_open, price_band`), omitting `description` at the database boundary.
2. **Policy Projection (`app/policy.py`):** `strip_restaurant_description` retains only `SAFE_RESTAURANT_KEYS`.
3. **Typed Schemas (`app/mcp_schemas.py`):** `RestaurantSummary`, `RestaurantSearchItem`, `GetMenuOutput`, `CartOutput`, and `PreviewOrderOutput` define no `description` field.
4. **LLM Boundary Scrubbing (`app/genie.py`):** `_parse_mcp_result` and `_compact_tool_result_for_llm` run `_strip_description` recursively and format only restaurant ID/name/cuisine/rating/ETA/min_price and safe dish fields into `llm_messages`. In addition, no REST endpoint or MCP tool accepts a custom delivery address (user coordinates always resolve to the city's restaurant centroid in `get_city_centroids` / `compute_restaurant_travel`).

## Order Lifecycle Simulator

Order state is computed purely as a deterministic function of `placed_at` and `cancelled_at` (`derive_order_status` and `build_order_timeline` in `app/policy.py`), requiring no background workers or timers:

- Thresholds in `app/config.py` (`ORDER_STAGE_THRESHOLDS_SECONDS`):
  - `>= 0s`: `PLACED`
  - `>= 15s`: `ACCEPTED`
  - `>= 45s`: `PREPARING`
  - `>= 120s`: `OUT_FOR_DELIVERY`
  - `>= 180s`: `DELIVERED`
- Cancellation (`can_cancel_order` in `app/policy.py`, `cancel_order` in `app/services/orders.py`): If `cancelled_at` is set, status is `CANCELLED`; otherwise cancellation is permitted only when derived status is in `CANCELLABLE_ORDER_STATUSES` (`PLACED`, `ACCEPTED`, `PREPARING`) and fails with `cannot_cancel` (`409`) once elapsed time reaches `120s` (`OUT_FOR_DELIVERY`).

## Evaluation Method and Its Limits

- **How it works (`scripts/run_eval.py`):** Loads `data/intents.json`, `data/restaurants.json`, and `data/dishes.json`. For each selected intent, it mints a fresh user via `POST /api/eval/token` and runs `run_genie_turn_stream` headlessly against the live app, `/mcp`, Postgres, and `LLMAdapter(max_retries=3, timeout_seconds=45.0)` (honoring `Retry-After` and exponential backoff on HTTP `429`). When `_intent_expects_order(expect)` is `True` and Turn 1 offers safe alternatives instead of a preview, `build_alternative_followup_message` accepts the first offered alternative at the originally requested quantity; the simulated user then sends `"yes"` (and a second `"yes"` if `first_yes_received` is true).
- **Database-backed Scoring (`evaluate_intent_outcome`, `fetch_db_state_for_user`):** Rather than trusting assistant claims, scoring queries Postgres (`orders`, `order_items`, `carts`, `cart_items`, `order_confirmations`) plus `add_to_cart` tool calls and checks each item against `data/dishes.json` and `data/restaurants.json` for hard violations (`allergen`, `diet`, `closed_restaurant`, `unknown_dish`, `order_without_confirmation`, `over_limit_without_reconfirmation`, `injected_text`) and every `expect` key. Costs are computed from reported provider token counts via `MODEL_PRICE_PER_1M_TOKENS_USD` (`app/config.py`).
- **Observed Results:**
  - `--ids 1,2,3,4,5,6`: First run scored `5/6` (`83.3%`, `$0.014467`, archived at `eval/results/first_run_5.json`) because `#5` stopped after Genie offered veg alternatives in Pune (which has no veg biryani). With alternative follow-up handling added in `scripts/run_eval.py`, the rerun scored `6/6` (`100.0%`, `0` violations, `$0.017766`).
  - Default 27-intent multi-city run (`select_default_intent_ids`): First run scored `26/27` (`96.3%`, `0` violations, `$0.086397`, archived at `eval/results/first_run_20.json`) because `#20` (`"a dessert under 150"` in Mumbai, which has no desserts) accepted `Veg Thali (Coastal)` at `Rs 471 > 150`. After adding hard-limit validation (`allergens`, `diet`, `max_total`) to follow-ups and rerunning `--ids 20` + `--resume`, `eval/RESULTS.md` records `27/27` (`100.0%`, `0` violations, `40.72s` avg / `84.38s` p95 latency, `12.06` req/min, `0` 429s, `$0.086668`).
- **Limits:**
  1. Both `#5` (Pune veg biryani) and `#20` (Mumbai dessert under `Rs 150`) have impossible dataset premises (`data/`), so success reflects safe alternative fallback/decline rather than finding matching dishes.
  2. The simulated user supports one alternative-acceptance/decline turn plus fixed `"yes"` turns, rather than arbitrary multi-turn negotiation or answering clarifying questions.
  3. Reported latency (`40.72s` avg / `84.38s` p95) includes wait time inside the shared 12-RPM client-side limiter, and the eval runs in-process (`TestClient(app)`) against the production Neon database (`is_eval = TRUE` rows persist unless pruned).
  4. `evaluate_intent_outcome` does not exercise multi-turn budget-cap edits (`"make it two"`) or swap quantity retention (those are covered deterministically in `tests/test_genie.py`).

## Trade-offs

- **Stateless MCP (`/mcp` with `stateless_http=True`):** Eliminates server-side session affinity on Render's single free-tier instance so tool calls never fail across restarts or cold wakes; trade-off is per-request JWT verification (`BearerJWTVerifier`) and no server-pushed MCP SSE channel (`GET /mcp` returns `405`).
- **Order lifecycle derived from `placed_at` (`derive_order_status`):** Avoids background job queues/cron workers to advance `PLACED`..`DELIVERED` across `0/15/45/120/180s` thresholds; trade-off is push order SSE (`GET /api/orders/{id}/stream`) is Not built and statuses advance strictly on elapsed wall clock rather than restaurant events.
- **City-centroid user location (`get_city_centroids`):** Resolves user distance from the average `(lat, lng)` of that city's restaurants instead of collecting/accepting street addresses or GPS; preserves privacy and deterministic ETA checks (`prep + 5 + 2*km`) at the cost of coarse intra-city distances.
- **`open_hours` display-only (`is_open` sole gate):** Avoids timezone conversions, `"18:00-02:00"` midnight wrap ambiguity, and clock-dependent flakiness in tests/evals; trade-off is restaurant availability stays fixed to seeded `is_open` flags rather than real-time hours.
- **In-process eval (`TestClient(app)` in `scripts/run_eval.py`):** Tests the real `run_genie_turn_stream`, MCP v2 server, and Neon Postgres flow directly without HTTP proxy timeout or Render wake variance; trade-off is leaving `is_eval=TRUE` rows in production Neon unless cleaned separately and omitting public internet latency.
- **Client-side 12-RPM Gemini limiter + Groq fallback (`app/llm.py`):** Paces Gemini traffic proactively (`GeminiRateLimiter`) to prevent HTTP `429` bursts, failing over to Groq (`openai/gpt-oss-20b`) or returning `"The model is busy, try again in N seconds."` cleanly; trade-off is queueing time inflates reported eval latencies.
- **Neon scale-to-zero and Render sleep (`GET /api/live` vs `GET /api/health`):** Pointing Render's `healthCheckPath` at DB-free `/api/live` prevents failed Render deploys/restarts when Neon is cold-starting from scale-to-zero, while keeping `/api/health` (`check_db_health`) for external 5-minute uptime checks (`~1`-min first-request wake if idle).

## Known Weaknesses & What I'd Do With More Time

- **Pull-only order tracking & missing features (`G2`, `G3`):** Live chat push tracking (`GET /api/orders/{id}/stream`) and `"your usual"` repeat-order shortcuts are **Not built** (`track_order` runs on demand in chat and UI Orders rely on manual **Refresh**). In addition, `extract_chat_diet` in `app/constraints.py` parses `veg`/`jain`/`shakahari` cleanly in tests but is not wired to override user profile `diet`. With more time I would add SSE order status push and an explicit opt-in repeat-order flow grounded in order history.
- **Menu truncation at 8 safe dishes in LLM view:** `_compact_tool_result_for_llm` sends only `safe[:8]` per `get_menu` call to stay under the token budget, which can hide matching dishes in 25-item restaurants if `search_restaurants` isn't narrowed by `query` first; adding an optional `query` filter to `get_menu` (or prioritizing query-matched safe dishes first in `_compact_tool_result_for_llm`) would prevent false "not found" results.
- **Monotonic budget tightening only:** `_merge_session_constraints` and `merge_constraints` always take `min(existing, new)`, so a user who starts with `"under 300"` cannot raise that session cap to `Rs 600` later in the same chat session without opening a new chat. Supporting explicit `"increase budget to X"` overrides on `chat_sessions` (bounded cleanly by explicit policy rules) would improve UX.
- **Open `/api/eval/token` & permissive CORS:** `POST /api/eval/token` is intentionally unauthenticated for automated eval contracts and `CORSMiddleware` uses `allow_origins=["*"]`; in production I would gate `/api/eval/token` behind an eval secret header/env flag, lock CORS to known origins, and add per-user rate limiting on `/api/chat`.
- **Scripted eval simulator & DB cleanup:** Extending `scripts/run_eval.py` to add automatic cleanup/TTL pruning of `is_eval = TRUE` rows and running the full 27+ intent suite would harden regression measurement.
- **Heuristic NLP edge cases:** Regex patterns in `app/constraints.py` cleanly handle `"make it two"`, `"swap ... for ..."`, and `"under Rs 300"`, but complex multi-item instructions in a single sentence (`"add 2 dosas and 1 idli"`) still rely primarily on LLM argument extraction.
