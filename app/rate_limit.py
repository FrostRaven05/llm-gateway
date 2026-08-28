from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque

from app.errors import GatewayError


class SlidingWindowRateLimiter:
    def __init__(self, limit: int, window_seconds: float) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def acquire(self, model: str) -> None:
        now = time.monotonic()
        async with self._lock:
            calls = self._calls[model]
            while calls and calls[0] <= now - self.window_seconds:
                calls.popleft()
            if len(calls) >= self.limit:
                raise GatewayError(
                    "rate_limit_exceeded",
                    f"rate limit exceeded for logical model {model}",
                    status_code=429,
                    retryable=True,
                )
            calls.append(now)

