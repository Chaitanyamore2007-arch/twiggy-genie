"""Database connection pool and health check helpers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_database_url, get_unpooled_database_url

_pool: ConnectionPool | None = None


def init_pool() -> ConnectionPool:
    """Initialize and open the pooled Postgres connection pool."""
    global _pool
    if _pool is not None and not _pool.closed:
        return _pool

    pool = ConnectionPool(
        conninfo=get_database_url(),
        # prepare_threshold=None avoids prepared statement errors on PgBouncer transaction pooling
        kwargs={"row_factory": dict_row, "prepare_threshold": None},
        min_size=1,
        max_size=10,
        max_idle=300,
        check=ConnectionPool.check_connection,
        open=False,
    )
    try:
        pool.open(wait=True)
    except Exception:
        pool.close()
        raise
    _pool = pool
    return _pool


def close_pool() -> None:
    """Close the global connection pool if open."""
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def get_conn() -> Iterator[psycopg.Connection]:
    """Yield a pooled dict-row Postgres connection."""
    pool = _pool if (_pool is not None and not _pool.closed) else init_pool()
    with pool.connection() as conn:
        yield conn


def get_direct_connection() -> psycopg.Connection:
    """Open a direct unpooled connection for schema setup and seeding."""
    return psycopg.connect(get_unpooled_database_url(), row_factory=dict_row)


def check_db_health() -> bool:
    """Verify database connectivity via a lightweight SELECT 1 query."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 AS ok")
            row = cur.fetchone()
            return bool(row and row["ok"] == 1)
