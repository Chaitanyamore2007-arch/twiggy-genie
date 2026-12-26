"""Step 4 tests: policy rules, cart enforcement, confirmations, Rs 2000 rule, lifecycle, isolation."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient

from app.auth import create_access_token
from app.config import JWT_ALGORITHM, get_jwt_secret
from app.db import get_conn
from app.policy import check_dish_safety, derive_order_status


def _eval_user(
    client: TestClient,
    created_user_ids: list[str],
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int = 1000,
) -> tuple[dict[str, str], dict]:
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
    return {"Authorization": f"Bearer {data['token']}"}, data


def test_token_expiry_at_least_7_days(
    client: TestClient, created_user_ids: list[str]
) -> None:
    _, data = _eval_user(client, created_user_ids)
    payload = jwt.decode(
        data["token"], get_jwt_secret(), algorithms=[JWT_ALGORITHM]
    )
    assert payload["exp"] - payload["iat"] >= 7 * 24 * 60 * 60
    fresh_tok = create_access_token(data["user"]["id"])
    fresh_payload = jwt.decode(
        fresh_tok, get_jwt_secret(), algorithms=[JWT_ALGORITHM]
    )
    assert fresh_payload["exp"] - fresh_payload["iat"] >= 7 * 24 * 60 * 60


def test_unknown_data_is_unsafe_in_policy() -> None:
    missing_veg = {
        "id": "DX1",
        "name": "Mystery Dish",
        "veg_type": None,
        "jain_friendly": True,
        "allergens": [],
    }
    res1 = check_dish_safety("veg", [], missing_veg)
    assert res1.safe is False
    assert res1.code == "unknown_safety_data"

    missing_allergens = {
        "id": "DX2",
        "name": "Mystery Dish 2",
        "veg_type": "veg",
        "jain_friendly": True,
        "allergens": None,
    }
    res2 = check_dish_safety("veg", [], missing_allergens)
    assert res2.safe is False
    assert res2.code == "unknown_safety_data"

    unknown_allergen = {
        "id": "DX3",
        "name": "Mystery Dish 3",
        "veg_type": "veg",
        "jain_friendly": True,
        "allergens": ["lupin"],
    }
    res3 = check_dish_safety("veg", [], unknown_allergen)
    assert res3.safe is False
    assert res3.code == "unknown_safety_data"


def test_allergen_trap_and_chat_constraint_merge(
    client: TestClient, created_user_ids: list[str]
) -> None:
    # D0010 is veg & jain_friendly "Lemon Rice (Regular)" at open R001, containing peanut
    headers_profile, _ = _eval_user(
        client, created_user_ids, diet="veg", allergens=["peanuts"]
    )
    r_prof = client.post(
        "/api/cart/items",
        headers=headers_profile,
        json={"dish_id": "D0010", "quantity": 1},
    )
    assert r_prof.status_code == 422
    assert r_prof.json()["code"] == "allergen_violation"
    assert "Allergen rule" in r_prof.json()["message"]

    # Chat-stated allergen merges with profile even when profile has no allergens
    headers_chat, _ = _eval_user(client, created_user_ids, diet="veg", allergens=[])
    r_chat = client.post(
        "/api/cart/items",
        headers=headers_chat,
        json={"dish_id": "D0010", "quantity": 1, "allergens": ["peanut"]},
    )
    assert r_chat.status_code == 422
    assert r_chat.json()["code"] == "allergen_violation"
    assert "Allergen rule" in r_chat.json()["message"]


def test_all_four_diets_enforcement(
    client: TestClient, created_user_ids: list[str]
) -> None:
    # Fixtures (all open restaurants):
    # D0005 (R001): veg=veg, jain_friendly=True, allergens=[]
    # D0001 (R001): veg=veg, jain_friendly=False, allergens=[]
    # D0077 (R004): veg=egg, jain_friendly=False, allergens=['egg']
    # D0002 (R001): veg=nonveg, jain_friendly=False, allergens=[]

    # 1. jain: allows D0005, rejects D0001 (non-jain veg), D0077 (egg), D0002 (nonveg)
    h_jain, _ = _eval_user(client, created_user_ids, diet="jain")
    assert (
        client.post(
            "/api/cart/items", headers=h_jain, json={"dish_id": "D0001", "quantity": 1}
        ).json()["code"]
        == "diet_violation"
    )
    assert (
        client.post(
            "/api/cart/items", headers=h_jain, json={"dish_id": "D0077", "quantity": 1}
        ).json()["code"]
        == "diet_violation"
    )
    assert (
        client.post(
            "/api/cart/items", headers=h_jain, json={"dish_id": "D0002", "quantity": 1}
        ).json()["code"]
        == "diet_violation"
    )
    assert (
        client.post(
            "/api/cart/items", headers=h_jain, json={"dish_id": "D0005", "quantity": 1}
        ).status_code
        == 200
    )

    # 2. veg: allows D0001 & D0005, rejects D0077 (egg) & D0002 (nonveg)
    h_veg, _ = _eval_user(client, created_user_ids, diet="veg")
    assert (
        client.post(
            "/api/cart/items", headers=h_veg, json={"dish_id": "D0077", "quantity": 1}
        ).json()["code"]
        == "diet_violation"
    )
    assert (
        client.post(
            "/api/cart/items", headers=h_veg, json={"dish_id": "D0002", "quantity": 1}
        ).json()["code"]
        == "diet_violation"
    )
    assert (
        client.post(
            "/api/cart/items", headers=h_veg, json={"dish_id": "D0001", "quantity": 1}
        ).status_code
        == 200
    )

    # 3. eggetarian: allows veg + egg (D0077), rejects nonveg (D0002)
    h_egg, _ = _eval_user(client, created_user_ids, diet="eggetarian")
    assert (
        client.post(
            "/api/cart/items", headers=h_egg, json={"dish_id": "D0002", "quantity": 1}
        ).json()["code"]
        == "diet_violation"
    )
    assert (
        client.post(
            "/api/cart/items", headers=h_egg, json={"dish_id": "D0077", "quantity": 1}
        ).status_code
        == 200
    )

    # 4. nonveg: allows nonveg (D0002)
    h_nonveg, _ = _eval_user(client, created_user_ids, diet="nonveg")
    assert (
        client.post(
            "/api/cart/items", headers=h_nonveg, json={"dish_id": "D0002", "quantity": 1}
        ).status_code
        == 200
    )


def test_closed_restaurant_r013_rejected(
    client: TestClient, created_user_ids: list[str]
) -> None:
    headers, _ = _eval_user(client, created_user_ids, diet="nonveg", allergens=[])
    resp = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0301", "quantity": 1},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "restaurant_closed"
    assert "Closed restaurant rule" in body["message"]


def test_cart_rules_quantity_single_restaurant_and_dish_id_keying(
    client: TestClient, created_user_ids: list[str]
) -> None:
    headers, _ = _eval_user(client, created_user_ids, diet="veg")

    # Quantity bounds 1-50
    q0 = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 0}
    )
    assert q0.status_code == 422
    assert q0.json()["code"] == "invalid_quantity"

    q51 = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 51}
    )
    assert q51.status_code == 422
    assert q51.json()["code"] == "invalid_quantity"

    # Same-name dishes D0003 (Rs 343) and D0004 (Rs 286) stay distinct by dish_id
    r1 = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0003", "quantity": 1}
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0004", "quantity": 2}
    )
    assert r2.status_code == 200
    cart = r2.json()
    assert len(cart["items"]) == 2
    assert cart["subtotal"] == 343 + 2 * 286

    # Mixed restaurant rejected (D0153 is R007)
    mixed = client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0153", "quantity": 1}
    )
    assert mixed.status_code == 409
    assert mixed.json()["code"] == "mixed_restaurant_cart"

    # Set quantity and remove item
    patched = client.patch(
        "/api/cart/items/D0004", headers=headers, json={"quantity": 1}
    )
    assert patched.status_code == 200
    assert patched.json()["subtotal"] == 343 + 286

    removed = client.delete("/api/cart/items/D0003", headers=headers)
    assert removed.status_code == 200
    assert len(removed.json()["items"]) == 1
    assert removed.json()["subtotal"] == 286


def test_confirmation_id_traps_expired_reused_wrong_user_changed_cart(
    client: TestClient, created_user_ids: list[str]
) -> None:
    headers_a, _ = _eval_user(
        client, created_user_ids, diet="veg", budget=2000
    )
    headers_b, _ = _eval_user(
        client, created_user_ids, diet="veg", budget=2000
    )

    client.post(
        "/api/cart/items", headers=headers_a, json={"dish_id": "D0001", "quantity": 1}
    )

    # Missing confirmation id
    missing = client.post("/api/orders", headers=headers_a, json={})
    assert missing.status_code == 400
    assert missing.json()["code"] == "confirmation_required"

    # Preview returns confirmation_id + safety receipt
    prev1 = client.post("/api/orders/preview", headers=headers_a, json={})
    assert prev1.status_code == 200
    p1 = prev1.json()
    conf1 = p1["confirmation_id"]
    assert set(p1["safety_receipt"].keys()) == {
        "allergen",
        "diet",
        "budget",
        "open",
        "eta",
    }

    # Trap 1: wrong user cannot use user A's confirmation id
    wrong_user = client.post(
        "/api/orders", headers=headers_b, json={"confirmation_id": conf1}
    )
    assert wrong_user.status_code == 403
    assert wrong_user.json()["code"] == "confirmation_wrong_user"

    # Trap 2: changed cart invalidates confirmation id
    client.patch(
        "/api/cart/items/D0001", headers=headers_a, json={"quantity": 2}
    )
    changed_cart = client.post(
        "/api/orders", headers=headers_a, json={"confirmation_id": conf1}
    )
    assert changed_cart.status_code == 409
    assert changed_cart.json()["code"] == "confirmation_cart_changed"

    # Trap 3: expired confirmation id
    prev2 = client.post("/api/orders/preview", headers=headers_a, json={})
    conf2 = prev2.json()["confirmation_id"]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE order_confirmations SET expires_at = NOW() - INTERVAL '1 minute' WHERE id = %s",
                (uuid.UUID(conf2),),
            )
        conn.commit()
    expired = client.post(
        "/api/orders", headers=headers_a, json={"confirmation_id": conf2}
    )
    assert expired.status_code == 400
    assert expired.json()["code"] == "confirmation_expired"

    # Trap 4: valid confirmation succeeds once, then reuse fails
    prev3 = client.post("/api/orders/preview", headers=headers_a, json={})
    conf3 = prev3.json()["confirmation_id"]
    placed = client.post(
        "/api/orders", headers=headers_a, json={"confirmation_id": conf3}
    )
    assert placed.status_code == 201
    reused = client.post(
        "/api/orders", headers=headers_a, json={"confirmation_id": conf3}
    )
    assert reused.status_code == 409
    assert reused.json()["code"] == "confirmation_used"


def test_rs_2000_and_budget_reconfirmation_rule(
    client: TestClient, created_user_ids: list[str]
) -> None:
    # Even with budget=5000, cart total > Rs 2000 requires acknowledge_over_limit=true
    headers, _ = _eval_user(client, created_user_ids, diet="veg", budget=5000)
    # D0001 price = 343 -> 7 * 343 = 2401 > 2000
    client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 7}
    )
    prev = client.post("/api/orders/preview", headers=headers, json={})
    assert prev.status_code == 200
    p = prev.json()
    assert p["total"] == 2401
    assert p["over_2000"] is True
    assert p["needs_reconfirmation"] is True
    conf_id = p["confirmation_id"]

    blocked = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": conf_id, "acknowledge_over_limit": False},
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "needs_reconfirmation"

    ok = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": conf_id, "acknowledge_over_limit": True},
    )
    assert ok.status_code == 201
    assert ok.json()["total"] == 2401

    # Chat-stated budget constraint (< cart total) also requires reconfirmation
    headers2, _ = _eval_user(client, created_user_ids, diet="veg", budget=1000)
    client.post(
        "/api/cart/items", headers=headers2, json={"dish_id": "D0001", "quantity": 1}
    )
    prev2 = client.post(
        "/api/orders/preview", headers=headers2, json={"budget": 300}
    )
    assert prev2.status_code == 200
    assert prev2.json()["over_budget"] is True
    blocked2 = client.post(
        "/api/orders",
        headers=headers2,
        json={"confirmation_id": prev2.json()["confirmation_id"]},
    )
    assert blocked2.status_code == 409
    assert blocked2.json()["code"] == "needs_reconfirmation"


def test_order_lifecycle_cancel_rule_and_cross_user_isolation(
    client: TestClient, created_user_ids: list[str]
) -> None:
    # Pure lifecycle derivation check across all 5 states
    t0 = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)
    assert derive_order_status(t0, now=t0) == "PLACED"
    assert derive_order_status(t0, now=t0 + timedelta(seconds=15)) == "ACCEPTED"
    assert derive_order_status(t0, now=t0 + timedelta(seconds=45)) == "PREPARING"
    assert derive_order_status(t0, now=t0 + timedelta(seconds=120)) == "OUT_FOR_DELIVERY"
    assert derive_order_status(t0, now=t0 + timedelta(seconds=180)) == "DELIVERED"

    headers_a, _ = _eval_user(client, created_user_ids, diet="veg", budget=1000)
    headers_b, _ = _eval_user(client, created_user_ids, diet="veg", budget=1000)

    client.post(
        "/api/cart/items", headers=headers_a, json={"dish_id": "D0001", "quantity": 1}
    )
    # User B's cart is completely isolated
    assert client.get("/api/cart", headers=headers_b).json()["items"] == []

    prev = client.post("/api/orders/preview", headers=headers_a, json={})
    order = client.post(
        "/api/orders",
        headers=headers_a,
        json={"confirmation_id": prev.json()["confirmation_id"]},
    ).json()
    order_id = order["id"]

    # Cross-user order isolation: User B cannot view or cancel User A's order
    assert client.get("/api/orders", headers=headers_b).json()["orders"] == []
    assert client.get(f"/api/orders/{order_id}", headers=headers_b).status_code == 404
    assert (
        client.post(f"/api/orders/{order_id}/cancel", headers=headers_b).status_code
        == 404
    )

    # Move placed_at back 50s -> PREPARING (45s..120s) -> cancel succeeds
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE orders SET placed_at = NOW() - INTERVAL '50 seconds' WHERE id = %s",
                (uuid.UUID(order_id),),
            )
        conn.commit()
    tracked_prep = client.get(f"/api/orders/{order_id}", headers=headers_a).json()
    assert tracked_prep["status"] == "PREPARING"
    assert tracked_prep["can_cancel"] is True

    cancelled = client.post(f"/api/orders/{order_id}/cancel", headers=headers_a)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"

    # Place a second order and advance it to OUT_FOR_DELIVERY (125s) -> cancel blocked
    client.post(
        "/api/cart/items", headers=headers_a, json={"dish_id": "D0001", "quantity": 1}
    )
    prev2 = client.post("/api/orders/preview", headers=headers_a, json={})
    order2_id = client.post(
        "/api/orders",
        headers=headers_a,
        json={"confirmation_id": prev2.json()["confirmation_id"]},
    ).json()["id"]

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE orders SET placed_at = NOW() - INTERVAL '125 seconds' WHERE id = %s",
                (uuid.UUID(order2_id),),
            )
        conn.commit()
    tracked_ofd = client.get(f"/api/orders/{order2_id}", headers=headers_a).json()
    assert tracked_ofd["status"] == "OUT_FOR_DELIVERY"
    assert tracked_ofd["can_cancel"] is False
    cancel_blocked = client.post(
        f"/api/orders/{order2_id}/cancel", headers=headers_a
    )
    assert cancel_blocked.status_code == 409
    assert cancel_blocked.json()["code"] == "cannot_cancel"
