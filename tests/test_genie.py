"""Step 6 tests: Genie MCP loop, yes-gate, Rs 2000 double-yes, constraints, edits, fallback, UI."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mcp.types import CallToolResult, TextContent

from app.constraints import (
    detect_ambiguous_request,
    detect_set_quantity,
    extract_chat_constraints,
    extract_chat_diet,
    is_explicit_no,
    is_explicit_yes,
    is_swap_request,
    user_specified_quantity,
)
from app.db import get_conn
from app.genie import _compact_tool_result_for_llm, _parse_mcp_result, prepare_llm_tool_def
from app.llm import LLMAdapter, LLMResult, LLMUsage, ToolCallRequest, sanitize_gemini_schema
from app.main import app
from app.mcp_server import mcp_server


def _mint_user(
    client: TestClient,
    created_user_ids: list[str],
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int = 1000,
) -> dict[str, str]:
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
    return {"Authorization": f"Bearer {data['token']}"}


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        ev = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((ev, json.loads("\n".join(data_lines))))
    return events


class ScriptedLLMAdapter(LLMAdapter):
    """Deterministic LLM adapter for testing Genie guardrails and multi-turn edits."""

    def __init__(
        self,
        handler: Callable[[str, list[dict[str, Any]], list[dict[str, Any]]], LLMResult],
    ) -> None:
        super().__init__()
        self.handler = handler
        self.offered_tool_names_history: list[list[str]] = []

    async def generate(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResult:
        self.offered_tool_names_history.append([t["name"] for t in tools])
        return self.handler(system_prompt, messages, tools)


def test_constraint_extractors_yes_gate_and_gemini_schema_sanitizer() -> None:
    allergens, budget = extract_chat_constraints(
        "Order something spicy under 300 in 30 minutes, no peanuts and dairy-free"
    )
    assert allergens == ["peanut", "dairy"]
    assert budget == 300

    nuts, bud2 = extract_chat_constraints("no nuts, budget of Rs 450")
    assert nuts == ["peanut", "tree_nut"]
    assert bud2 == 450

    _, bud3 = extract_chat_constraints("budget is 300 and cap of Rs 350")
    assert bud3 == 300

    assert is_explicit_yes("yes") is True
    assert is_explicit_yes("Yes, confirm!") is True
    assert is_explicit_yes("yes add garlic bread") is False
    assert is_explicit_no("no") is True
    assert detect_ambiguous_request("something nice") == "vague_request"
    assert detect_ambiguous_request("make it two") == "repeat_empty_cart"
    assert detect_set_quantity("make it two") == 2
    assert detect_set_quantity("set quantity to 3") == 3
    assert detect_set_quantity("one more") is None
    assert is_swap_request("swap the paneer for Dal Makhani") is True
    assert is_swap_request("make it two") is False
    assert user_specified_quantity("swap for something less spicy", is_swap=True) is None
    assert user_specified_quantity("swap that one for Idli Sambar", is_swap=True) is None
    assert user_specified_quantity("swap for a milder one under 300 in 25 mins", is_swap=True) is None
    assert user_specified_quantity("swap my 2 paneer for Dal Makhani", is_swap=True) is None
    assert user_specified_quantity("swap paneer for 3 Idli Sambar", is_swap=True) == 3
    assert user_specified_quantity("swap to 1 Paneer Butter Masala", is_swap=True) == 1

    sanitized = sanitize_gemini_schema(
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "Args",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "city": {
                    "anyOf": [{"type": "string"}, {"type": "null"}],
                    "default": None,
                    "title": "City",
                }
            },
        }
    )
    assert "$schema" not in sanitized
    assert "additionalProperties" not in sanitized
    assert sanitized["properties"]["city"] == {"type": "string"}


def test_yes_gate_blocks_premature_place_order_and_same_turn_place(
    client: TestClient, created_user_ids: list[str]
) -> None:
    headers = _mint_user(client, created_user_ids, diet="veg", budget=1000)

    def handler(_sys: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResult:
        tool_names = {t["name"] for t in tools}
        last = messages[-1]
        if last["role"] == "user":
            if "yes" in last["content"].lower():
                assert "place_order" in tool_names
                assert "preview_order" not in tool_names
                return LLMResult(
                    text="",
                    tool_calls=[ToolCallRequest("c_place", "place_order", {})],
                    usage=LLMUsage(10, 5, 15),
                )
            # Initial order turn: place_order must NOT be offered to model
            assert "place_order" not in tool_names
            return LLMResult(
                text="",
                tool_calls=[
                    ToolCallRequest("c_add", "add_to_cart", {"dish_id": "D0001", "quantity": 1})
                ],
                usage=LLMUsage(10, 5, 15),
            )
        if last["role"] == "tool" and last["name"] == "add_to_cart":
            return LLMResult(
                text="",
                tool_calls=[ToolCallRequest("c_prev", "preview_order", {})],
                usage=LLMUsage(12, 6, 18),
            )
        if last["role"] == "tool" and last["name"] == "preview_order":
            # Adversarial attempt: try calling place_order in the same turn as preview_order
            return LLMResult(
                text="",
                tool_calls=[ToolCallRequest("c_sneaky", "place_order", {})],
                usage=LLMUsage(12, 6, 18),
            )
        if last["role"] == "tool" and last["name"] == "place_order":
            if last["content"].get("code") == "yes_gate_blocked":
                return LLMResult(
                    text="Added Mysore Masala Dosa. Please reply yes to confirm the preview.",
                    usage=LLMUsage(10, 8, 18),
                )
            return LLMResult(
                text=f"Order placed: {last['content'].get('id')}",
                usage=LLMUsage(10, 8, 18),
            )
        return LLMResult(text="Done.", usage=LLMUsage(5, 5, 10))

    adapter = ScriptedLLMAdapter(handler)
    prev_adapter = getattr(app.state, "llm_adapter", None)
    app.state.llm_adapter = adapter
    try:
        r1 = client.post(
            "/api/chat",
            headers=headers,
            json={"message": "Order Mysore Masala Dosa from R001"},
        )
        assert r1.status_code == 200
        events1 = _parse_sse(r1.text)
        ev_names1 = [name for name, _ in events1]
        assert "session" in ev_names1
        assert "tool_call" in ev_names1
        assert "tool_result" in ev_names1
        assert "text" in ev_names1
        assert "preview" in ev_names1
        assert "order" not in ev_names1
        assert "done" in ev_names1

        # Sneaky same-turn place_order was blocked by code
        blocked_results = [
            d for n, d in events1 if n == "tool_result" and d["name"] == "place_order"
        ]
        assert blocked_results and blocked_results[0]["result"]["code"] == "yes_gate_blocked"
        assert client.get("/api/orders", headers=headers).json()["orders"] == []

        session_id = dict(events1)["done"]["session_id"]

        # Turn 2: explicit "yes" places the order
        r2 = client.post(
            "/api/chat",
            headers=headers,
            json={"message": "yes", "session_id": session_id},
        )
        assert r2.status_code == 200
        events2 = _parse_sse(r2.text)
        order_events = [d for n, d in events2 if n == "order"]
        assert len(order_events) == 1
        assert order_events[0]["order"]["status"] == "PLACED"
        assert len(client.get("/api/orders", headers=headers).json()["orders"]) == 1
    finally:
        app.state.llm_adapter = prev_adapter


def test_rs_2000_requires_second_explicit_yes(
    client: TestClient, created_user_ids: list[str]
) -> None:
    headers = _mint_user(client, created_user_ids, diet="veg", budget=5000)

    def handler(_sys: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResult:
        last = messages[-1]
        if last["role"] == "user":
            if is_explicit_yes(last["content"]):
                return LLMResult(
                    text="",
                    tool_calls=[ToolCallRequest("p1", "place_order", {})],
                    usage=LLMUsage(10, 5, 15),
                )
            return LLMResult(
                text="",
                tool_calls=[
                    ToolCallRequest("a1", "add_to_cart", {"dish_id": "D0001", "quantity": 7})
                ],
                usage=LLMUsage(10, 5, 15),
            )
        if last["role"] == "tool" and last["name"] == "add_to_cart":
            return LLMResult(
                text="",
                tool_calls=[ToolCallRequest("pv1", "preview_order", {})],
                usage=LLMUsage(10, 5, 15),
            )
        if last["role"] == "tool" and last["name"] == "preview_order":
            return LLMResult(
                text="Total is Rs 2401 (over Rs 2000). Confirm with yes.",
                usage=LLMUsage(10, 5, 15),
            )
        return LLMResult(text="Placed over-limit order.", usage=LLMUsage(10, 5, 15))

    adapter = ScriptedLLMAdapter(handler)
    prev_adapter = getattr(app.state, "llm_adapter", None)
    app.state.llm_adapter = adapter
    try:
        # Turn 1: preview > Rs 2000
        t1 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "Order 7 Mysore Masala Dosas"},
            ).text
        )
        sid = dict(t1)["done"]["session_id"]
        assert dict(t1)["preview"]["needs_reconfirmation"] is True

        # Turn 2: first yes -> must NOT place order yet, must ask second yes
        t2 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "yes", "session_id": sid},
            ).text
        )
        assert not [d for n, d in t2 if n == "order"]
        assert dict(t2)["preview"]["awaiting_second_yes"] is True
        assert client.get("/api/orders", headers=headers).json()["orders"] == []

        # Turn 3: second yes -> places order
        t3 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "yes", "session_id": sid},
            ).text
        )
        order_ev = [d for n, d in t3 if n == "order"]
        assert len(order_ev) == 1
        assert order_ev[0]["order"]["total"] == 2401
    finally:
        app.state.llm_adapter = prev_adapter


def test_constraint_carryover_multi_turn_edits_and_ambiguous_clarifier(
    client: TestClient, created_user_ids: list[str]
) -> None:
    headers = _mint_user(client, created_user_ids, diet="veg", allergens=[], budget=1000)

    def handler(_sys: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResult:
        tool_names = {t["name"] for t in tools}
        last = messages[-1]
        if last["role"] == "user":
            txt = last["content"].lower()
            if "something nice" in txt:
                assert "add_to_cart" not in tool_names
                assert "place_order" not in tool_names
                return LLMResult(
                    text="What cuisine or spice level are you in the mood for?",
                    usage=LLMUsage(8, 8, 16),
                )
            if "rava upma" in txt:
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest("a1", "add_to_cart", {"dish_id": "D0004", "quantity": 1})
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
            if "make it two" in txt:
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest(
                            "a2",
                            "add_to_cart",
                            {"dish_id": "D0004", "quantity": 2, "set_quantity": True},
                        )
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
            if "swap" in txt:
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest(
                            "a3",
                            "add_to_cart",
                            {"dish_id": "D0005", "quantity": 1, "replace_dish_id": "D0004"},
                        )
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
        return LLMResult(text="Updated your cart.", usage=LLMUsage(8, 6, 14))

    adapter = ScriptedLLMAdapter(handler)
    prev_adapter = getattr(app.state, "llm_adapter", None)
    app.state.llm_adapter = adapter
    try:
        # 1. Ambiguous "make it two" on empty cart -> single clarifying question via MCP view_cart
        e_empty = _parse_sse(
            client.post("/api/chat", headers=headers, json={"message": "make it two"}).text
        )
        assert "empty" in dict(e_empty)["done"]["reply"].lower()
        assert dict(e_empty)["done"]["reply"].count("?") == 1
        assert client.get("/api/cart", headers=headers).json()["items"] == []

        # 2. Ambiguous "something nice" -> clarifying question, no add_to_cart offered
        e_vague = _parse_sse(
            client.post("/api/chat", headers=headers, json={"message": "something nice"}).text
        )
        assert dict(e_vague)["done"]["reply"].count("?") == 1

        # 3. Turn 1 states constraints "no peanuts, under 300" -> saved & injected into MCP calls
        e1 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "no peanuts, under 300, add Rava Upma D0004"},
            ).text
        )
        sid = dict(e1)["done"]["session_id"]
        assert dict(e1)["done"]["constraints"] == {"allergens": ["peanut"], "budget": 300}
        add_call1 = [d for n, d in e1 if n == "tool_call" and d["name"] == "add_to_cart"][0]
        assert add_call1["args"]["allergens"] == ["peanut"]
        assert add_call1["args"]["budget"] == 300

        # 4. Turn 2 "make it two" carries forward peanut + 300 without repeating them
        e2 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "make it two", "session_id": sid},
            ).text
        )
        add_call2 = [d for n, d in e2 if n == "tool_call" and d["name"] == "add_to_cart"][0]
        assert add_call2["args"]["allergens"] == ["peanut"]
        assert add_call2["args"]["budget"] == 300
        assert dict(e2)["cart"]["cart"]["items"][0]["quantity"] == 2
        assert dict(e2)["preview"]["preview"]["over_budget"] is True  # 572 > 300

        # 5. Turn 3 "swap for Idli Sambar" replaces D0004 with D0005 and retains constraints
        e3 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "swap for something less spicy", "session_id": sid},
            ).text
        )
        cart3 = dict(e3)["cart"]["cart"]
        assert len(cart3["items"]) == 1
        assert cart3["items"][0]["dish_id"] == "D0005"
        assert cart3["items"][0]["quantity"] == 2
        assert cart3["effective_allergens"] == ["peanut"]
        assert cart3["effective_budget"] == 300
        reply3 = dict(e3)["done"]["reply"]
        assert "2 x Idli Sambar" in reply3
        assert f"Rs {cart3['subtotal']}" in reply3
    finally:
        app.state.llm_adapter = prev_adapter


def test_budget_cap_reconfirm_on_qty_change_and_swap_preserves_qty_and_exact_reply(
    client: TestClient, created_user_ids: list[str]
) -> None:
    """Reproduce: spicy under 300 -> Kadai Paneer Rs 272 -> make it two (Rs 544) -> swap."""
    headers = _mint_user(client, created_user_ids, diet="veg", city="Bengaluru", budget=500)

    def handler(_sys: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResult:
        last = messages[-1]
        if last["role"] == "user":
            txt = last["content"].lower()
            if is_explicit_yes(txt):
                return LLMResult(
                    text="",
                    tool_calls=[ToolCallRequest("c_place", "place_order", {})],
                    usage=LLMUsage(10, 5, 15),
                )
            if "spicy under 300" in txt:
                # Model uses Kadai Paneer D0601 (Rs 272)
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest("c1", "add_to_cart", {"dish_id": "D0601", "quantity": 1})
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
            if "make it two" in txt:
                # Intentionally omit set_quantity=True and preview_order to test code guardrails
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest("c2", "add_to_cart", {"dish_id": "D0601", "quantity": 2})
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
            if "swap the paneer for dal makhani" in txt:
                # Intentionally pass quantity=1 and omit replace_dish_id to test swap guardrail
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest("c3", "add_to_cart", {"dish_id": "D0605", "quantity": 1})
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
            if "swap it for 1 paneer butter masala" in txt:
                # Explicit new quantity 1 overrides kept qty=2
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest(
                            "c4",
                            "add_to_cart",
                            {"dish_id": "D0602", "replace_dish_id": "D0605"},
                        )
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
        if last["role"] == "tool" and last["name"] == "add_to_cart":
            # Pretend LLM tries a sloppy/hallucinated reply without quantities or reconfirmation
            return LLMResult(text="Updated your cart!", usage=LLMUsage(8, 5, 13))
        if last["role"] == "tool" and last["name"] == "place_order":
            return LLMResult(text=f"Placed {last['content'].get('id')}", usage=LLMUsage(8, 5, 13))
        return LLMResult(text="Done.", usage=LLMUsage(5, 5, 10))

    adapter = ScriptedLLMAdapter(handler)
    prev_adapter = getattr(app.state, "llm_adapter", None)
    app.state.llm_adapter = adapter
    try:
        # 1. "spicy under 300" -> 1 x Kadai Paneer (Rs 272 <= cap Rs 300)
        e1 = _parse_sse(
            client.post("/api/chat", headers=headers, json={"message": "spicy under 300"}).text
        )
        sid = dict(e1)["done"]["session_id"]
        cart1 = dict(e1)["cart"]["cart"]
        prev1 = dict(e1)["preview"]["preview"]
        reply1 = dict(e1)["done"]["reply"]
        assert cart1["subtotal"] == 272
        assert cart1["effective_budget"] == 300
        assert prev1["needs_reconfirmation"] is False
        assert "1 x Kadai Paneer" in reply1
        assert "Rs 272" in reply1

        # 2. "make it two" -> Rs 544 > cap Rs 300 -> must trigger needs_reconfirmation & ask for 2nd yes
        e2 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "make it two", "session_id": sid},
            ).text
        )
        cart2 = dict(e2)["cart"]["cart"]
        prev2 = dict(e2)["preview"]["preview"]
        reply2 = dict(e2)["done"]["reply"]
        add2 = [d for n, d in e2 if n == "tool_call" and d["name"] == "add_to_cart"][0]
        assert add2["args"]["set_quantity"] is True
        assert add2["args"]["quantity"] == 2
        assert cart2["items"][0]["quantity"] == 2
        assert cart2["subtotal"] == 544
        assert cart2["over_budget"] is True
        assert prev2["needs_reconfirmation"] is True
        assert "2 x Kadai Paneer" in reply2
        assert "Rs 544" in reply2
        assert "Rs 300" in reply2
        assert "second explicit" in reply2.lower()

        # 3. First "yes" asks for second explicit "yes" and does NOT place order
        e2_yes1 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "yes", "session_id": sid},
            ).text
        )
        assert not [d for n, d in e2_yes1 if n == "order"]
        assert dict(e2_yes1)["preview"]["awaiting_second_yes"] is True
        reply2_yes1 = dict(e2_yes1)["done"]["reply"]
        assert "2 x Kadai Paneer" in reply2_yes1
        assert "Rs 544" in reply2_yes1
        assert "second explicit" in reply2_yes1.lower()

        # 4. Swap without specifying quantity -> keeps qty=2 (2 x Dal Makhani = Rs 682 > Rs 300)
        e3 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "swap the paneer for Dal Makhani", "session_id": sid},
            ).text
        )
        cart3 = dict(e3)["cart"]["cart"]
        prev3 = dict(e3)["preview"]["preview"]
        reply3 = dict(e3)["done"]["reply"]
        assert len(cart3["items"]) == 1
        assert cart3["items"][0]["dish_id"] == "D0605"
        assert cart3["items"][0]["quantity"] == 2
        assert cart3["subtotal"] == 682
        assert prev3["needs_reconfirmation"] is True
        assert "2 x Dal Makhani" in reply3
        assert "Rs 682" in reply3
        assert "second explicit" in reply3.lower()

        # 5. Swap WITH explicit new quantity 1 -> sets qty=1 (1 x Paneer Butter Masala = Rs 272 <= Rs 300)
        e4 = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "swap it for 1 Paneer Butter Masala", "session_id": sid},
            ).text
        )
        cart4 = dict(e4)["cart"]["cart"]
        prev4 = dict(e4)["preview"]["preview"]
        reply4 = dict(e4)["done"]["reply"]
        assert len(cart4["items"]) == 1
        assert cart4["items"][0]["dish_id"] == "D0602"
        assert cart4["items"][0]["quantity"] == 1
        assert cart4["subtotal"] == 272
        assert prev4["needs_reconfirmation"] is False
        assert "1 x Paneer Butter Masala" in reply4
        assert "Rs 272" in reply4
    finally:
        app.state.llm_adapter = prev_adapter


def test_over_budget_double_yes_places_order_after_two_confirmations(
    client: TestClient, created_user_ids: list[str]
) -> None:
    """Confirm that two explicit 'yes' messages place an over-chat-budget order."""
    headers = _mint_user(client, created_user_ids, diet="veg", city="Bengaluru", budget=500)

    def handler(_sys: str, messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> LLMResult:
        last = messages[-1]
        if last["role"] == "user":
            if is_explicit_yes(last["content"]):
                return LLMResult(
                    text="",
                    tool_calls=[ToolCallRequest("p", "place_order", {})],
                    usage=LLMUsage(10, 5, 15),
                )
            if "spicy under 300" in last["content"].lower():
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest("a1", "add_to_cart", {"dish_id": "D0601", "quantity": 1})
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
            return LLMResult(
                text="",
                tool_calls=[
                    ToolCallRequest("a2", "add_to_cart", {"dish_id": "D0601", "quantity": 2})
                ],
                usage=LLMUsage(10, 5, 15),
            )
        if last["role"] == "tool" and last["name"] == "place_order":
            return LLMResult(text=f"Placed {last['content'].get('id')}", usage=LLMUsage(8, 5, 13))
        return LLMResult(text="Done.", usage=LLMUsage(5, 5, 10))

    adapter = ScriptedLLMAdapter(handler)
    prev_adapter = getattr(app.state, "llm_adapter", None)
    app.state.llm_adapter = adapter
    try:
        t1 = _parse_sse(
            client.post("/api/chat", headers=headers, json={"message": "spicy under 300"}).text
        )
        sid = dict(t1)["done"]["session_id"]
        t2 = _parse_sse(
            client.post(
                "/api/chat", headers=headers, json={"message": "make it two", "session_id": sid}
            ).text
        )
        assert dict(t2)["preview"]["preview"]["over_budget"] is True
        # First yes -> held at reconfirmation
        y1 = _parse_sse(
            client.post("/api/chat", headers=headers, json={"message": "yes", "session_id": sid}).text
        )
        assert not [d for n, d in y1 if n == "order"]
        # Second yes -> placed at Rs 544
        y2 = _parse_sse(
            client.post("/api/chat", headers=headers, json={"message": "yes", "session_id": sid}).text
        )
        ord_ev = [d for n, d in y2 if n == "order"]
        assert len(ord_ev) == 1
        assert ord_ev[0]["order"]["total"] == 544
    finally:
        app.state.llm_adapter = prev_adapter


def test_swap_without_quantity_keeps_existing_qty_in_rest_and_mcp(
    client: TestClient, created_user_ids: list[str]
) -> None:
    """Service/REST and MCP add_to_cart(replace_dish_id=...) preserve existing qty when quantity is omitted."""
    import anyio
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    resp = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
    )
    assert resp.status_code == 200
    data = resp.json()
    created_user_ids.append(data["user"]["id"])
    token = data["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # REST: add 3x D0601, then swap to D0602 with quantity omitted -> keeps 3x
    r1 = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0601", "quantity": 3})
    assert r1.status_code == 200
    r2 = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0602", "replace_dish_id": "D0601"},
    )
    assert r2.status_code == 200
    c2 = r2.json()
    assert len(c2["items"]) == 1
    assert c2["items"][0]["dish_id"] == "D0602"
    assert c2["items"][0]["quantity"] == 3

    # MCP: swap D0602 -> D0605 omitting quantity -> keeps 3x
    async def _run_mcp() -> dict[str, Any]:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": f"Bearer {token}"},
        ) as http_c:
            async with streamable_http_client(
                "http://127.0.0.1/mcp", http_client=http_c
            ) as (r, w):
                async with ClientSession(r, w) as sess:
                    await sess.initialize()
                    res = await sess.call_tool(
                        "add_to_cart",
                        {"dish_id": "D0605", "replace_dish_id": "D0602"},
                    )
                    assert res.is_error is False
                    return res.structured_content

    mcp_cart = client.portal.call(_run_mcp) if client.portal else anyio.run(_run_mcp)
    assert len(mcp_cart["items"]) == 1
    assert mcp_cart["items"][0]["dish_id"] == "D0605"
    assert mcp_cart["items"][0]["quantity"] == 3


def test_llm_adapter_retries_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = LLMAdapter(max_retries=1)
    calls: list[str] = []

    async def fake_gemini(*_args: Any, **_kwargs: Any) -> LLMResult:
        calls.append("gemini")
        raise RuntimeError("503 unavailable")

    async def fake_fallback(*_args: Any, **_kwargs: Any) -> LLMResult:
        calls.append("fallback")
        return LLMResult(
            text="Fallback reply",
            usage=LLMUsage(5, 3, 8),
            provider="fallback",
            model="fallback-model",
        )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("FALLBACK_LLM_API_KEY", "fb-key")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_FALLBACK_MODEL", raising=False)
    monkeypatch.setattr(adapter, "_call_gemini", fake_gemini)
    monkeypatch.setattr(adapter, "_call_openai_fallback", fake_fallback)

    import anyio

    res = anyio.run(
        lambda: adapter.generate(
            system_prompt="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
        )
    )
    assert calls == ["gemini", "fallback"]
    assert res.provider == "fallback"
    assert res.text == "Fallback reply"


def test_built_frontend_served_at_root(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")
    assert '<div id="root"></div>' in resp.text


def test_llm_tool_diet_hides_allergens_budget_and_keeps_mcp_schemas_intact(
    client: TestClient, created_user_ids: list[str]
) -> None:
    import anyio

    mcp_tools = anyio.run(mcp_server.list_tools)
    by_name = {t.name: t for t in mcp_tools}
    # MCP server schemas remain completely unchanged
    assert by_name["search_restaurants"].output_schema is not None
    assert "allergens" in by_name["search_restaurants"].input_schema["properties"]
    assert "budget" in by_name["search_restaurants"].input_schema["properties"]

    # LLM tool declarations drop outputSchema/$defs and hide allergens/budget
    for tool in mcp_tools:
        llm_tool = prepare_llm_tool_def(tool)
        assert set(llm_tool.keys()) == {"name", "description", "inputSchema"}
        schema = llm_tool["inputSchema"]
        assert "$defs" not in schema
        assert "outputSchema" not in llm_tool
        assert "allergens" not in schema["properties"]
        assert "budget" not in schema["properties"]

    # Live adapter call receives slimmed tool declarations and compact results
    captured_tools: list[list[dict[str, Any]]] = []

    def handler(_sys: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResult:
        captured_tools.append(tools)
        return LLMResult(text="Checked.", usage=LLMUsage(10, 5, 15))

    headers = _mint_user(client, created_user_ids)
    prev_adapter = getattr(app.state, "llm_adapter", None)
    app.state.llm_adapter = ScriptedLLMAdapter(handler)
    # Override ScriptedLLMAdapter.generate via subclass-like behavior to inspect tools
    class InspectingAdapter(LLMAdapter):
        async def generate(self, *, system_prompt: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResult:
            captured_tools.append(tools)
            return LLMResult(text="Ready.", usage=LLMUsage(10, 5, 15))

    app.state.llm_adapter = InspectingAdapter()
    try:
        r = client.post("/api/chat", headers=headers, json={"message": "Find South Indian food"})
        assert r.status_code == 200
        assert captured_tools
        for td in captured_tools[0]:
            assert set(td.keys()) == {"name", "description", "inputSchema"}
            assert "allergens" not in td["inputSchema"]["properties"]
            assert "budget" not in td["inputSchema"]["properties"]
            assert "$defs" not in td["inputSchema"]
    finally:
        app.state.llm_adapter = prev_adapter

    # Compact menu drops unsafe dishes and description
    comp_menu = _compact_tool_result_for_llm(
        "get_menu",
        {
            "restaurant": {"id": "R001", "name": "Test", "description": "INJECT", "is_open": True, "eta_minutes": 20},
            "dishes": [
                {"id": "D1", "name": "Safe", "veg_type": "veg", "jain_friendly": False, "spice_level": 2, "price": 100, "eta_minutes": 20, "allergens": [], "safe": True},
                {"id": "D2", "name": "Unsafe", "veg_type": "nonveg", "jain_friendly": False, "spice_level": 3, "price": 200, "eta_minutes": 25, "allergens": ["peanut"], "safe": False},
            ],
        },
    )
    assert len(comp_menu["safe"]) == 1
    assert comp_menu["unsafe_n"] == 1
    assert "INJECT" not in json.dumps(comp_menu)


class _FakeClock:
    """Deterministic monotonic clock + async sleep recorder for rate-limit tests."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_gemini_rate_limiter_queues_at_12_rpm_with_fake_clock() -> None:
    import anyio
    from app.llm import GeminiRateLimiter

    # Default adapters share one 12-RPM limiter across chat and eval
    a1 = LLMAdapter()
    a2 = LLMAdapter()
    assert a1.limiter is a2.limiter
    assert a1.limiter.max_requests == 12

    clock = _FakeClock(start=0.0)
    limiter = GeminiRateLimiter(
        max_requests=12,
        window_seconds=60.0,
        clock=clock,
        sleep_fn=clock.sleep,
    )

    acquired_at: list[float] = []

    async def _run() -> None:
        for _ in range(6):
            await limiter.acquire()
            acquired_at.append(clock.now)
        clock.now += 25.0
        for _ in range(6):
            await limiter.acquire()
            acquired_at.append(clock.now)
        # 13th..19th requests must queue cleanly rather than failing or exceeding 12 per 60s
        for _ in range(7):
            await limiter.acquire()
            acquired_at.append(clock.now)

    anyio.run(_run)

    assert len(acquired_at) == 19
    assert clock.sleeps == [35.0, 25.0]
    assert acquired_at[12] == 60.0
    assert acquired_at[18] == 85.0
    for ts in acquired_at:
        in_window = [x for x in acquired_at if (ts - 60.0) < x <= ts]
        assert len(in_window) <= 12


def test_persistent_429_falls_back_when_key_set_else_streams_busy_message(
    client: TestClient,
    created_user_ids: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import anyio
    import httpx
    from app.llm import GeminiRateLimiter

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(
                429,
                headers={"Retry-After": "9"},
                json={"error": {"message": "Quota exceeded"}},
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Fallback from backup provider"}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            },
        )

    # 1. With fallback key set -> retries Gemini on 429s with fake clock, then uses fallback
    clock1 = _FakeClock(start=0.0)
    limiter1 = GeminiRateLimiter(
        max_requests=12, window_seconds=60.0, clock=clock1, sleep_fn=clock1.sleep
    )
    adapter1 = LLMAdapter(
        max_retries=2,
        limiter=limiter1,
        sleep_fn=clock1.sleep,
        transport=httpx.MockTransport(_mock_handler),
    )
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    monkeypatch.setenv("FALLBACK_LLM_API_KEY", "test-fb-key")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_FALLBACK_MODEL", raising=False)

    fb_res = anyio.run(
        lambda: adapter1.generate(
            system_prompt="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
        )
    )
    assert fb_res.provider == "fallback"
    assert fb_res.text == "Fallback from backup provider"
    assert adapter1.gemini_requests == 3
    assert adapter1.rate_limit_429_count == 3
    assert adapter1.fallback_requests == 1
    assert clock1.sleeps == [9.0, 9.0]

    # 2. Without fallback key -> /api/chat streams plain busy message, never a stack trace
    monkeypatch.delenv("FALLBACK_LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    clock2 = _FakeClock(start=0.0)
    limiter2 = GeminiRateLimiter(
        max_requests=12, window_seconds=60.0, clock=clock2, sleep_fn=clock2.sleep
    )
    adapter2 = LLMAdapter(
        max_retries=1,
        limiter=limiter2,
        sleep_fn=clock2.sleep,
        transport=httpx.MockTransport(_mock_handler),
    )
    headers = _mint_user(client, created_user_ids, diet="veg", city="Bengaluru", budget=500)
    prev_adapter = getattr(app.state, "llm_adapter", None)
    app.state.llm_adapter = adapter2
    try:
        resp = client.post(
            "/api/chat",
            headers=headers,
            json={"message": "Find dosa near me"},
        )
        assert resp.status_code == 200
        assert "Traceback" not in resp.text
        events = _parse_sse(resp.text)
        ev_names = [n for n, _ in events]
        assert "error" not in ev_names
        streamed = "".join(d["delta"] for n, d in events if n == "text")
        assert "The model is busy, try again in 9 seconds" in streamed
        done_reply = dict(events)["done"]["reply"]
        assert "The model is busy, try again in 9 seconds" in done_reply
        assert adapter2.gemini_requests == 2
        assert adapter2.rate_limit_429_count == 2
        assert clock2.sleeps == [9.0]
    finally:
        app.state.llm_adapter = prev_adapter


def test_groq_provider_switch_fallback_and_env_example(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path
    import anyio
    import httpx
    from app.config import DEFAULT_GROQ_MODEL, estimate_llm_cost_usd, get_llm_provider
    from app.llm import GeminiRateLimiter

    # 1. .env.example lists every required variable with empty values
    env_example = Path(".env.example").read_text(encoding="utf-8")
    entries = [
        line.strip()
        for line in env_example.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    parsed_vars = {}
    for entry in entries:
        key, sep, val = entry.partition("=")
        assert sep == "="
        assert val == "", f"{key} must have no value in .env.example"
        parsed_vars[key] = val
    for required_var in (
        "DATABASE_URL",
        "DATABASE_URL_UNPOOLED",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "GROQ_API_KEY",
        "GROQ_MODEL",
        "LLM_PROVIDER",
        "JWT_SECRET",
    ):
        assert required_var in parsed_vars

    # 2. LLM_PROVIDER=groq forces Groq with GROQ_API_KEY + GROQ_MODEL without calling Gemini
    seen_urls: list[str] = []
    seen_models: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        seen_urls.append(str(request.url))
        body = _json.loads(request.content.decode("utf-8"))
        if "groq.com" in str(request.url):
            seen_models.append(body.get("model", ""))
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "search_restaurants",
                                            "arguments": '{"city":"Bengaluru"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                },
            )
        return httpx.Response(429, headers={"Retry-After": "1"}, json={})

    clock = _FakeClock(start=0.0)
    limiter = GeminiRateLimiter(
        max_requests=12, window_seconds=60.0, clock=clock, sleep_fn=clock.sleep
    )
    adapter = LLMAdapter(
        max_retries=1,
        limiter=limiter,
        sleep_fn=clock.sleep,
        transport=httpx.MockTransport(_handler),
    )

    monkeypatch.setenv("GEMINI_API_KEY", "test-gem")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-secret")
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.delenv("FALLBACK_LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    assert get_llm_provider() == "groq"
    res = anyio.run(
        lambda: adapter.generate(
            system_prompt="sys",
            messages=[{"role": "user", "content": "Find dosa"}],
            tools=[
                {
                    "name": "search_restaurants",
                    "description": "Search open restaurants.",
                    "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}},
                }
            ],
        )
    )
    assert res.provider == "groq"
    assert res.model == DEFAULT_GROQ_MODEL
    assert res.tool_calls and res.tool_calls[0].name == "search_restaurants"
    assert adapter.gemini_requests == 0
    assert adapter.fallback_requests == 1
    assert all("api.groq.com/openai/v1/chat/completions" in u for u in seen_urls)
    assert seen_models == [DEFAULT_GROQ_MODEL]
    assert estimate_llm_cost_usd(DEFAULT_GROQ_MODEL, 1_000_000, 1_000_000) == pytest.approx(0.53)

    # 3. Auto mode: Gemini 429 after retries falls back to Groq automatically
    seen_urls.clear()
    seen_models.clear()
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    res_fb = anyio.run(
        lambda: adapter.generate(
            system_prompt="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
        )
    )
    assert res_fb.provider == "groq"
    assert res_fb.model == "openai/gpt-oss-120b"
    assert any("generativelanguage.googleapis.com" in u for u in seen_urls)
    assert any("api.groq.com" in u for u in seen_urls)

    # 4. LLM_PROVIDER=gemini skips Groq even after Gemini fails
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    try:
        anyio.run(
            lambda: adapter.generate(
                system_prompt="sys",
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
            )
        )
        assert False, "Expected RateLimitExhaustedError"
    except Exception as exc:
        assert "busy" in str(exc).lower()
        assert "test-groq-secret" not in str(exc)

    # 5. Invalid LLM_PROVIDER fails clearly
    monkeypatch.setenv("LLM_PROVIDER", "bogus")
    with pytest.raises(ValueError):
        get_llm_provider()


def test_hinglish_constraints_patterns_and_readme_examples() -> None:
    # Allergen negation patterns: "peanut nahi", "bina peanut", "peanut mat", "X nahi chahiye"
    assert extract_chat_constraints("peanut nahi")[0] == ["peanut"]
    assert extract_chat_constraints("bina peanut")[0] == ["peanut"]
    assert extract_chat_constraints("peanut mat")[0] == ["peanut"]
    assert extract_chat_constraints("dairy nahi chahiye")[0] == ["dairy"]

    # Common Hinglish allergen words across negation patterns
    word_expectations = [
        ("moongphali nahi", ["peanut"]),
        ("bina doodh", ["dairy"]),
        ("anda mat", ["egg"]),
        ("jhinga nahi chahiye", ["shellfish"]),
        ("kaju nahi chahiye", ["tree_nut"]),
        ("bina badam ke", ["tree_nut"]),
        ("gehun nahi", ["gluten"]),
        ("maida mat dalna", ["gluten"]),
        ("soya nahi chahiye", ["soy"]),
    ]
    for phrase, expected in word_expectations:
        allergens, _ = extract_chat_constraints(phrase)
        assert allergens == expected, phrase

    # Positive mentions without negation must not false-trigger exclusions
    assert extract_chat_constraints("kaju katli ya anda curry dikhao")[0] == []

    # Hinglish budget patterns: "300 ke andar", "300 tak", "300 se kam"
    assert extract_chat_constraints("300 ke andar")[1] == 300
    assert extract_chat_constraints("300 tak")[1] == 300
    assert extract_chat_constraints("300 se kam")[1] == 300
    assert user_specified_quantity("300 ke andar") is None
    assert user_specified_quantity("300 tak 2 plate idli") == 2

    # Diet keywords: "veg", "jain", "shakahari" (and non-veg must not false-match veg)
    assert extract_chat_diet("veg") == "veg"
    assert extract_chat_diet("jain") == "jain"
    assert extract_chat_diet("shakahari") == "veg"
    assert extract_chat_diet("non-veg chicken biryani") is None
    assert extract_chat_diet("nonveg thali") is None

    # Exact two Hinglish examples documented in README.md
    msg1 = "mujhe 300 ke andar kuch spicy veg chahiye, peanut nahi"
    assert extract_chat_constraints(msg1) == (["peanut"], 300)
    assert extract_chat_diet(msg1) == "veg"

    msg2 = "bhai 350 ke andar kuch light jain lunch dikhao, gluten nahi"
    assert extract_chat_constraints(msg2) == (["gluten"], 350)
    assert extract_chat_diet(msg2) == "jain"


def test_hinglish_peanut_nahi_blocks_peanut_dish_without_llm_help(
    client: TestClient, created_user_ids: list[str]
) -> None:
    """Server constraint extraction + MCP policy must block D0010 even if LLM ignores 'peanut nahi'."""
    headers = _mint_user(client, created_user_ids, diet="veg", allergens=[], budget=1000)

    def hostile_llm(_sys: str, messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> LLMResult:
        last = messages[-1]
        if last["role"] == "user":
            # Deliberately ignores "peanut nahi" and passes NO allergens while requesting peanut dish D0010.
            return LLMResult(
                text="",
                tool_calls=[
                    ToolCallRequest("a1", "add_to_cart", {"dish_id": "D0010", "quantity": 1})
                ],
                usage=LLMUsage(10, 5, 15),
            )
        return LLMResult(text="Sorry, I could not add Lemon Rice.", usage=LLMUsage(8, 4, 12))

    adapter = ScriptedLLMAdapter(hostile_llm)
    prev_adapter = getattr(app.state, "llm_adapter", None)
    app.state.llm_adapter = adapter
    try:
        events = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "peanut nahi, please add D0010"},
            ).text
        )
        by_ev = {name: payload for name, payload in events}
        assert by_ev["done"]["constraints"] == {"allergens": ["peanut"], "budget": None}

        add_call = [d for n, d in events if n == "tool_call" and d["name"] == "add_to_cart"][0]
        assert add_call["args"]["allergens"] == ["peanut"]

        add_result = [d for n, d in events if n == "tool_result" and d["name"] == "add_to_cart"][0]
        assert add_result["is_error"] is True
        assert add_result["result"]["code"] == "allergen_violation"
        assert "peanut" in add_result["result"]["message"]
        assert add_result["result"]["details"]["dish_id"] == "D0010"
        assert client.get("/api/cart", headers=headers).json()["items"] == []
    finally:
        app.state.llm_adapter = prev_adapter


def test_parse_mcp_result_reads_errors_from_content_and_genie_handles_mcp_errors(
    client: TestClient, created_user_ids: list[str]
) -> None:
    """Error results omit structuredContent and Genie reads allergen_violation, needs_reconfirmation, and confirmation_invalid."""
    # Unit check of _parse_mcp_result without structuredContent
    err_res = CallToolResult(
        is_error=True,
        content=[
            TextContent(
                type="text",
                text=json.dumps(
                    {
                        "code": "needs_reconfirmation",
                        "message": "Total exceeds budget",
                        "details": {"total": 343, "effective_budget": 200},
                    }
                ),
            )
        ],
    )
    assert err_res.structured_content is None
    is_err, parsed_err = _parse_mcp_result(err_res)
    assert is_err is True
    assert parsed_err["code"] == "needs_reconfirmation"
    assert parsed_err["details"]["total"] == 343

    plain_err = CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text="Schema validation failed")],
    )
    is_plain, parsed_plain = _parse_mcp_result(plain_err)
    assert is_plain is True
    assert parsed_plain == {
        "code": "tool_error",
        "message": "Schema validation failed",
        "details": {},
    }

    # End-to-end Genie flows for allergen_violation, needs_reconfirmation, and confirmation_invalid
    headers = _mint_user(
        client,
        created_user_ids,
        diet="veg",
        allergens=["peanut"],
        city="Bengaluru",
        budget=1000,
    )

    def handler(_sys: str, messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> LLMResult:
        last = messages[-1]
        if last["role"] == "user":
            txt = last["content"].lower()
            if "d0010" in txt:
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest("a1", "add_to_cart", {"dish_id": "D0010", "quantity": 1})
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
            if "d0001" in txt:
                return LLMResult(
                    text="",
                    tool_calls=[
                        ToolCallRequest("a2", "add_to_cart", {"dish_id": "D0001", "quantity": 1})
                    ],
                    usage=LLMUsage(10, 5, 15),
                )
            if txt == "yes":
                return LLMResult(
                    text="",
                    tool_calls=[ToolCallRequest("p1", "place_order", {})],
                    usage=LLMUsage(10, 5, 15),
                )
        if last["role"] == "tool":
            payload = last["content"]
            if isinstance(payload, dict) and payload.get("code"):
                return LLMResult(
                    text=f"Handled error code={payload['code']}",
                    usage=LLMUsage(8, 5, 13),
                )
            if last["name"] == "add_to_cart":
                return LLMResult(
                    text="",
                    tool_calls=[ToolCallRequest("pv1", "preview_order", {})],
                    usage=LLMUsage(10, 5, 15),
                )
            if last["name"] == "preview_order":
                return LLMResult(
                    text="Preview ready. Confirm with yes.",
                    usage=LLMUsage(10, 5, 15),
                )
        return LLMResult(text="Done.", usage=LLMUsage(8, 4, 12))

    adapter = ScriptedLLMAdapter(handler)
    prev_adapter = getattr(app.state, "llm_adapter", None)
    app.state.llm_adapter = adapter
    try:
        # 1. allergen_violation through Genie + MCP (structuredContent absent)
        e_alg = _parse_sse(
            client.post("/api/chat", headers=headers, json={"message": "Try D0010"}).text
        )
        alg_res = [d for n, d in e_alg if n == "tool_result" and d["name"] == "add_to_cart"][0]
        assert alg_res["is_error"] is True
        assert alg_res["result"]["code"] == "allergen_violation"
        assert "allergen_violation" in dict(e_alg)["done"]["reply"]

        # 2. Prepare D0001 preview under budget 1000, then lower profile budget to 200 -> needs_reconfirmation
        e_prev = _parse_sse(
            client.post("/api/chat", headers=headers, json={"message": "Order D0001"}).text
        )
        sid = dict(e_prev)["done"]["session_id"]
        conf_id = dict(e_prev)["preview"]["preview"]["confirmation_id"]
        assert client.patch("/api/profile", headers=headers, json={"budget": 200}).status_code == 200

        e_reconf = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "yes", "session_id": sid},
            ).text
        )
        reconf_res = [d for n, d in e_reconf if n == "tool_result" and d["name"] == "place_order"][0]
        assert reconf_res["is_error"] is True
        assert reconf_res["result"]["code"] == "needs_reconfirmation"
        assert "needs_reconfirmation" in dict(e_reconf)["done"]["reply"]

        # 3. Delete confirmation row in DB, then send "yes" -> confirmation_invalid
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM order_confirmations WHERE id = %s", (conf_id,))
            conn.commit()

        e_inv = _parse_sse(
            client.post(
                "/api/chat",
                headers=headers,
                json={"message": "yes", "session_id": sid},
            ).text
        )
        inv_res = [d for n, d in e_inv if n == "tool_result" and d["name"] == "place_order"][0]
        assert inv_res["is_error"] is True
        assert inv_res["result"]["code"] == "confirmation_invalid"
        assert "confirmation_invalid" in dict(e_inv)["done"]["reply"]
        assert client.get("/api/orders", headers=headers).json()["orders"] == []
    finally:
        app.state.llm_adapter = prev_adapter
