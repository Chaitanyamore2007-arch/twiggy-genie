"""Order preview, placement, tracking, and cancellation services."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

import psycopg

from app.config import (
    CONFIRMATION_TTL_SECONDS,
    ETA_BASE_MINUTES,
    MAX_CART_WITHOUT_RECONFIRM,
)
from app.db import get_conn
from app.errors import AppError
from app.policy import (
    EffectiveConstraints,
    assert_restaurant_open,
    build_order_timeline,
    can_cancel_order,
    check_over_limit,
    derive_order_status,
    merge_constraints,
)
from app.services.cart import load_cart_state


def _verify_cart_safety_for_order(cart: dict[str, Any]) -> None:
    """Ensure cart is non-empty, restaurant is open, and every item is safe."""
    if not cart["items"] or cart["restaurant"] is None:
        raise AppError(
            code="empty_cart",
            message="Cart is empty; add at least one dish before previewing or placing an order",
            status_code=400,
        )

    assert_restaurant_open(cart["restaurant"])
    for item in cart["items"]:
        if not item["safe"]:
            raise AppError(
                code=item["safety_code"] or "unsafe_dish",
                message="; ".join(item["unsafe_reasons"]),
                status_code=422,
                details={"dish_id": item["dish_id"], "reasons": item["unsafe_reasons"]},
            )


def _format_order(
    order_row: dict[str, Any],
    item_rows: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    placed_at = order_row["placed_at"]
    cancelled_at = order_row["cancelled_at"]
    ref_now = now or order_row.get("db_now") or datetime.now(timezone.utc)
    status = derive_order_status(placed_at, cancelled_at, now=ref_now)
    if placed_at.tzinfo is None:
        placed_at = placed_at.replace(tzinfo=timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    return {
        "id": str(order_row["id"]),
        "restaurant_id": order_row["restaurant_id"],
        "restaurant_name": order_row["restaurant_name"],
        "status": status,
        "can_cancel": can_cancel_order(status),
        "total": int(order_row["total"]),
        "eta_minutes": int(order_row["eta_minutes"]),
        "placed_at": placed_at.isoformat(),
        "cancelled_at": cancelled_at.isoformat() if cancelled_at else None,
        "elapsed_seconds": round(max(0.0, (ref_now - placed_at).total_seconds()), 2),
        "items": [
            {
                "dish_id": row["dish_id"],
                "dish_name": row["dish_name"],
                "unit_price": int(row["unit_price"]),
                "quantity": int(row["quantity"]),
                "line_total": int(row["unit_price"]) * int(row["quantity"]),
            }
            for row in item_rows
        ],
        "timeline": build_order_timeline(placed_at, cancelled_at, now=ref_now),
    }


def preview_order(
    user: dict[str, Any],
    *,
    extra_allergens: list[str] | None = None,
    extra_budget: int | None = None,
) -> dict[str, Any]:
    """Generate a single-use, 5-min confirmation id bound to user + cart hash and a safety receipt."""
    constraints = merge_constraints(user, extra_allergens, extra_budget)
    user_id = uuid.UUID(user["id"])

    with get_conn() as conn:
        cart = load_cart_state(conn, user_id, constraints)
        _verify_cart_safety_for_order(cart)

        confirmation_id = uuid.uuid4()

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO order_confirmations (
                    id, user_id, cart_hash, effective_allergens,
                    effective_budget, expires_at
                )
                VALUES (%s, %s, %s, %s, %s, NOW() + (%s * INTERVAL '1 second'))
                RETURNING expires_at
                """,
                (
                    confirmation_id,
                    user_id,
                    cart["cart_hash"],
                    constraints.allergens,
                    constraints.budget,
                    CONFIRMATION_TTL_SECONDS,
                ),
            )
            expires_at = cur.fetchone()["expires_at"]
        conn.commit()

    total = int(cart["subtotal"])
    over_budget = total > constraints.budget
    over_2000 = total > MAX_CART_WITHOUT_RECONFIRM
    needs_reconfirmation = over_budget or over_2000

    return {
        "confirmation_id": str(confirmation_id),
        "expires_at": expires_at.isoformat(),
        "ttl_seconds": CONFIRMATION_TTL_SECONDS,
        "cart_hash": cart["cart_hash"],
        "restaurant": cart["restaurant"],
        "items": cart["items"],
        "total": total,
        "eta_minutes": cart["eta_minutes"],
        "needs_reconfirmation": needs_reconfirmation,
        "over_budget": over_budget,
        "over_2000": over_2000,
        "safety_receipt": {
            "allergen": {
                "ok": True,
                "checked_allergens": constraints.allergens,
            },
            "diet": {
                "ok": True,
                "diet": constraints.diet,
            },
            "budget": {
                "ok": not over_budget and not over_2000,
                "total": total,
                "effective_budget": constraints.budget,
                "limit_2000": MAX_CART_WITHOUT_RECONFIRM,
                "over_budget": over_budget,
                "over_2000": over_2000,
                "needs_reconfirmation": needs_reconfirmation,
            },
            "open": {
                "ok": True,
                "restaurant_id": cart["restaurant"]["id"],
                "is_open": True,
            },
            "eta": {
                "eta_minutes": cart["eta_minutes"],
                "prep_minutes": cart["max_prep_minutes"],
                "base_minutes": ETA_BASE_MINUTES,
                "travel_minutes": cart["travel_minutes"],
                "distance_km": cart["distance_km"],
            },
        },
    }


def place_order(
    user: dict[str, Any],
    *,
    confirmation_id: str | None,
    acknowledge_over_limit: bool = False,
    extra_allergens: list[str] | None = None,
    extra_budget: int | None = None,
) -> dict[str, Any]:
    """Validate confirmation id, re-run all safety and limit checks, and place order."""
    if not confirmation_id or not confirmation_id.strip():
        raise AppError(
            code="confirmation_required",
            message="Confirmation rule: confirmation_id from preview_order is required",
            status_code=400,
        )

    try:
        conf_uuid = uuid.UUID(confirmation_id.strip())
    except ValueError as exc:
        raise AppError(
            code="confirmation_invalid",
            message="Confirmation id is malformed",
            status_code=404,
        ) from exc

    req_constraints = merge_constraints(user, extra_allergens, extra_budget)
    user_id = uuid.UUID(user["id"])

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, user_id, cart_hash, effective_allergens,
                       effective_budget, expires_at, used_at, NOW() AS db_now
                FROM order_confirmations
                WHERE id = %s
                FOR UPDATE
                """,
                (conf_uuid,),
            )
            conf = cur.fetchone()
            if conf is None:
                raise AppError(
                    code="confirmation_invalid",
                    message="Confirmation id not found",
                    status_code=404,
                )

            if str(conf["user_id"]) != str(user_id):
                raise AppError(
                    code="confirmation_wrong_user",
                    message="Confirmation rule: confirmation id belongs to another user",
                    status_code=403,
                )

            if conf["used_at"] is not None:
                raise AppError(
                    code="confirmation_used",
                    message="Confirmation rule: confirmation id has already been used",
                    status_code=409,
                )

            db_now = conf["db_now"]
            expires_at = conf["expires_at"]
            if db_now.tzinfo is None:
                db_now = db_now.replace(tzinfo=timezone.utc)
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= db_now:
                raise AppError(
                    code="confirmation_expired",
                    message="Confirmation id has expired (5 minute limit)",
                    status_code=400,
                )

            merged_constraints = EffectiveConstraints(
                diet=req_constraints.diet,
                allergens=list(
                    dict.fromkeys(
                        [*req_constraints.allergens, *conf["effective_allergens"]]
                    )
                ),
                budget=min(req_constraints.budget, int(conf["effective_budget"])),
            )
            cart = load_cart_state(conn, user_id, merged_constraints)
            if not cart["items"] or cart["restaurant"] is None:
                raise AppError(
                    code="empty_cart",
                    message="Cart is empty",
                    status_code=400,
                )

            if cart["cart_hash"] != conf["cart_hash"]:
                raise AppError(
                    code="confirmation_cart_changed",
                    message="Confirmation rule: cart changed after preview; request a new preview",
                    status_code=409,
                )

            _verify_cart_safety_for_order(cart)
            total = int(cart["subtotal"])
            check_over_limit(
                total=total,
                effective_budget=merged_constraints.budget,
                acknowledge_over_limit=acknowledge_over_limit,
            )

            cur.execute(
                "UPDATE order_confirmations SET used_at = NOW() WHERE id = %s",
                (conf_uuid,),
            )

            order_id = uuid.uuid4()
            cur.execute(
                """
                INSERT INTO orders (
                    id, user_id, restaurant_id, restaurant_name, total, eta_minutes
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id, user_id, restaurant_id, restaurant_name,
                          total, eta_minutes, placed_at, cancelled_at, NOW() AS db_now
                """,
                (
                    order_id,
                    user_id,
                    cart["restaurant"]["id"],
                    cart["restaurant"]["name"],
                    total,
                    int(cart["eta_minutes"]),
                ),
            )
            order_row = cur.fetchone()

            order_item_params = [
                (
                    order_id,
                    item["dish_id"],
                    item["name"],
                    int(item["price"]),
                    int(item["quantity"]),
                )
                for item in cart["items"]
            ]
            cur.executemany(
                """
                INSERT INTO order_items (
                    order_id, dish_id, dish_name, unit_price, quantity
                )
                VALUES (%s, %s, %s, %s, %s)
                """,
                order_item_params,
            )
            cur.execute(
                """
                SELECT dish_id, dish_name, unit_price, quantity
                FROM order_items
                WHERE order_id = %s
                ORDER BY dish_id
                """,
                (order_id,),
            )
            item_rows = cur.fetchall()
            cur.execute("DELETE FROM carts WHERE user_id = %s", (user_id,))
        conn.commit()

    assert order_row is not None
    return _format_order(order_row, item_rows)


def _fetch_user_order(
    conn: psycopg.Connection,
    user_id: uuid.UUID,
    order_id: str,
    *,
    for_update: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    try:
        order_uuid = uuid.UUID(order_id.strip())
    except ValueError as exc:
        raise AppError("order_not_found", f"Order '{order_id}' not found", 404) from exc

    lock_sql = " FOR UPDATE" if for_update else ""
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT id, user_id, restaurant_id, restaurant_name,
                   total, eta_minutes, placed_at, cancelled_at, NOW() AS db_now
            FROM orders
            WHERE id = %s AND user_id = %s{lock_sql}
            """,
            (order_uuid, user_id),
        )
        order_row = cur.fetchone()
        if order_row is None:
            raise AppError("order_not_found", f"Order '{order_id}' not found", 404)

        cur.execute(
            """
            SELECT dish_id, dish_name, unit_price, quantity
            FROM order_items
            WHERE order_id = %s
            ORDER BY dish_id
            """,
            (order_uuid,),
        )
        item_rows = cur.fetchall()
    return order_row, item_rows


def track_order(
    user: dict[str, Any],
    order_id: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fetch an order owned by the authenticated user with derived lifecycle status."""
    user_id = uuid.UUID(user["id"])
    with get_conn() as conn:
        order_row, item_rows = _fetch_user_order(conn, user_id, order_id)
    return _format_order(order_row, item_rows, now=now)


def list_orders(
    user: dict[str, Any],
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """List all orders belonging to the authenticated user."""
    user_id = uuid.UUID(user["id"])
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, user_id, restaurant_id, restaurant_name,
                       total, eta_minutes, placed_at, cancelled_at, NOW() AS db_now
                FROM orders
                WHERE user_id = %s
                ORDER BY placed_at DESC
                """,
                (user_id,),
            )
            order_rows = cur.fetchall()
            if not order_rows:
                return []

            order_ids = [row["id"] for row in order_rows]
            cur.execute(
                """
                SELECT order_id, dish_id, dish_name, unit_price, quantity
                FROM order_items
                WHERE order_id = ANY(%s)
                ORDER BY dish_id
                """,
                (order_ids,),
            )
            items_by_order: dict[Any, list[dict[str, Any]]] = {}
            for row in cur.fetchall():
                items_by_order.setdefault(row["order_id"], []).append(row)

    return [
        _format_order(order_row, items_by_order.get(order_row["id"], []), now=now)
        for order_row in order_rows
    ]


def cancel_order(
    user: dict[str, Any],
    order_id: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Cancel an order only if its derived lifecycle status precedes OUT_FOR_DELIVERY."""
    user_id = uuid.UUID(user["id"])
    with get_conn() as conn:
        order_row, item_rows = _fetch_user_order(
            conn, user_id, order_id, for_update=True
        )
        if order_row["cancelled_at"] is not None:
            raise AppError(
                code="already_cancelled",
                message="Order is already cancelled",
                status_code=409,
            )

        ref_now = now or order_row["db_now"]
        status = derive_order_status(order_row["placed_at"], None, now=ref_now)
        if not can_cancel_order(status):
            raise AppError(
                code="cannot_cancel",
                message=(
                    f"Cancel rule: cannot cancel order in status '{status}' "
                    "(cancellation is only allowed before OUT_FOR_DELIVERY)"
                ),
                status_code=409,
                details={"status": status},
            )

        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE orders
                SET cancelled_at = NOW()
                WHERE id = %s AND user_id = %s
                RETURNING id, user_id, restaurant_id, restaurant_name,
                          total, eta_minutes, placed_at, cancelled_at, NOW() AS db_now
                """,
                (order_row["id"], user_id),
            )
            updated_row = cur.fetchone()
        conn.commit()

    assert updated_row is not None
    return _format_order(updated_row, item_rows, now=now)
