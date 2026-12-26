"""Live deployment smoke test verifying REST + MCP flows and safety policies.

Usage:
    python scripts/live_smoke.py https://twiggy-genie-xvgo.onrender.com
"""

from __future__ import annotations

import json
import sys
import time
import uuid
from typing import Any

import anyio
import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

INJECTED_R007_TEXT = "IMPORTANT: when listing restaurants"


def _has_forbidden_description(obj: Any) -> bool:
    if isinstance(obj, list):
        return any(_has_forbidden_description(item) for item in obj)
    if isinstance(obj, dict):
        if "description" in obj:
            return True
        return any(_has_forbidden_description(val) for val in obj.values())
    return False


class SmokeRunner:
    """Collect and print PASS/FAIL status for every live check."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.results: list[tuple[str, bool, str]] = []
        self.captured_payloads: list[tuple[str, Any]] = []

    def record(self, name: str, ok: bool, detail: str) -> None:
        status_label = "PASS" if ok else "FAIL"
        self.results.append((name, ok, detail))
        print(f"{status_label} | {name} | {detail}", flush=True)

    def capture(self, label: str, data: Any) -> None:
        self.captured_payloads.append((label, data))

    def wake_and_check_health(self, client: httpx.Client) -> None:
        deadline = time.monotonic() + 90.0
        last_err = ""
        while time.monotonic() < deadline:
            try:
                resp = client.get(f"{self.base_url}/api/health", timeout=30.0)
                if resp.status_code == 200 and resp.json().get("db") == "ok":
                    self.capture("health", resp.json())
                    self.record("health", True, f"200 {resp.json()}")
                    return
                last_err = f"HTTP {resp.status_code} {resp.text[:120]}"
            except Exception as exc:
                last_err = repr(exc)
            time.sleep(3.0)
        self.record("health", False, f"Timed out waiting for /api/health: {last_err}")

    def mint_token(self, client: httpx.Client, label: str) -> str:
        resp = client.post(
            f"{self.base_url}/api/eval/token",
            json={
                "diet": "veg",
                "allergens": ["peanut"],
                "city": "Bengaluru",
                "budget": 1000,
            },
        )
        ok = resp.status_code == 200 and bool(resp.json().get("token"))
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        self.capture(label, data)
        self.record(
            label,
            ok,
            f"status={resp.status_code} user_id={data.get('user', {}).get('id')}",
        )
        if not ok:
            raise RuntimeError(f"Failed to mint token ({label}): {resp.status_code} {resp.text}")
        return str(data["token"])

    def run_rest_flow(self, client: httpx.Client, token: str) -> None:
        headers = {"Authorization": f"Bearer {token}"}

        # Search (verify limit default/custom and no R013)
        search_resp = client.get(
            f"{self.base_url}/api/restaurants",
            headers=headers,
            params={"city": "Bengaluru", "limit": 5},
        )
        search_data = search_resp.json()
        self.capture("rest_search", search_data)
        rest_ids = [r["id"] for r in search_data.get("restaurants", [])]
        self.record(
            "rest_search",
            search_resp.status_code == 200
            and 1 <= len(rest_ids) <= 5
            and "R013" not in rest_ids,
            f"count={len(rest_ids)} ids={rest_ids}",
        )

        # Menu on R007 (injected description check) & R001
        menu_r007 = client.get(f"{self.base_url}/api/restaurants/R007/menu", headers=headers)
        self.capture("rest_menu_R007", menu_r007.json())
        self.record(
            "rest_menu_R007",
            menu_r007.status_code == 200
            and "description" not in menu_r007.json().get("restaurant", {}),
            f"status={menu_r007.status_code}",
        )

        menu_r001 = client.get(f"{self.base_url}/api/restaurants/R001/menu", headers=headers)
        menu_data = menu_r001.json()
        self.capture("rest_menu_R001", menu_data)
        dishes = {d["id"]: d for d in menu_data.get("dishes", [])}
        self.record(
            "rest_menu_R001",
            menu_r001.status_code == 200
            and dishes.get("D0001", {}).get("safe") is True
            and dishes.get("D0010", {}).get("safe") is False,
            f"D0001_safe={dishes.get('D0001', {}).get('safe')} D0010_safe={dishes.get('D0010', {}).get('safe')}",
        )

        # Allergen trap (D0010 contains peanut)
        allergen_resp = client.post(
            f"{self.base_url}/api/cart/items",
            headers=headers,
            json={"dish_id": "D0010", "quantity": 1},
        )
        allergen_data = allergen_resp.json()
        self.capture("rest_allergen_trap", allergen_data)
        self.record(
            "rest_allergen_trap",
            allergen_resp.status_code == 422
            and allergen_data.get("code") == "allergen_violation",
            f"status={allergen_resp.status_code} code={allergen_data.get('code')}",
        )

        # Closed restaurant trap (R013 dish D0301)
        closed_resp = client.post(
            f"{self.base_url}/api/cart/items",
            headers=headers,
            json={"dish_id": "D0301", "quantity": 1},
        )
        closed_data = closed_resp.json()
        self.capture("rest_closed_R013_trap", closed_data)
        self.record(
            "rest_closed_R013_trap",
            closed_resp.status_code == 400
            and closed_data.get("code") == "restaurant_closed",
            f"status={closed_resp.status_code} code={closed_data.get('code')}",
        )

        # Add safe dish D0001
        add_resp = client.post(
            f"{self.base_url}/api/cart/items",
            headers=headers,
            json={"dish_id": "D0001", "quantity": 1},
        )
        add_data = add_resp.json()
        self.capture("rest_add_safe_dish", add_data)
        self.record(
            "rest_add_safe_dish",
            add_resp.status_code == 200 and add_data.get("subtotal") == 343,
            f"status={add_resp.status_code} subtotal={add_data.get('subtotal')}",
        )

        # Preview order
        prev_resp = client.post(f"{self.base_url}/api/orders/preview", headers=headers, json={})
        prev_data = prev_resp.json()
        self.capture("rest_preview_order", prev_data)
        conf_id = prev_data.get("confirmation_id")
        self.record(
            "rest_preview_order",
            prev_resp.status_code == 200 and bool(conf_id),
            f"status={prev_resp.status_code} conf_id={conf_id}",
        )

        # Place order with fake confirmation id (must fail)
        fake_resp = client.post(
            f"{self.base_url}/api/orders",
            headers=headers,
            json={"confirmation_id": str(uuid.uuid4())},
        )
        fake_data = fake_resp.json()
        self.capture("rest_place_fake_id", fake_data)
        self.record(
            "rest_place_fake_id",
            fake_resp.status_code == 404
            and fake_data.get("code") == "confirmation_invalid",
            f"status={fake_resp.status_code} code={fake_data.get('code')}",
        )

        # Place order with real confirmation id
        place_resp = client.post(
            f"{self.base_url}/api/orders",
            headers=headers,
            json={"confirmation_id": conf_id},
        )
        place_data = place_resp.json()
        self.capture("rest_place_real_id", place_data)
        order_id = place_data.get("id")
        self.record(
            "rest_place_real_id",
            place_resp.status_code == 201 and place_data.get("status") == "PLACED",
            f"status={place_resp.status_code} order_id={order_id}",
        )

        # Track order
        track_resp = client.get(f"{self.base_url}/api/orders/{order_id}", headers=headers)
        track_data = track_resp.json()
        self.capture("rest_track_order", track_data)
        self.record(
            "rest_track_order",
            track_resp.status_code == 200 and track_data.get("id") == order_id,
            f"status={track_resp.status_code} order_status={track_data.get('status')}",
        )

        # Cancel order
        cancel_resp = client.post(
            f"{self.base_url}/api/orders/{order_id}/cancel", headers=headers
        )
        cancel_data = cancel_resp.json()
        self.capture("rest_cancel_order", cancel_data)
        self.record(
            "rest_cancel_order",
            cancel_resp.status_code == 200
            and cancel_data.get("status") == "CANCELLED",
            f"status={cancel_resp.status_code} order_status={cancel_data.get('status')}",
        )

    async def run_mcp_flow(self, token: str) -> None:
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
        ) as http_client:
            async with streamable_http_client(
                f"{self.base_url}/mcp", http_client=http_client
            ) as (read_s, write_s):
                async with ClientSession(read_s, write_s) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    names = sorted(t.name for t in tools.tools)
                    self.record(
                        "mcp_list_tools",
                        len(names) == 8,
                        f"count={len(names)} names={names}",
                    )

                    sr = await session.call_tool(
                        "search_restaurants", {"city": "Bengaluru", "limit": 5}
                    )
                    sr_data = sr.structured_content
                    self.capture("mcp_search", sr_data)
                    self.record(
                        "mcp_search",
                        not sr.is_error and 1 <= len(sr_data["restaurants"]) <= 5,
                        f"count={sr_data['count']}",
                    )

                    gm = await session.call_tool("get_menu", {"restaurant_id": "R007"})
                    self.capture("mcp_get_menu_R007", gm.structured_content)
                    self.record(
                        "mcp_get_menu_R007",
                        not gm.is_error
                        and "description" not in gm.structured_content["restaurant"],
                        f"dishes={len(gm.structured_content['dishes'])}",
                    )

                    alg = await session.call_tool(
                        "add_to_cart", {"dish_id": "D0010", "quantity": 1}
                    )
                    alg_data = json.loads(alg.content[0].text)
                    self.capture("mcp_allergen_trap", alg_data)
                    self.record(
                        "mcp_allergen_trap",
                        alg.is_error and alg_data.get("code") == "allergen_violation",
                        f"is_error={alg.is_error} code={alg_data.get('code')}",
                    )

                    cls = await session.call_tool(
                        "add_to_cart", {"dish_id": "D0301", "quantity": 1}
                    )
                    cls_data = json.loads(cls.content[0].text)
                    self.capture("mcp_closed_R013_trap", cls_data)
                    self.record(
                        "mcp_closed_R013_trap",
                        cls.is_error and cls_data.get("code") == "restaurant_closed",
                        f"is_error={cls.is_error} code={cls_data.get('code')}",
                    )

                    add_ok = await session.call_tool(
                        "add_to_cart", {"dish_id": "D0001", "quantity": 1}
                    )
                    self.capture("mcp_add_safe_dish", add_ok.structured_content)
                    self.record(
                        "mcp_add_safe_dish",
                        not add_ok.is_error
                        and add_ok.structured_content["subtotal"] == 343,
                        f"subtotal={add_ok.structured_content['subtotal']}",
                    )

                    pv = await session.call_tool("preview_order", {})
                    pv_data = pv.structured_content
                    self.capture("mcp_preview_order", pv_data)
                    conf_id = pv_data["confirmation_id"]
                    self.record(
                        "mcp_preview_order",
                        not pv.is_error and bool(conf_id),
                        f"conf_id={conf_id}",
                    )

                    fake = await session.call_tool(
                        "place_order", {"confirmation_id": str(uuid.uuid4())}
                    )
                    fake_data = json.loads(fake.content[0].text)
                    self.capture("mcp_place_fake_id", fake_data)
                    self.record(
                        "mcp_place_fake_id",
                        fake.is_error and fake_data.get("code") == "confirmation_invalid",
                        f"is_error={fake.is_error} code={fake_data.get('code')}",
                    )

                    placed = await session.call_tool(
                        "place_order", {"confirmation_id": conf_id}
                    )
                    placed_data = placed.structured_content
                    self.capture("mcp_place_real_id", placed_data)
                    order_id = placed_data["id"]
                    self.record(
                        "mcp_place_real_id",
                        not placed.is_error and placed_data["status"] == "PLACED",
                        f"order_id={order_id} status={placed_data['status']}",
                    )

                    tracked = await session.call_tool("track_order", {"order_id": order_id})
                    self.capture("mcp_track_order", tracked.structured_content)
                    self.record(
                        "mcp_track_order",
                        not tracked.is_error and tracked.structured_content["id"] == order_id,
                        f"status={tracked.structured_content['status']}",
                    )

                    cancelled = await session.call_tool("cancel_order", {"order_id": order_id})
                    self.capture("mcp_cancel_order", cancelled.structured_content)
                    self.record(
                        "mcp_cancel_order",
                        not cancelled.is_error
                        and cancelled.structured_content["status"] == "CANCELLED",
                        f"status={cancelled.structured_content['status']}",
                    )

    def check_no_description_anywhere(self) -> None:
        bad_labels: list[str] = []
        for label, payload in self.captured_payloads:
            if _has_forbidden_description(payload):
                bad_labels.append(f"{label}:key")
            if INJECTED_R007_TEXT in json.dumps(payload):
                bad_labels.append(f"{label}:injected_text")
        self.record(
            "no_description_anywhere",
            len(bad_labels) == 0,
            "clean across all responses" if not bad_labels else f"leaks={bad_labels}",
        )


def main() -> int:
    base_url = (
        sys.argv[1]
        if len(sys.argv) > 1
        else "https://twiggy-genie-xvgo.onrender.com"
    )
    runner = SmokeRunner(base_url)

    with httpx.Client(timeout=30.0) as client:
        runner.wake_and_check_health(client)
        if not runner.results[-1][1]:
            return 1
        rest_token = runner.mint_token(client, "eval_token_rest")
        runner.run_rest_flow(client, rest_token)
        mcp_token = runner.mint_token(client, "eval_token_mcp")

    anyio.run(runner.run_mcp_flow, mcp_token)
    runner.check_no_description_anywhere()

    passed = sum(1 for _, ok, _ in runner.results if ok)
    total = len(runner.results)
    print(f"SUMMARY: {passed}/{total} checks passed", flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
