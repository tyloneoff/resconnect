from __future__ import annotations

import asyncio

import pytest

from fractal_remnawave_bot.support_bot.throttle import PerUserThrottle


class FakeClock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_throttle_enforces_burst_and_reports_retry_delay() -> None:
    clock = FakeClock()
    throttle = PerUserThrottle(burst=2, window_seconds=10, clock=clock)

    async def scenario() -> None:
        first = await throttle.check(101)
        second = await throttle.check(101)
        denied = await throttle.check(101)

        assert first.allowed is True
        assert first.remaining == 1
        assert second.allowed is True
        assert second.remaining == 0
        assert denied.allowed is False
        assert denied.remaining == 0
        assert denied.retry_after == pytest.approx(10.0)

    asyncio.run(scenario())


def test_throttle_isolated_by_user_and_reopens_at_window_boundary() -> None:
    clock = FakeClock()
    throttle = PerUserThrottle(burst=1, window_seconds=5, clock=clock)

    async def scenario() -> None:
        assert (await throttle.check(101)).allowed is True
        assert (await throttle.check(101)).allowed is False
        assert (await throttle.check(202)).allowed is True

        clock.advance(5)
        reopened = await throttle.check(101)
        assert reopened.allowed is True
        assert reopened.retry_after == 0

    asyncio.run(scenario())


def test_concurrent_checks_atomically_respect_single_burst() -> None:
    throttle = PerUserThrottle(burst=7, window_seconds=30)

    async def scenario() -> None:
        decisions = await asyncio.gather(*(throttle.check(101) for _ in range(100)))
        assert sum(decision.allowed for decision in decisions) == 7
        assert sum(not decision.allowed for decision in decisions) == 93

    asyncio.run(scenario())


def test_registry_is_bounded_and_evicts_least_recently_used_user() -> None:
    clock = FakeClock()
    throttle = PerUserThrottle(
        burst=1,
        window_seconds=100,
        max_users=2,
        clock=clock,
    )

    async def scenario() -> None:
        assert (await throttle.check(101)).allowed is True
        assert (await throttle.check(202)).allowed is True
        assert (await throttle.check(101)).allowed is False  # 202 is now LRU.
        assert (await throttle.check(303)).allowed is True
        assert await throttle.tracked_users() == 2

        # The recently used user remains throttled, while the evicted user gets
        # a fresh window. This demonstrates deterministic LRU eviction.
        assert (await throttle.check(101)).allowed is False
        assert (await throttle.check(202)).allowed is True
        assert await throttle.tracked_users() == 2

    asyncio.run(scenario())


def test_idle_entries_are_cleaned_up_lazily() -> None:
    clock = FakeClock()
    throttle = PerUserThrottle(
        burst=2,
        window_seconds=5,
        max_users=10,
        cleanup_interval_seconds=2,
        clock=clock,
    )

    async def scenario() -> None:
        await throttle.check(101)
        await throttle.check(202)
        assert await throttle.tracked_users() == 2

        clock.advance(6)
        await throttle.check(303)
        assert await throttle.tracked_users() == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"burst": 0},
        {"burst": True},
        {"window_seconds": 0},
        {"window_seconds": float("inf")},
        {"max_users": 0},
        {"max_users": True},
        {"cleanup_interval_seconds": 0},
    ],
)
def test_invalid_configuration_is_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        PerUserThrottle(**kwargs)


@pytest.mark.parametrize("user_id", [0, -1, True, "101"])
def test_invalid_user_id_is_rejected(user_id: object) -> None:
    throttle = PerUserThrottle()

    async def scenario() -> None:
        with pytest.raises(ValueError):
            await throttle.check(user_id)  # type: ignore[arg-type]

    asyncio.run(scenario())
