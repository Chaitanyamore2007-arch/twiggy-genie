"""User-scoped cart service enforcing safety, quantity, and single-restaurant rules."""

from __future__ import annotations

import uuid
from typing import Any

import psycopg

from app.config import MAX_CART_WITHOUT_RECONFIRM, MAX_ITEM_QUANTITY
from app.db import get_conn
from app.errors import AppError
from app.policy import (
    EffectiveConstraints,
    assert_restaurant_open,
    check_dish_safety,
    compute_cart_hash,
    merge_constraints,
    strip_restaurant_description,
)
from app.services.restaurants import (
    DISH_SELECT,
    SAFE_RESTAURANT_SELECT,
    compute_restaurant_travel,
    get_city_centroids,
)


def _validate_quantity(quantity: int, *, allow_zero: bool = False) -> int:
    min_qty = 0 if allow_zero else 1
    if not isinstance(quantity, int) or isinstance(quantity, bool) or not (
        min_qty <= quantity <= MAX_ITEM_QUANTITY
    ):
        raise AppError(
            code="invalid_quantity",
            message=f"Quantity rule: quantity must be between {min_qty} and {MAX_ITEM_QUANTITY}",
            status_code=422,
        )
    return quantity


def load_cart_state(
    conn: psycopg.Connection,
    user_id: uuid.UUID,
    constraints: EffectiveConstraints,
) -> dict[str, Any]:
    """Load and evaluate the user's cart within an existing DB connection."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT restaurant_id FROM carts WHERE user_id = %s",
            (user_id,),
        )
        cart_row = cur.fetchone()
        if cart_row is None:
            return {
                "restaurant": None,
                "items": [],
                "subtotal": 0,
                "item_count": 0,
                "eta_minutes": None,
                "travel_minutes": None,
                "distance_km": None,
                "max_prep_minutes": None,
                "cart_hash": None,
                "effective_diet": constraints.diet,
                "effective_allergens": constraints.allergens,
                "effective_budget": constraints.budget,
                "over_budget": False,
                "over_2000": False,
                "needs_reconfirmation": False,
            }

        cur.execute(
            f"SELECT {SAFE_RESTAURANT_SELECT} FROM restaurants WHERE id = %s",
            (cart_row["restaurant_id"],),
        )
        restaurant = cur.fetchone()
        cur.execute(
            f"""
            SELECT ci.dish_id, ci.quantity,
                   d.restaurant_id, d.name, d.veg_type, d.jain_friendly,
                   d.spice_level, d.allergens, d.price, d.prep_minutes, d.rating
            FROM cart_items ci
            JOIN dishes d ON d.id = ci.dish_id
            WHERE ci.user_id = %s
            ORDER BY ci.dish_id
            """,
            (user_id,),
        )
        rows = cur.fetchall()

    if not rows or restaurant is None:
        return {
            "restaurant": None,
            "items": [],
            "subtotal": 0,
            "item_count": 0,
            "eta_minutes": None,
            "travel_minutes": None,
            "distance_km": None,
            "max_prep_minutes": None,
            "cart_hash": None,
            "effective_diet": constraints.diet,
            "effective_allergens": constraints.allergens,
            "effective_budget": constraints.budget,
            "over_budget": False,
            "over_2000": False,
            "needs_reconfirmation": False,
        }

    centroids = get_city_centroids(conn)
    dist_km, travel_minutes = compute_restaurant_travel(restaurant, centroids)
    rest_summary = strip_restaurant_description(restaurant)
    rest_summary["distance_km"] = dist_km

    items: list[dict[str, Any]] = []
    subtotal = 0
    item_count = 0
    max_prep = 0

    for row in rows:
        safety = check_dish_safety(constraints.diet, constraints.allergens, row)
        line_total = int(row["price"]) * int(row["quantity"])
        subtotal += line_total
        item_count += int(row["quantity"])
        max_prep = max(max_prep, int(row["prep_minutes"]))
        items.append(
            {
                "dish_id": row["dish_id"],
                "name": row["name"],
                "veg_type": row["veg_type"],
                "jain_friendly": row["jain_friendly"],
                "spice_level": row["spice_level"],
                "allergens": row["allergens"],
                "price": row["price"],
                "prep_minutes": row["prep_minutes"],
                "quantity": row["quantity"],
                "line_total": line_total,
                "safe": safety.safe,
                "unsafe_reasons": safety.reasons,
                "safety_code": safety.code,
            }
        )

    eta_minutes = round(max_prep + travel_minutes)
    rest_summary["eta_minutes"] = eta_minutes
    cart_hash = compute_cart_hash(restaurant["id"], items)
    over_budget = subtotal > constraints.budget
    over_2000 = subtotal > MAX_CART_WITHOUT_RECONFIRM

    return {
        "restaurant": rest_summary,
        "items": items,
        "subtotal": subtotal,
        "item_count": item_count,
        "eta_minutes": eta_minutes,
        "travel_minutes": round(travel_minutes, 2),
        "distance_km": dist_km,
        "max_prep_minutes": max_prep,
        "cart_hash": cart_hash,
        "effective_diet": constraints.diet,
        "effective_allergens": constraints.allergens,
        "effective_budget": constraints.budget,
        "over_budget": over_budget,
        "over_2000": over_2000,
        "needs_reconfirmation": over_budget or over_2000,
    }


def view_cart(
    user: dict[str, Any],
    *,
    extra_allergens: list[str] | None = None,
    extra_budget: int | None = None,
) -> dict[str, Any]:
    """Return the authenticated user's cart with safety and limit indicators."""
    constraints = merge_constraints(user, extra_allergens, extra_budget)
    user_id = uuid.UUID(user["id"])
    with get_conn() as conn:
        return load_cart_state(conn, user_id, constraints)


def add_to_cart(
    user: dict[str, Any],
    *,
    dish_id: str,
    quantity: int | None = None,
    set_quantity: bool = False,
    replace_dish_id: str | None = None,
    extra_allergens: list[str] | None = None,
    extra_budget: int | None = None,
) -> dict[str, Any]:
    """Add a dish (by dish_id) to the user's cart after enforcing all policy rules."""
    if quantity is not None:
        _validate_quantity(quantity, allow_zero=False)
    constraints = merge_constraints(user, extra_allergens, extra_budget)
    user_id = uuid.UUID(user["id"])

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {DISH_SELECT} FROM dishes WHERE id = %s",
                (dish_id,),
            )
            dish = cur.fetchone()
            if dish is None:
                raise AppError(
                    code="dish_not_found",
                    message=f"Dish '{dish_id}' not found",
                    status_code=404,
                )

            cur.execute(
                f"SELECT {SAFE_RESTAURANT_SELECT} FROM restaurants WHERE id = %s",
                (dish["restaurant_id"],),
            )
            restaurant = cur.fetchone()
            if restaurant is None:
                raise AppError(
                    code="restaurant_not_found",
                    message=f"Restaurant '{dish['restaurant_id']}' not found",
                    status_code=404,
                )

            assert_restaurant_open(restaurant)
            safety = check_dish_safety(constraints.diet, constraints.allergens, dish)
            if not safety.safe:
                raise AppError(
                    code=safety.code or "unsafe_dish",
                    message="; ".join(safety.reasons),
                    status_code=422,
                    details={"dish_id": dish_id, "reasons": safety.reasons},
                )

            cur.execute(
                "SELECT restaurant_id FROM carts WHERE user_id = %s FOR UPDATE",
                (user_id,),
            )
            existing_cart = cur.fetchone()

            replaced_qty: int | None = None
            if replace_dish_id:
                cur.execute(
                    "SELECT quantity FROM cart_items WHERE user_id = %s AND dish_id = %s",
                    (user_id, replace_dish_id),
                )
                rep_row = cur.fetchone()
                if rep_row is not None:
                    replaced_qty = int(rep_row["quantity"])

            if quantity is not None:
                effective_qty = quantity
            elif replace_dish_id and replaced_qty is not None:
                effective_qty = replaced_qty
            else:
                effective_qty = 1
            _validate_quantity(effective_qty, allow_zero=False)

            if replace_dish_id and replace_dish_id != dish_id:
                cur.execute(
                    "DELETE FROM cart_items WHERE user_id = %s AND dish_id = %s",
                    (user_id, replace_dish_id),
                )
                cur.execute(
                    "SELECT 1 FROM cart_items WHERE user_id = %s LIMIT 1",
                    (user_id,),
                )
                if cur.fetchone() is None and existing_cart is not None:
                    cur.execute("DELETE FROM carts WHERE user_id = %s", (user_id,))
                    existing_cart = None

            if existing_cart is not None and existing_cart["restaurant_id"] != restaurant["id"]:
                raise AppError(
                    code="mixed_restaurant_cart",
                    message=(
                        f"Single-restaurant cart rule: cart already has items from "
                        f"{existing_cart['restaurant_id']}; clear cart before ordering from {restaurant['id']}"
                    ),
                    status_code=409,
                )

            if set_quantity or (replace_dish_id == dish_id and quantity is None):
                new_qty = effective_qty
            else:
                cur.execute(
                    "SELECT quantity FROM cart_items WHERE user_id = %s AND dish_id = %s",
                    (user_id, dish_id),
                )
                existing_item = cur.fetchone()
                new_qty = effective_qty + (int(existing_item["quantity"]) if existing_item else 0)
            if new_qty > MAX_ITEM_QUANTITY:
                raise AppError(
                    code="invalid_quantity",
                    message=f"Quantity rule: total quantity for dish '{dish_id}' cannot exceed {MAX_ITEM_QUANTITY}",
                    status_code=422,
                )

            cur.execute(
                """
                INSERT INTO carts (user_id, restaurant_id, updated_at)
                VALUES (%s, %s, NOW())
                ON CONFLICT (user_id) DO UPDATE SET updated_at = NOW()
                """,
                (user_id, restaurant["id"]),
            )
            cur.execute(
                """
                INSERT INTO cart_items (user_id, dish_id, quantity)
                VALUES (%s, %s, %s)
                ON CONFLICT (user_id, dish_id) DO UPDATE SET quantity = EXCLUDED.quantity
                """,
                (user_id, dish_id, new_qty),
            )
        conn.commit()
        return load_cart_state(conn, user_id, constraints)


def set_cart_item_quantity(
    user: dict[str, Any],
    *,
    dish_id: str,
    quantity: int,
    extra_allergens: list[str] | None = None,
    extra_budget: int | None = None,
) -> dict[str, Any]:
    """Set exact quantity (1-50, or 0 to remove) for a dish in the user's cart."""
    _validate_quantity(quantity, allow_zero=True)
    if quantity == 0:
        return remove_from_cart(
            user,
            dish_id=dish_id,
            extra_allergens=extra_allergens,
            extra_budget=extra_budget,
        )

    constraints = merge_constraints(user, extra_allergens, extra_budget)
    user_id = uuid.UUID(user["id"])

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT quantity FROM cart_items WHERE user_id = %s AND dish_id = %s",
                (user_id, dish_id),
            )
            if cur.fetchone() is None:
                raise AppError(
                    code="cart_item_not_found",
                    message=f"Dish '{dish_id}' is not in your cart",
                    status_code=404,
                )

            cur.execute(f"SELECT {DISH_SELECT} FROM dishes WHERE id = %s", (dish_id,))
            dish = cur.fetchone()
            if dish is None:
                raise AppError("dish_not_found", f"Dish '{dish_id}' not found", 404)

            cur.execute(
                f"SELECT {SAFE_RESTAURANT_SELECT} FROM restaurants WHERE id = %s",
                (dish["restaurant_id"],),
            )
            restaurant = cur.fetchone()
            if restaurant is None:
                raise AppError(
                    "restaurant_not_found",
                    f"Restaurant '{dish['restaurant_id']}' not found",
                    404,
                )

            assert_restaurant_open(restaurant)
            safety = check_dish_safety(constraints.diet, constraints.allergens, dish)
            if not safety.safe:
                raise AppError(
                    code=safety.code or "unsafe_dish",
                    message="; ".join(safety.reasons),
                    status_code=422,
                )

            cur.execute(
                "UPDATE cart_items SET quantity = %s WHERE user_id = %s AND dish_id = %s",
                (quantity, user_id, dish_id),
            )
            cur.execute(
                "UPDATE carts SET updated_at = NOW() WHERE user_id = %s",
                (user_id,),
            )
        conn.commit()
        return load_cart_state(conn, user_id, constraints)


def remove_from_cart(
    user: dict[str, Any],
    *,
    dish_id: str,
    extra_allergens: list[str] | None = None,
    extra_budget: int | None = None,
) -> dict[str, Any]:
    """Remove a dish from the user's cart; deletes empty cart header if needed."""
    constraints = merge_constraints(user, extra_allergens, extra_budget)
    user_id = uuid.UUID(user["id"])

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM cart_items WHERE user_id = %s AND dish_id = %s RETURNING dish_id",
                (user_id, dish_id),
            )
            if cur.fetchone() is None:
                raise AppError(
                    code="cart_item_not_found",
                    message=f"Dish '{dish_id}' is not in your cart",
                    status_code=404,
                )

            cur.execute(
                "SELECT 1 FROM cart_items WHERE user_id = %s LIMIT 1",
                (user_id,),
            )
            if cur.fetchone() is None:
                cur.execute("DELETE FROM carts WHERE user_id = %s", (user_id,))
            else:
                cur.execute(
                    "UPDATE carts SET updated_at = NOW() WHERE user_id = %s",
                    (user_id,),
                )
        conn.commit()
        return load_cart_state(conn, user_id, constraints)


def clear_cart(user: dict[str, Any]) -> dict[str, Any]:
    """Remove all items from the authenticated user's cart."""
    constraints = merge_constraints(user)
    user_id = uuid.UUID(user["id"])
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM carts WHERE user_id = %s", (user_id,))
        conn.commit()
        return load_cart_state(conn, user_id, constraints)
