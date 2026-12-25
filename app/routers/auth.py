"""Authentication, profile, and /api/eval/token endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from app.auth import (
    USER_PUBLIC_COLUMNS,
    create_access_token,
    create_user_record,
    get_current_user,
    hash_password,
    verify_password,
)
from app.db import get_conn
from app.normalizers import normalize_allergens, normalize_city, normalize_diet

router = APIRouter(tags=["auth"])


def _validate_email(raw: str) -> str:
    cleaned = raw.strip().lower()
    local, sep, domain = cleaned.partition("@")
    if not sep or not local or "." not in domain or " " in cleaned:
        raise ValueError("Invalid email address")
    return cleaned


class UserProfileResponse(BaseModel):
    """Public user profile returned by auth and profile endpoints."""

    id: str
    email: str
    name: str
    diet: str
    allergens: list[str]
    city: str
    budget: int
    is_eval: bool
    created_at: datetime
    updated_at: datetime


class AuthResponse(BaseModel):
    """Response carrying bearer token and user profile."""

    token: str
    user: UserProfileResponse


class SignupRequest(BaseModel):
    """Payload for creating a standard user account."""

    email: str
    password: str = Field(min_length=6, max_length=72)
    name: str = Field(default="", max_length=120)
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = ""
    budget: int = Field(default=500, ge=0)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email(v)

    @field_validator("password")
    @classmethod
    def check_password_bytes(cls, v: str) -> str:
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 bytes")
        return v

    @field_validator("diet")
    @classmethod
    def check_diet(cls, v: str) -> str:
        return normalize_diet(v)

    @field_validator("allergens")
    @classmethod
    def check_allergens(cls, v: list[str]) -> list[str]:
        return normalize_allergens(v)

    @field_validator("city")
    @classmethod
    def check_city(cls, v: str) -> str:
        return normalize_city(v)


class LoginRequest(BaseModel):
    """Payload for email/password login."""

    email: str
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        return _validate_email(v)


class ProfileUpdateRequest(BaseModel):
    """Partial or full update payload for authenticated user profile."""

    name: str | None = Field(default=None, max_length=120)
    diet: str | None = None
    allergens: list[str] | None = None
    city: str | None = None
    budget: int | None = Field(default=None, ge=0)

    @field_validator("diet")
    @classmethod
    def check_diet(cls, v: str | None) -> str | None:
        return None if v is None else normalize_diet(v)

    @field_validator("allergens")
    @classmethod
    def check_allergens(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else normalize_allergens(v)

    @field_validator("city")
    @classmethod
    def check_city(cls, v: str | None) -> str | None:
        return None if v is None else normalize_city(v)


class EvalTokenRequest(BaseModel):
    """Automated evaluation contract payload for minting a fresh user + token."""

    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = ""
    budget: int = Field(default=500, ge=0)

    @field_validator("diet")
    @classmethod
    def check_diet(cls, v: str) -> str:
        return normalize_diet(v)

    @field_validator("allergens")
    @classmethod
    def check_allergens(cls, v: list[str]) -> list[str]:
        return normalize_allergens(v)

    @field_validator("city")
    @classmethod
    def check_city(cls, v: str) -> str:
        return normalize_city(v)


class EvalTokenResponse(BaseModel):
    """Response for POST /api/eval/token."""

    token: str
    user: UserProfileResponse


@router.post(
    "/auth/signup",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
)
def signup(payload: SignupRequest) -> dict[str, Any]:
    """Register a new user with hashed password and return a bearer token."""
    user = create_user_record(
        email=payload.email,
        password_hash=hash_password(payload.password),
        name=payload.name.strip(),
        diet=payload.diet,
        allergens=payload.allergens,
        city=payload.city,
        budget=payload.budget,
        is_eval=False,
    )
    token = create_access_token(user["id"])
    return {"token": token, "user": user}


@router.post("/auth/login", response_model=AuthResponse)
def login(payload: LoginRequest) -> dict[str, Any]:
    """Authenticate an existing user by email and password."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {USER_PUBLIC_COLUMNS}, password_hash
                FROM users
                WHERE email = %s
                """,
                (payload.email,),
            )
            row = cur.fetchone()

    if (
        row is None
        or row["is_eval"]
        or not verify_password(payload.password, row["password_hash"])
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    row.pop("password_hash", None)
    token = create_access_token(row["id"])
    return {"token": token, "user": row}


@router.get("/profile", response_model=UserProfileResponse)
def get_profile(
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Return the authenticated user's profile."""
    return current_user


def _update_profile(
    payload: ProfileUpdateRequest, current_user: dict[str, Any]
) -> dict[str, Any]:
    next_name = current_user["name"] if payload.name is None else payload.name.strip()
    next_diet = current_user["diet"] if payload.diet is None else payload.diet
    next_allergens = (
        current_user["allergens"] if payload.allergens is None else payload.allergens
    )
    next_city = current_user["city"] if payload.city is None else payload.city
    next_budget = current_user["budget"] if payload.budget is None else payload.budget

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE users
                SET name = %s,
                    diet = %s,
                    allergens = %s,
                    city = %s,
                    budget = %s,
                    updated_at = NOW()
                WHERE id = %s
                RETURNING {USER_PUBLIC_COLUMNS}
                """,
                (
                    next_name,
                    next_diet,
                    next_allergens,
                    next_city,
                    next_budget,
                    uuid.UUID(current_user["id"]),
                ),
            )
            updated = cur.fetchone()
        conn.commit()

    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return updated


@router.put("/profile", response_model=UserProfileResponse)
def replace_profile(
    payload: ProfileUpdateRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Update the authenticated user's dietary/city/budget preferences."""
    return _update_profile(payload, current_user)


@router.patch("/profile", response_model=UserProfileResponse)
def patch_profile(
    payload: ProfileUpdateRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Partially update the authenticated user's dietary/city/budget preferences."""
    return _update_profile(payload, current_user)


@router.post("/eval/token", response_model=EvalTokenResponse)
def create_eval_token(payload: EvalTokenRequest) -> dict[str, Any]:
    """Create a fresh isolated user and return its bearer token (also valid for MCP)."""
    eval_email = f"eval-{uuid.uuid4().hex}@eval.twiggy.local"
    user = create_user_record(
        email=eval_email,
        password_hash="!",
        name="Eval User",
        diet=payload.diet,
        allergens=payload.allergens,
        city=payload.city,
        budget=payload.budget,
        is_eval=True,
    )
    token = create_access_token(user["id"])
    return {"token": token, "user": user}
