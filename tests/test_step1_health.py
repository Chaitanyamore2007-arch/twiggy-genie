"""Step 1 & seed verification tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.db import get_conn
from app.seed import apply_schema_and_seed


def test_health_endpoint(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok"}


def test_seeded_restaurants_and_dishes(client: TestClient) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM restaurants")
            r_cnt = cur.fetchone()["cnt"]
            cur.execute("SELECT COUNT(*) AS cnt FROM dishes")
            d_cnt = cur.fetchone()["cnt"]
            cur.execute("SELECT id FROM restaurants WHERE id IN ('R001', 'R120') ORDER BY id")
            r_ids = [row["id"] for row in cur.fetchall()]
            cur.execute("SELECT id FROM dishes WHERE id IN ('D0001', 'D3000') ORDER BY id")
            d_ids = [row["id"] for row in cur.fetchall()]

    assert r_cnt == 120
    assert d_cnt == 3000
    assert r_ids == ["R001", "R120"]
    assert d_ids == ["D0001", "D3000"]


def test_seed_is_idempotent(client: TestClient) -> None:
    r_count, d_count = apply_schema_and_seed()
    assert (r_count, d_count) == (120, 3000)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM restaurants")
            assert cur.fetchone()["cnt"] == 120
            cur.execute("SELECT COUNT(*) AS cnt FROM dishes")
            assert cur.fetchone()["cnt"] == 3000
