"""FastAPI entrypoint for Twiggy Genie."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import BASE_DIR
from app.db import check_db_health, close_pool, init_pool
from app.errors import AppError
from app.mcp_server import create_mcp_asgi_app, mcp_server
from app.routers.auth import router as auth_router
from app.routers.cart import router as cart_router
from app.routers.chat import router as chat_router
from app.routers.orders import router as orders_router
from app.routers.restaurants import router as restaurants_router

_mcp_asgi_app = create_mcp_asgi_app()


class _MCPDispatcher:
    """ASGI class wrapper so Starlette Route dispatches raw (scope, receive, send)."""

    async def __call__(self, scope, receive, send) -> None:
        await _mcp_asgi_app(scope, receive, send)


_mcp_endpoint = _MCPDispatcher()


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Open the pooled Postgres connection and MCP session manager on startup."""
    global _mcp_asgi_app
    init_pool()
    if getattr(mcp_server.session_manager, "_has_started", False):
        _mcp_asgi_app = create_mcp_asgi_app()
    async with mcp_server.session_manager.run():
        try:
            yield
        finally:
            close_pool()


app = FastAPI(title="Twiggy Genie", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id"],
)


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
app.include_router(chat_router, prefix="/api")
app.add_route(
    "/mcp",
    _mcp_endpoint,
    methods=["GET", "POST", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
app.add_route(
    "/mcp/",
    _mcp_endpoint,
    methods=["GET", "POST", "DELETE", "OPTIONS"],
    include_in_schema=False,
)


FRONTEND_DIST = BASE_DIR / "frontend" / "dist"
FRONTEND_ASSETS = FRONTEND_DIST / "assets"
if FRONTEND_ASSETS.is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_ASSETS)), name="frontend-assets")


@app.get("/")
def root():
    """Serve the built React (Vite) app when present, else JSON status."""
    index_file = FRONTEND_DIST / "index.html"
    if index_file.is_file():
        return FileResponse(str(index_file))
    return {"service": "twiggy-genie", "status": "ok"}


@app.get("/api/live")
def live() -> dict[str, str]:
    """Lightweight DB-free liveness probe for Render health checks."""
    return {"status": "ok"}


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
