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
    extract_chat_constraints,
    is_explicit_no,
    is_explicit_yes,
)
from app.db import get_conn
from app.errors import AppError
from app.llm import LLMAdapter, LLMUsage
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

    if "code" in cleaned and "message" in cleaned and len(cleaned) <= 4:
        return cleaned

    if tool_name == "search_restaurants":
        restaurants = cleaned.get("restaurants") or []
        compact_list = [
            {
                "id": r.get("id"),
                "name": r.get("name"),
                "city": r.get("city"),
                "cuisine": r.get("cuisine"),
                "rating": r.get("rating"),
                "eta_minutes": r.get("eta_minutes"),
                "min_price": r.get("min_price"),
                "matching_dish_count": r.get("matching_dish_count"),
            }
            for r in restaurants[:5]
        ]
        return {
            "restaurants": compact_list,
            "total_matches": len(restaurants),
            "effective_diet": cleaned.get("effective_diet"),
            "effective_allergens": cleaned.get("effective_allergens"),
            "effective_budget": cleaned.get("effective_budget"),
        }

    if tool_name == "get_menu":
        dishes = cleaned.get("dishes") or []
        safe_dishes = [
            {
                "id": d.get("id"),
                "name": d.get("name"),
                "veg_type": d.get("veg_type"),
                "jain_friendly": d.get("jain_friendly"),
                "spice_level": d.get("spice_level"),
                "allergens": d.get("allergens"),
                "price": d.get("price"),
                "eta_minutes": d.get("eta_minutes"),
                "rating": d.get("rating"),
            }
            for d in dishes
            if d.get("safe") is True
        ][:15]
        rest = cleaned.get("restaurant") or {}
        return {
            "restaurant": {
                "id": rest.get("id"),
                "name": rest.get("name"),
                "city": rest.get("city"),
                "cuisine": rest.get("cuisine"),
                "is_open": rest.get("is_open"),
                "eta_minutes": rest.get("eta_minutes"),
            },
            "safe_dishes": safe_dishes,
            "safe_count": len([d for d in dishes if d.get("safe") is True]),
            "unsafe_count": len([d for d in dishes if not d.get("safe")]),
            "effective_diet": cleaned.get("effective_diet"),
            "effective_allergens": cleaned.get("effective_allergens"),
        }

    return cleaned


def _parse_mcp_result(result: Any) -> tuple[bool, dict[str, Any]]:
    if getattr(result, "structured_content", None) is not None:
        payload = _strip_description(result.structured_content)
        if isinstance(payload, dict):
            return bool(result.is_error), payload
        return bool(result.is_error), {"result": payload}

    text = ""
    if getattr(result, "content", None):
        text = getattr(result.content[0], "text", "") or ""
    try:
        parsed = json.loads(text) if text else {}
        if isinstance(parsed, dict):
            return bool(result.is_error), _strip_description(parsed)
        return bool(result.is_error), {"result": _strip_description(parsed)}
    except json.JSONDecodeError:
        return bool(result.is_error), {"message": text}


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
    cart_summary = {
        "restaurant_id": (current_cart.get("restaurant") or {}).get("id"),
        "restaurant_name": (current_cart.get("restaurant") or {}).get("name"),
        "subtotal": current_cart.get("subtotal", 0),
        "items": [
            {
                "dish_id": i["dish_id"],
                "name": i["name"],
                "quantity": i["quantity"],
                "price": i["price"],
            }
            for i in (current_cart.get("items") or [])
        ],
    }

    lines = [
        "You are Twiggy Genie, a safe food ordering assistant.",
        f"User profile: diet={user['diet']}, city={user.get('city') or 'unspecified'}, "
        f"effective_allergens={all_allergens}, effective_budget_rs={effective_budget}.",
        f"Current cart: {json.dumps(cart_summary)}",
        "Rules:",
        "- Use ONLY the provided MCP tools. Never invent restaurant ids, dish ids, prices, or allergens.",
        "- Always get dish_id from get_menu before calling add_to_cart; same-name dishes have different dish_ids.",
        "- Never recommend unsafe dishes or closed restaurants. If requested item violates allergens/diet, refuse and suggest safe alternatives.",
        "- When modifying an existing cart item: use add_to_cart(dish_id=..., quantity=N, set_quantity=True) to set quantity, or add_to_cart(dish_id=new_id, quantity=1, replace_dish_id=old_id) to swap dishes.",
        "- When you add or edit items for an order, call preview_order so the user can review the safety receipt.",
        "- Never promise an order is placed until place_order succeeds.",
    ]
    if ambiguous_kind == "vague_request":
        lines.append(
            "- The user's request is ambiguous. Ask EXACTLY ONE short clarifying question (e.g., preferred cuisine, flavor, or budget) and do NOT add any dish."
        )
    if allow_place_order and pending_preview is not None:
        lines.append(
            f"- The user explicitly confirmed preview confirmation_id={pending_preview['confirmation_id']}. "
            "Call place_order now with that confirmation_id."
        )
    return "\n".join(lines)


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
    tool_trace: list[dict[str, Any]] = []
    placed_order: dict[str, Any] | None = None
    reply_text = ""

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
                    total_rs = pending_preview.get("total")
                    budget_rs = (
                        pending_preview.get("safety_receipt", {})
                        .get("budget", {})
                        .get("effective_budget")
                    )
                    reasons: list[str] = []
                    if pending_preview.get("over_2000"):
                        reasons.append(f"exceeds Rs {MAX_CART_WITHOUT_RECONFIRM}")
                    if pending_preview.get("over_budget") and budget_rs is not None:
                        reasons.append(f"exceeds your budget of Rs {budget_rs}")
                    reason_text = " and ".join(reasons) if reasons else "exceeds your limit"
                    reply_text = (
                        f"Your order total is Rs {total_rs}, which {reason_text}. "
                        "Please reply 'yes' one more time to confirm placing this over-limit order."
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
                        {
                            "name": t.name,
                            "description": t.description or "",
                            "inputSchema": t.input_schema,
                        }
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
                    llm_messages: list[dict[str, Any]] = [
                        *[
                            {"role": m["role"], "content": m["content"]}
                            for m in history[-MAX_CHAT_HISTORY_MESSAGES:]
                        ],
                        {"role": "user", "content": user_message},
                    ]

                    cart_modified_in_turn = False
                    previewed_in_turn = False

                    for _step in range(MAX_GENIE_TOOL_STEPS):
                        llm_res = await adapter.generate(
                            system_prompt=system_prompt,
                            messages=llm_messages,
                            tools=offered_tools,
                        )
                        total_usage.prompt_tokens += llm_res.usage.prompt_tokens
                        total_usage.completion_tokens += llm_res.usage.completion_tokens
                        total_usage.total_tokens += llm_res.usage.total_tokens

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

                            if not is_err:
                                if tc.name == "add_to_cart":
                                    latest_cart = parsed
                                    cart_modified_in_turn = True
                                    pending_preview = None
                                elif tc.name == "view_cart":
                                    latest_cart = parsed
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
        "Genie turn complete session_id=%s prompt_tokens=%d completion_tokens=%d total_tokens=%d",
        sid,
        total_usage.prompt_tokens,
        total_usage.completion_tokens,
        total_usage.total_tokens,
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
                "prompt_tokens": total_usage.prompt_tokens,
                "completion_tokens": total_usage.completion_tokens,
                "total_tokens": total_usage.total_tokens,
            },
            "tool_calls": tool_trace,
        },
    }
