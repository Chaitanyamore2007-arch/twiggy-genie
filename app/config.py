"""Application configuration and domain constants."""

from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
LOCAL_JWT_SECRET_PATH = BASE_DIR / ".local_jwt_secret"

load_dotenv(BASE_DIR / ".env")

# Delivery ETA formula constants: prep_minutes + ETA_BASE_MINUTES + ETA_MINUTES_PER_KM * km
ETA_BASE_MINUTES = 5
ETA_MINUTES_PER_KM = 2

# Order & confirmation policy thresholds
CONFIRMATION_TTL_SECONDS = 300
MAX_CART_WITHOUT_RECONFIRM = 2000
MAX_ITEM_QUANTITY = 50

# Short demo lifecycle timings (elapsed seconds from placed_at)
ORDER_STAGE_THRESHOLDS_SECONDS: tuple[tuple[int, str], ...] = (
    (0, "PLACED"),
    (15, "ACCEPTED"),
    (45, "PREPARING"),
    (120, "OUT_FOR_DELIVERY"),
    (180, "DELIVERED"),
)
CANCELLABLE_ORDER_STATUSES = frozenset({"PLACED", "ACCEPTED", "PREPARING"})

JWT_ALGORITHM = "HS256"
JWT_TTL_SECONDS = 60 * 60 * 24 * 7

ALLOWED_DIETS = frozenset({"veg", "jain", "eggetarian", "nonveg"})
ALLOWED_ALLERGENS = frozenset(
    {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
)
KNOWN_CITIES = (
    "Bengaluru",
    "Chennai",
    "Delhi",
    "Hyderabad",
    "Mumbai",
    "Pune",
)


# LLM defaults
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
GROQ_API_BASE_URL = "https://api.groq.com/openai/v1"
MAX_CHAT_HISTORY_MESSAGES = 10
MAX_GENIE_TOOL_STEPS = 8

# USD per 1M tokens (from Gemini API docs & Groq pricing docs)
MODEL_PRICE_PER_1M_TOKENS_USD: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.6-flash": (0.50, 3.00),
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-4-argon": (0.75, 3.75),
    "gemini-4-hydrogen": (1.50, 7.50),
    "openai/gpt-oss-20b": (0.17, 0.36),
    "llama-3.3-70b-versatile": (0.59, 0.79),
}


def estimate_llm_cost_usd(
    model: str, prompt_tokens: int, completion_tokens: int
) -> float:
    """Estimate USD cost for a turn using configured per-1M-token rates."""
    in_rate, out_rate = MODEL_PRICE_PER_1M_TOKENS_USD.get(model, (0.30, 2.50))
    return (prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0


def get_gemini_model() -> str:
    """Return configured Gemini model name supporting tool calling."""
    return (os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()


def get_gemini_api_key() -> str | None:
    """Return Gemini API key from environment without logging its value."""
    val = os.getenv("GEMINI_API_KEY")
    return val.strip() if val and val.strip() else None


def get_groq_model() -> str:
    """Return configured Groq model name supporting tool calling."""
    return (os.getenv("GROQ_MODEL") or DEFAULT_GROQ_MODEL).strip()


def get_groq_api_key() -> str | None:
    """Return Groq API key from environment without logging its value."""
    val = os.getenv("GROQ_API_KEY")
    return val.strip() if val and val.strip() else None


def get_llm_provider() -> str | None:
    """Return forced LLM provider ('gemini' or 'groq'), or None for automatic primary+fallback."""
    raw = (os.getenv("LLM_PROVIDER") or "").strip().lower()
    if not raw or raw == "auto":
        return None
    if raw in ("gemini", "groq"):
        return raw
    raise ValueError(
        f"Invalid LLM_PROVIDER '{raw}'. Expected 'gemini', 'groq', or unset."
    )


def get_database_url() -> str:
    """Return the pooled Postgres connection string for runtime queries."""
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL environment variable is not set")
    return url


def get_unpooled_database_url() -> str:
    """Return the unpooled Postgres connection string for schema/seed tasks."""
    url = os.getenv("DATABASE_URL_UNPOOLED") or os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL_UNPOOLED / DATABASE_URL is not set")
    return url


@lru_cache(maxsize=1)
def get_jwt_secret() -> str:
    """Return JWT signing secret from env, or persist an ephemeral local dev secret."""
    secret = os.getenv("JWT_SECRET")
    if secret:
        return secret

    if os.getenv("RENDER"):
        raise RuntimeError("JWT_SECRET environment variable must be set in production")

    if LOCAL_JWT_SECRET_PATH.exists():
        stored = LOCAL_JWT_SECRET_PATH.read_text(encoding="utf-8").strip()
        if stored:
            return stored

    generated = secrets.token_hex(32)
    LOCAL_JWT_SECRET_PATH.write_text(generated, encoding="utf-8")
    return generated
