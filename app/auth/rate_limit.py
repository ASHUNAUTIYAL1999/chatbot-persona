"""A small in-process throttle for the credential endpoints.

Password endpoints are the one place where an attacker gets unlimited free
guesses, and bcrypt only makes each guess expensive — it does not make ten
thousand of them impossible. This caps attempts per key (client IP + the
identifier being tried) inside a sliding window.

Deliberately boring and dependency-free, with one honest limitation: the
counters live in this process's memory. Behind N uvicorn workers the effective
limit is N x `login_max_attempts`, and a restart forgets everything. For a
single-process deployment that is the whole job; for a real cluster, swap
`InMemoryRateLimiter` for a Redis-backed counter with the same two methods and
nothing else has to change.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from threading import Lock


@dataclass(slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int = 0


@dataclass(slots=True)
class InMemoryRateLimiter:
    """Sliding-window attempt counter.

    `max_attempts` failures within `window_seconds` block further attempts for
    that key until the oldest one ages out of the window.
    """

    max_attempts: int
    window_seconds: int
    _hits: dict[str, deque[float]] = field(default_factory=dict)
    _lock: Lock = field(default_factory=Lock)

    def check(self, key: str) -> RateLimitDecision:
        """Report whether `key` may attempt again, without recording anything.

        Read-only so a *successful* login is never charged against the limit —
        only `record_failure` counts.
        """
        now = time.monotonic()
        with self._lock:
            hits = self._prune(key, now)
            if hits is None or len(hits) < self.max_attempts:
                return RateLimitDecision(allowed=True)
            retry_after = self.window_seconds - (now - hits[0])
            return RateLimitDecision(
                allowed=False,
                # Always at least a second, so a client honouring Retry-After
                # can't busy-loop on a sub-second value.
                retry_after_seconds=max(1, int(retry_after) + 1),
            )

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            self._evict(hits, now)
            hits.append(now)

    def reset(self, key: str) -> None:
        """Forget a key's failures — called after a successful login."""
        with self._lock:
            self._hits.pop(key, None)

    def clear(self) -> None:
        """Forget every key. For tests, and for lifting a lockout by hand."""
        with self._lock:
            self._hits.clear()

    def _prune(self, key: str, now: float) -> deque[float] | None:
        """Expire `key`'s old hits, forgetting the key if none remain.

        Dropping empty keys is what keeps this from growing one dict entry per
        address ever seen. Caller must hold the lock.
        """
        hits = self._hits.get(key)
        if hits is None:
            return None
        self._evict(hits, now)
        if not hits:
            del self._hits[key]
            return None
        return hits

    def _evict(self, hits: deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while hits and hits[0] <= cutoff:
            hits.popleft()
