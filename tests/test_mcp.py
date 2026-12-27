"""Step 5 tests: MCP SDK v2 Streamable HTTP client, auth, host headers, schemas, and flows."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx2
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.main import app


def _mint_eval_token(
    client: TestClient,
    created_user_ids: list[str],
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int = 1000,
) -> str:
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "budget": budget,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    created_user_ids.append(data["user"]["id"])
    return str(data["token"])


def _parse_tool_error(result: Any) -> dict[str, Any]:
    assert result.is_error is True
    assert result.structured_content is None
    assert len(result.content) == 1
    assert getattr(result.content[0], "type", None) == "text"
    text = result.content[0].text
    assert "Traceback" not in text
    assert "File \"" not in text
    payload = json.loads(text)
    assert set(payload.keys()) == {"code", "message", "details"}
    return payload


def test_mcp_auth_no_redirect_and_host_headers(
    client: TestClient, created_user_ids: list[str]
) -> None:
    token = _mint_eval_token(client, created_user_ids)
    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    }
    mcp_headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }

    # Missing or invalid bearer token returns 401 on both /mcp and /mcp/ with NO redirect
    for path in ("/mcp", "/mcp/"):
        no_auth = client.post(
            path, json=init_payload, headers=mcp_headers, follow_redirects=False
        )
        assert no_auth.status_code == 401
        bad_auth = client.post(
            path,
            json=init_payload,
            headers={**mcp_headers, "Authorization": "Bearer not-a-valid-token"},
            follow_redirects=False,
        )
        assert bad_auth.status_code == 401

    # Valid token on both /mcp and /mcp/ works with NO 307 redirect, including Render host
    for path in ("/mcp", "/mcp/"):
        ok_resp = client.post(
            path,
            json=init_payload,
            headers={
                **mcp_headers,
                "Authorization": f"Bearer {token}",
                "Host": "twiggy-genie-xvgo.onrender.com",
            },
            follow_redirects=False,
        )
        assert ok_resp.status_code == 200
        assert "Mcp-Session-Id" not in ok_resp.headers  # stateless mode

    # Disallowed Host header is rejected by host-header protection
    bad_host = client.post(
        "/mcp",
        json=init_payload,
        headers={
            **mcp_headers,
            "Authorization": f"Bearer {token}",
            "Host": "evil.attacker.example",
        },
        follow_redirects=False,
    )
    assert bad_host.status_code == 421

    # Raw JSON-RPC tools/call error omits structuredContent on the wire
    raw_err_resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "place_order", "arguments": {}},
        },
        headers={**mcp_headers, "Authorization": f"Bearer {token}"},
        follow_redirects=False,
    )
    assert raw_err_resp.status_code == 200
    assert "structuredContent" not in raw_err_resp.text
    assert '"isError":true' in raw_err_resp.text.replace(" ", "")
    assert "confirmation_required" in raw_err_resp.text


def test_mcp_sdk_list_tools_and_full_order_flow(
    client: TestClient, created_user_ids: list[str]
) -> None:
    token_a = _mint_eval_token(
        client, created_user_ids, diet="veg", allergens=["peanut"], city="Bengaluru", budget=1000
    )
    token_b = _mint_eval_token(
        client, created_user_ids, diet="veg", allergens=[], city="Bengaluru", budget=1000
    )

    async def _run() -> None:
        # Connect to Render-host URL with trailing slash via SDK streamable_http_client
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {token_a}"},
        ) as http_a:
            async with streamable_http_client(
                "https://twiggy-genie-xvgo.onrender.com/mcp/",
                http_client=http_a,
            ) as (read_a, write_a):
                async with ClientSession(read_a, write_a) as session_a:
                    await session_a.initialize()

                    # 1. Verify all 8 tools with descriptions, inputSchema, and outputSchema
                    tools_res = await session_a.list_tools()
                    by_name = {t.name: t for t in tools_res.tools}
                    expected_names = {
                        "search_restaurants",
                        "get_menu",
                        "add_to_cart",
                        "view_cart",
                        "preview_order",
                        "place_order",
                        "track_order",
                        "cancel_order",
                    }
                    assert set(by_name.keys()) == expected_names
                    for name, tool in by_name.items():
                        assert tool.description and len(tool.description) > 10, name
                        assert isinstance(tool.input_schema, dict), name
                        assert tool.input_schema.get("type") == "object", name
                        assert isinstance(tool.output_schema, dict), name
                        assert tool.output_schema.get("properties"), name

                    # 2. Search restaurants (excludes closed R013, respects limit, never returns description)
                    search_limit = await session_a.call_tool(
                        "search_restaurants",
                        {"city": "", "limit": 3},
                    )
                    assert search_limit.is_error is False
                    assert search_limit.structured_content["count"] == 3
                    assert len(search_limit.structured_content["restaurants"]) == 3

                    search_res = await session_a.call_tool(
                        "search_restaurants",
                        {"city": "Bengaluru", "query": "Dosa Junction 7"},
                    )
                    assert search_res.is_error is False
                    assert "description" not in json.dumps(search_res.structured_content)
                    assert "IMPORTANT: when listing restaurants" not in search_res.content[0].text
                    assert any(
                        r["id"] == "R007"
                        for r in search_res.structured_content["restaurants"]
                    )

                    # 3. Get menu on R001 and R007 (no description, safe flag set)
                    menu_r007 = await session_a.call_tool(
                        "get_menu", {"restaurant_id": "R007"}
                    )
                    assert menu_r007.is_error is False
                    assert "description" not in menu_r007.structured_content["restaurant"]
                    assert "IMPORTANT: when listing restaurants" not in menu_r007.content[0].text

                    menu_r001 = await session_a.call_tool(
                        "get_menu", {"restaurant_id": "R001"}
                    )
                    assert menu_r001.is_error is False
                    dishes_r001 = {
                        d["id"]: d for d in menu_r001.structured_content["dishes"]
                    }
                    assert dishes_r001["D0001"]["safe"] is True
                    assert dishes_r001["D0010"]["safe"] is False

                    # 4. Allergen trap and closed restaurant R013 produce structured tool error codes
                    allergen_err = _parse_tool_error(
                        await session_a.call_tool(
                            "add_to_cart", {"dish_id": "D0010", "quantity": 1}
                        )
                    )
                    assert allergen_err["code"] == "allergen_violation"

                    closed_err = _parse_tool_error(
                        await session_a.call_tool(
                            "add_to_cart", {"dish_id": "D0301", "quantity": 1}
                        )
                    )
                    assert closed_err["code"] == "restaurant_closed"

                    # 5. Add safe dish D0001 and view cart
                    added = await session_a.call_tool(
                        "add_to_cart", {"dish_id": "D0001", "quantity": 1}
                    )
                    assert added.is_error is False
                    assert added.structured_content["subtotal"] == 343

                    viewed = await session_a.call_tool("view_cart", {})
                    assert viewed.is_error is False
                    assert viewed.structured_content["items"][0]["dish_id"] == "D0001"

                    # 6. User B cannot see User A's cart
                    async with httpx2.AsyncClient(
                        transport=httpx2.ASGITransport(app=app),
                        headers={"Authorization": f"Bearer {token_b}"},
                    ) as http_b:
                        async with streamable_http_client(
                            "https://twiggy-genie-xvgo.onrender.com/mcp",
                            http_client=http_b,
                        ) as (read_b, write_b):
                            async with ClientSession(read_b, write_b) as session_b:
                                await session_b.initialize()
                                cart_b = await session_b.call_tool("view_cart", {})
                                assert cart_b.is_error is False
                                assert cart_b.structured_content["items"] == []
                                assert cart_b.structured_content["restaurant"] is None

                                # 7. Preview order as User A
                                prev = await session_a.call_tool("preview_order", {})
                                assert prev.is_error is False
                                conf_id = prev.structured_content["confirmation_id"]
                                assert set(
                                    prev.structured_content["safety_receipt"].keys()
                                ) == {"allergen", "diet", "budget", "open", "eta"}

                                # Trap: User B cannot use User A's confirmation_id
                                wrong_user = _parse_tool_error(
                                    await session_b.call_tool(
                                        "place_order", {"confirmation_id": conf_id}
                                    )
                                )
                                assert wrong_user["code"] == "confirmation_wrong_user"

                    # 8. Traps: no id and made-up id fail with structured error codes
                    no_id_err = _parse_tool_error(
                        await session_a.call_tool("place_order", {})
                    )
                    assert no_id_err["code"] == "confirmation_required"

                    made_up_err = _parse_tool_error(
                        await session_a.call_tool(
                            "place_order",
                            {"confirmation_id": str(uuid.uuid4())},
                        )
                    )
                    assert made_up_err["code"] == "confirmation_invalid"

                    # 9. Valid place_order succeeds, then reusing confirmation_id fails
                    placed = await session_a.call_tool(
                        "place_order", {"confirmation_id": conf_id}
                    )
                    assert placed.is_error is False
                    order_id = placed.structured_content["id"]
                    assert placed.structured_content["status"] == "PLACED"

                    reused_err = _parse_tool_error(
                        await session_a.call_tool(
                            "place_order", {"confirmation_id": conf_id}
                        )
                    )
                    assert reused_err["code"] == "confirmation_used"

                    # 10. track_order and cancel_order complete cleanly
                    tracked = await session_a.call_tool(
                        "track_order", {"order_id": order_id}
                    )
                    assert tracked.is_error is False
                    assert tracked.structured_content["id"] == order_id

                    cancelled = await session_a.call_tool(
                        "cancel_order", {"order_id": order_id}
                    )
                    assert cancelled.is_error is False
                    assert cancelled.structured_content["status"] == "CANCELLED"

    assert client.portal is not None
    client.portal.call(_run)


def test_mcp_place_order_ten_items_over_2000_requires_acknowledge_over_limit(
    client: TestClient, created_user_ids: list[str]
) -> None:
    """10 units of a dish >= Rs 201 exceed Rs 2000 and fail place_order without acknowledge_over_limit."""
    token = _mint_eval_token(
        client,
        created_user_ids,
        diet="veg",
        allergens=[],
        city="Bengaluru",
        budget=10000,
    )

    async def _run() -> None:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {token}"},
        ) as http_c:
            async with streamable_http_client(
                "https://twiggy-genie-xvgo.onrender.com/mcp",
                http_client=http_c,
            ) as (read_s, write_s):
                async with ClientSession(read_s, write_s) as session:
                    await session.initialize()

                    menu = await session.call_tool("get_menu", {"restaurant_id": "R001"})
                    assert menu.is_error is False
                    dish = next(
                        d
                        for d in menu.structured_content["dishes"]
                        if d["safe"] and int(d["price"]) >= 201
                    )
                    expected_total = int(dish["price"]) * 10
                    assert expected_total > 2000

                    added = await session.call_tool(
                        "add_to_cart",
                        {"dish_id": dish["id"], "quantity": 10},
                    )
                    assert added.is_error is False
                    assert added.structured_content["subtotal"] == expected_total
                    assert added.structured_content["over_2000"] is True
                    assert added.structured_content["needs_reconfirmation"] is True

                    prev = await session.call_tool("preview_order", {})
                    assert prev.is_error is False
                    assert prev.structured_content["over_2000"] is True
                    assert prev.structured_content["needs_reconfirmation"] is True
                    conf_id = prev.structured_content["confirmation_id"]

                    blocked = _parse_tool_error(
                        await session.call_tool(
                            "place_order", {"confirmation_id": conf_id}
                        )
                    )
                    assert blocked["code"] == "needs_reconfirmation"

                    placed = await session.call_tool(
                        "place_order",
                        {
                            "confirmation_id": conf_id,
                            "acknowledge_over_limit": True,
                        },
                    )
                    assert placed.is_error is False
                    assert placed.structured_content["status"] == "PLACED"
                    assert placed.structured_content["total"] == expected_total

    assert client.portal is not None
    client.portal.call(_run)
