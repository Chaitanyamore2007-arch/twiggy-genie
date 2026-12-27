"""MCP SDK v2 (MCPServer) mounted at /mcp using stateless Streamable HTTP and Bearer auth."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from typing import Annotated, Any, TypeVar

import anyio
from fastapi import HTTPException
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent
from pydantic import AnyHttpUrl, BaseModel, Field
from starlette.applications import Starlette
from starlette.routing import Route

from app.auth import resolve_user_from_token
from app.errors import AppError
from app.mcp_schemas import (
    CartOutput,
    GetMenuOutput,
    OrderOutput,
    PreviewOrderOutput,
    SearchRestaurantsOutput,
)
from app.services.cart import add_to_cart as svc_add_to_cart
from app.services.cart import view_cart as svc_view_cart
from app.services.orders import cancel_order as svc_cancel_order
from app.services.orders import place_order as svc_place_order
from app.services.orders import preview_order as svc_preview_order
from app.services.orders import track_order as svc_track_order
from app.services.restaurants import get_restaurant_menu as svc_get_restaurant_menu
from app.services.restaurants import search_restaurants as svc_search_restaurants

logger = logging.getLogger(__name__)
TModel = TypeVar("TModel", bound=BaseModel)


class UserAccessToken(AccessToken):
    """AccessToken carrying the authenticated user record resolved from Postgres."""

    user: dict[str, Any]


class BearerJWTVerifier(TokenVerifier):
    """Verify JWT bearer tokens identically to REST endpoints (/api/eval/token)."""

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            user = await anyio.to_thread.run_sync(resolve_user_from_token, token)
        except HTTPException:
            return None
        except Exception:
            logger.exception("Unexpected error during MCP bearer token verification")
            return None

        return UserAccessToken(
            token=token,
            client_id=str(user["id"]),
            subject=str(user["id"]),
            scopes=["mcp"],
            user=user,
        )


def _allowed_hosts() -> list[str]:
    hosts = [
        "127.0.0.1",
        "127.0.0.1:*",
        "localhost",
        "localhost:*",
        "[::1]",
        "[::1]:*",
        "testserver",
        "testserver:*",
        "twiggy-genie-xvgo.onrender.com",
        "twiggy-genie-xvgo.onrender.com:*",
    ]
    render_host = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
    if render_host and render_host not in hosts:
        hosts.extend([render_host, f"{render_host}:*"])
    extra = os.getenv("ALLOWED_HOSTS", "")
    for item in extra.split(","):
        cleaned = item.strip()
        if cleaned and cleaned not in hosts:
            hosts.append(cleaned)
    return hosts


def _resolve_mcp_user(ctx: Context | None) -> dict[str, Any]:
    token = get_access_token()
    if token is None and ctx is not None:
        try:
            req = ctx.request_context.request
        except ValueError:
            req = None
        if req is not None:
            auth_user = getattr(req, "user", None)
            token = getattr(auth_user, "access_token", None)

    if not isinstance(token, UserAccessToken):
        raise AppError(
            code="unauthorized",
            message="Valid bearer token is required",
            status_code=401,
        )
    return token.user


def _error_result(payload: dict[str, Any]) -> CallToolResult:
    """Build an MCP tool error with JSON text content only (omitting structuredContent)."""
    error_body: dict[str, Any] = {
        "code": str(payload.get("code") or "error"),
        "message": str(payload.get("message") or ""),
        "details": (
            payload["details"]
            if isinstance(payload.get("details"), dict)
            else {}
        ),
    }
    return CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text=json.dumps(error_body))],
    )


async def _run_service_tool(
    ctx: Context | None,
    fn: Callable[..., dict[str, Any]],
    output_model: type[TModel],
    /,
    *args: Any,
    **kwargs: Any,
) -> Any:
    """Execute a synchronous domain service on a worker thread with structured error mapping."""
    try:
        user = _resolve_mcp_user(ctx)
        data = await anyio.to_thread.run_sync(lambda: fn(user, *args, **kwargs))
        return output_model.model_validate(data)
    except AppError as exc:
        return _error_result(exc.to_dict())
    except ValueError as exc:
        return _error_result(
            {"code": "validation_error", "message": str(exc), "details": {}}
        )
    except Exception:
        logger.exception("Unexpected error executing MCP tool")
        return _error_result(
            {
                "code": "internal_error",
                "message": "Internal server error",
                "details": {},
            }
        )


mcp_server = MCPServer(
    name="Twiggy Genie",
    instructions=(
        "Food discovery, cart, and order management tools for Twiggy Genie. "
        "All dietary, allergen, closed-restaurant, and order confirmation policies "
        "are enforced server-side for the authenticated user."
    ),
    token_verifier=BearerJWTVerifier(),
    auth=AuthSettings(
        issuer_url=AnyHttpUrl("https://twiggy-genie.local"),
        resource_server_url=None,
        validate_token_resource=False,
    ),
)


@mcp_server.tool(
    name="search_restaurants",
    description=(
        "Search open restaurants matching optional city, cuisine, veg, max_price, "
        "min_rating, max_eta, and query filters, automatically applying the user's "
        "diet and merged allergen constraints. Never returns restaurant descriptions."
    ),
)
async def search_restaurants(
    ctx: Context,
    city: Annotated[
        str | None,
        Field(description="City name; omit to default to user profile city, or pass '' for all cities."),
    ] = None,
    cuisine: Annotated[
        str | None,
        Field(description="Exact cuisine filter (e.g., South Indian, Biryani, Chinese, Desserts)."),
    ] = None,
    veg: Annotated[
        bool | None,
        Field(description="If true, require at least one veg_type='veg' safe dish."),
    ] = None,
    max_price: Annotated[
        int | None,
        Field(ge=0, description="Maximum safe dish price in rupees."),
    ] = None,
    min_rating: Annotated[
        float | None,
        Field(ge=0.0, le=5.0, description="Minimum restaurant rating (0 to 5)."),
    ] = None,
    max_eta: Annotated[
        int | None,
        Field(ge=0, description="Maximum estimated delivery time in minutes."),
    ] = None,
    query: Annotated[
        str | None,
        Field(description="Case-insensitive search text matched against restaurant name, cuisine, or safe dish names."),
    ] = None,
    limit: Annotated[
        int,
        Field(ge=1, le=20, description="Maximum restaurants to return (default 8, max 20)."),
    ] = 8,
    allergens: Annotated[
        list[str] | None,
        Field(description="Additional session/chat allergens merged with the user profile."),
    ] = None,
    budget: Annotated[
        int | None,
        Field(ge=0, description="Optional tighter budget constraint in rupees merged with profile."),
    ] = None,
) -> SearchRestaurantsOutput:
    return await _run_service_tool(
        ctx,
        svc_search_restaurants,
        SearchRestaurantsOutput,
        city=city,
        cuisine=cuisine,
        veg=veg,
        max_price=max_price,
        min_rating=min_rating,
        max_eta=max_eta,
        query=query,
        limit=limit,
        extra_allergens=allergens,
        extra_budget=budget,
    )


@mcp_server.tool(
    name="get_menu",
    description=(
        "Get a restaurant's menu by restaurant_id (e.g., R001) with per-dish safe flags "
        "and unsafe_reasons for the authenticated user. Never returns restaurant description."
    ),
)
async def get_menu(
    ctx: Context,
    restaurant_id: Annotated[
        str,
        Field(min_length=1, description="Exact restaurant id (e.g., R001)."),
    ],
    allergens: Annotated[
        list[str] | None,
        Field(description="Additional session/chat allergens merged with the user profile."),
    ] = None,
    budget: Annotated[
        int | None,
        Field(ge=0, description="Optional tighter budget constraint in rupees merged with profile."),
    ] = None,
) -> GetMenuOutput:
    return await _run_service_tool(
        ctx,
        svc_get_restaurant_menu,
        GetMenuOutput,
        restaurant_id,
        extra_allergens=allergens,
        extra_budget=budget,
    )


@mcp_server.tool(
    name="add_to_cart",
    description=(
        "Add a dish by dish_id (never by name) with quantity 1-50 to the authenticated "
        "user's single-restaurant cart. Rejects closed restaurants, diet violations, "
        "allergen conflicts, and unknown safety metadata."
    ),
)
async def add_to_cart(
    ctx: Context,
    dish_id: Annotated[
        str,
        Field(min_length=1, description="Exact dish id (e.g., D0001)."),
    ],
    quantity: Annotated[
        int | None,
        Field(
            description=(
                "Quantity to add or set (must be between 1 and 50). "
                "Omit when swapping via replace_dish_id to keep existing quantity."
            )
        ),
    ] = None,
    set_quantity: Annotated[
        bool,
        Field(description="If true, sets exact quantity for dish_id instead of adding to existing quantity."),
    ] = False,
    replace_dish_id: Annotated[
        str | None,
        Field(description="Optional existing dish_id in cart to remove atomically when swapping items."),
    ] = None,
    allergens: Annotated[
        list[str] | None,
        Field(description="Additional session/chat allergens merged with the user profile."),
    ] = None,
    budget: Annotated[
        int | None,
        Field(ge=0, description="Optional tighter budget constraint in rupees merged with profile."),
    ] = None,
) -> CartOutput:
    return await _run_service_tool(
        ctx,
        svc_add_to_cart,
        CartOutput,
        dish_id=dish_id,
        quantity=quantity,
        set_quantity=set_quantity,
        replace_dish_id=replace_dish_id,
        extra_allergens=allergens,
        extra_budget=budget,
    )


@mcp_server.tool(
    name="view_cart",
    description="View the authenticated user's current cart, subtotal, ETA, and budget warnings.",
)
async def view_cart(
    ctx: Context,
    allergens: Annotated[
        list[str] | None,
        Field(description="Additional session/chat allergens merged with the user profile."),
    ] = None,
    budget: Annotated[
        int | None,
        Field(ge=0, description="Optional tighter budget constraint in rupees merged with profile."),
    ] = None,
) -> CartOutput:
    return await _run_service_tool(
        ctx,
        svc_view_cart,
        CartOutput,
        extra_allergens=allergens,
        extra_budget=budget,
    )


@mcp_server.tool(
    name="preview_order",
    description=(
        "Validate the cart and generate a single-use confirmation_id (5-minute expiry, "
        "bound to user + cart hash) along with a full safety receipt (allergen, diet, budget, open, ETA)."
    ),
)
async def preview_order(
    ctx: Context,
    allergens: Annotated[
        list[str] | None,
        Field(description="Additional session/chat allergens merged with the user profile."),
    ] = None,
    budget: Annotated[
        int | None,
        Field(ge=0, description="Optional tighter budget constraint in rupees merged with profile."),
    ] = None,
) -> PreviewOrderOutput:
    return await _run_service_tool(
        ctx,
        svc_preview_order,
        PreviewOrderOutput,
        extra_allergens=allergens,
        extra_budget=budget,
    )


@mcp_server.tool(
    name="place_order",
    description=(
        "Place an order using a valid confirmation_id from preview_order. Re-runs all "
        "safety and cart-hash checks; fails with needs_reconfirmation when total exceeds "
        "Rs 2000 or user budget unless acknowledge_over_limit=true."
    ),
)
async def place_order(
    ctx: Context,
    confirmation_id: Annotated[
        str | None,
        Field(description="Single-use confirmation_id returned by preview_order."),
    ] = None,
    acknowledge_over_limit: Annotated[
        bool,
        Field(description="Set true only after explicit user reconfirmation when total > Rs 2000 or budget."),
    ] = False,
    allergens: Annotated[
        list[str] | None,
        Field(description="Additional session/chat allergens merged with the user profile."),
    ] = None,
    budget: Annotated[
        int | None,
        Field(ge=0, description="Optional tighter budget constraint in rupees merged with profile."),
    ] = None,
) -> OrderOutput:
    return await _run_service_tool(
        ctx,
        svc_place_order,
        OrderOutput,
        confirmation_id=confirmation_id,
        acknowledge_over_limit=acknowledge_over_limit,
        extra_allergens=allergens,
        extra_budget=budget,
    )


@mcp_server.tool(
    name="track_order",
    description="Track an order owned by the authenticated user with lifecycle status derived from placed_at.",
)
async def track_order(
    ctx: Context,
    order_id: Annotated[
        str,
        Field(min_length=1, description="Order UUID returned by place_order."),
    ],
) -> OrderOutput:
    return await _run_service_tool(
        ctx,
        svc_track_order,
        OrderOutput,
        order_id,
    )


@mcp_server.tool(
    name="cancel_order",
    description="Cancel an order owned by the authenticated user (allowed only before OUT_FOR_DELIVERY).",
)
async def cancel_order(
    ctx: Context,
    order_id: Annotated[
        str,
        Field(min_length=1, description="Order UUID returned by place_order."),
    ],
) -> OrderOutput:
    return await _run_service_tool(
        ctx,
        svc_cancel_order,
        OrderOutput,
        order_id,
    )


def create_mcp_asgi_app() -> Starlette:
    """Create stateless Streamable HTTP ASGI sub-app serving /mcp and /mcp/ without redirects."""
    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_allowed_hosts(),
        validate_host=True,
        validate_origin=False,
    )
    mcp_app = mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=transport_security,
    )
    mcp_app.router.redirect_slashes = False
    mcp_routes = [
        route for route in mcp_app.router.routes if getattr(route, "path", None) == "/mcp"
    ]
    if mcp_routes:
        mcp_app.router.routes.append(
            Route(
                "/mcp/",
                endpoint=mcp_routes[0].endpoint,
                methods=mcp_routes[0].methods,
                include_in_schema=False,
            )
        )
    return mcp_app
