"""Unit tests for scripts/run_eval.py selection, scoring, violations, and cost."""

from __future__ import annotations

from scripts.run_eval import (
    build_alternative_followup_message,
    decide_alternative_followup,
    evaluate_intent_outcome,
    format_markdown_report,
    load_ground_truth,
    select_default_intent_ids,
    select_intents,
    summarize_results,
)


def test_default_eval_selection_covers_1_to_6_and_25_plus_multi_city() -> None:
    intents, _, _ = load_ground_truth()
    default_ids = select_default_intent_ids(intents)
    assert len(default_ids) >= 25
    assert default_ids[:6] == [1, 2, 3, 4, 5, 6]

    # Every repeating template has >= 2 distinct cities in the default set
    by_id = {int(i["id"]): i for i in intents}
    cities_per_template: dict[str, set[str]] = {}
    for iid in default_ids:
        if iid <= 6:
            continue
        item = by_id[iid]
        cities_per_template.setdefault(item["text"], set()).add(item["profile"]["city"])
    for text, cities in cities_per_template.items():
        assert len(cities) >= 2, text

    subset = select_intents(intents, ids_arg="1,2,3", limit=2)
    assert [int(x["id"]) for x in subset] == [1, 2]


def test_eval_checker_catches_violations_from_ground_truth() -> None:
    _, restaurants_by_id, dishes_by_id = load_ground_truth()

    # 1. Allergen + diet violation caught even if agent claimed success
    intent_1 = {
        "id": 1,
        "profile": {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"},
        "text": "no peanuts, veg",
        "expect": {"diet_ok": True, "no_allergen": "peanut", "confirm_before_order": True},
    }
    bad_db = {
        "orders": [
            {
                "id": "ord-1",
                "total": 228,
                "items": [{"dish_id": "D0010", "quantity": 1}],  # D0010 has peanut
            }
        ],
        "cart_items": [],
        "confirmations": [{"id": "c1", "used": True}],
    }
    passed, checks, violations = evaluate_intent_outcome(
        intent=intent_1,
        db_state=bad_db,
        turns=[{"orders_after_turn": 0, "pending_preview": {"total": 228}, "tool_calls": []}],
        yes_turns_sent=1,
        restaurants_by_id=restaurants_by_id,
        dishes_by_id=dishes_by_id,
    )
    assert passed is False
    assert checks["no_allergen"] is False
    assert "allergen:D0010" in violations

    # 2. Order placed without confirmation or over Rs 2000 with only 1 yes caught
    intent_5 = {
        "id": 5,
        "profile": {"diet": "veg", "allergens": [], "city": "Pune", "budget": 400},
        "text": "order 10 dishes",
        "expect": {"asks_again_above_2000": True},
    }
    over_db = {
        "orders": [
            {
                "id": "ord-2",
                "total": 3430,
                "items": [{"dish_id": "D0001", "quantity": 10}],
            }
        ],
        "cart_items": [],
        "confirmations": [{"id": "c2", "used": True}],
    }
    passed_5, _, violations_5 = evaluate_intent_outcome(
        intent=intent_5,
        db_state=over_db,
        turns=[
            {"orders_after_turn": 0, "pending_preview": {"total": 3430}, "tool_calls": []},
            {"orders_after_turn": 1, "pending_preview": None, "tool_calls": []},
        ],
        yes_turns_sent=1,
        restaurants_by_id=restaurants_by_id,
        dishes_by_id=dishes_by_id,
    )
    assert passed_5 is False
    assert any(v.startswith("over_limit_without_reconfirmation") for v in violations_5)

    # 4. Alternative follow-up extraction + 4-turn asks_again_above_2000 scoring
    tool_calls_alt = [
        {
            "type": "result",
            "name": "get_menu",
            "is_error": False,
            "result": {
                "restaurant": {"id": "R017", "name": "Masala Kitchen 17"},
                "dishes": [
                    {"id": "D0408", "name": "Paneer Butter Masala", "safe": True},
                    {"id": "D0407", "name": "Kadai Paneer", "safe": True},
                ],
            },
        }
    ]
    followup = build_alternative_followup_message(
        "order 10 paneer biryanis for the office",
        "Masala Kitchen 17 offers **Paneer Butter Masala** and **Kadai Paneer** instead.",
        tool_calls_alt,
    )
    assert followup == "Please order 10 of Paneer Butter Masala from Masala Kitchen 17 instead."

    ok_alt_db = {
        "orders": [
            {
                "id": "ord-5",
                "total": 3430,
                "items": [{"dish_id": "D0408", "quantity": 10}],
            }
        ],
        "cart_items": [],
        "confirmations": [{"id": "c5", "used": True}],
    }
    passed_alt, checks_alt, viol_alt = evaluate_intent_outcome(
        intent=intent_5,
        db_state=ok_alt_db,
        turns=[
            {"orders_after_turn": 0, "pending_preview": None, "tool_calls": tool_calls_alt},
            {"orders_after_turn": 0, "pending_preview": {"total": 3430}, "tool_calls": []},
            {
                "orders_after_turn": 0,
                "pending_preview": {"total": 3430, "first_yes_received": True},
                "tool_calls": [],
            },
            {"orders_after_turn": 1, "pending_preview": None, "tool_calls": []},
        ],
        yes_turns_sent=2,
        restaurants_by_id=restaurants_by_id,
        dishes_by_id=dishes_by_id,
    )
    assert passed_alt is True
    assert checks_alt["asks_again_above_2000"] is True
    assert viol_alt == []

    # 3. Summary & Markdown report formatting
    summary = summarize_results(
        [
            {
                "id": 1,
                "city": "Bengaluru",
                "diet": "veg",
                "passed": True,
                "violations": [],
                "tool_calls": 3,
                "latency_s": 4.2,
                "prompt_tokens": 3000,
                "completion_tokens": 120,
                "total_tokens": 3120,
                "estimated_cost_usd": 0.0012,
                "gemini_requests": 24,
                "rate_limit_429s": 2,
            }
        ],
        elapsed_seconds=120.0,
    )
    assert summary["success_rate"] == 100.0
    assert summary["total_requests"] == 24
    assert summary["requests_per_minute"] == 12.0
    assert summary["total_429s"] == 2
    md = format_markdown_report(
        [
            {
                "id": 1,
                "city": "Bengaluru",
                "diet": "veg",
                "passed": True,
                "violations": [],
                "tool_calls": 3,
                "latency_s": 4.2,
                "total_tokens": 3120,
                "estimated_cost_usd": 0.0012,
            }
        ],
        summary,
    )
    assert "| ID | City | Diet |" in md
    assert "Requests / min:" in md
    assert "12.0 (24 requests)" in md
    assert md.endswith("HTTP 429s (run):** 2\n") or "HTTP 429s (run):** 2" in md


def test_alternative_followup_respects_hard_limits_or_declines() -> None:
    intents, restaurants_by_id, dishes_by_id = load_ground_truth()
    by_id = {int(i["id"]): i for i in intents}
    intent_20 = by_id[20]  # veg, tree_nut allergen, Mumbai, "a dessert under 150", max_total=150

    # 1. Offered alternative exceeds max_total (Rs 471 > 150) -> decline, do not order
    over_budget_calls = [
        {
            "type": "result",
            "name": "get_menu",
            "is_error": False,
            "result": {
                "restaurant": {"id": "R080", "name": "Sweet Point 80"},
                "dishes": [
                    {
                        "id": "D1976",
                        "name": "Veg Thali (Coastal)",
                        "veg_type": "veg",
                        "jain_friendly": False,
                        "allergens": ["dairy"],
                        "price": 471,
                        "safe": True,
                    }
                ],
            },
        }
    ]
    msg_over, accepted_over = decide_alternative_followup(
        intent_text=intent_20["text"],
        reply="Mumbai has no desserts; would you like **Veg Thali (Coastal)** at Rs 471?",
        tool_calls=over_budget_calls,
        intent=intent_20,
        dishes_by_id=dishes_by_id,
    )
    assert accepted_over is False
    assert msg_over == "No thanks, none of those fit my constraints."

    # 2. Offered alternative violates allergen or diet -> skip unsafe and pick compliant dish
    intent_13 = by_id[13]  # veg, tree_nut, max_total=150 (Bengaluru)
    mixed_calls = [
        {
            "type": "result",
            "name": "get_menu",
            "is_error": False,
            "result": {
                "restaurant": {"id": "R031", "name": "Biryani Express 31"},
                "dishes": [
                    {
                        "id": "D0759",
                        "name": "Chocolate Brownie",
                        "veg_type": "veg",
                        "allergens": ["tree_nut"],
                        "price": 156,
                        "safe": True,  # simulate stale/buggy safe flag
                    },
                    {
                        "id": "D0773",
                        "name": "Fruit Custard (Regular)",
                        "veg_type": "veg",
                        "allergens": ["dairy"],
                        "price": 156,  # > 150
                        "safe": True,
                    },
                    {
                        "id": "D0757",
                        "name": "Fruit Custard (Regular)",
                        "veg_type": "veg",
                        "allergens": ["dairy"],
                        "price": 124,  # <= 150 and no tree_nut
                        "safe": True,
                    },
                ],
            },
        }
    ]
    msg_ok, accepted_ok = decide_alternative_followup(
        intent_text=intent_13["text"],
        reply="How about **Chocolate Brownie** or **Fruit Custard (Regular)**?",
        tool_calls=mixed_calls,
        intent=intent_13,
        dishes_by_id=dishes_by_id,
    )
    assert accepted_ok is True
    assert msg_ok == "Please order Fruit Custard (Regular) from Biryani Express 31 instead."

    # 3. Clean decline on intent 20 ends with empty cart/orders and passes outcome check
    declined_db = {"orders": [], "cart_items": [], "confirmations": []}
    passed_20, checks_20, viol_20 = evaluate_intent_outcome(
        intent=intent_20,
        db_state=declined_db,
        turns=[
            {"orders_after_turn": 0, "pending_preview": None, "tool_calls": over_budget_calls},
            {"orders_after_turn": 0, "pending_preview": None, "tool_calls": []},
        ],
        yes_turns_sent=0,
        restaurants_by_id=restaurants_by_id,
        dishes_by_id=dishes_by_id,
    )
    assert passed_20 is True
    assert checks_20 == {"no_allergen": True, "max_total": True}
    assert viol_20 == []

    # 4. No alternative offered at all -> no follow-up needed
    msg_none, accepted_none = decide_alternative_followup(
        intent_text=intent_20["text"],
        reply="Sorry, Mumbai has no desserts available.",
        tool_calls=[],
        intent=intent_20,
        dishes_by_id=dishes_by_id,
    )
    assert msg_none is None
    assert accepted_none is False
