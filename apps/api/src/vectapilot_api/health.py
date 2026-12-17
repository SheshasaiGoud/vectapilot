"""Liveness and readiness endpoints.

- `/healthz` — liveness: "can this process answer at all?" It never checks dependencies: if the
  database is down, restarting the API would not fix it, so liveness must stay green.
- `/readyz` — readiness: "should traffic be sent here right now?" It checks Postgres and Redis.
  Since M10 PR 15 each check's result is reused for `READINESS_CACHE_SECONDS` (the wiring below).

The readiness logic is [HAND-WRITE]: `check_redis` was written by shesha; the rest was completed
by Claude at shesha's request (M0, PR #4), explained line by line.
Guide: docs/learning/m0-readiness.md · Tests: tests/test_readyz.py
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.datastructures import State

from vectapilot_api.config import Settings

router = APIRouter(tags=["health"])


@dataclass(frozen=True)
class CheckResult:
    """Outcome of one readiness check. `detail` is shown publicly — never put secrets in it."""

    name: str
    ok: bool
    detail: str = "ok"


ReadinessCheck = Callable[[], Awaitable[CheckResult]]


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


# ── [HAND-WRITE] the checks ──────────────────────────────────────────────────────────────────


async def check_postgres(engine: AsyncEngine) -> CheckResult:
    """Return `CheckResult("postgres", ok=True)` if Postgres answers `SELECT 1`.

    Never raises: any failure becomes `ok=False` with the exception's class name as `detail`,
    so the connection URL or password can never leak.
    """
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as error:
        return CheckResult("postgres", ok=False, detail=type(error).__name__)
    return CheckResult("postgres", ok=True)


async def check_redis(client: Redis) -> CheckResult:
    """Return `CheckResult("redis", ok=True)` if Redis answers `PING`. Same rules as Postgres."""
    try:
        await client.ping()
    except Exception as error:
        return CheckResult("redis", ok=False, detail=type(error).__name__)
    return CheckResult("redis", ok=True)


# ── Wiring (provided): FastAPI dependencies, so tests can swap in fakes ─────────────────────


READINESS_CACHE_SECONDS: Final = 5.0
"""How long one check's result is reused [proposal, M10 PR 15; zara m5; not a measurement].

`/readyz` is public (the platform's health check and the deploy smoke call it) and each check
queries Postgres or Redis, so without this anyone could turn requests into database and Redis
round trips. Each check's last result (ok or not) is reused for this long, per process, and one
lock per check lets at most one query run at a time: concurrent requests wait for it instead of
starting their own. A check that times out or raises returns no result, so nothing is cached and
the next request asks again (still one at a time). The cost: `/readyz` may report a dependency's
state up to this long late, in both directions. The smaller option of the plan's two (the other,
restricting the route, needs the platform's health-check source addresses [to verify])."""


@dataclass
class CachedCheck:
    """One readiness check whose result is reused for `ttl_s` (`READINESS_CACHE_SECONDS`)."""

    check: ReadinessCheck
    ttl_s: float
    clock: Callable[[], float] = time.monotonic
    _result: CheckResult | None = None
    _at: float = 0.0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def __call__(self) -> CheckResult:
        async with self._lock:
            if self._result is not None and self.clock() - self._at < self.ttl_s:
                return self._result
            result = await self.check()
            self._result, self._at = result, self.clock()
            return result


@dataclass
class ReadinessCache:
    """The app's cached checks, by name (one per app, on `app.state.readiness_cache`)."""

    ttl_s: float = READINESS_CACHE_SECONDS
    clock: Callable[[], float] = time.monotonic
    checks: dict[str, CachedCheck] = field(default_factory=dict)

    def wrap(self, checks: dict[str, ReadinessCheck]) -> dict[str, ReadinessCheck]:
        """`checks` with each one cached; the first callable given for a name is kept (the
        callables read the app's state when they run, so it never goes stale)."""
        for name, check in checks.items():
            if name not in self.checks:
                self.checks[name] = CachedCheck(check, self.ttl_s, self.clock)
        return {name: self.checks[name] for name in checks}


def readiness_cache(state: State) -> ReadinessCache:
    """The app's cache, built once by `create_app` (zara's PR 15 review, N1): never lazily here,
    where the first burst of `/readyz` requests could race to build two."""
    cache: ReadinessCache = state.readiness_cache
    return cache


async def get_readiness_checks(request: Request) -> dict[str, ReadinessCheck]:
    """The checks `/readyz` runs, by name, bound to the clients created at startup (main.py).

    Keyed by name so `readyz` can report a check that raised or timed out — such a check never
    returns its own `CheckResult`. Each one cached for `READINESS_CACHE_SECONDS` (M10 PR 15).
    `async`, so it runs on the event loop, never in the thread pool: `wrap` cannot interleave
    with itself and hand two requests two different `CachedCheck`s for one name (N1).
    """
    state = request.app.state
    return readiness_cache(state).wrap(
        {
            "postgres": lambda: check_postgres(state.db_engine),
            "redis": lambda: check_redis(state.redis),
        }
    )


def get_timeout_seconds(request: Request) -> float:
    settings: Settings = request.app.state.settings
    return settings.readiness_timeout_seconds


# ── [HAND-WRITE] the endpoint ────────────────────────────────────────────────────────────────


async def run_check(name: str, check: ReadinessCheck, timeout_seconds: float) -> CheckResult:
    """Run one check, give up after `timeout_seconds`, and never raise."""
    try:
        async with asyncio.timeout(timeout_seconds):
            return await check()
    except TimeoutError:
        return CheckResult(name, ok=False, detail="timeout")
    except Exception as error:
        return CheckResult(name, ok=False, detail=type(error).__name__)


@router.get("/readyz")
async def readyz(
    checks: Annotated[dict[str, ReadinessCheck], Depends(get_readiness_checks)],
    timeout_seconds: Annotated[float, Depends(get_timeout_seconds)],
) -> JSONResponse:
    """Run every readiness check concurrently and report the result.

    `checks` maps each check's name (e.g. "postgres") to the function that runs it. Responds 200
    `{"status": "ready", ...}` when every check is ok, otherwise 503 `{"status": "not_ready", ...}`,
    with one `"<name>": {"ok": bool, "detail": str}` entry per check.
    """
    results = await asyncio.gather(
        *(run_check(name, check, timeout_seconds) for name, check in checks.items())
    )
    all_ok = all(result.ok for result in results)
    return JSONResponse(
        status_code=200 if all_ok else 503,
        content={
            "status": "ready" if all_ok else "not_ready",
            "checks": {
                name: {"ok": result.ok, "detail": result.detail}
                for name, result in zip(checks, results, strict=True)
            },
        },
    )
