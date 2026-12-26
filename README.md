# Twiggy Genie

FastAPI + MCP SDK v2 (`MCPServer`) food discovery and ordering service backed by Neon Postgres, with server-enforced dietary, allergen, confirmation, and budget policies.

## Local Setup

1. Create and activate a Python 3.14.3 virtual environment and install dependencies:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. Configure `.env` with `DATABASE_URL` (pooled Neon URL), `DATABASE_URL_UNPOOLED` (unpooled Neon URL for schema/seed), `GEMINI_API_KEY`, and optionally `JWT_SECRET`.
3. Create tables and seed `R001`–`R120` and `D0001`–`D3000`:
   ```powershell
   .\.venv\Scripts\python.exe -m app.seed
   ```
4. Run the server and tests:
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   .\.venv\Scripts\python.exe -m pytest -v
   ```

## Obtaining a Bearer Token (REST & MCP)

Both REST endpoints (`/api/...`) and the MCP server (`/mcp`) accept the same Bearer JWT token.

### Option A: Evaluation / Test Token (`POST /api/eval/token`)

Creates a fresh isolated user with the given dietary profile and returns a 7-day Bearer token:

```bash
curl -s -X POST https://twiggy-genie-xvgo.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Allowed `diet` values: `veg`, `jain`, `eggetarian`, `nonveg`.
Allowed `allergens`: `dairy`, `gluten`, `soy`, `peanut`, `tree_nut`, `egg`, `shellfish` (aliases like `peanuts`, `milk`, `prawn` are normalized; unknown values return `422`).

### Option B: Standard User (`POST /api/auth/signup` / `POST /api/auth/login`)

```bash
curl -s -X POST https://twiggy-genie-xvgo.onrender.com/api/auth/signup \
  -H "Content-Type: application/json" \
  -d '{"email":"you@example.com","password":"yourpassword","diet":"veg","allergens":[],"city":"Bengaluru","budget":500}'
```

## Connecting to the MCP Server (`/mcp`)

- **Endpoint:** `https://twiggy-genie-xvgo.onrender.com/mcp` (or `http://127.0.0.1:8000/mcp` locally; both `/mcp` and `/mcp/` work without redirects)
- **Transport:** Streamable HTTP (`stateless_http=True`)
- **Authentication:** Header `Authorization: Bearer <token>`

### MCP Inspector

1. Run MCP Inspector:
   ```bash
   npx @modelcontextprotocol/inspector
   ```
2. Select **Transport Type:** `Streamable HTTP`.
3. Set **URL:** `https://twiggy-genie-xvgo.onrender.com/mcp` (or your local URL).
4. Under **Authentication / Headers**, add `Authorization: Bearer <token>` from `POST /api/eval/token`.
5. Click **Connect** and list/invoke the 8 tools:
   - `search_restaurants`
   - `get_menu`
   - `add_to_cart`
   - `view_cart`
   - `preview_order`
   - `place_order`
   - `track_order`
   - `cancel_order`

### Python MCP SDK v2 Client (`mcp>=2,<3`)

```python
import anyio
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

TOKEN = "<token-from-/api/eval/token>"
URL = "https://twiggy-genie-xvgo.onrender.com/mcp"

async def main() -> None:
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}) as http:
        async with streamable_http_client(URL, http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                print([t.name for t in tools.tools])
                res = await session.call_tool("search_restaurants", {"city": "Bengaluru", "limit": 8})
                print(res.structured_content)

anyio.run(main)
```

## Demo Order Lifecycle & Smoke Test

Order status is derived deterministically from `placed_at` (with cancellation allowed only before `OUT_FOR_DELIVERY`):

- `0s`: `PLACED`
- `15s`: `ACCEPTED`
- `45s`: `PREPARING`
- `120s`: `OUT_FOR_DELIVERY`
- `180s`: `DELIVERED`

Run the live REST + MCP smoke check against a deployed or local instance:

```powershell
.\.venv\Scripts\python.exe scripts/live_smoke.py https://twiggy-genie-xvgo.onrender.com
```
