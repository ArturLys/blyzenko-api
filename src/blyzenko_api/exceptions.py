"""Custom exceptions for blyzenko-api."""

from __future__ import annotations

from typing import Any


class BlyzenkoError(Exception):
    """Base exception for Blyzenko API errors."""


class AuthRequiredError(BlyzenkoError):
    """Raised when an operation requires an authenticated user session."""


class ApiResponseError(BlyzenkoError):
    """Raised when the Blyzenko HTTP API returns a non-success response."""

    def __init__(self, status_code: int, message: str, payload: Any = None) -> None:
        self.status_code = status_code
        self.payload = payload
        super().__init__(f"HTTP {status_code}: {message}")
