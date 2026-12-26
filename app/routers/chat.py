"""Streaming SSE chat endpoint backed by the Genie MCP agent loop."""

from __future__ import annotations

import json
import logging
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from app.auth import bearer_scheme, get_current_user
from app.genie import get_user_session, run_genie_turn_stream
from app.llm import LLMAdapter

router = APIRouter(tags=["chat"])
logger = logging.getLogger(__name__)


class ChatRequest(BaseModel):
    """Chat turn payload."""

    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/chat/sessions/{session_id}")
def read_chat_session(
    session_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve user-owned chat session state (constraints, pending preview, history)."""
    return get_user_session(current_user["id"], session_id)


@router.post("/chat")
async def chat_stream(
    request: Request,
    payload: ChatRequest,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> StreamingResponse:
    """Stream Genie agent text, tool calls/results, cart, and preview over SSE."""
    token = credentials.credentials if credentials else ""
    adapter: LLMAdapter = getattr(request.app.state, "llm_adapter", None) or LLMAdapter()

    # Validate session ownership upfront before starting the SSE stream
    if payload.session_id:
        await anyio.to_thread.run_sync(
            get_user_session, current_user["id"], payload.session_id
        )

    async def event_generator():
        try:
            async for evt in run_genie_turn_stream(
                asgi_app=request.app,
                user=current_user,
                token=token,
                user_message=payload.message.strip(),
                session_id=payload.session_id,
                llm_adapter=adapter,
            ):
                yield _format_sse(evt["event"], evt["data"])
        except Exception:
            logger.exception("Failed to complete Genie turn")
            yield _format_sse(
                "error",
                {"code": "chat_error", "message": "Failed to complete Genie turn"},
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
