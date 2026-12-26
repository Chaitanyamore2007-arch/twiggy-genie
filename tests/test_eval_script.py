"""Unit tests for scripts/run_eval.py selection, scoring, violations, and cost."""

from __future__ import annotations

from scripts.run_eval import (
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
            }
        ]
    )
    assert summary["success_rate"] == 100.0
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
