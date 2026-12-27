"""Genie agent loop calling the 8 MCP tools over MCP ClientSession with code-enforced guardrails."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import anyio
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.config import (
    MAX_CART_WITHOUT_RECONFIRM,
    MAX_CHAT_HISTORY_MESSAGES,
    MAX_GENIE_TOOL_STEPS,
)
from app.constraints import (
    detect_ambiguous_request,
    detect_set_quantity,
    extract_chat_constraints,
    is_explicit_no,
    is_explicit_yes,
    is_swap_request,
    user_specified_quantity,
)
from app.db import get_conn
from app.errors import AppError
from app.llm import LLMAdapter, LLMUsage, RateLimitExhaustedError
from app.normalizers import normalize_allergens

logger = logging.getLogger(__name__)

_CONSTRAINT_TOOLS = frozenset(
    {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
    }
)


_HIDDEN_LLM_PARAMS = frozenset({"allergens", "budget"})

_LLM_TOOL_DESCRIPTIONS: dict[str, str] = {
    "search_restaurants": "Search open restaurants.",
    "get_menu": "Get restaurant menu with safe dish flags.",
    "add_to_cart": "Add dish_id (qty 1-50) to cart, or edit/swap.",
    "view_cart": "View current cart.",
    "preview_order": "Preview cart and safety receipt.",
    "place_order": "Place confirmed order.",
    "track_order": "Track order status.",
    "cancel_order": "Cancel order before delivery.",
}


def prepare_llm_tool_def(tool: Any) -> dict[str, Any]:
    """Build a compact LLM-only tool definition (name+description+inputSchema; no outputSchema/$defs/allergens/budget)."""
    raw_schema = dict(getattr(tool, "input_schema", None) or {})
    raw_schema.pop("$defs", None)
    raw_schema.pop("$schema", None)
    raw_schema.pop("title", None)
    raw_schema.pop("additionalProperties", None)

    props = dict(raw_schema.get("properties") or {})
    compact_props: dict[str, Any] = {}
    for pname, pspec in props.items():
        if pname in _HIDDEN_LLM_PARAMS:
            continue
        if isinstance(pspec, dict):
            # Keep only schema shape (and unwrap nullable anyOf) without verbose prose
            cleaned = dict(pspec)
            cleaned.pop("title", None)
            cleaned.pop("default", None)
            if "anyOf" in cleaned and isinstance(cleaned["anyOf"], list):
                non_null = [
                    b for b in cleaned["anyOf"]
                    if isinstance(b, dict) and b.get("type") != "null"
                ]
                if non_null:
                    cleaned = dict(non_null[0])
            cleaned.pop("description", None)
            compact_props[pname] = cleaned
        else:
            compact_props[pname] = pspec

    required = [
        r for r in (raw_schema.get("required") or [])
        if r not in _HIDDEN_LLM_PARAMS and r in compact_props
    ]
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": compact_props,
    }
    if required:
        input_schema["required"] = required

    name = str(tool.name)
    desc = _LLM_TOOL_DESCRIPTIONS.get(name) or (getattr(tool, "description", None) or "")
    return {
        "name": name,
        "description": desc,
        "inputSchema": input_schema,
    }


def _approx_tokens(obj: Any) -> int:
    """Rough char/4 token estimate for per-component telemetry alongside exact provider usage."""
    text = obj if isinstance(obj, str) else json.dumps(obj, separators=(",", ":"))
    return max(1, (len(text) + 3) // 4) if text else 0


def _strip_description(obj: Any) -> Any:
    if isinstance(obj, list):
        return [_strip_description(item) for item in obj]
    if isinstance(obj, dict):
        return {
            k: _strip_description(v) for k, v in obj.items() if k != "description"
        }
    return obj


def _compact_tool_result_for_llm(tool_name: str, data: dict[str, Any]) -> dict[str, Any]:
    """Keep prompts small and safe: top 5 restaurants, safe dishes only, never description."""
    cleaned = _strip_description(data)
    if not isinstance(cleaned, dict):
        return {"result": cleaned}

    if isinstance(cleaned.get("code"), str) and "message" in cleaned:
        return cleaned

    if tool_name == "search_restaurants":
        restaurants = cleaned.get("restaurants") or []
        return {
            "matches": [
                f"{r.get('id')} {r.get('name')} ({r.get('cuisine')}, {r.get('rating')}, {r.get('eta_minutes')}m, min {r.get('min_price')})"
                for r in restaurants[:5]
            ],
            "n": len(restaurants),
        }

    if tool_name == "get_menu":
        dishes = cleaned.get("dishes") or []
        safe = [d for d in dishes if d.get("safe") is True]
        rest = cleaned.get("restaurant") or {}
        return {
            "rest": f"{rest.get('id')} {rest.get('name')} ({'open' if rest.get('is_open') else 'closed'}, {rest.get('eta_minutes')}m)",
            "safe": [
                f"{d.get('id')} {d.get('name')} ({d.get('veg_type')}"
                + (", jain" if d.get("jain_friendly") else "")
                + f", spice {d.get('spice_level')}, Rs {d.get('price')}, {d.get('eta_minutes')}m"
                + (f", contains {' '.join(d.get('allergens') or [])}" if d.get("allergens") else "")
                + ")"
                for d in safe[:8]
            ],
            "safe_n": len(safe),
            "unsafe_n": len(dishes) - len(safe),
        }

    if tool_name in ("add_to_cart", "view_cart"):
        rest = cleaned.get("restaurant") or {}
        items = cleaned.get("items") or []
        return {
            "rest": f"{rest.get('id')} {rest.get('name')}" if rest else None,
            "items": [
                f"{i.get('dish_id')} {i.get('name')} x{i.get('quantity')} Rs {i.get('line_total')}"
                for i in items
            ],
            "sub": cleaned.get("subtotal", 0),
            "budget": cleaned.get("effective_budget"),
            "eta": cleaned.get("eta_minutes"),
            "over_2000": bool(cleaned.get("over_2000")),
            "over_budget": bool(cleaned.get("over_budget")),
            "reconfirm": bool(cleaned.get("needs_reconfirmation")),
        }

    if tool_name == "preview_order":
        items = cleaned.get("items") or []
        budget_info = (cleaned.get("safety_receipt") or {}).get("budget") or {}
        return {
            "confirmation_id": cleaned.get("confirmation_id"),
            "items": [
                f"{i.get('dish_id')} {i.get('name')} x{i.get('quantity')} Rs {i.get('line_total')}"
                for i in items
            ],
            "total": cleaned.get("total"),
            "budget": budget_info.get("effective_budget"),
            "eta": cleaned.get("eta_minutes"),
            "over_2000": bool(cleaned.get("over_2000")),
            "over_budget": bool(cleaned.get("over_budget")),
            "reconfirm": bool(cleaned.get("needs_reconfirmation")),
            "receipt": "ok",
        }

    if tool_name in ("place_order", "track_order", "cancel_order"):
        return {
            "id": cleaned.get("id"),
            "restaurant": cleaned.get("restaurant_name"),
            "status": cleaned.get("status"),
            "total": cleaned.get("total"),
            "eta": cleaned.get("eta_minutes"),
            "can_cancel": cleaned.get("can_cancel"),
        }

    return cleaned


def _extract_text_from_content(content: Any) -> str:
    if not content:
        return ""
    parts: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if text is None and isinstance(block, dict):
            text = block.get("text")
        if isinstance(text, str) and text:
            parts.append(text)
    return "\n".join(parts)


def _parse_mcp_result(result: Any) -> tuple[bool, dict[str, Any]]:
    is_err = bool(getattr(result, "is_error", False))
    structured = getattr(result, "structured_content", None)

    if structured is not None and not is_err:
        payload = _strip_description(structured)
        if isinstance(payload, dict):
            return False, payload
        return False, {"result": payload}

    text = _extract_text_from_content(getattr(result, "content", None))
    if text:
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                cleaned = _strip_description(parsed)
                if is_err and "code" not in cleaned:
                    cleaned["code"] = "tool_error"
                return is_err, cleaned
            return is_err, (
                {
                    "code": "tool_error",
                    "message": str(parsed),
                    "details": {"result": _strip_description(parsed)},
                }
                if is_err
                else {"result": _strip_description(parsed)}
            )
        except json.JSONDecodeError:
            if is_err:
                return True, {"code": "tool_error", "message": text, "details": {}}
            return False, {"message": text}

    if structured is not None:
        payload = _strip_description(structured)
        if isinstance(payload, dict):
            return is_err, payload
        return is_err, {"result": payload}

    return is_err, (
        {"code": "tool_error", "message": "Empty tool error response", "details": {}}
        if is_err
        else {}
    )


def _load_or_create_session(user_id: str, session_id: str | None) -> dict[str, Any]:
    uid = uuid.UUID(user_id)
    with get_conn() as conn:
        with conn.cursor() as cur:
            if session_id:
                try:
                    sid = uuid.UUID(session_id)
                except ValueError as exc:
                    raise AppError(
                        "session_not_found",
                        "Chat session not found",
                        404,
                    ) from exc
                cur.execute(
                    """
                    SELECT id::text AS id, constraints_allergens, constraints_budget,
                           pending_preview, history
                    FROM chat_sessions
                    WHERE id = %s AND user_id = %s
                    """,
                    (sid, uid),
                )
                row = cur.fetchone()
                if row is None:
                    raise AppError(
                        "session_not_found",
                        "Chat session not found",
                        404,
                    )
                return row

            new_id = uuid.uuid4()
            cur.execute(
                """
                INSERT INTO chat_sessions (id, user_id)
                VALUES (%s, %s)
                RETURNING id::text AS id, constraints_allergens, constraints_budget,
                          pending_preview, history
                """,
                (new_id, uid),
            )
            row = cur.fetchone()
        conn.commit()
    assert row is not None
    return row


def _save_session(
    *,
    session_id: str,
    user_id: str,
    constraints_allergens: list[str],
    constraints_budget: int | None,
    pending_preview: dict[str, Any] | None,
    history: list[dict[str, Any]],
) -> None:
    capped_history = history[-MAX_CHAT_HISTORY_MESSAGES:]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE chat_sessions
                SET constraints_allergens = %s,
                    constraints_budget = %s,
                    pending_preview = %s::jsonb,
                    history = %s::jsonb,
                    updated_at = NOW()
                WHERE id = %s AND user_id = %s
                """,
                (
                    constraints_allergens,
                    constraints_budget,
                    json.dumps(pending_preview) if pending_preview is not None else None,
                    json.dumps(capped_history),
                    uuid.UUID(session_id),
                    uuid.UUID(user_id),
                ),
            )
        conn.commit()


def get_user_session(user_id: str, session_id: str) -> dict[str, Any]:
    """Fetch a user-owned chat session for UI reload/inspection."""
    return _load_or_create_session(user_id, session_id)


def _merge_session_constraints(
    existing_allergens: list[str],
    existing_budget: int | None,
    new_allergens: list[str] | None,
    new_budget: int | None,
) -> tuple[list[str], int | None]:
    normalized_new: list[str] = []
    if new_allergens:
        try:
            normalized_new = normalize_allergens(new_allergens)
        except ValueError:
            normalized_new = []

    merged_allergens = list(dict.fromkeys([*existing_allergens, *normalized_new]))
    merged_budget = existing_budget
    if isinstance(new_budget, int) and not isinstance(new_budget, bool) and new_budget >= 0:
        merged_budget = (
            new_budget if merged_budget is None else min(merged_budget, new_budget)
        )
    return merged_allergens, merged_budget


def _build_system_prompt(
    *,
    user: dict[str, Any],
    constraints_allergens: list[str],
    constraints_budget: int | None,
    current_cart: dict[str, Any],
    pending_preview: dict[str, Any] | None,
    allow_place_order: bool,
    ambiguous_kind: str | None,
) -> str:
    effective_budget = (
        min(int(user["budget"]), constraints_budget)
        if constraints_budget is not None
        else int(user["budget"])
    )
    all_allergens = list(
        dict.fromkeys([*(user.get("allergens") or []), *constraints_allergens])
    )
    items = current_cart.get("items") or []
    cart_summary = (
        f"{(current_cart.get('restaurant') or {}).get('id')}: "
        + ", ".join(f"{i['dish_id']}({i['name']})x{i['quantity']}" for i in items)
        + f" sub=Rs{current_cart.get('subtotal', 0)}"
        if items
        else "empty"
    )

    lines = [
        "Twiggy Genie food assistant. Use MCP tools only; never invent ids/prices/allergens.",
        f"Profile: diet={user['diet']}, city={user.get('city') or 'any'}, "
        f"allergens={all_allergens}, budget=Rs{effective_budget}. Cart: {cart_summary}.",
        "Rules: get dish_id from get_menu before add_to_cart; refuse diet/allergen-unsafe items & offer safe ones; "
        "budget is a cap on cart TOTAL (never block qty changes or swaps due to budget): apply qty changes (set_quantity=true) "
        "or swaps (replace_dish_id, omit quantity unless user gives a new one) then call preview_order; "
        "if total exceeds budget or Rs2000, warn with total and ask for a second explicit 'yes' before placing.",
    ]
    if ambiguous_kind == "vague_request":
        lines.append("Ambiguous request: ask ONE short clarifying question; do NOT add any dish.")
    if allow_place_order and pending_preview is not None:
        lines.append(
            f"Confirmed preview confirmation_id={pending_preview['confirmation_id']}; call place_order now."
        )
    return "\n".join(lines)


def _resolve_swap_replace_dish_id(
    user_message: str,
    target_dish_id: Any,
    latest_cart: dict[str, Any],
) -> str | None:
    """Infer replace_dish_id on a swap request when omitted by the model."""
    items = latest_cart.get("items") or []
    candidates = [it for it in items if str(it.get("dish_id")) != str(target_dish_id)]
    if not candidates:
        return None
    if len(candidates) == 1 and len(items) == 1:
        return str(candidates[0]["dish_id"])

    msg_lower = user_message.lower()
    matched = [
        it for it in candidates if str(it.get("name", "")).lower() in msg_lower
    ]
    if len(matched) == 1:
        return str(matched[0]["dish_id"])

    # Fallback: match distinct words from dish names if unambiguous
    word_matches: list[dict[str, Any]] = []
    for it in candidates:
        words = [w for w in str(it.get("name", "")).lower().split() if len(w) >= 4]
        if any(w in msg_lower for w in words):
            word_matches.append(it)
    if len(word_matches) == 1:
        return str(word_matches[0]["dish_id"])
    return None


def _prepare_add_to_cart_args(
    raw_args: dict[str, Any],
    *,
    user_message: str,
    latest_cart: dict[str, Any],
) -> dict[str, Any]:
    """Enforce swap quantity preservation and exact set_quantity semantics in code."""
    args = dict(raw_args)
    swap_req = is_swap_request(user_message)
    explicit_qty = user_specified_quantity(user_message, is_swap=swap_req)
    exact_set_qty = detect_set_quantity(user_message)
    cart_by_id = {
        str(it["dish_id"]): it for it in (latest_cart.get("items") or [])
    }

    if swap_req and not args.get("replace_dish_id") and cart_by_id:
        inferred = _resolve_swap_replace_dish_id(
            user_message, args.get("dish_id"), latest_cart
        )
        if inferred:
            args["replace_dish_id"] = inferred

    rep_id = str(args["replace_dish_id"]) if args.get("replace_dish_id") else None
    if rep_id:
        if explicit_qty is None and rep_id in cart_by_id:
            args["quantity"] = int(cart_by_id[rep_id]["quantity"])
        elif explicit_qty is not None:
            args["quantity"] = explicit_qty
            if str(args.get("dish_id")) != rep_id:
                args["set_quantity"] = True
    else:
        target_id = str(args.get("dish_id") or "")
        if exact_set_qty is not None and target_id in cart_by_id:
            args["quantity"] = exact_set_qty
            args["set_quantity"] = True

    return args


def _format_cart_reply_from_tool_result(
    *,
    source: dict[str, Any],
    has_preview: bool,
    awaiting_second_yes: bool = False,
    error_prefix: str | None = None,
) -> str:
    """Build a deterministic cart message stating each item's quantity, total, and cap reconfirmation."""
    items = source.get("items") or []
    if not items:
        base = "Your cart is currently empty. Total: Rs 0."
        return f"{error_prefix} {base}".strip() if error_prefix else base

    rest = source.get("restaurant") or {}
    rest_name = rest.get("name")
    total = int(source["total"]) if "total" in source else int(source.get("subtotal", 0))
    eta = source.get("eta_minutes")

    if "safety_receipt" in source:
        budget_cap = (source.get("safety_receipt") or {}).get("budget", {}).get(
            "effective_budget"
        )
    else:
        budget_cap = source.get("effective_budget")

    over_2000 = bool(source.get("over_2000")) or total > MAX_CART_WITHOUT_RECONFIRM
    over_budget = bool(source.get("over_budget")) or (
        budget_cap is not None and total > int(budget_cap)
    )
    needs_reconfirm = (
        bool(source.get("needs_reconfirmation")) or over_2000 or over_budget
    )

    items_text = ", ".join(
        f"{int(it['quantity'])} x {it['name']} (Rs {int(it['line_total'])})"
        for it in items
    )
    prefix = f"{rest_name} cart: " if rest_name else "Cart: "
    eta_part = f" (ETA {eta} min)" if eta is not None else ""
    summary = f"{prefix}{items_text}. Total: Rs {total}{eta_part}."

    parts: list[str] = []
    if error_prefix:
        parts.append(error_prefix)
    parts.append(summary)

    if needs_reconfirm:
        reasons: list[str] = []
        if over_2000:
            reasons.append(f"exceeds Rs {MAX_CART_WITHOUT_RECONFIRM}")
        if over_budget and budget_cap is not None:
            reasons.append(f"exceeds your budget cap of Rs {budget_cap}")
        reason_text = " and ".join(reasons) if reasons else "exceeds your cap"
        if awaiting_second_yes:
            parts.append(
                f"Your cart total of Rs {total} {reason_text} (needs_reconfirmation). "
                "Please reply 'yes' a second explicit time to confirm placing this over-limit order."
            )
        else:
            parts.append(
                f"Warning: Cart total Rs {total} {reason_text} (needs_reconfirmation). "
                "Please confirm with 'yes', and a second explicit 'yes' will be required before placing."
            )
    elif has_preview:
        parts.append("Reply 'yes' to place the order.")

    return " ".join(parts)


def _chunk_text(text: str, size: int = 24) -> list[str]:
    if not text:
        return []
    return [text[i : i + size] for i in range(0, len(text), size)]


async def run_genie_turn_stream(
    *,
    asgi_app: Any,
    user: dict[str, Any],
    token: str,
    user_message: str,
    session_id: str | None = None,
    llm_adapter: LLMAdapter | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run one conversational Genie turn via MCP ClientSession, yielding SSE events."""
    adapter = llm_adapter or LLMAdapter()
    session_row = await anyio.to_thread.run_sync(
        _load_or_create_session, user["id"], session_id
    )
    sid: str = session_row["id"]
    session_allergens: list[str] = list(session_row["constraints_allergens"] or [])
    session_budget: int | None = session_row["constraints_budget"]
    pending_preview: dict[str, Any] | None = session_row["pending_preview"]
    history: list[dict[str, Any]] = list(session_row["history"] or [])

    extracted_allergens, extracted_budget = extract_chat_constraints(user_message)
    session_allergens, session_budget = _merge_session_constraints(
        session_allergens, session_budget, extracted_allergens, extracted_budget
    )

    yield {
        "event": "session",
        "data": {
            "session_id": sid,
            "constraints": {
                "allergens": session_allergens,
                "budget": session_budget,
            },
        },
    }

    total_usage = LLMUsage()
    last_provider = ""
    last_model = ""
    tool_trace: list[dict[str, Any]] = []
    placed_order: dict[str, Any] | None = None
    reply_text = ""
    rate_limited = False
    breakdown = {"tool_declarations_est": 0, "history_and_system_est": 0, "tool_results_est": 0}

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=asgi_app),
        headers={"Authorization": f"Bearer {token}"},
    ) as http_client:
        async with streamable_http_client(
            "http://127.0.0.1/mcp",
            http_client=http_client,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as mcp_session:
                await mcp_session.initialize()
                tools_result = await mcp_session.list_tools()

                async def call_mcp(
                    tool_name: str,
                    raw_args: dict[str, Any],
                    *,
                    emit_trace: bool = True,
                ) -> tuple[bool, dict[str, Any]]:
                    nonlocal session_allergens, session_budget
                    args = dict(raw_args)
                    if tool_name in _CONSTRAINT_TOOLS:
                        arg_allergens = args.get("allergens")
                        arg_budget = args.get("budget")
                        session_allergens, session_budget = _merge_session_constraints(
                            session_allergens,
                            session_budget,
                            arg_allergens if isinstance(arg_allergens, list) else None,
                            arg_budget if isinstance(arg_budget, int) else None,
                        )
                        if session_allergens:
                            args["allergens"] = session_allergens
                        if session_budget is not None:
                            args["budget"] = session_budget

                    if emit_trace:
                        yield_call = {"name": tool_name, "args": args}
                        tool_trace.append({"type": "call", **yield_call})

                    res = await mcp_session.call_tool(tool_name, args)
                    is_err, parsed = _parse_mcp_result(res)
                    if emit_trace:
                        tool_trace.append(
                            {
                                "type": "result",
                                "name": tool_name,
                                "is_error": is_err,
                                "result": parsed,
                            }
                        )
                    return is_err, parsed

                # Sync current cart state via MCP (no direct service calls)
                cart_args: dict[str, Any] = {}
                if session_allergens:
                    cart_args["allergens"] = session_allergens
                if session_budget is not None:
                    cart_args["budget"] = session_budget
                _, latest_cart = await call_mcp("view_cart", cart_args, emit_trace=False)

                if pending_preview is not None:
                    if (
                        not latest_cart.get("items")
                        or latest_cart.get("cart_hash") != pending_preview.get("cart_hash")
                    ):
                        pending_preview = None

                affirmative = is_explicit_yes(user_message)
                negative = is_explicit_no(user_message)
                ambiguous_kind = detect_ambiguous_request(user_message)

                allow_place_order = False
                enforced_confirmation_id: str | None = None
                enforced_ack_over_limit = False

                # Guardrail 1: "make it two" (or similar) with an empty cart -> single clarifying question
                if ambiguous_kind == "repeat_empty_cart" and not latest_cart.get("items"):
                    tool_trace.append({"type": "call", "name": "view_cart", "args": cart_args})
                    tool_trace.append(
                        {
                            "type": "result",
                            "name": "view_cart",
                            "is_error": False,
                            "result": latest_cart,
                        }
                    )
                    yield {
                        "event": "tool_call",
                        "data": {"name": "view_cart", "args": cart_args},
                    }
                    yield {
                        "event": "tool_result",
                        "data": {
                            "name": "view_cart",
                            "is_error": False,
                            "result": latest_cart,
                        },
                    }
                    reply_text = (
                        "Your cart is currently empty — which dish and restaurant would you like two of?"
                    )
                    for delta in _chunk_text(reply_text):
                        yield {"event": "text", "data": {"delta": delta}}

                # Guardrail 2: user explicitly declines pending preview
                elif negative and pending_preview is not None:
                    pending_preview = None
                    reply_text = (
                        "Okay, I did not place the order. Tell me what you would like to change in your cart."
                    )
                    for delta in _chunk_text(reply_text):
                        yield {"event": "text", "data": {"delta": delta}}

                # Guardrail 3: first "yes" on over-limit (> Rs 2000 or > budget) preview asks a second explicit yes
                elif (
                    affirmative
                    and pending_preview is not None
                    and pending_preview.get("needs_reconfirmation")
                    and not pending_preview.get("first_yes_received")
                ):
                    pending_preview["first_yes_received"] = True
                    reply_text = _format_cart_reply_from_tool_result(
                        source=pending_preview,
                        has_preview=True,
                        awaiting_second_yes=True,
                    )
                    for delta in _chunk_text(reply_text):
                        yield {"event": "text", "data": {"delta": delta}}

                else:
                    if affirmative and pending_preview is not None:
                        allow_place_order = True
                        enforced_confirmation_id = pending_preview["confirmation_id"]
                        enforced_ack_over_limit = bool(
                            pending_preview.get("needs_reconfirmation")
                            and pending_preview.get("first_yes_received")
                        )
                    else:
                        if not affirmative:
                            pending_preview = None

                    # Filter tools exposed to the model based on code-enforced gates
                    all_tool_defs = [
                        prepare_llm_tool_def(t)
                        for t in tools_result.tools
                    ]
                    offered_tools: list[dict[str, Any]] = []
                    for td in all_tool_defs:
                        tname = td["name"]
                        if tname == "place_order" and not allow_place_order:
                            continue
                        if allow_place_order and tname in (
                            "preview_order",
                            "add_to_cart",
                            "search_restaurants",
                            "get_menu",
                        ):
                            continue
                        if (
                            ambiguous_kind == "vague_request"
                            and not latest_cart.get("items")
                            and tname in ("add_to_cart", "preview_order", "place_order")
                        ):
                            continue
                        offered_tools.append(td)

                    system_prompt = _build_system_prompt(
                        user=user,
                        constraints_allergens=session_allergens,
                        constraints_budget=session_budget,
                        current_cart=latest_cart,
                        pending_preview=pending_preview,
                        allow_place_order=allow_place_order,
                        ambiguous_kind=(
                            ambiguous_kind
                            if (ambiguous_kind == "vague_request" and not latest_cart.get("items"))
                            else None
                        ),
                    )
                    capped_history = [
                        {
                            "role": m["role"],
                            "content": (
                                m["content"][:300]
                                if m["role"] == "assistant"
                                else m["content"]
                            ),
                        }
                        for m in history[-min(MAX_CHAT_HISTORY_MESSAGES, 6) :]
                    ]
                    llm_messages: list[dict[str, Any]] = [
                        *capped_history,
                        {"role": "user", "content": user_message},
                    ]

                    cart_modified_in_turn = False
                    cart_viewed_in_turn = False
                    previewed_in_turn = False
                    rate_limited = False
                    turn_error_notes: list[str] = []

                    for _step in range(MAX_GENIE_TOOL_STEPS):
                        breakdown["tool_declarations_est"] += _approx_tokens(offered_tools)
                        breakdown["history_and_system_est"] += _approx_tokens(system_prompt) + _approx_tokens(
                            [m for m in llm_messages if m["role"] in ("user", "assistant")]
                        )
                        breakdown["tool_results_est"] += _approx_tokens(
                            [m for m in llm_messages if m["role"] == "tool"]
                        )
                        try:
                            llm_res = await adapter.generate(
                                system_prompt=system_prompt,
                                messages=llm_messages,
                                tools=offered_tools,
                            )
                        except RateLimitExhaustedError as exc:
                            logger.warning(
                                "Gemini 429 persisted after retries session_id=%s retry_after=%ds",
                                sid,
                                exc.retry_after_seconds,
                            )
                            rate_limited = True
                            reply_text = (
                                f"The model is busy, try again in {exc.retry_after_seconds} seconds."
                            )
                            break
                        total_usage.prompt_tokens += llm_res.usage.prompt_tokens
                        total_usage.completion_tokens += llm_res.usage.completion_tokens
                        total_usage.total_tokens += llm_res.usage.total_tokens
                        if llm_res.provider:
                            last_provider = llm_res.provider
                        if llm_res.model:
                            last_model = llm_res.model

                        if not llm_res.tool_calls:
                            reply_text = llm_res.text
                            break

                        llm_messages.append(
                            {
                                "role": "assistant",
                                "content": llm_res.text,
                                "tool_calls": [
                                    {
                                        "id": tc.id,
                                        "name": tc.name,
                                        "arguments": tc.arguments,
                                    }
                                    for tc in llm_res.tool_calls
                                ],
                                "gemini_parts": llm_res.raw_assistant_parts,
                            }
                        )

                        for tc in llm_res.tool_calls:
                            args = dict(tc.arguments)

                            # Enforce gate even if model ignores offered tool list
                            if tc.name == "place_order" and not allow_place_order:
                                err_payload = {
                                    "code": "yes_gate_blocked",
                                    "message": "place_order is blocked until user confirms a preview with a new 'yes'",
                                }
                                yield {
                                    "event": "tool_call",
                                    "data": {"name": tc.name, "args": args},
                                }
                                yield {
                                    "event": "tool_result",
                                    "data": {
                                        "name": tc.name,
                                        "is_error": True,
                                        "result": err_payload,
                                    },
                                }
                                llm_messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": tc.id,
                                        "name": tc.name,
                                        "content": err_payload,
                                    }
                                )
                                continue

                            if tc.name == "preview_order" and allow_place_order:
                                err_payload = {
                                    "code": "preview_place_same_turn_blocked",
                                    "message": "Cannot run preview_order in the same confirmation turn as place_order",
                                }
                                llm_messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": tc.id,
                                        "name": tc.name,
                                        "content": err_payload,
                                    }
                                )
                                continue

                            if tc.name == "place_order" and allow_place_order:
                                args["confirmation_id"] = enforced_confirmation_id
                                args["acknowledge_over_limit"] = enforced_ack_over_limit

                            if tc.name == "add_to_cart":
                                args = _prepare_add_to_cart_args(
                                    args,
                                    user_message=user_message,
                                    latest_cart=latest_cart,
                                )

                            emit_args = dict(args)
                            if tc.name in _CONSTRAINT_TOOLS:
                                if session_allergens:
                                    emit_args["allergens"] = list(
                                        dict.fromkeys(
                                            [
                                                *session_allergens,
                                                *(
                                                    emit_args.get("allergens")
                                                    if isinstance(emit_args.get("allergens"), list)
                                                    else []
                                                ),
                                            ]
                                        )
                                    )
                                if session_budget is not None:
                                    cur_b = emit_args.get("budget")
                                    emit_args["budget"] = (
                                        min(session_budget, cur_b)
                                        if isinstance(cur_b, int)
                                        else session_budget
                                    )

                            yield {
                                "event": "tool_call",
                                "data": {"name": tc.name, "args": emit_args},
                            }
                            is_err, parsed = await call_mcp(tc.name, args)
                            yield {
                                "event": "tool_result",
                                "data": {
                                    "name": tc.name,
                                    "is_error": is_err,
                                    "result": parsed,
                                },
                            }

                            if is_err:
                                err_code = parsed.get("code")
                                err_msg = parsed.get("message")
                                if (
                                    isinstance(err_msg, str)
                                    and err_msg
                                    and err_code
                                    not in (
                                        "yes_gate_blocked",
                                        "preview_place_same_turn_blocked",
                                    )
                                ):
                                    turn_error_notes.append(err_msg)
                            else:
                                if tc.name == "add_to_cart":
                                    latest_cart = parsed
                                    cart_modified_in_turn = True
                                    previewed_in_turn = False
                                    pending_preview = None
                                elif tc.name == "view_cart":
                                    latest_cart = parsed
                                    cart_viewed_in_turn = True
                                elif tc.name == "preview_order":
                                    previewed_in_turn = True
                                    pending_preview = {
                                        **parsed,
                                        "first_yes_received": False,
                                    }
                                    # Preview and place can never happen in the same turn
                                    allow_place_order = False
                                    offered_tools = [
                                        t
                                        for t in offered_tools
                                        if t["name"] != "place_order"
                                    ]
                                elif tc.name == "place_order":
                                    placed_order = parsed
                                    pending_preview = None
                                    allow_place_order = False
                                    _, latest_cart = await call_mcp(
                                        "view_cart", {}, emit_trace=False
                                    )

                            llm_messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc.id,
                                    "name": tc.name,
                                    "content": _compact_tool_result_for_llm(
                                        tc.name, parsed
                                    ),
                                }
                            )

                    # Auto-preview after cart edits if model returned text without calling preview_order
                    if (
                        cart_modified_in_turn
                        and not previewed_in_turn
                        and placed_order is None
                        and latest_cart.get("items")
                    ):
                        prev_args: dict[str, Any] = {}
                        if session_allergens:
                            prev_args["allergens"] = session_allergens
                        if session_budget is not None:
                            prev_args["budget"] = session_budget
                        yield {
                            "event": "tool_call",
                            "data": {"name": "preview_order", "args": prev_args},
                        }
                        p_err, p_parsed = await call_mcp("preview_order", prev_args)
                        yield {
                            "event": "tool_result",
                            "data": {
                                "name": "preview_order",
                                "is_error": p_err,
                                "result": p_parsed,
                            },
                        }
                        if not p_err:
                            pending_preview = {
                                **p_parsed,
                                "first_yes_received": False,
                            }

                    if not rate_limited and placed_order is None and (
                        cart_modified_in_turn
                        or previewed_in_turn
                        or cart_viewed_in_turn
                    ):
                        source = (
                            pending_preview
                            if pending_preview is not None
                            else latest_cart
                        )
                        err_prefix = (
                            "; ".join(turn_error_notes) if turn_error_notes else None
                        )
                        reply_text = _format_cart_reply_from_tool_result(
                            source=source,
                            has_preview=pending_preview is not None,
                            error_prefix=err_prefix,
                        )

                    if not reply_text:
                        reply_text = (
                            "Your order has been placed."
                            if placed_order
                            else "Here is your updated cart and safety preview."
                            if pending_preview
                            else "How can I help with your order?"
                        )

                    for delta in _chunk_text(reply_text):
                        yield {"event": "text", "data": {"delta": delta}}

    # Update capped history and persist session
    if not rate_limited:
        history.append({"role": "user", "content": user_message})
        history.append({"role": "assistant", "content": reply_text})
    await anyio.to_thread.run_sync(
        lambda: _save_session(
            session_id=sid,
            user_id=user["id"],
            constraints_allergens=session_allergens,
            constraints_budget=session_budget,
            pending_preview=pending_preview,
            history=history,
        )
    )

    logger.info(
        "Genie turn complete session_id=%s prompt_tokens=%d completion_tokens=%d total_tokens=%d breakdown_est=%s",
        sid,
        total_usage.prompt_tokens,
        total_usage.completion_tokens,
        total_usage.total_tokens,
        breakdown,
    )

    yield {"event": "cart", "data": {"cart": latest_cart}}
    if pending_preview is not None:
        yield {
            "event": "preview",
            "data": {
                "preview": pending_preview,
                "cart": latest_cart,
                "needs_reconfirmation": bool(pending_preview.get("needs_reconfirmation")),
                "awaiting_second_yes": bool(pending_preview.get("first_yes_received")),
            },
        }
    if placed_order is not None:
        yield {"event": "order", "data": {"order": placed_order}}

    yield {
        "event": "done",
        "data": {
            "session_id": sid,
            "reply": reply_text,
            "constraints": {
                "allergens": session_allergens,
                "budget": session_budget,
            },
            "pending_preview": pending_preview,
            "order": placed_order,
            "usage": {
                "provider": last_provider,
                "model": last_model,
                "prompt_tokens": total_usage.prompt_tokens,
                "completion_tokens": total_usage.completion_tokens,
                "total_tokens": total_usage.total_tokens,
                "breakdown_est": breakdown,
            },
            "tool_calls": tool_trace,
        },
    }
