"""Authentication helpers: password hashing, JWT tokens, and user persistence."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.errors import UniqueViolation

from app.config import JWT_ALGORITHM, JWT_TTL_SECONDS, get_jwt_secret
from app.db import get_conn

bearer_scheme = HTTPBearer(auto_error=False)

USER_PUBLIC_COLUMNS = (
    "id::text AS id, email, name, diet, allergens, city, budget, is_eval, "
    "created_at, updated_at"
)


def hash_password(password: str) -> str:
    """Hash a plaintext password with bcrypt after checking the 72-byte limit."""
    raw = password.encode("utf-8")
    if len(raw) > 72:
        raise ValueError("Password must be at most 72 bytes")
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    if not password_hash.startswith("$2"):
        return False
    raw = password.encode("utf-8")
    if len(raw) > 72:
        return False
    return bcrypt.checkpw(raw, password_hash.encode("utf-8"))


def create_access_token(user_id: str) -> str:
    """Create a signed HS256 JWT bearer token for the given user id."""
    now = int(datetime.now(timezone.utc).timestamp())
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + JWT_TTL_SECONDS,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> str:
    """Decode and validate a JWT bearer token and return the user id."""
    try:
        payload = jwt.decode(
            token,
            get_jwt_secret(),
            algorithms=[JWT_ALGORITHM],
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user_id = payload.get("sub")
    if not user_id or not isinstance(user_id, str):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing subject",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user_id


def get_user_by_id(user_id: str) -> dict[str, Any] | None:
    """Fetch public user profile fields by UUID string."""
    try:
        parsed = uuid.UUID(user_id)
    except ValueError:
        return None

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {USER_PUBLIC_COLUMNS} FROM users WHERE id = %s",
                (parsed,),
            )
            return cur.fetchone()


def resolve_user_from_token(token: str) -> dict[str, Any]:
    """Decode a bearer token and load the active user row or raise 401."""
    user_id = decode_access_token(token)
    user = get_user_by_id(user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found for token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, Any]:
    """FastAPI dependency extracting and authenticating the Bearer token user."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return resolve_user_from_token(credentials.credentials)


def create_user_record(
    *,
    email: str,
    password_hash: str,
    name: str,
    diet: str,
    allergens: list[str],
    city: str,
    budget: int,
    is_eval: bool,
) -> dict[str, Any]:
    """Insert a new user into Postgres and return its public fields."""
    user_id = uuid.uuid4()
    with get_conn() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    f"""
                    INSERT INTO users (
                        id, email, name, password_hash,
                        diet, allergens, city, budget, is_eval
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING {USER_PUBLIC_COLUMNS}
                    """,
                    (
                        user_id,
                        email,
                        name,
                        password_hash,
                        diet,
                        allergens,
                        city,
                        budget,
                        is_eval,
                    ),
                )
            except UniqueViolation as exc:
                conn.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Email already registered",
                ) from exc
            row = cur.fetchone()
        conn.commit()
    assert row is not None
    return row
