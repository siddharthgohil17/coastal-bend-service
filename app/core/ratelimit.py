"""Per-tenant sliding-window rate limit (in process; one instance)."""

import os
import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit_per_minute: int) -> float | None:
        """Return None if allowed, else seconds to wait (Retry-After)."""
        now = time.monotonic()
        hits = self._hits[key]
        while hits and now - hits[0] >= 60:
            hits.popleft()
        if len(hits) >= limit_per_minute:
            return max(1.0, 60 - (now - hits[0]))
        hits.append(now)
        return None

    def reset(self) -> None:
        self._hits.clear()


limiter = RateLimiter()


def limit_for(is_demo: bool) -> int:
    if is_demo:
        return int(os.getenv("DEMO_RATE_LIMIT_PER_MINUTE", "60"))
    return int(os.getenv("RATE_LIMIT_PER_MINUTE", "600"))
