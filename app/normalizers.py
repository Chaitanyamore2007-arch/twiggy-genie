"""Input normalizers and canonical validators for diet, allergens, and city."""

from __future__ import annotations

from app.config import ALLOWED_ALLERGENS, ALLOWED_DIETS, KNOWN_CITIES

ALLERGEN_ALIASES: dict[str, str] = {
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "gluten": "gluten",
    "wheat": "gluten",
    "soy": "soy",
    "soya": "soy",
    "soybean": "soy",
    "soybeans": "soy",
    "soyabean": "soy",
    "soyabeans": "soy",
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "tree_nut": "tree_nut",
    "tree_nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "almond": "tree_nut",
    "almonds": "tree_nut",
    "cashew": "tree_nut",
    "cashews": "tree_nut",
    "walnut": "tree_nut",
    "walnuts": "tree_nut",
    "pistachio": "tree_nut",
    "pistachios": "tree_nut",
    "egg": "egg",
    "eggs": "egg",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "shrimps": "shellfish",
    "crab": "shellfish",
    "crabs": "shellfish",
    "lobster": "shellfish",
    "lobsters": "shellfish",
}

DIET_ALIASES: dict[str, str] = {
    "veg": "veg",
    "vegetarian": "veg",
    "jain": "jain",
    "eggetarian": "eggetarian",
    "nonveg": "nonveg",
    "non_veg": "nonveg",
    "non-veg": "nonveg",
}

_CITY_LOOKUP = {city.lower(): city for city in KNOWN_CITIES}


def normalize_diet(raw: str) -> str:
    """Normalize diet label or raise ValueError for unsupported diets."""
    key = raw.strip().lower().replace(" ", "_")
    canonical = DIET_ALIASES.get(key)
    if canonical not in ALLOWED_DIETS:
        raise ValueError(
            f"Unsupported diet '{raw}'. Allowed: {sorted(ALLOWED_DIETS)}"
        )
    return canonical


def normalize_allergen(raw: str) -> str:
    """Normalize an allergen alias to its canonical name or raise ValueError."""
    key = raw.strip().lower().replace("-", "_").replace(" ", "_")
    canonical = ALLERGEN_ALIASES.get(key)
    if canonical not in ALLOWED_ALLERGENS:
        raise ValueError(
            f"Unknown allergen '{raw}'. Allowed: {sorted(ALLOWED_ALLERGENS)}"
        )
    return canonical


def normalize_allergens(items: list[str] | None) -> list[str]:
    """Normalize and deduplicate a list of allergens while preserving order."""
    if not items:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        canonical = normalize_allergen(item)
        if canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return result


def parse_allergen_query_params(values: list[str] | None) -> list[str] | None:
    """Flatten repeated or comma-separated allergen query params before normalization."""
    if not values:
        return None
    parts: list[str] = []
    for raw in values:
        for token in raw.split(","):
            stripped = token.strip()
            if stripped:
                parts.append(stripped)
    return parts or None


def normalize_city(raw: str | None) -> str:
    """Trim city name and canonicalize casing for known dataset cities."""
    if not raw:
        return ""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    return _CITY_LOOKUP.get(cleaned.lower(), cleaned)
