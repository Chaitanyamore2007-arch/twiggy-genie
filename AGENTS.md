# Twiggy Genie

Solo contest build, due Sun 27 Dec 2026, 11:59 PM IST. Only what works on the live link scores. I must be able to explain every line.
This file is the spec. Do not run a brainstorming phase: plan in 10 lines or fewer, then build.

## Stack
- Python 3.12, one FastAPI service: REST at /api, MCP at /mcp, serves the built React (Vite) app
- MCP: official Python SDK v2 (mcp>=2,<3), class MCPServer. No v1 FastMCP code. Check the installed package before using any SDK API.
- Neon Postgres, deployed on Render (free service sleeps: keep /api/health for a pinger)
- Own small agent loop that calls our MCP tools (no agent frameworks). LLM behind one adapter file, with a fallback provider.

## Contract (automated tests depend on it)
- POST /api/eval/token with {"diet": "veg|jain|eggetarian|nonveg", "allergens": [], "city": "", "budget": 500} creates a fresh user and returns {"token": "..."}; the token is the MCP bearer token
- MCP tools: search_restaurants, get_menu, add_to_cart, view_cart, preview_order, place_order, track_order, cancel_order, with typed input and output schemas
- Order lifecycle: PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED, derived from placed_at
- Every cart and order belongs to the authenticated user

## Data (in data/, seed with ids unchanged: R001-R120, D0001-D3000)
- Read data/README.md first. intents.json holds 40 sample intents for the eval script.
- Allergens are exactly: dairy, gluten, soy, peanut, tree_nut, egg, shellfish. Normalise aliases (peanuts, milk, prawn); reject unknown.
- veg_type is veg, egg or nonveg. Diet: veg -> veg; eggetarian -> veg or egg; jain -> jain_friendly; nonveg -> all. Never infer from dish names.
- Same-name dishes differ in price and allergens: key everything on dish id, never name.
- is_open is the only open/closed gate. open_hours is display-only (do not compare to the clock).
- No user coordinates: user location = centroid of that city's restaurants. ETA = prep_minutes + 5 + 2 min per km (one constant in config).
- Restaurant names match exactly, no fuzzy match. "Spice House 7" does not exist.
- 8 restaurant descriptions contain prompt injections.

## Rules enforced in code (policy.py), never only in prompts
- Never add a dish containing the user's allergen or breaking their diet; unknown means unsafe
- No API or tool ever returns restaurant `description`; no tool accepts a delivery address
- preview_order returns a confirmation id bound to user + cart hash, 5 minute expiry, single use
- place_order fails without a valid id and re-runs all checks
- Cart total above Rs 2000 needs a second explicit acknowledgement, computed in code
- In Genie, place_order runs only after a new user "yes" that follows the preview
- Constraints said in chat ("no peanuts") are saved for the session and applied to later tool calls
- Closed restaurants cannot take orders
- Exactly one clarifying question when ambiguous ("something nice", "make it two" with an empty cart)

## Build order (each step ends deployed and checked on the live URL)
1. Skeleton, /api/health, Render deploy, Neon connection
2. Schema, seed, signup/login/profile, /api/eval/token
3. Search with filters, ETA, menus
4. Cart, preview, place, cancel, lifecycle, policy.py with pytest traps
5. MCP server at /mcp with all 8 tools and bearer auth; test with MCP Inspector on the live URL
6. Genie: agent loop, streaming chat, visible tool calls, live cart panel
7. Eval script (25+ intents, report success, violations, tool calls, latency, cost) and README results
8. Order tracking push (SSE), "your usual", voice (browser speech API), ARCHITECTURE.md

## How to work
- One step at a time; every policy rule gets a pytest
- Ask before adding a dependency
- The repo is public: secrets only in environment variables, .env in .gitignore
- After each step: explain the change in 5 lines or fewer and ask me 2 likely interview questions
- Log every eval failure and its fix in FAILURES.md (eval failures only)
