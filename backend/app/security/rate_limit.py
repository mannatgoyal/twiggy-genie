"""Single-process sliding-window rate limiter for authentication endpoints.

Note: This limiter is in-memory and protects a single FastAPI worker process.
For multi-replica or multi-worker production deployments, enforce equivalent
rate limiting at the API gateway / reverse proxy or via a shared store (e.g. Redis).
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque

from fastapi import Request

from app.config import get_settings
from app.errors import AppError

_LOCK = threading.Lock()
_BUCKETS: dict[tuple[str, str], deque[float]] = {}


def reset_rate_limits() -> None:
    """Clear all in-memory buckets (used by automated tests)."""
    with _LOCK:
        _BUCKETS.clear()


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        first_hop = forwarded.split(",", 1)[0].strip()
        if first_hop:
            return first_hop
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def check_auth_rate_limit(scope: str, request: Request) -> None:
    """Enforce sliding-window limit for an auth endpoint; raise 429 when exceeded."""
    settings = get_settings()
    if not settings.auth_rate_limit_enabled:
        return

    now = time.monotonic()
    window = float(settings.auth_rate_limit_window_seconds)
    max_attempts = settings.auth_rate_limit_max_attempts
    key = (scope, _client_key(request))

    with _LOCK:
        bucket = _BUCKETS.get(key)
        if bucket is None:
            bucket = deque()
            _BUCKETS[key] = bucket

        cutoff = now - window
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= max_attempts:
            retry_after = max(1, math.ceil(window - (now - bucket[0])))
            raise AppError(
                code="RATE_LIMITED",
                message="Too many authentication attempts. Please try again later.",
                status_code=429,
                details={"retry_after_seconds": retry_after},
            )

        bucket.append(now)


def limit_login(request: Request) -> None:
    check_auth_rate_limit("auth_login", request)


def limit_register(request: Request) -> None:
    check_auth_rate_limit("auth_register", request)
