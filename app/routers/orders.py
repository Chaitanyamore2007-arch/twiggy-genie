"""Thin REST router for order preview, placement, tracking, and cancellation."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, status
from pydantic import BaseModel

from app.auth import get_current_user
from app.services.orders import (
    cancel_order,
    list_orders,
    place_order,
    preview_order,
    track_order,
)

router = APIRouter(tags=["orders"])


class OrderConstraintsRequest(BaseModel):
    """Optional chat-stated constraints passed during preview."""

    allergens: list[str] | None = None
    budget: int | None = None


class PlaceOrderRequest(BaseModel):
    """Order placement request requiring a confirmation_id from preview_order."""

    confirmation_id: str | None = None
    acknowledge_over_limit: bool = False
    allergens: list[str] | None = None
    budget: int | None = None


@router.post("/orders/preview")
def create_order_preview(
    payload: OrderConstraintsRequest = Body(default_factory=OrderConstraintsRequest),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Preview cart and issue a 5-min single-use confirmation_id + safety receipt."""
    return preview_order(
        current_user,
        extra_allergens=payload.allergens,
        extra_budget=payload.budget,
    )


@router.post("/orders", status_code=status.HTTP_201_CREATED)
def create_order(
    payload: PlaceOrderRequest = Body(default_factory=PlaceOrderRequest),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Place an order using a valid confirmation_id after re-running all checks."""
    return place_order(
        current_user,
        confirmation_id=payload.confirmation_id,
        acknowledge_over_limit=payload.acknowledge_over_limit,
        extra_allergens=payload.allergens,
        extra_budget=payload.budget,
    )


@router.get("/orders")
def get_orders(
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """List orders belonging to the authenticated user."""
    orders = list_orders(current_user)
    return {"orders": orders, "count": len(orders)}


@router.get("/orders/{order_id}")
def get_order_status(
    order_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Track a specific order owned by the authenticated user."""
    return track_order(current_user, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel_user_order(
    order_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Cancel an order if it has not reached OUT_FOR_DELIVERY."""
    return cancel_order(current_user, order_id)
