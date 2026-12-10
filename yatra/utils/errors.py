"""Errors that carry a user-facing message."""
from __future__ import annotations


class AppError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class ToolError(Exception):
    """An external data source failed (timeout, HTTP error, bad response)."""
