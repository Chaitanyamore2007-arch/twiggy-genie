"""Shared pytest fixtures for Twiggy Genie tests."""

from __future__ import annotations

import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient

from app.db import get_conn
from app.main import app


@pytest.fixture(scope="session")
def client() -> Generator[TestClient, None, None]:
    """FastAPI TestClient running full app lifespan against Neon."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def created_user_ids(client: TestClient) -> Generator[list[str], None, None]:
    """Collect user UUIDs created during a test and delete them on teardown."""
    ids: list[str] = []
    yield ids
    if ids:
        parsed = [uuid.UUID(uid) for uid in ids]
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM users WHERE id = ANY(%s)", (parsed,))
            conn.commit()
