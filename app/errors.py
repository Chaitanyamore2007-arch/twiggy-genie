"""Structured domain errors shared across REST routes and MCP tools."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Domain/policy error carrying a stable machine-readable code."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        """Serialize error into a structured dictionary with a code field."""
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "detail": self.message,
        }
        if self.details:
            payload["details"] = self.details
        return payload
