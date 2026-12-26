"""Thin REST router for user-scoped cart operations."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from app.auth import get_current_user
from app.normalizers import parse_allergen_query_params
from app.services.cart import (
    add_to_cart,
    clear_cart,
    remove_from_cart,
    set_cart_item_quantity,
    view_cart,
)

router = APIRouter(tags=["cart"])


class AddCartItemRequest(BaseModel):
    """Request body for adding a dish by id and quantity (1-50)."""

    dish_id: str
    quantity: int | None = None
    set_quantity: bool = False
    replace_dish_id: str | None = None
    allergens: list[str] | None = None
    budget: int | None = None


class UpdateCartItemRequest(BaseModel):
    """Request body for updating a cart item's quantity."""

    quantity: int
    allergens: list[str] | None = None
    budget: int | None = None


@router.get("/cart")
def get_cart(
    allergens: list[str] | None = Query(default=None),
    budget: int | None = Query(default=None),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """View the authenticated user's cart."""
    return view_cart(
        current_user,
        extra_allergens=parse_allergen_query_params(allergens),
        extra_budget=budget,
    )


@router.post("/cart/items")
def add_cart_item(
    payload: AddCartItemRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Add a dish to the user's cart after safety and open-restaurant validation."""
    return add_to_cart(
        current_user,
        dish_id=payload.dish_id,
        quantity=payload.quantity,
        set_quantity=payload.set_quantity,
        replace_dish_id=payload.replace_dish_id,
        extra_allergens=payload.allergens,
        extra_budget=payload.budget,
    )


@router.patch("/cart/items/{dish_id}")
@router.put("/cart/items/{dish_id}")
def update_cart_item(
    dish_id: str,
    payload: UpdateCartItemRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Set exact quantity (1-50, or 0 to remove) for a cart item."""
    return set_cart_item_quantity(
        current_user,
        dish_id=dish_id,
        quantity=payload.quantity,
        extra_allergens=payload.allergens,
        extra_budget=payload.budget,
    )


@router.delete("/cart/items/{dish_id}")
def delete_cart_item(
    dish_id: str,
    allergens: list[str] | None = Query(default=None),
    budget: int | None = Query(default=None),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Remove a dish from the authenticated user's cart."""
    return remove_from_cart(
        current_user,
        dish_id=dish_id,
        extra_allergens=parse_allergen_query_params(allergens),
        extra_budget=budget,
    )


@router.delete("/cart")
def empty_cart(
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Clear the authenticated user's cart."""
    return clear_cart(current_user)
