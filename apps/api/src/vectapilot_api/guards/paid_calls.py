"""The `paid_calls` switch before every budget reservation (M10 PR 10; ADR 0021 D17 (a); ADR 0018
§8 as amended 2026-12-09; `vectapilot_api.guards.switches`).

**Where it is read.** `SwitchedLimiter` wraps the app's `Limiter` for the budget's two questions,
`remaining` (the route's pre-check, G9) and `reserve` (every `BudgetedGateway` call and every
budgeted embedding): before either reaches Redis, the business's switch is read, and `disabled`
raises `GuardRefused(OFF)`. The routes answer that as a `budget` hand-off decided by
`paid_calls_off`, with the business's guidance (`limits.refusal_decision`), before any provider
call: the pre-check runs before the service, and every paid call reserves first. The windows
(`admit`) and `settle` pass straight through, and `app.state.limiter` itself (the staff activity
windows, the confirm and extraction routes' limits, the widget) stays the unwrapped one: those
make no paid call.

**Read once per request** (`BudgetTally.paid_calls`): the first read inside a tracked request
(`budget.track_budget`, which both guarded routes open around the pre-check and the service)
decides every later call of that request, so a turn's model steps add no database read inside
the turn's own time bound (`TURN_TIMEOUT_RULE` counts Redis, not Postgres). Outside a tracked
request (no route does that) each call reads.

**Cached for a bounded time** [proposal: `paid_calls_cache_seconds`, 30 s]: `PostgresPaidCalls`
keeps each business's answer for that long per process, so the switch costs one indexed read per
business per window, not one per message, and an owner's change acts within it (the owner CLI
says so). Bounded in size (`CACHE_ENTRIES`, oldest dropped first). A failed read is never cached.

**Fail closed.** The read runs as the app role in the business's own transaction (RLS, then its
own clause), bounded by `timeout_s` [proposal: `session_lookup_timeout_seconds`, 2 s]. A timeout,
a database error or a missing table raises `GuardRefused(UNAVAILABLE)` with the class name only
(a `guard_error` hand-off, never a paid call). No row means enabled (`switches.is_enabled`).
A row of another business (RLS and the query's own clause both broken) raises
`SwitchRowMismatch`, failing closed the same way (zara's PR 10 review, N6).
"""

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Final, Protocol

from sqlalchemy.ext.asyncio import AsyncConnection

from vectapilot_api.guards.budget import current_tally
from vectapilot_api.guards.limits import GuardRefused, Limiter, RefusalKind, Reserved
from vectapilot_api.guards.switches import READ_PAID_CALLS, is_enabled
from vectapilot_api.guards.types import RouteSlug


class SwitchRowMismatch(Exception):
    """The switch read returned a row of another business: never trusted, fails closed (N6)."""


CACHE_ENTRIES: Final = 4_096
"""The most businesses one process remembers (a safety bound on memory, not a measurement)."""


class PaidCalls(Protocol):
    """Whether a business may make paid calls now (`PostgresPaidCalls`; a stand-in in tests).
    Raises `GuardRefused(UNAVAILABLE)` when it cannot tell: never True by default."""

    async def enabled(self, business_id: str) -> bool: ...


class BusinessTransactions(Protocol):
    """What the reader needs from `db.Database`: one business transaction (role check, RLS)."""

    def business_transaction(
        self, business_id: str
    ) -> AbstractAsyncContextManager[AsyncConnection]: ...


class PostgresPaidCalls:
    """`paid_calls` from `business_switches`, cached per process (module docstring)."""

    def __init__(
        self,
        database: BusinessTransactions,
        *,
        ttl_s: float,
        timeout_s: float,
        clock: Callable[[], float] = time.monotonic,
        entries: int = CACHE_ENTRIES,
    ) -> None:
        if ttl_s < 0 or timeout_s <= 0 or entries < 1:
            raise ValueError("the cache's lifetime, the read's bound and the entries are positive")
        self._database = database
        self._ttl_s = ttl_s
        self._timeout_s = timeout_s
        self._clock = clock
        self._entries = entries
        self._memo: OrderedDict[str, tuple[float, bool]] = OrderedDict()

    async def enabled(self, business_id: str) -> bool:
        now = self._clock()
        cached = self._memo.get(business_id)
        if cached is not None and now < cached[0]:
            return cached[1]
        failure: str | None = None
        value = False
        try:
            async with asyncio.timeout(self._timeout_s):
                value = await self._read(business_id)
        except Exception as error:  # a cancel is not an Exception: it propagates
            failure = type(error).__name__
        if failure is not None:  # outside `except`: nothing chained, never cached
            raise GuardRefused(RefusalKind.UNAVAILABLE, error_type=failure)
        self._memo.pop(business_id, None)
        self._memo[business_id] = (now + self._ttl_s, value)
        while len(self._memo) > self._entries:
            self._memo.popitem(last=False)
        return value

    async def _read(self, business_id: str) -> bool:
        async with self._database.business_transaction(business_id) as connection:
            rows = (await connection.execute(READ_PAID_CALLS, {"business_id": business_id})).all()
        if any(row.business_id != business_id for row in rows):
            raise SwitchRowMismatch  # no value in it: only the class name is recorded
        return is_enabled(rows[0].paid_calls if rows else None)


class SwitchedLimiter:
    """A `Limiter` whose budget questions ask the `paid_calls` switch first (module docstring)."""

    def __init__(self, inner: Limiter, switch: PaidCalls) -> None:
        self._inner = inner
        self._switch = switch

    async def _require_enabled(self, business_id: str) -> None:
        tally = current_tally()
        if tally is not None and business_id in tally.paid_calls:
            enabled = tally.paid_calls[business_id]
        else:
            enabled = await self._switch.enabled(business_id)
            if tally is not None:
                tally.paid_calls[business_id] = enabled
        if not enabled:
            raise GuardRefused(RefusalKind.OFF)

    async def admit(
        self,
        business_id: str,
        route: RouteSlug,
        customer_ref: str | None = None,
        *,
        client: str | None = None,
    ) -> None:
        await self._inner.admit(business_id, route, customer_ref, client=client)

    async def reserve(self, business_id: str, amount_micro_usd: int) -> Reserved:
        await self._require_enabled(business_id)
        return await self._inner.reserve(business_id, amount_micro_usd)

    async def settle(self, reserved: Reserved, spent_micro_usd: int) -> None:
        await self._inner.settle(reserved, spent_micro_usd)

    async def remaining(self, business_id: str) -> int:
        await self._require_enabled(business_id)
        return await self._inner.remaining(business_id)
