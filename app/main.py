"""FastAPI entrypoint for Twiggy Genie."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status

from app.db import check_db_health, close_pool, init_pool
from app.routers.auth import router as auth_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Open the pooled Postgres connection on startup and close on shutdown."""
    init_pool()
    try:
        yield
    finally:
        close_pool()


app = FastAPI(title="Twiggy Genie", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router, prefix="/api")


@app.get("/")
def root() -> dict[str, str]:
    """Minimal root payload until the built Vite frontend is wired in."""
    return {"service": "twiggy-genie", "status": "ok"}


@app.get("/api/health")
def health() -> dict[str, str]:
    """Health check endpoint verifying live Postgres connectivity."""
    try:
        ok = check_db_health()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database health check failed",
        ) from exc

    if not ok:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unreachable",
        )
    return {"status": "ok", "db": "ok"}
