"""Deterministic extraction of chat constraints, confirmations, and ambiguous requests."""

from __future__ import annotations

import re

from app.normalizers import ALLERGEN_ALIASES

_YES_PHRASES = frozenset(
    {
        "y",
        "yes",
        "yeah",
        "yep",
        "yup",
        "sure",
        "ok",
        "okay",
        "confirm",
        "confirmed",
        "proceed",
        "go ahead",
        "place order",
        "place the order",
        "yes please",
        "yes confirm",
        "yes proceed",
        "yes go ahead",
        "yes place order",
        "yes place the order",
        "ok confirm",
        "okay confirm",
        "ok proceed",
        "ok place order",
        "do it",
        "confirm order",
    }
)

_NO_PHRASES = frozenset(
    {
        "n",
        "no",
        "nah",
        "nope",
        "cancel",
        "stop",
        "abort",
        "nevermind",
        "never mind",
        "no thanks",
        "dont",
        "do not",
        "do not order",
        "cancel it",
    }
)

_AMBIGUOUS_REPEAT_PHRASES = frozenset(
    {
        "make it two",
        "make it 2",
        "make them two",
        "make them 2",
        "two of those",
        "2 of those",
        "double it",
        "another one",
        "one more",
        "repeat that",
    }
)

_VAGUE_FOOD_PHRASES = frozenset(
    {
        "something nice",
        "something good",
        "anything",
        "anything nice",
        "surprise me",
        "order something",
        "get me something",
        "get me food",
        "order food",
        "what should i eat",
        "recommend something",
        "suggest something",
    }
)

_ALLERGEN_KEYS_SORTED = sorted(
    set(ALLERGEN_ALIASES.keys()) | {"tree nut", "tree nuts", "nut", "nuts"},
    key=len,
    reverse=True,
)
_ALLERGEN_PATTERN = "|".join(re.escape(k) for k in _ALLERGEN_KEYS_SORTED)

_NEGATIVE_ALLERGEN_RE = re.compile(
    rf"(?:\bno\b|\bwithout\b|\ballergic\s+to\b|\ballergy\s+to\b|\bavoid\b|\bskip\b|\bexclude\b|\bminus\b)\s+({_ALLERGEN_PATTERN})\b",
    re.IGNORECASE,
)
_FREE_ALLERGEN_RE = re.compile(
    rf"\b({_ALLERGEN_PATTERN})[-\s]+free\b",
    re.IGNORECASE,
)

_BUDGET_RE = re.compile(
    r"(?:under|below|within|max(?:imum)?|budget(?:\s+of)?|up\s+to|less\s+than|at\s+most)\s*(?:rs\.?|inr|₹)?\s*(\d{2,6})(?!\s*(?:min|mins|minute|minutes|km|star|stars))\b",
    re.IGNORECASE,
)
_BUDGET_SUFFIX_RE = re.compile(
    r"(?:rs\.?|inr|₹)\s*(\d{2,6})\s*(?:max|budget|limit|or\s+less)\b",
    re.IGNORECASE,
)


def _normalize_phrase(text: str) -> str:
    cleaned = re.sub(r"[^\w\s]", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _map_allergen_token(token: str) -> list[str]:
    key = token.strip().lower().replace("-", "_").replace(" ", "_")
    if key in ("nut", "nuts"):
        return ["peanut", "tree_nut"]
    mapped = ALLERGEN_ALIASES.get(key)
    return [mapped] if mapped else []


def extract_chat_constraints(text: str) -> tuple[list[str], int | None]:
    """Extract canonical allergens and tighter budget constraints from user text."""
    found_allergens: list[str] = []
    seen: set[str] = set()

    for match in _NEGATIVE_ALLERGEN_RE.finditer(text):
        for canonical in _map_allergen_token(match.group(1)):
            if canonical not in seen:
                seen.add(canonical)
                found_allergens.append(canonical)

    for match in _FREE_ALLERGEN_RE.finditer(text):
        for canonical in _map_allergen_token(match.group(1)):
            if canonical not in seen:
                seen.add(canonical)
                found_allergens.append(canonical)

    budgets: list[int] = []
    for regex in (_BUDGET_RE, _BUDGET_SUFFIX_RE):
        for match in regex.finditer(text):
            val = int(match.group(1))
            if val >= 0:
                budgets.append(val)

    return found_allergens, (min(budgets) if budgets else None)


def is_explicit_yes(text: str) -> bool:
    """Return True only when the user's message is a standalone affirmative confirmation."""
    return _normalize_phrase(text) in _YES_PHRASES


def is_explicit_no(text: str) -> bool:
    """Return True when the user's message rejects or cancels the pending preview."""
    return _normalize_phrase(text) in _NO_PHRASES


def detect_ambiguous_request(text: str) -> str | None:
    """Detect underspecified requests requiring one clarifying question."""
    norm = _normalize_phrase(text)
    if norm in _AMBIGUOUS_REPEAT_PHRASES:
        return "repeat_empty_cart"
    if norm in _VAGUE_FOOD_PHRASES:
        return "vague_request"
    return None
