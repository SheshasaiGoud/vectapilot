"""M10 PR 15 (zara m5, [proposal]): `/readyz` is public and each check queries Postgres or Redis, so
each check's result is reused for `READINESS_CACHE_SECONDS` per process, with at most one query
in flight per check. Unit: the real app with its checks swapped for counters (no database, no
Redis), and `CachedCheck` alone with a fake clock.

The `[HAND-WRITE]` checks and endpoint (`check_postgres`, `check_redis`, `run_check`, `readyz`)
are unchanged; only the provided wiring (`get_readiness_checks`) caches. `tests/test_readyz.py`
overrides that wiring and so still tests the endpoint uncached.
"""

import asyncio
import inspect
from collections.abc import Iterator
from dataclasses import dataclass

import httpx2
import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_settings
from vectapilot_api import health
from vectapilot_api.health import CachedCheck, CheckResult, ReadinessCache
from vectapilot_api.main import create_app


@dataclass
class Clock:
    now: float = 1_000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Counted:
    name: str
    ok: bool = True
    calls: int = 0

    async def __call__(self, *_: object) -> CheckResult:
        self.calls += 1
        return CheckResult(self.name, ok=self.ok, detail="ok" if self.ok else "OSError")


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Counted, Counted]]:
    postgres, redis = Counted("postgres"), Counted("redis")
    monkeypatch.setattr(health, "check_postgres", postgres)
    monkeypatch.setattr(health, "check_redis", redis)
    yield postgres, redis


def test_the_window_is_five_seconds_written_out() -> None:
    assert health.READINESS_CACHE_SECONDS == 5.0


def test_two_quick_readyz_calls_query_each_dependency_once(
    counted: tuple[Counted, Counted],
) -> None:
    postgres, redis = counted
    with TestClient(create_app(make_settings())) as client:
        first, second = client.get("/readyz"), client.get("/readyz")

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert (postgres.calls, redis.calls) == (1, 1)


def test_after_the_window_readyz_asks_again(counted: tuple[Counted, Counted]) -> None:
    postgres, redis = counted
    clock = Clock()
    app = create_app(make_settings())
    with TestClient(app) as client:
        app.state.readiness_cache = ReadinessCache(clock=clock)
        client.get("/readyz")
        clock.now += health.READINESS_CACHE_SECONDS - 0.01
        client.get("/readyz")
        assert (postgres.calls, redis.calls) == (1, 1)
        clock.now += 0.01
        client.get("/readyz")

    assert (postgres.calls, redis.calls) == (2, 2)


def test_a_failed_result_is_reused_too(counted: tuple[Counted, Counted]) -> None:
    postgres, _ = counted
    postgres.ok = False
    with TestClient(create_app(make_settings())) as client:
        first, second = client.get("/readyz"), client.get("/readyz")

    assert first.status_code == second.status_code == 503
    assert postgres.calls == 1


def test_each_app_has_its_own_cache(counted: tuple[Counted, Counted]) -> None:
    postgres, _ = counted
    for _ in range(2):
        with TestClient(create_app(make_settings())) as client:
            client.get("/readyz")

    assert postgres.calls == 2


@pytest.mark.anyio
async def test_concurrent_calls_share_one_query() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def slow() -> CheckResult:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return CheckResult("postgres", ok=True)

    cached = CachedCheck(slow, ttl_s=5.0, clock=Clock())
    waiting = [asyncio.create_task(cached()) for _ in range(3)]
    await started.wait()
    release.set()
    results = await asyncio.gather(*waiting)

    assert calls == 1
    assert {r.ok for r in results} == {True}


@pytest.mark.anyio
async def test_a_check_that_raises_or_times_out_is_not_cached() -> None:
    calls = 0

    async def broken() -> CheckResult:
        nonlocal calls
        calls += 1
        raise OSError("down")

    cached = CachedCheck(broken, ttl_s=5.0, clock=Clock())
    for _ in range(2):
        with pytest.raises(OSError):
            await cached()
    assert calls == 2  # the next request asks again (still one at a time)

    async def hangs() -> CheckResult:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    hung = CachedCheck(hangs, ttl_s=5.0, clock=Clock())
    result = await health.run_check("redis", hung, timeout_seconds=0.01)
    assert (result.ok, result.detail) == (False, "timeout")
    assert hung._result is None  # nothing cached; the lock was released
    assert not hung._lock.locked()


def test_the_wrapper_keeps_the_first_callable_for_a_name() -> None:
    cache = ReadinessCache()
    first, second = Counted("postgres"), Counted("postgres")

    wrapped = cache.wrap({"postgres": first})
    again = cache.wrap({"postgres": second})

    assert wrapped["postgres"] is again["postgres"]
    assert cache.checks["postgres"].check is first


def test_create_app_builds_the_cache_once_and_the_wiring_runs_on_the_event_loop() -> None:
    # zara's PR 15 review, N1: no lazy build a first burst of requests could race on, and no
    # thread pool in which two requests could each wrap a check for the same name.
    app = create_app(make_settings())
    built = app.state.readiness_cache

    assert isinstance(built, ReadinessCache)
    assert health.readiness_cache(app.state) is built
    assert inspect.iscoroutinefunction(health.get_readiness_checks)


def test_a_first_burst_of_readyz_calls_queries_each_dependency_once(
    counted: tuple[Counted, Counted],
) -> None:
    postgres, redis = counted

    async def burst() -> list[int]:

        app = create_app(make_settings())
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
                answers = await asyncio.gather(*(client.get("/readyz") for _ in range(8)))
        return [answer.status_code for answer in answers]

    assert asyncio.run(burst()) == [200] * 8
    assert (postgres.calls, redis.calls) == (1, 1)
