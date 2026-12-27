# Twiggy Genie Code Tour (10 Core Files)

One-page guide to the 10 backend modules that control API routing, policy enforcement, MCP tools, the Genie agent loop, and LLM orchestration.

## 1. `app/main.py` — App Entrypoint & Routing
- `lifespan`: Opens the pooled Postgres connection (`init_pool`) and runs `mcp_server.session_manager.run()`, closing the pool cleanly on shutdown.
- `app_error_handler` / `http_error_handler` / `validation_error_handler`: Normalize all FastAPI, domain, and Pydantic validation failures into JSON with a top-level `code` field.
- `app.add_route("/mcp", ...)` & `"/mcp/"`: Mounts the stateless MCP ASGI dispatcher (`_MCPDispatcher`) directly without trailing-slash redirects.
- `root`: Serves `frontend/dist/index.html` when built (plus `/assets` static mount), or falls back to a JSON status payload.
- `live`: Lightweight DB-free `/api/live` probe (`{"status": "ok"}`) used by Render's `healthCheckPath`.
- `health`: Executes `check_db_health()` for `/api/health` (verifies Postgres connectivity, returning `503` if unreachable).

## 2. `app/auth.py` — Identity, Passwords & JWTs
- `hash_password` / `verify_password`: Hashes and verifies passwords using `bcrypt` while enforcing its 72-byte input cap.
- `create_access_token` / `decode_access_token`: Signs and validates 7-day `HS256` JWT Bearer tokens carrying `sub`, `iat`, `exp`, and `jti`.
- `get_user_by_id` / `resolve_user_from_token`: Loads public user fields (`USER_PUBLIC_COLUMNS`, never `password_hash`) from Postgres or raises `401`.
- `get_current_user`: FastAPI `Depends` helper extracting the Bearer token shared by REST and MCP auth checks.
- `create_user_record`: Inserts standard signup or isolated `is_eval=TRUE` users into `users`, mapping duplicate emails to HTTP `409`.

## 3. `app/policy.py` — Pure Policy & Lifecycle Rules
- `strip_restaurant_description`: Projects restaurant dicts onto `SAFE_RESTAURANT_KEYS` so `description` is never returned anywhere.
- `merge_constraints`: Tightens user profile and per-call chat constraints monotonically (union of canonical allergens, `min` of budgets).
- `check_dish_safety`: Evaluates a dish's `veg_type`, `jain_friendly`, and `allergens`, treating missing or unvalidated metadata as unsafe.
- `assert_restaurant_open`: Enforces `is_open is True` strictly, ignoring display-only `open_hours`, raising `restaurant_closed`.
- `compute_cart_hash`: Produces a deterministic SHA-256 digest over `(restaurant_id, sorted(dish_id, quantity, price))`.
- `check_over_limit`: Checks cart total against `MAX_CART_WITHOUT_RECONFIRM` (2000) and `effective_budget`, raising `needs_reconfirmation` (`409`) unless `acknowledge_over_limit=True`.
- `derive_order_status` / `build_order_timeline` / `can_cancel_order`: Compute `PLACED` -> `ACCEPTED` (15s) -> `PREPARING` (45s) -> `OUT_FOR_DELIVERY` (120s) -> `DELIVERED` (180s) solely from `placed_at`, allowing cancellation only before `OUT_FOR_DELIVERY`.

## 4. `app/constraints.py` — Deterministic NL Constraint & Edit Parsers
- `extract_chat_constraints` / `extract_chat_diet`: Parses English and Hinglish allergen negations (`no`/`bina`/`nahi`/`mat`, common Hindi words), budgets (`under`, `ke andar`, `tak`, `se kam`), and diet keywords (`veg`, `jain`, `shakahari`, ignoring `non-veg`).
- `is_explicit_yes` / `is_explicit_no`: Recognizes standalone confirmation or rejection phrases (`yes`, `confirm`, `no`, `cancel`) for the confirmation gate.
- `detect_ambiguous_request`: Flags `repeat_empty_cart` (`make it two`, etc.) and `vague_request` (`something nice`, etc.) for single-question clarification.
- `is_swap_request`: Detects item replacement phrasing (`swap`, `replace`, `switch`, `instead of`, `change X to Y`).
- `detect_set_quantity`: Extracts explicit target quantities from override commands (`make it two`, `set quantity to 3`) so edits don't double-add.
- `user_specified_quantity`: Extracts an explicit count (`1..50`) while ignoring budgets, currency, ETAs, dish/restaurant IDs, old swapped quantities, and pronoun `"one"`.

## 5. `app/services/restaurants.py` — Search, ETA & Menus
- `haversine_km` / `get_city_centroids` / `compute_restaurant_travel`: Computes distance from each city's average restaurant `(lat, lng)` and adds `ETA_BASE_MINUTES` (5) + `ETA_MINUTES_PER_KM` (2) per km.
- `_parse_veg_filter`: Normalizes query values (`true`/`1`/`veg`, etc.) into a strict boolean or raises `422`.
- `search_restaurants`: Filters `is_open = TRUE` restaurants in SQL (`SAFE_RESTAURANT_SELECT`), applies diet/allergen/veg/price/ETA/query filters per dish in Python, sorts by rating then ETA, and caps at `limit` (1–20, default 8).
- `get_restaurant_menu`: Returns description-free restaurant metadata plus every dish enriched with `eta_minutes`, `safe`, and `unsafe_reasons`.

## 6. `app/services/cart.py` — User-Scoped Cart Management
- `_validate_quantity`: Enforces integer quantity bounds (`1..50`, or `0..50` when `allow_zero=True`).
- `load_cart_state`: Loads the user's cart within an existing DB connection, computing per-item safety flags, ETA, `cart_hash`, and `over_budget` / `over_2000` indicators.
- `view_cart`: Merges chat constraints and returns `load_cart_state` for the authenticated user.
- `add_to_cart`: Validates open restaurant + dish safety, enforces single-restaurant cart, reads any `replace_dish_id` quantity before deletion to preserve qty when `quantity=None`, and upserts `carts` + `cart_items`.
- `set_cart_item_quantity` / `remove_from_cart` / `clear_cart`: Updates exact quantity (or deletes empty cart headers), always re-checking `is_open` and dish safety.

## 7. `app/services/orders.py` — Preview, Confirmation & Order Placement
- `_verify_cart_safety_for_order`: Rejects empty carts, closed restaurants, or any cart line whose `safe` flag is `False`.
- `_format_order`: Serializes an order header + `order_items` alongside its derived status, `can_cancel`, elapsed seconds, and timeline.
- `preview_order`: Issues a 300s `order_confirmations` UUID bound to `(user_id, cart_hash)` and returns the 5-part `safety_receipt`.
- `place_order`: Locks the confirmation row (`FOR UPDATE`), verifies ownership/single-use/expiry/`cart_hash`, re-checks safety + `check_over_limit`, marks `used_at`, writes `orders`/`order_items`, and clears `carts`.
- `_fetch_user_order` / `track_order` / `list_orders`: Queries orders strictly scoped to `user_id` and derives real-time lifecycle state.
- `cancel_order`: Locks the order row (`FOR UPDATE`), rejects already-cancelled or `OUT_FOR_DELIVERY`+ orders, and sets `cancelled_at = NOW()`.

## 8. `app/mcp_server.py` — Stateless MCP SDK v2 Server
- `BearerJWTVerifier.verify_token`: Bridges MCP Bearer auth cleanly into `resolve_user_from_token` so REST and `/mcp` share one user model and token format.
- `_allowed_hosts`: Configures `TransportSecuritySettings` allowed hosts (`localhost`, `127.0.0.1`, `testserver`, Render host, `ALLOWED_HOSTS`).
- `_resolve_mcp_user` / `_error_result` / `_run_service_tool`: Extracts the authenticated user from MCP context, runs sync services via `anyio.to_thread`, validates Pydantic output schemas, and converts errors into `CallToolResult(is_error=True)` with JSON `{code, message, details}` text content and no `structuredContent`.
- 8 `@mcp_server.tool()` handlers (`search_restaurants`..`cancel_order`): Expose typed schemas delegating 1:1 to domain services (with optional `quantity=None` on `add_to_cart` swaps).
- `create_mcp_asgi_app`: Builds `mcp_server.streamable_http_app(stateless_http=True)` and binds both `/mcp` and `/mcp/` without redirects.

## 9. `app/genie.py` — MCP Agent Loop & Code-Enforced Guardrails
- `prepare_llm_tool_def`: Strips `outputSchema`, `$defs`, `allergens`, and `budget` for LLM declarations while keeping MCP server schemas intact.
- `_extract_text_from_content` / `_parse_mcp_result` / `_strip_description` / `_compact_tool_result_for_llm`: Reads JSON tool results (including error payloads from text content when `structuredContent` is omitted), strips any `description` key recursively, and trims LLM responses (top 5 restaurants, up to 8 safe dishes, compact cart/preview metrics).
- `_load_or_create_session` / `_save_session` / `get_user_session`: Loads and persists per-user `chat_sessions` (constraints, `pending_preview`, last 10 history turns) scoped by `(id, user_id)`.
- `_merge_session_constraints` / `_build_system_prompt`: Tightens session allergens/budget and builds a concise system prompt explaining cart-cap and swap semantics.
- `_resolve_swap_replace_dish_id` / `_prepare_add_to_cart_args`: Infers `replace_dish_id` on swap requests, keeps existing qty unless user states a new one, and forces `set_quantity=True` on `"make it N"`.
- `_format_cart_reply_from_tool_result`: Generates every cart/preview reply directly from MCP tool results (item quantities, total, over-cap notice, second-`"yes"` prompt).
- `run_genie_turn_stream`: Orchestrates in-process MCP `ClientSession`, enforces Guardrails 1–3, blocks premature/same-turn `place_order`, auto-previews cart edits, logs prompt/breakdown tokens, and streams SSE events.

## 10. `app/llm.py` — Primary Gemini, Rate Limiter & Fallback Adapter
- `GeminiRateLimiter` (`acquire`, `seconds_until_next_slot`): Thread-safe shared 12-RPM sliding-window limiter used by chat and eval, queueing requests instead of failing.
- `RateLimitExhaustedError`: Carries `retry_after_seconds` when Gemini HTTP `429` persists after retries so Genie streams `"The model is busy, try again in N seconds."` instead of a traceback.
- `sanitize_gemini_schema`: Recursively removes JSON Schema keys rejected by Gemini (`$schema`, `$defs`, `outputSchema`, `title`, `additionalProperties`, `default`) and unwraps nullable `anyOf`.
- `_to_gemini_payload` / `_parse_gemini_response`: Preserves raw Gemini assistant parts (including `thoughtSignature`) across tool calls and normalizes `usageMetadata` + `ToolCallRequest`.
- `_to_openai_messages`: Translates internal chat/tool history to OpenAI/Groq `chat/completions` format.
- `LLMAdapter._post_with_backoff`: Retries transient HTTP failures (`429`, `5xx`, timeouts), honoring `Retry-After` or jittered exponential backoff up to `30s` on `429`.
- `LLMAdapter._call_gemini` / `_call_openai_fallback` / `generate`: Executes primary Gemini (`GEMINI_MODEL`), optional `GEMINI_FALLBACK_MODEL`, then configured OpenAI/Groq fallback, logging per-call token usage.
