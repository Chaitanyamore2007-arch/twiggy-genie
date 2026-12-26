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

_CHAT_ALLERGEN_ALIASES: dict[str, str] = {
    **ALLERGEN_ALIASES,
    "moongphali": "peanut",
    "mungfali": "peanut",
    "doodh": "dairy",
    "dudh": "dairy",
    "anda": "egg",
    "ande": "egg",
    "jhinga": "shellfish",
    "kaju": "tree_nut",
    "badam": "tree_nut",
    "gehun": "gluten",
    "gehu": "gluten",
    "maida": "gluten",
    "soya": "soy",
}

_ALLERGEN_KEYS_SORTED = sorted(
    set(_CHAT_ALLERGEN_ALIASES.keys()) | {"tree nut", "tree nuts", "nut", "nuts"},
    key=len,
    reverse=True,
)
_ALLERGEN_PATTERN = "|".join(re.escape(k) for k in _ALLERGEN_KEYS_SORTED)
_SINGLE_ALLERGEN_RE = re.compile(rf"\b({_ALLERGEN_PATTERN})\b", re.IGNORECASE)
_ALLERGEN_CONJ_SPAN = (
    rf"(?:{_ALLERGEN_PATTERN})(?:\s+(?:aur|ya|and|or)\s+(?:{_ALLERGEN_PATTERN}))*"
)

_NEGATIVE_ALLERGEN_RE = re.compile(
    rf"(?:\bno\b|\bwithout\b|\ballergic\s+to\b|\ballergy\s+to\b|\bavoid\b|\bskip\b|\bexclude\b|\bminus\b)\s+({_ALLERGEN_PATTERN})\b",
    re.IGNORECASE,
)
_FREE_ALLERGEN_RE = re.compile(
    rf"\b({_ALLERGEN_PATTERN})[-\s]+free\b",
    re.IGNORECASE,
)
_HINGLISH_PREFIX_ALLERGEN_RE = re.compile(
    rf"\bbina\s+({_ALLERGEN_CONJ_SPAN})\b",
    re.IGNORECASE,
)
_HINGLISH_SUFFIX_ALLERGEN_RE = re.compile(
    rf"\b({_ALLERGEN_CONJ_SPAN})(?:\s+(?:bilkul|bhi))?\s+(?:nahi(?:\s+chahiye)?|nahin(?:\s+chahiye)?|mat)\b",
    re.IGNORECASE,
)

_BUDGET_RE = re.compile(
    r"(?:under|below|within|max(?:imum)?(?:\s+(?:of|is|:))?|cap(?:\s+(?:of|is|:))?|limit(?:\s+(?:of|is|:))?|budget(?:\s+(?:of|is|:))?|up\s+to|less\s+than|at\s+most)\s*(?:rs\.?|inr|₹)?\s*(\d{2,6})(?!\s*(?:min|mins|minute|minutes|km|star|stars))\b",
    re.IGNORECASE,
)
_BUDGET_SUFFIX_RE = re.compile(
    r"(?:(?:rs\.?|inr|₹)\s*(\d{2,6})|\b(\d{2,6})\s*(?:rs\.?|inr|rupees?))\s*(?:max|budget|limit|cap|total|or\s+less)\b",
    re.IGNORECASE,
)
_HINGLISH_BUDGET_RE = re.compile(
    r"(?:(?:rs\.?|inr|₹)\s*)?\b(\d{2,6})(?:\s*(?:rs\.?|inr|rupees?))?\s+(?:ke\s+andar|tak|se\s+kam)\b",
    re.IGNORECASE,
)

_NON_VEG_RE = re.compile(r"\bnon[-\s]*veg(?:etarian)?\b", re.IGNORECASE)
_JAIN_DIET_RE = re.compile(r"\bjain\b", re.IGNORECASE)
_VEG_DIET_RE = re.compile(r"\b(?:veg|vegetarian|shakahari)\b", re.IGNORECASE)

_NUMBER_WORDS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "couple": 2,
}
_NUM_TOKEN_PATTERN = r"\d{1,2}|" + "|".join(_NUMBER_WORDS.keys())

_SWAP_WORD_RE = re.compile(
    r"\b(?:swap|replace|switch|instead\s+of)\b",
    re.IGNORECASE,
)
_CHANGE_SWAP_RE = re.compile(
    r"\bchange\b(?:\s+(?:the|my))?\s+[a-z][a-z\s]{1,40}\s+(?:to|for|with)\s+(?!\d+\b|one\b|two\b|three\b|four\b|five\b|six\b|seven\b|eight\b|nine\b|ten\b)[a-z]",
    re.IGNORECASE,
)

_SET_QTY_RE = re.compile(
    rf"\b(?:make\s+(?:it|them)|set\s+(?:qty|quantity)\s*(?:to|as)?|change\s+(?:(?:the\s+)?(?:qty|quantity)|it|them)\s+to|update\s+(?:(?:the\s+)?(?:qty|quantity)|it|them)\s+to)\s+({_NUM_TOKEN_PATTERN})\b",
    re.IGNORECASE,
)
_EXPLICIT_ONE_RE = re.compile(
    r"\b(?:just\s+one|only\s+one|make\s+it\s+one|(?:qty|quantity)\s*(?:of|to|:)?\s*one|for\s+one\s+(?=[a-z]))\b",
    re.IGNORECASE,
)
_PRONOUN_ONE_RE = re.compile(
    r"\b(?:this|that|which|another|same|other|next|first|second|cheaper|mild|milder|spicy|spicier|less\s+spicy|veg|jain|a)\s+one\b|\bone\s+(?:more|that|which|less|more)\b|\bfor\s+one\s+(?:that|which|less|more|spicier|milder|cheaper|similar)\b",
    re.IGNORECASE,
)
_CURRENCY_RE = re.compile(
    r"(?:rs\.?|inr|₹)\s*\d+(?:\.\d+)?|\b\d+(?:\.\d+)?\s*(?:rs\.?|inr|rupees?)\b",
    re.IGNORECASE,
)
_NON_QTY_METRIC_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:min|mins|minute|minutes|km|kms|kilometer|kilometers|hr|hrs|hour|hours|star|stars|%)\b",
    re.IGNORECASE,
)
_ID_TOKEN_RE = re.compile(r"\b[RD]\d+\b", re.IGNORECASE)
_OLD_SWAP_COUNT_RE = re.compile(
    rf"\b(?:my|the|existing|current)\s+({_NUM_TOKEN_PATTERN})\s+(?=[^,.!?]*\b(?:for|with|into)\b)",
    re.IGNORECASE,
)
_X_QTY_RE = re.compile(r"\bx(\d{1,2})\b|\b(\d{1,2})x\b", re.IGNORECASE)
_NAMED_QTY_RE = re.compile(
    rf"\b(?:qty|quantity)\s*(?:of|to|:)?\s*({_NUM_TOKEN_PATTERN})\b",
    re.IGNORECASE,
)
_STANDALONE_DIGIT_RE = re.compile(r"\b([1-9]|[1-4]\d|50)\b")
_STANDALONE_WORD_RE = re.compile(
    r"\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b",
    re.IGNORECASE,
)


def _normalize_phrase(text: str) -> str:
    cleaned = re.sub(r"[^\w\s]", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _map_allergen_token(token: str) -> list[str]:
    key = token.strip().lower().replace("-", "_").replace(" ", "_")
    if key in ("nut", "nuts"):
        return ["peanut", "tree_nut"]
    mapped = _CHAT_ALLERGEN_ALIASES.get(key)
    return [mapped] if mapped else []


def extract_chat_diet(text: str) -> str | None:
    """Extract veg or jain diet keyword (including Hinglish shakahari) from user text."""
    cleaned = _NON_VEG_RE.sub(" ", text)
    if _JAIN_DIET_RE.search(cleaned):
        return "jain"
    if _VEG_DIET_RE.search(cleaned):
        return "veg"
    return None


def extract_chat_constraints(text: str) -> tuple[list[str], int | None]:
    """Extract canonical allergens and tighter budget constraints from user text."""
    matches_by_pos: list[tuple[int, str]] = []

    for regex in (_NEGATIVE_ALLERGEN_RE, _FREE_ALLERGEN_RE):
        for match in regex.finditer(text):
            for canonical in _map_allergen_token(match.group(1)):
                matches_by_pos.append((match.start(1), canonical))

    for regex in (_HINGLISH_PREFIX_ALLERGEN_RE, _HINGLISH_SUFFIX_ALLERGEN_RE):
        for match in regex.finditer(text):
            span = match.group(1)
            base_pos = match.start(1)
            for item in _SINGLE_ALLERGEN_RE.finditer(span):
                for canonical in _map_allergen_token(item.group(1)):
                    matches_by_pos.append((base_pos + item.start(1), canonical))

    matches_by_pos.sort(key=lambda pair: pair[0])
    found_allergens: list[str] = []
    seen: set[str] = set()
    for _, canonical in matches_by_pos:
        if canonical not in seen:
            seen.add(canonical)
            found_allergens.append(canonical)

    budgets: list[int] = []
    for regex in (_BUDGET_RE, _BUDGET_SUFFIX_RE, _HINGLISH_BUDGET_RE):
        for match in regex.finditer(text):
            raw_val = next((g for g in match.groups() if g is not None), None)
            if raw_val is not None:
                val = int(raw_val)
                if val >= 0:
                    budgets.append(val)

    return found_allergens, (min(budgets) if budgets else None)


def _parse_qty_token(tok: str) -> int | None:
    cleaned = tok.strip().lower()
    if cleaned in _NUMBER_WORDS:
        val = _NUMBER_WORDS[cleaned]
    else:
        try:
            val = int(cleaned)
        except ValueError:
            return None
    return val if 1 <= val <= 50 else None


def is_swap_request(text: str) -> bool:
    """Return True when the user asks to swap or replace an existing cart item."""
    return bool(_SWAP_WORD_RE.search(text) or _CHANGE_SWAP_RE.search(text))


def detect_set_quantity(text: str) -> int | None:
    """Extract an exact target quantity from phrases like 'make it two' or 'set quantity to 3'."""
    match = _SET_QTY_RE.search(text)
    if not match:
        return None
    return _parse_qty_token(match.group(1))


def user_specified_quantity(text: str, *, is_swap: bool = False) -> int | None:
    """Return an explicit dish quantity (1-50) if the user gave one, ignoring budgets/ETAs/IDs."""
    cleaned = _BUDGET_RE.sub(" ", text)
    cleaned = _BUDGET_SUFFIX_RE.sub(" ", cleaned)
    cleaned = _HINGLISH_BUDGET_RE.sub(" ", cleaned)
    cleaned = _CURRENCY_RE.sub(" ", cleaned)
    cleaned = _NON_QTY_METRIC_RE.sub(" ", cleaned)
    cleaned = _ID_TOKEN_RE.sub(" ", cleaned)
    cleaned = _PRONOUN_ONE_RE.sub(" ", cleaned)
    if is_swap:
        cleaned = _OLD_SWAP_COUNT_RE.sub(" ", cleaned)

    for regex in (_SET_QTY_RE, _NAMED_QTY_RE):
        m = regex.search(cleaned)
        if m:
            val = _parse_qty_token(m.group(1))
            if val is not None:
                return val

    mx = _X_QTY_RE.search(cleaned)
    if mx:
        raw = next((g for g in mx.groups() if g is not None), "")
        val = _parse_qty_token(raw)
        if val is not None:
            return val

    if _EXPLICIT_ONE_RE.search(cleaned):
        return 1

    md = _STANDALONE_DIGIT_RE.search(cleaned)
    if md:
        return int(md.group(1))

    mw = _STANDALONE_WORD_RE.search(cleaned)
    if mw:
        return _parse_qty_token(mw.group(1))

    return None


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
