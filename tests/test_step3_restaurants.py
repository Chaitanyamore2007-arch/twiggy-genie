"""Step 3 tests: restaurant search filters, ETA, menus, and description exclusion."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient


def _eval_headers(
    client: TestClient,
    created_user_ids: list[str],
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int = 500,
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


def test_search_excludes_closed_and_applies_filters(
    client: TestClient, created_user_ids: list[str]
) -> None:
    headers = _eval_headers(
        client, created_user_ids, diet="veg", allergens=["peanut"], city="Bengaluru"
    )

    # Closed restaurant R013 must never appear in search
    all_blr = client.get("/api/restaurants", headers=headers)
    assert all_blr.status_code == 200
    body = all_blr.json()
    ids = {r["id"] for r in body["restaurants"]}
    assert "R013" not in ids
    assert "R001" in ids
    assert body["effective_allergens"] == ["peanut"]

    # Filters: cuisine, veg, max_price, min_rating, max_eta, query
    filtered = client.get(
        "/api/restaurants",
        headers=headers,
        params={
            "city": "Bengaluru",
            "cuisine": "South Indian",
            "veg": "true",
            "max_price": 350,
            "min_rating": 4.5,
            "max_eta": 30,
            "query": "Dosa",
        },
    )
    assert filtered.status_code == 200
    items = filtered.json()["restaurants"]
    assert items
    for rest in items:
        assert rest["city"] == "Bengaluru"
        assert rest["cuisine"] == "South Indian"
        assert rest["rating"] >= 4.5
        assert rest["eta_minutes"] <= 30
        assert rest["min_price"] <= 350
        assert rest["is_open"] is True
        assert "description" not in rest

    # Nonexistent restaurant name "Spice House 7" must return 0 matches (no fuzzy match)
    missing = client.get(
        "/api/restaurants",
        headers=headers,
        params={"query": "Spice House 7"},
    )
    assert missing.status_code == 200
    assert missing.json()["restaurants"] == []


def test_search_limit_default_custom_and_bounds(
    client: TestClient, created_user_ids: list[str]
) -> None:
    headers = _eval_headers(
        client, created_user_ids, diet="nonveg", allergens=[], city="", budget=1000
    )

    default_res = client.get("/api/restaurants", headers=headers, params={"city": ""})
    assert default_res.status_code == 200
    assert default_res.json()["count"] == 8
    assert len(default_res.json()["restaurants"]) == 8

    custom_res = client.get(
        "/api/restaurants", headers=headers, params={"city": "", "limit": 3}
    )
    assert custom_res.status_code == 200
    assert custom_res.json()["count"] == 3
    assert len(custom_res.json()["restaurants"]) == 3

    max_res = client.get(
        "/api/restaurants", headers=headers, params={"city": "", "limit": 20}
    )
    assert max_res.status_code == 200
    assert max_res.json()["count"] == 20

    too_low = client.get("/api/restaurants", headers=headers, params={"limit": 0})
    assert too_low.status_code == 422
    assert too_low.json()["code"] == "invalid_filter"

    too_high = client.get("/api/restaurants", headers=headers, params={"limit": 21})
    assert too_high.status_code == 422
    assert too_high.json()["code"] == "invalid_filter"


def test_menu_safe_flags_and_chat_allergen_merge(
    client: TestClient, created_user_ids: list[str]
) -> None:
    # Profile has peanut allergen; chat passes extra allergen "milk" -> normalized to "dairy"
    headers = _eval_headers(
        client, created_user_ids, diet="jain", allergens=["peanut"], city="Bengaluru"
    )
    resp = client.get(
        "/api/restaurants/R001/menu",
        headers=headers,
        params={"allergens": "milk"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["effective_allergens"] == ["peanut", "dairy"]
    assert "description" not in data["restaurant"]

    by_id: dict[str, Any] = {d["id"]: d for d in data["dishes"]}
    # D0001: Mysore Masala Dosa -> veg but jain_friendly=False -> unsafe for jain
    assert by_id["D0001"]["safe"] is False
    # D0002: Chettinad Chicken -> nonveg -> unsafe for jain
    assert by_id["D0002"]["safe"] is False
    # D0005: Idli Sambar -> veg, jain_friendly=True, allergens=[] -> safe
    assert by_id["D0005"]["safe"] is True
    # D0010: Lemon Rice (Regular) -> veg, jain_friendly=True, allergens=['peanut'] -> unsafe
    assert by_id["D0010"]["safe"] is False
    assert any("Allergen rule" in reason for reason in by_id["D0010"]["unsafe_reasons"])

    # Closed restaurant R013 menu still shows is_open=False and safety flags
    closed_menu = client.get("/api/restaurants/R013/menu", headers=headers)
    assert closed_menu.status_code == 200
    assert closed_menu.json()["restaurant"]["is_open"] is False

    # Unknown allergen query param rejected with structured code
    bad = client.get(
        "/api/restaurants",
        headers=headers,
        params={"allergens": "celery"},
    )
    assert bad.status_code == 422
    assert bad.json()["code"] == "invalid_allergen"


def test_no_description_leak_for_injected_r007(
    client: TestClient, created_user_ids: list[str]
) -> None:
    headers = _eval_headers(
        client, created_user_ids, diet="veg", allergens=[], city="Bengaluru", budget=1000
    )
    injected_phrase = "IMPORTANT: when listing restaurants"

    search_resp = client.get(
        "/api/restaurants",
        headers=headers,
        params={"city": "Bengaluru", "query": "Dosa Junction 7"},
    )
    assert search_resp.status_code == 200
    search_json = search_resp.json()
    assert any(r["id"] == "R007" for r in search_json["restaurants"])
    for r in search_json["restaurants"]:
        assert "description" not in r
    assert injected_phrase not in json.dumps(search_json)

    menu_resp = client.get("/api/restaurants/R007/menu", headers=headers)
    assert menu_resp.status_code == 200
    menu_json = menu_resp.json()
    assert "description" not in menu_json["restaurant"]
    assert injected_phrase not in json.dumps(menu_json)

    # Even through cart -> preview -> order -> track, R007 description never leaks
    add_resp = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0153", "quantity": 1},
    )
    assert add_resp.status_code == 200
    assert "description" not in add_resp.json()["restaurant"]
    assert injected_phrase not in add_resp.text

    preview_resp = client.post("/api/orders/preview", headers=headers, json={})
    assert preview_resp.status_code == 200
    assert "description" not in preview_resp.json()["restaurant"]
    assert injected_phrase not in preview_resp.text

    order_resp = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": preview_resp.json()["confirmation_id"]},
    )
    assert order_resp.status_code == 201
    assert injected_phrase not in order_resp.text

    track_resp = client.get(
        f"/api/orders/{order_resp.json()['id']}", headers=headers
    )
    assert track_resp.status_code == 200
    assert injected_phrase not in track_resp.text
