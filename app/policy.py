"""Enforced policy rules for diet, allergens, privacy, limits, and order lifecycle."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import (
    ALLOWED_ALLERGENS,
    ALLOWED_DIETS,
    CANCELLABLE_ORDER_STATUSES,
    MAX_CART_WITHOUT_RECONFIRM,
    ORDER_STAGE_THRESHOLDS_SECONDS,
)
from app.errors import AppError
from app.normalizers import normalize_allergens, normalize_diet

ALLOWED_VEG_TYPES = frozenset({"veg", "egg", "nonveg"})
SAFE_RESTAURANT_KEYS = (
    "id",
    "name",
    "city",
    "cuisine",
    "lat",
    "lng",
    "rating",
    "open_hours",
    "is_open",
    "price_band",
)


@dataclass(frozen=True)
class EffectiveConstraints:
    """Merged user profile and per-request chat constraints."""

    diet: str
    allergens: list[str]
    budget: int


@dataclass(frozen=True)
class DishSafetyResult:
    """Result of checking a dish against diet, allergens, and metadata completeness."""

    safe: bool
    reasons: list[str]
    code: str | None = None


def strip_restaurant_description(row: dict[str, Any]) -> dict[str, Any]:
    """Return a restaurant dict containing only safe public fields (never description)."""
    return {k: row[k] for k in SAFE_RESTAURANT_KEYS if k in row}


def merge_constraints(
    user: dict[str, Any],
    extra_allergens: list[str] | None = None,
    extra_budget: int | None = None,
) -> EffectiveConstraints:
    """Merge profile constraints with chat-stated constraints (only ever tightening)."""
    try:
        diet = normalize_diet(str(user.get("diet", "")))
    except ValueError as exc:
        raise AppError(
            code="unknown_safety_data",
            message=f"Unknown data safety rule: {exc}",
            status_code=422,
        ) from exc

    try:
        profile_allergens = normalize_allergens(user.get("allergens"))
    except ValueError as exc:
        raise AppError(
            code="unknown_safety_data",
            message=f"Unknown data safety rule: {exc}",
            status_code=422,
        ) from exc

    try:
        chat_allergens = normalize_allergens(extra_allergens)
    except ValueError as exc:
        raise AppError(
            code="invalid_allergen",
            message=f"Allergen validation rule: {exc}",
            status_code=422,
        ) from exc

    merged_allergens = list(dict.fromkeys([*profile_allergens, *chat_allergens]))

    raw_profile_budget = user.get("budget")
    if not isinstance(raw_profile_budget, int) or raw_profile_budget < 0:
        raise AppError(
            code="unknown_safety_data",
            message="Unknown data safety rule: missing or invalid user budget",
            status_code=422,
        )

    effective_budget = raw_profile_budget
    if extra_budget is not None:
        if not isinstance(extra_budget, int) or extra_budget < 0:
            raise AppError(
                code="invalid_budget",
                message="Budget constraint must be a non-negative integer",
                status_code=422,
            )
        effective_budget = min(raw_profile_budget, extra_budget)

    return EffectiveConstraints(
        diet=diet,
        allergens=merged_allergens,
        budget=effective_budget,
    )


def check_dish_safety(
    diet: str | None,
    effective_allergens: list[str],
    dish: dict[str, Any],
) -> DishSafetyResult:
    """Enforce allergen, diet, and unknown-metadata=unsafe rules for a dish."""
    reasons: list[str] = []
    primary_code: str | None = None

    if not diet or diet not in ALLOWED_DIETS:
        return DishSafetyResult(
            safe=False,
            reasons=["Unknown data safety rule: user diet is unknown"],
            code="unknown_safety_data",
        )

    veg_type = dish.get("veg_type")
    jain_friendly = dish.get("jain_friendly")
    raw_dish_allergens = dish.get("allergens")

    if (
        veg_type not in ALLOWED_VEG_TYPES
        or not isinstance(jain_friendly, bool)
        or raw_dish_allergens is None
        or not isinstance(raw_dish_allergens, list)
    ):
        return DishSafetyResult(
            safe=False,
            reasons=["Unknown data safety rule: dish diet or allergen metadata is missing"],
            code="unknown_safety_data",
        )

    try:
        dish_allergens = normalize_allergens(raw_dish_allergens)
    except ValueError as exc:
        return DishSafetyResult(
            safe=False,
            reasons=[f"Unknown data safety rule: unrecognized dish allergen ({exc})"],
            code="unknown_safety_data",
        )

    if any(a not in ALLOWED_ALLERGENS for a in dish_allergens):
        return DishSafetyResult(
            safe=False,
            reasons=["Unknown data safety rule: dish contains unvalidated allergen"],
            code="unknown_safety_data",
        )

    conflicts = [a for a in effective_allergens if a in dish_allergens]
    if conflicts:
        primary_code = "allergen_violation"
        reasons.append(
            f"Allergen rule: dish '{dish.get('name', dish.get('id'))}' contains "
            f"restricted allergen(s): {', '.join(conflicts)}"
        )

    diet_ok = False
    if diet == "veg":
        diet_ok = veg_type == "veg"
    elif diet == "eggetarian":
        diet_ok = veg_type in ("veg", "egg")
    elif diet == "jain":
        diet_ok = jain_friendly is True and veg_type == "veg"
    elif diet == "nonveg":
        diet_ok = True

    if not diet_ok:
        if primary_code is None:
            primary_code = "diet_violation"
        reasons.append(
            f"Diet rule: '{diet}' diet does not allow dish with "
            f"veg_type='{veg_type}' and jain_friendly={jain_friendly}"
        )

    return DishSafetyResult(safe=not reasons, reasons=reasons, code=primary_code)


def assert_restaurant_open(restaurant: dict[str, Any]) -> None:
    """Reject closed restaurants strictly using is_open (never open_hours)."""
    if restaurant.get("is_open") is not True:
        raise AppError(
            code="restaurant_closed",
            message=(
                f"Closed restaurant rule: restaurant {restaurant['id']} "
                f"({restaurant['name']}) is currently closed"
            ),
            status_code=400,
            details={"restaurant_id": restaurant["id"], "rule": "is_open"},
        )


def compute_cart_hash(restaurant_id: str, items: list[dict[str, Any]]) -> str:
    """Compute a deterministic hash over restaurant_id, dish_ids, quantities, and unit prices."""
    canonical_items = sorted(
        (
            {
                "dish_id": str(item["dish_id"]),
                "quantity": int(item["quantity"]),
                "price": int(item["price"]),
            }
            for item in items
        ),
        key=lambda x: x["dish_id"],
    )
    payload = json.dumps(
        {"restaurant_id": restaurant_id, "items": canonical_items},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def check_over_limit(
    *,
    total: int,
    effective_budget: int,
    acknowledge_over_limit: bool,
) -> tuple[bool, bool, bool]:
    """Check Rs 2000 and budget thresholds; raise needs_reconfirmation if unacknowledged."""
    over_2000 = total > MAX_CART_WITHOUT_RECONFIRM
    over_budget = total > effective_budget
    needs_reconfirmation = over_2000 or over_budget
    if needs_reconfirmation and not acknowledge_over_limit:
        reasons: list[str] = []
        if over_2000:
            reasons.append(f"total Rs {total} exceeds Rs {MAX_CART_WITHOUT_RECONFIRM}")
        if over_budget:
            reasons.append(f"total Rs {total} exceeds budget Rs {effective_budget}")
        raise AppError(
            code="needs_reconfirmation",
            message=(
                "Reconfirmation rule: " + " and ".join(reasons)
                + "; set acknowledge_over_limit=true to confirm"
            ),
            status_code=409,
            details={
                "total": total,
                "effective_budget": effective_budget,
                "limit_2000": MAX_CART_WITHOUT_RECONFIRM,
                "over_2000": over_2000,
                "over_budget": over_budget,
            },
        )
    return over_2000, over_budget, needs_reconfirmation


def derive_order_status(
    placed_at: datetime,
    cancelled_at: datetime | None = None,
    now: datetime | None = None,
) -> str:
    """Derive current order lifecycle status solely from placed_at and cancelled_at."""
    if cancelled_at is not None:
        return "CANCELLED"

    ref_now = now or datetime.now(timezone.utc)
    if placed_at.tzinfo is None:
        placed_at = placed_at.replace(tzinfo=timezone.utc)
    if cancelled_at is not None and cancelled_at.tzinfo is None:
        cancelled_at = cancelled_at.replace(tzinfo=timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    elapsed = max(0.0, (ref_now - placed_at).total_seconds())
    current = ORDER_STAGE_THRESHOLDS_SECONDS[0][1]
    for threshold_sec, stage in ORDER_STAGE_THRESHOLDS_SECONDS:
        if elapsed >= threshold_sec:
            current = stage
    return current


def can_cancel_order(status: str) -> bool:
    """Return True only when order status precedes OUT_FOR_DELIVERY."""
    return status in CANCELLABLE_ORDER_STATUSES


def build_order_timeline(
    placed_at: datetime,
    cancelled_at: datetime | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Build stage timeline with reached flags derived from placed_at."""
    ref_now = now or datetime.now(timezone.utc)
    if placed_at.tzinfo is None:
        placed_at = placed_at.replace(tzinfo=timezone.utc)
    if cancelled_at is not None and cancelled_at.tzinfo is None:
        cancelled_at = cancelled_at.replace(tzinfo=timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    elapsed = max(0.0, (ref_now - placed_at).total_seconds())
    timeline: list[dict[str, Any]] = []
    for threshold_sec, stage in ORDER_STAGE_THRESHOLDS_SECONDS:
        at_ts = placed_at + timedelta(seconds=threshold_sec)
        reached = elapsed >= threshold_sec and (
            cancelled_at is None or at_ts <= cancelled_at
        )
        timeline.append(
            {
                "status": stage,
                "at": at_ts.isoformat(),
                "reached": reached,
            }
        )
    if cancelled_at is not None:
        timeline.append(
            {
                "status": "CANCELLED",
                "at": cancelled_at.isoformat(),
                "reached": True,
            }
        )
    return timeline
