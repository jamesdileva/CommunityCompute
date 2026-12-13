"""Rate limiting + abuse detection (Sprint 42).

Dependency-free, in-process token buckets (the prototype runs a single
coordinator process; a shared store arrives only if that stops being true):

- a **global per-source bucket** on every HTTP route;
- **per-identity buckets** for worker traffic (claim/result/register/…)
  and customer `/api/v1` traffic, keyed by bearer-token hash or worker id —
  raw tokens are never stored or logged;
- **auth-failure escalation**: `max_failures` 401/403 responses from one
  source inside a sliding window trigger a temporary block.

Limits are abuse-level backstops driven by `RATE_LIMIT_*` settings (0 =
bucket unlimited; `RATE_LIMIT_ENABLED=false` disables the middleware).
Sprint 30 customer quotas are a separate, finer-grained mechanism and are
unchanged. Snapshots expose counts only — never raw IPs or tokens.
"""

from __future__ import annotations

import threading
import time
from collections import deque


class _Bucket:
    __slots__ = ("tokens", "updated_at")

    def __init__(self, tokens: float, now: float) -> None:
        self.tokens = tokens
        self.updated_at = now


class RateLimiter:
    """Thread-safe token buckets + sliding-window auth-failure blocks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}
        self._failures: dict[str, deque[float]] = {}
        self._blocked_until: dict[str, float] = {}

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._failures.clear()
            self._blocked_until.clear()

    def allow(self, key: str, per_min: int,
              now: float | None = None) -> tuple[bool, float]:
        """Consume one token. Returns (allowed, retry_after_seconds)."""
        if per_min <= 0:
            return True, 0.0
        moment = time.monotonic() if now is None else now
        refill_per_s = per_min / 60.0
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(float(per_min), moment)
                self._buckets[key] = bucket
            elapsed = max(0.0, moment - bucket.updated_at)
            bucket.tokens = min(float(per_min),
                                  bucket.tokens + elapsed * refill_per_s)
            bucket.updated_at = moment
            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return True, 0.0
            return False, (1.0 - bucket.tokens) / refill_per_s

    def record_auth_failure(self, source: str, max_failures: int,
                            window_s: int, block_s: int,
                            now: float | None = None) -> bool:
        """Record one 401/403; True when this failure triggered a block."""
        if max_failures <= 0 or block_s <= 0:
            return False
        moment = time.monotonic() if now is None else now
        with self._lock:
            failures = self._failures.setdefault(source, deque())
            cutoff = moment - window_s
            while failures and failures[0] < cutoff:
                failures.popleft()
            failures.append(moment)
            if len(failures) >= max_failures:
                self._blocked_until[source] = moment + block_s
                failures.clear()
                return True
            return False

    def record_auth_success(self, source: str) -> None:
        with self._lock:
            self._failures.pop(source, None)

    def auth_retry_after(self, source: str,
                         now: float | None = None) -> float:
        """Seconds of block remaining for a source (0 = not blocked)."""
        moment = time.monotonic() if now is None else now
        with self._lock:
            until = self._blocked_until.get(source)
            if until is None:
                return 0.0
            if until <= moment:
                del self._blocked_until[source]
                return 0.0
            return until - moment

    def snapshot(self, now: float | None = None) -> dict:
        """Operator counters only — bucket identity is never exposed raw."""
        moment = time.monotonic() if now is None else now
        with self._lock:
            expired = [k for k, until in self._blocked_until.items()
                       if until <= moment]
            for key in expired:
                del self._blocked_until[key]
            return {
                "tracked_buckets": len(self._buckets),
                "blocked_sources": len(self._blocked_until),
                "auth_failure_sources": len(self._failures),
            }


limiter = RateLimiter()
