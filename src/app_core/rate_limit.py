"""Simple in-memory rate limiter (local/demo safe). Additive, no hard deps."""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

_lock = threading.Lock()
_buckets: dict[str, deque[float]] = defaultdict(deque)


def check_rate(key: str, limit: int, window_seconds: int = 60) -> dict:
    now = time.time()
    cutoff = now - float(window_seconds)
    with _lock:
        q = _buckets[key]
        while q and q[0] < cutoff:
            q.popleft()
        allowed = len(q) < int(limit)
        if allowed:
            q.append(now)
        remaining = max(0, int(limit) - len(q))
        return {"allowed": allowed, "key": key, "limit": int(limit), "remaining": remaining, "window_seconds": int(window_seconds)}


def reset_rate_limits() -> None:
    with _lock:
        _buckets.clear()
