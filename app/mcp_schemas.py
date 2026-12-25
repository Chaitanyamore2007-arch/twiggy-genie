"""Typed Pydantic output schemas for the 8 Twiggy Genie MCP tools."""

from __future__ import annotations

from pydantic import BaseModel


class RestaurantSummary(BaseModel):
    """Public restaurant fields (never includes description)."""

    id: str
    name: str
    city: str
    cuisine: str
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float | None = None
    eta_minutes: int | None = None


class RestaurantSearchItem(RestaurantSummary):
    """Restaurant search match with minimum price and ETA among safe dishes."""

    distance_km: float
    eta_minutes: int
    min_price: int
    matching_dish_count: int


class SearchRestaurantsOutput(BaseModel):
    """Output schema for search_restaurants."""

    restaurants: list[RestaurantSearchItem]
    count: int
    effective_diet: str
    effective_allergens: list[str]
    effective_budget: int


class MenuDishItem(BaseModel):
    """Dish entry on a restaurant menu with server-computed safety flags."""

    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int
    safe: bool
    unsafe_reasons: list[str]


class GetMenuOutput(BaseModel):
    """Output schema for get_menu."""

    restaurant: RestaurantSummary
    dishes: list[MenuDishItem]
    effective_diet: str
    effective_allergens: list[str]
    effective_budget: int


class CartItemOutput(BaseModel):
    """Single dish line inside a user's cart."""

    dish_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    quantity: int
    line_total: int
    safe: bool
    unsafe_reasons: list[str]
    safety_code: str | None = None


class CartOutput(BaseModel):
    """Output schema for add_to_cart and view_cart."""

    restaurant: RestaurantSummary | None = None
    items: list[CartItemOutput]
    subtotal: int
    item_count: int
    eta_minutes: int | None = None
    travel_minutes: float | None = None
    distance_km: float | None = None
    max_prep_minutes: int | None = None
    cart_hash: str | None = None
    effective_diet: str
    effective_allergens: list[str]
    effective_budget: int
    over_budget: bool
    over_2000: bool
    needs_reconfirmation: bool


class AllergenReceipt(BaseModel):
    ok: bool
    checked_allergens: list[str]


class DietReceipt(BaseModel):
    ok: bool
    diet: str


class BudgetReceipt(BaseModel):
    ok: bool
    total: int
    effective_budget: int
    limit_2000: int
    over_budget: bool
    over_2000: bool
    needs_reconfirmation: bool


class OpenReceipt(BaseModel):
    ok: bool
    restaurant_id: str
    is_open: bool


class EtaReceipt(BaseModel):
    eta_minutes: int
    prep_minutes: int
    base_minutes: int
    travel_minutes: float
    distance_km: float


class SafetyReceipt(BaseModel):
    """Structured safety receipt emitted by preview_order."""

    allergen: AllergenReceipt
    diet: DietReceipt
    budget: BudgetReceipt
    open: OpenReceipt
    eta: EtaReceipt


class PreviewOrderOutput(BaseModel):
    """Output schema for preview_order."""

    confirmation_id: str
    expires_at: str
    ttl_seconds: int
    cart_hash: str
    restaurant: RestaurantSummary
    items: list[CartItemOutput]
    total: int
    eta_minutes: int
    needs_reconfirmation: bool
    over_budget: bool
    over_2000: bool
    safety_receipt: SafetyReceipt


class OrderItemOutput(BaseModel):
    dish_id: str
    dish_name: str
    unit_price: int
    quantity: int
    line_total: int


class OrderTimelineStage(BaseModel):
    status: str
    at: str
    reached: bool


class OrderOutput(BaseModel):
    """Output schema for place_order, track_order, and cancel_order."""

    id: str
    restaurant_id: str
    restaurant_name: str
    status: str
    can_cancel: bool
    total: int
    eta_minutes: int
    placed_at: str
    cancelled_at: str | None = None
    elapsed_seconds: float
    items: list[OrderItemOutput]
    timeline: list[OrderTimelineStage]
