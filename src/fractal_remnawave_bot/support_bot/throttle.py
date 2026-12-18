from __future__ import annotations

import asyncio
import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ThrottleDecision:
    """Result of a per-user throttle check."""

    allowed: bool
    retry_after: float
    remaining: int


class PerUserThrottle:
    """Async-safe sliding-window throttle with bounded in-memory state.

    Only accepted events are retained. Each tracked user therefore consumes at
    most ``burst`` timestamps, and the LRU registry never exceeds
    ``max_users`` entries. Idle windows are removed lazily during checks.
    """

    def __init__(
        self,
        *,
        burst: int = 5,
        window_seconds: float = 30.0,
        max_users: int = 10_000,
        cleanup_interval_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(burst, bool) or not isinstance(burst, int) or burst <= 0:
            raise ValueError("burst must be a positive integer")
        if not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError("window_seconds must be positive and finite")
        if isinstance(max_users, bool) or not isinstance(max_users, int) or max_users <= 0:
            raise ValueError("max_users must be a positive integer")
        if not math.isfinite(cleanup_interval_seconds) or cleanup_interval_seconds <= 0:
            raise ValueError("cleanup_interval_seconds must be positive and finite")

        self.burst = burst
        self.window_seconds = float(window_seconds)
        self.max_users = max_users
        self.cleanup_interval_seconds = float(cleanup_interval_seconds)
        self._clock = clock
        self._windows: OrderedDict[int, deque[float]] = OrderedDict()
        self._lock = asyncio.Lock()
        self._next_cleanup_at = 0.0

    async def check(self, user_id: int) -> ThrottleDecision:
        """Atomically consume one event allowance for ``user_id`` if available."""

        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
            raise ValueError("user_id must be a positive integer")

        async with self._lock:
            now = float(self._clock())
            if not math.isfinite(now):
                raise RuntimeError("throttle clock returned a non-finite value")

            if now >= self._next_cleanup_at:
                self._prune_all(now)
                self._next_cleanup_at = now + self.cleanup_interval_seconds

            timestamps = self._windows.get(user_id)
            if timestamps is None:
                self._make_room(now)
                timestamps = deque()
                self._windows[user_id] = timestamps
            else:
                self._windows.move_to_end(user_id)

            self._prune_window(timestamps, now)
            if len(timestamps) >= self.burst:
                retry_after = max(
                    0.0,
                    timestamps[0] + self.window_seconds - now,
                )
                return ThrottleDecision(
                    allowed=False,
                    retry_after=retry_after,
                    remaining=0,
                )

            timestamps.append(now)
            return ThrottleDecision(
                allowed=True,
                retry_after=0.0,
                remaining=self.burst - len(timestamps),
            )

    async def tracked_users(self) -> int:
        """Return the current registry size without exposing mutable state."""

        async with self._lock:
            return len(self._windows)

    def _make_room(self, now: float) -> None:
        if len(self._windows) < self.max_users:
            return

        # A forced cleanup avoids evicting an active user merely because the
        # periodic cleanup interval has not elapsed yet.
        self._prune_all(now)
        if len(self._windows) >= self.max_users:
            self._windows.popitem(last=False)

    def _prune_all(self, now: float) -> None:
        for user_id, timestamps in list(self._windows.items()):
            self._prune_window(timestamps, now)
            if not timestamps:
                del self._windows[user_id]

    def _prune_window(self, timestamps: deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while timestamps and timestamps[0] <= cutoff:
            timestamps.popleft()


__all__ = ["PerUserThrottle", "ThrottleDecision"]
