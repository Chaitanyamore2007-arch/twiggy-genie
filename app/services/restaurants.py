"""Restaurant search and menu lookup services with ETA and safety flags."""

from __future__ import annotations

import math
from typing import Any

import psycopg

from app.config import ETA_BASE_MINUTES, ETA_MINUTES_PER_KM
from app.db import get_conn
from app.errors import AppError
from app.normalizers import normalize_city
from app.policy import (
    check_dish_safety,
    merge_constraints,
    strip_restaurant_description,
)

# Explicit column lists: NEVER select restaurant `description`.
SAFE_RESTAURANT_SELECT = (
    "id, name, city, cuisine, lat, lng, rating, open_hours, is_open, price_band"
)
DISH_SELECT = (
    "id, restaurant_id, name, veg_type, jain_friendly, spice_level, "
    "allergens, price, prep_minutes, rating"
)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometers between two lat/lng coordinates."""
    earth_radius_km = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = (
        math.sin(dp / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    )
    return 2.0 * earth_radius_km * math.asin(math.sqrt(a))


_centroids_cache: dict[str, tuple[float, float]] | None = None


def get_city_centroids(conn: psycopg.Connection) -> dict[str, tuple[float, float]]:
    """Compute and cache (avg lat, avg lng) centroid for every seeded city."""
    global _centroids_cache
    if _centroids_cache:
        return _centroids_cache
    with conn.cursor() as cur:
        cur.execute(
            "SELECT city, AVG(lat) AS lat, AVG(lng) AS lng FROM restaurants GROUP BY city"
        )
        centroids = {
            row["city"]: (float(row["lat"]), float(row["lng"]))
            for row in cur.fetchall()
        }
    if centroids:
        _centroids_cache = centroids
    return centroids


def compute_restaurant_travel(
    restaurant: dict[str, Any],
    centroids: dict[str, tuple[float, float]],
) -> tuple[float, float]:
    """Return (distance_km, travel_minutes) from the city's restaurant centroid."""
    centroid = centroids.get(restaurant["city"])
    if centroid is None:
        return 0.0, float(ETA_BASE_MINUTES)
    dist_km = haversine_km(
        centroid[0],
        centroid[1],
        float(restaurant["lat"]),
        float(restaurant["lng"]),
    )
    travel_minutes = float(ETA_BASE_MINUTES) + float(ETA_MINUTES_PER_KM) * dist_km
    return round(dist_km, 2), travel_minutes


def _parse_veg_filter(veg: bool | str | None) -> bool:
    """Normalize optional veg filter parameter into a boolean."""
    if veg is None or isinstance(veg, bool):
        return bool(veg)
    cleaned = veg.strip().lower()
    if cleaned in ("true", "1", "yes", "veg"):
        return True
    if cleaned in ("false", "0", "no", ""):
        return False
    raise AppError(
        code="invalid_filter",
        message=f"Invalid veg filter '{veg}'",
        status_code=422,
    )


def search_restaurants(
    user: dict[str, Any],
    *,
    city: str | None = None,
    cuisine: str | None = None,
    veg: bool | str | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta: int | None = None,
    query: str | None = None,
    limit: int = 8,
    extra_allergens: list[str] | None = None,
    extra_budget: int | None = None,
) -> dict[str, Any]:
    """Search open restaurants filtered by diet, allergens, price, rating, ETA, and query."""
    constraints = merge_constraints(user, extra_allergens, extra_budget)
    veg_only = _parse_veg_filter(veg)

    if max_price is not None and max_price < 0:
        raise AppError("invalid_filter", "max_price must be non-negative", 422)
    if min_rating is not None and not (0.0 <= min_rating <= 5.0):
        raise AppError("invalid_filter", "min_rating must be between 0 and 5", 422)
    if max_eta is not None and max_eta < 0:
        raise AppError("invalid_filter", "max_eta must be non-negative", 422)
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 20):
        raise AppError("invalid_filter", "limit must be between 1 and 20", 422)

    if city is None:
        target_city = normalize_city(user.get("city"))
    else:
        target_city = normalize_city(city)

    cleaned_cuisine = cuisine.strip() if cuisine else ""
    cleaned_query = query.strip().lower() if query else ""

    sql_clauses = ["is_open = TRUE"]
    params: list[Any] = []
    if target_city:
        sql_clauses.append("LOWER(city) = LOWER(%s)")
        params.append(target_city)
    if cleaned_cuisine:
        sql_clauses.append("LOWER(cuisine) = LOWER(%s)")
        params.append(cleaned_cuisine)
    if min_rating is not None:
        sql_clauses.append("rating >= %s")
        params.append(min_rating)

    where_sql = " AND ".join(sql_clauses)

    with get_conn() as conn:
        centroids = get_city_centroids(conn)
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {SAFE_RESTAURANT_SELECT} FROM restaurants WHERE {where_sql}",
                params,
            )
            restaurants = cur.fetchall()

            if not restaurants:
                return {
                    "restaurants": [],
                    "count": 0,
                    "effective_diet": constraints.diet,
                    "effective_allergens": constraints.allergens,
                    "effective_budget": constraints.budget,
                }

            restaurant_ids = [r["id"] for r in restaurants]
            cur.execute(
                f"SELECT {DISH_SELECT} FROM dishes WHERE restaurant_id = ANY(%s)",
                (restaurant_ids,),
            )
            dishes_by_rest: dict[str, list[dict[str, Any]]] = {}
            for dish in cur.fetchall():
                dishes_by_rest.setdefault(dish["restaurant_id"], []).append(dish)

    results: list[dict[str, Any]] = []
    for rest in restaurants:
        dist_km, travel_minutes = compute_restaurant_travel(rest, centroids)
        rest_matches_query = bool(
            cleaned_query
            and (
                cleaned_query in rest["name"].lower()
                or cleaned_query in rest["cuisine"].lower()
            )
        )

        matching_dishes: list[tuple[dict[str, Any], int]] = []
        for dish in dishes_by_rest.get(rest["id"], []):
            safety = check_dish_safety(constraints.diet, constraints.allergens, dish)
            if not safety.safe:
                continue
            if veg_only and dish["veg_type"] != "veg":
                continue
            if max_price is not None and dish["price"] > max_price:
                continue
            dish_eta = round(dish["prep_minutes"] + travel_minutes)
            if max_eta is not None and dish_eta > max_eta:
                continue
            if cleaned_query and not rest_matches_query:
                if cleaned_query not in dish["name"].lower():
                    continue
            matching_dishes.append((dish, dish_eta))

        if not matching_dishes:
            continue

        item = strip_restaurant_description(rest)
        item["distance_km"] = dist_km
        item["eta_minutes"] = min(eta for _, eta in matching_dishes)
        item["min_price"] = min(d["price"] for d, _ in matching_dishes)
        item["matching_dish_count"] = len(matching_dishes)
        results.append(item)

    results.sort(key=lambda x: (-x["rating"], x["eta_minutes"], x["id"]))
    limited = results[:limit]
    return {
        "restaurants": limited,
        "count": len(limited),
        "effective_diet": constraints.diet,
        "effective_allergens": constraints.allergens,
        "effective_budget": constraints.budget,
    }


def get_restaurant_menu(
    user: dict[str, Any],
    restaurant_id: str,
    *,
    extra_allergens: list[str] | None = None,
    extra_budget: int | None = None,
) -> dict[str, Any]:
    """Fetch a restaurant summary (no description) and its dishes with safety flags."""
    constraints = merge_constraints(user, extra_allergens, extra_budget)

    with get_conn() as conn:
        centroids = get_city_centroids(conn)
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {SAFE_RESTAURANT_SELECT} FROM restaurants WHERE id = %s",
                (restaurant_id,),
            )
            restaurant = cur.fetchone()
            if restaurant is None:
                raise AppError(
                    code="restaurant_not_found",
                    message=f"Restaurant '{restaurant_id}' not found",
                    status_code=404,
                )

            cur.execute(
                f"SELECT {DISH_SELECT} FROM dishes WHERE restaurant_id = %s ORDER BY id",
                (restaurant_id,),
            )
            dishes = cur.fetchall()

    dist_km, travel_minutes = compute_restaurant_travel(restaurant, centroids)
    rest_summary = strip_restaurant_description(restaurant)
    rest_summary["distance_km"] = dist_km
    rest_summary["eta_minutes"] = (
        round(min(d["prep_minutes"] for d in dishes) + travel_minutes)
        if dishes
        else round(travel_minutes)
    )

    menu_dishes: list[dict[str, Any]] = []
    for dish in dishes:
        safety = check_dish_safety(constraints.diet, constraints.allergens, dish)
        enriched = dict(dish)
        enriched["eta_minutes"] = round(dish["prep_minutes"] + travel_minutes)
        enriched["safe"] = safety.safe
        enriched["unsafe_reasons"] = safety.reasons
        menu_dishes.append(enriched)

    return {
        "restaurant": rest_summary,
        "dishes": menu_dishes,
        "effective_diet": constraints.diet,
        "effective_allergens": constraints.allergens,
        "effective_budget": constraints.budget,
    }
