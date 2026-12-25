"""FastAPI entrypoint for Twiggy Genie."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.db import check_db_health, close_pool, init_pool
from app.errors import AppError
from app.routers.auth import router as auth_router
from app.routers.cart import router as cart_router
from app.routers.orders import router as orders_router
from app.routers.restaurants import router as restaurants_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Open the pooled Postgres connection on startup and close on shutdown."""
    init_pool()
    try:
        yield
    finally:
        close_pool()


app = FastAPI(title="Twiggy Genie", version="0.1.0", lifespan=lifespan)


@app.exception_handler(AppError)
async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    """Serialize structured AppError responses with a stable `code` field."""
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


@app.exception_handler(HTTPException)
async def http_error_handler(_: Request, exc: HTTPException) -> JSONResponse:
    """Ensure FastAPI HTTPException responses also expose a `code` field."""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": f"http_{exc.status_code}",
            "message": str(exc.detail),
            "detail": exc.detail,
        },
        headers=exc.headers,
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    _: Request, exc: RequestValidationError
) -> JSONResponse:
    """Ensure Pydantic request validation errors expose a `code` field."""
    encoded_errors = jsonable_encoder(exc.errors())
    first_msg = encoded_errors[0].get("msg") if encoded_errors else "Request validation failed"
    return JSONResponse(
        status_code=422,
        content={
            "code": "validation_error",
            "message": str(first_msg),
            "detail": encoded_errors,
        },
    )


app.include_router(auth_router, prefix="/api")
app.include_router(restaurants_router, prefix="/api")
app.include_router(cart_router, prefix="/api")
app.include_router(orders_router, prefix="/api")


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
