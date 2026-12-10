"""One HTTP client for every external data source: timeouts, a User-Agent and retries.

Tests swap the transport for recorded responses with `use_transport`.
"""
from __future__ import annotations

import threading
import time
from typing import Any

import httpx

from config import settings
from utils.errors import ToolError

_lock = threading.Lock()
_client: httpx.Client | None = None
_transport: httpx.BaseTransport | None = None

RETRY_STATUSES = {429, 500, 502, 503, 504}


def use_transport(transport: httpx.BaseTransport | None) -> None:
    """Route every request through `transport` (tests); None restores the network."""
    global _client, _transport
    with _lock:
        if _client is not None:
            _client.close()
        _client = None
        _transport = transport


def _get_client() -> httpx.Client:
    global _client
    with _lock:
        if _client is None:
            _client = httpx.Client(
                timeout=settings.http_timeout_seconds,
                headers={"User-Agent": settings.user_agent, "Accept": "application/json"},
                transport=_transport,
                follow_redirects=True,
            )
        return _client


def get_json(url: str, params: dict[str, Any] | None = None, *, attempts: int = 2,
             allow_statuses: tuple[int, ...] = (), timeout: float | None = None) -> Any:
    """GET a JSON document. Retries timeouts and 429/5xx once with a short back-off."""
    last_error = "unknown error"
    for attempt in range(1, attempts + 1):
        try:
            response = _get_client().get(url, params=params, timeout=timeout or settings.http_timeout_seconds)
        except httpx.HTTPError as exc:
            last_error = f"{type(exc).__name__}"
        else:
            if response.status_code < 400 or response.status_code in allow_statuses:
                try:
                    return response.json()
                except ValueError:
                    raise ToolError(f"{url} returned a non-JSON response")
            last_error = f"HTTP {response.status_code}"
            if response.status_code not in RETRY_STATUSES:
                break
        if attempt < attempts:
            time.sleep(0.6 * attempt)
    raise ToolError(f"{httpx.URL(url).host}: {last_error}")
