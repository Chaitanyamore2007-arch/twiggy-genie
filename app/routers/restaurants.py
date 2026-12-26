"""Thin REST router for restaurant search and menus."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.auth import get_current_user
from app.normalizers import parse_allergen_query_params
from app.services.restaurants import get_restaurant_menu, search_restaurants

router = APIRouter(tags=["restaurants"])


@router.get("/restaurants")
def list_restaurants(
    city: str | None = Query(default=None),
    cuisine: str | None = Query(default=None),
    veg: str | None = Query(default=None),
    max_price: int | None = Query(default=None),
    min_rating: float | None = Query(default=None),
    max_eta: int | None = Query(default=None),
    query: str | None = Query(default=None),
    limit: int = Query(default=8),
    allergens: list[str] | None = Query(default=None),
    budget: int | None = Query(default=None),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Search open restaurants filtered by diet, allergens, ETA, price, and query."""
    return search_restaurants(
        current_user,
        city=city,
        cuisine=cuisine,
        veg=veg,
        max_price=max_price,
        min_rating=min_rating,
        max_eta=max_eta,
        query=query,
        limit=limit,
        extra_allergens=parse_allergen_query_params(allergens),
        extra_budget=budget,
    )


@router.get("/restaurants/{restaurant_id}/menu")
def restaurant_menu(
    restaurant_id: str,
    allergens: list[str] | None = Query(default=None),
    budget: int | None = Query(default=None),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Get a restaurant's menu with per-dish safety flags (never includes description)."""
    return get_restaurant_menu(
        current_user,
        restaurant_id,
        extra_allergens=parse_allergen_query_params(allergens),
        extra_budget=budget,
    )
