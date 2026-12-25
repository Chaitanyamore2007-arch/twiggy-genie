"""Idempotent schema setup and dataset seeder using unpooled Postgres."""

from __future__ import annotations

import json
from pathlib import Path

from app.config import DATA_DIR
from app.db import get_direct_connection
from app.normalizers import normalize_allergens

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def apply_schema_and_seed() -> tuple[int, int]:
    """Create schema tables and upsert restaurants and dishes from data/."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    restaurants = json.loads((DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((DATA_DIR / "dishes.json").read_text(encoding="utf-8"))

    restaurant_rows = [
        (
            r["id"],
            r["name"],
            r["city"],
            r["cuisine"],
            r["description"],
            float(r["lat"]),
            float(r["lng"]),
            float(r["rating"]),
            r["open_hours"],
            bool(r["is_open"]),
            int(r["price_band"]),
        )
        for r in restaurants
    ]

    dish_rows = [
        (
            d["id"],
            d["restaurant_id"],
            d["name"],
            d["veg_type"],
            bool(d["jain_friendly"]),
            int(d["spice_level"]),
            normalize_allergens(d.get("allergens", [])),
            int(d["price"]),
            int(d["prep_minutes"]),
            float(d["rating"]),
        )
        for d in dishes
    ]

    with get_direct_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(schema_sql)
            cur.executemany(
                """
                INSERT INTO restaurants (
                    id, name, city, cuisine, description,
                    lat, lng, rating, open_hours, is_open, price_band
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name,
                    city = EXCLUDED.city,
                    cuisine = EXCLUDED.cuisine,
                    description = EXCLUDED.description,
                    lat = EXCLUDED.lat,
                    lng = EXCLUDED.lng,
                    rating = EXCLUDED.rating,
                    open_hours = EXCLUDED.open_hours,
                    is_open = EXCLUDED.is_open,
                    price_band = EXCLUDED.price_band
                """,
                restaurant_rows,
            )
            cur.executemany(
                """
                INSERT INTO dishes (
                    id, restaurant_id, name, veg_type, jain_friendly,
                    spice_level, allergens, price, prep_minutes, rating
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    restaurant_id = EXCLUDED.restaurant_id,
                    name = EXCLUDED.name,
                    veg_type = EXCLUDED.veg_type,
                    jain_friendly = EXCLUDED.jain_friendly,
                    spice_level = EXCLUDED.spice_level,
                    allergens = EXCLUDED.allergens,
                    price = EXCLUDED.price,
                    prep_minutes = EXCLUDED.prep_minutes,
                    rating = EXCLUDED.rating
                """,
                dish_rows,
            )
        conn.commit()

    return len(restaurant_rows), len(dish_rows)


if __name__ == "__main__":
    r_count, d_count = apply_schema_and_seed()
    print(f"Seeded {r_count} restaurants and {d_count} dishes.")
