"""In-memory sliding-window rate limiter utility."""
import time
from collections import defaultdict, deque
from typing import Deque, Dict

from fastapi import status

from app.core.errors import AppException


class SlidingWindowRateLimiter:
    """Thread/async-safe single-process sliding-window rate limiter keyed by string."""

    def __init__(self, *, window_seconds: int, max_requests: int, error_message: str) -> None:
        self.window_seconds = window_seconds
        self.max_requests = max_requests
        self.error_message = error_message
        self.hits: Dict[str, Deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        """Record a hit for `key` or raise AppException(429) if the window limit is reached."""
        now = time.monotonic()
        bucket = self.hits[key]
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_requests:
            raise AppException(
                message=self.error_message,
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                error_code="RATE_LIMITED",
            )
        bucket.append(now)

    def clear(self) -> None:
        """Reset all tracked buckets (useful for tests)."""
        self.hits.clear()
