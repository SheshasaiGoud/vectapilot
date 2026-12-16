"""A scriptable in-memory `Limiter` for tests (M7 PR 5; G9's test seam, `create_app(...,
limiter=...)`), as `FakeProvider` is for the gateway.

Unit tests run with a dead Redis (`tests/conftest.py`), so they never reach `RedisLimiter`. Each
operation follows a mode: `allow`, `refuse` (a full window, an exhausted budget) or `raise` (what
`RedisLimiter` raises when Redis is down: `GuardRefused(UNAVAILABLE)` with `ConnectionError`).
`limit` and `budget` each take one mode, or a sequence consumed one call at a time (then the last
mode repeats). Every call is recorded by operation and business, never by text.

It counts reservations in memory (`spent`), so a test can read what a turn reserved and settled,
but it is not a model of Redis: windows and the day's cap are the integration tests' job.

M10 PR 9: `admit` records whether a client was named (`clientele`, never the hash), and the staff
activity window follows its own script, `activity`: `active` (renewed, or still open for a poll's
`check_activity`), `idle` (expired: the one 401) or `raise` (Redis down). Activity calls are
recorded apart (`activity_calls`), so `calls` stays the limits and the budget.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final, Literal
from uuid import UUID

from vectapilot_api.guards.limits import GuardRefused, RefusalKind, Reserved
from vectapilot_api.guards.types import RouteSlug

Mode = Literal["allow", "refuse", "raise"]
ActivityMode = Literal["active", "idle", "raise"]
REDIS_DOWN: Final = "ConnectionError"
"""The class name a `raise` mode reports, as `RedisLimiter` would for a refused connection."""


@dataclass
class _Script[M: str]:
    modes: list[M]

    def next(self) -> M:
        return self.modes.pop(0) if len(self.modes) > 1 else self.modes[0]

    def peek(self) -> M:
        return self.modes[0]


def _script[M: str](modes: M | Sequence[M]) -> _Script[M]:
    listed: list[M] = [modes] if isinstance(modes, str) else list(modes)
    if not listed:
        raise ValueError("a script has at least one mode")
    return _Script(listed)


@dataclass(frozen=True)
class LimiterCall:
    operation: Literal["admit", "reserve", "settle", "remaining"]
    business_id: str
    route: RouteSlug | None = None
    customered: bool = False
    """Whether `admit` named a customer (never the reference itself)."""
    clientele: bool = False
    """Whether `admit` named a client (M10 PR 9; never the hash itself)."""


@dataclass(frozen=True)
class ActivityCall:
    """One staff activity call (M10 PR 9): which, for which business and session."""

    operation: Literal["open", "renew", "check"]
    business_id: str
    session_id: UUID


@dataclass
class FakeLimiter:
    """The fake (module docstring). `retry_after_s` is a refused limit's `Retry-After`;
    `remaining_micro_usd` what `remaining` answers while the budget allows."""

    limit: Mode | Sequence[Mode] = "allow"
    budget: Mode | Sequence[Mode] = "allow"
    activity: ActivityMode | Sequence[ActivityMode] = "active"
    retry_after_s: int = 30
    remaining_micro_usd: int = 500_000
    calls: list[LimiterCall] = field(default_factory=list)
    activity_calls: list[ActivityCall] = field(default_factory=list)
    spent: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    """Micro-USD counted per reservation key (reserved, then adjusted by each settle)."""

    def __post_init__(self) -> None:
        self._limit: _Script[Mode] = _script(self.limit)
        self._budget: _Script[Mode] = _script(self.budget)
        self._activity: _Script[ActivityMode] = _script(self.activity)

    def _unavailable(self) -> GuardRefused:
        return GuardRefused(RefusalKind.UNAVAILABLE, error_type=REDIS_DOWN)

    async def admit(
        self,
        business_id: str,
        route: RouteSlug,
        customer_ref: str | None = None,
        *,
        client: str | None = None,
    ) -> None:
        self.calls.append(
            LimiterCall("admit", business_id, route, customer_ref is not None, client is not None)
        )
        mode = self._limit.next()
        if mode == "raise":
            raise self._unavailable()
        if mode == "refuse":
            raise GuardRefused(RefusalKind.LIMIT, retry_after_s=self.retry_after_s)

    async def open_activity(self, business_id: str, session_id: UUID) -> None:
        self.activity_calls.append(ActivityCall("open", business_id, session_id))
        if self._activity.peek() == "raise":  # follows the script, never consumes it
            raise self._unavailable()

    async def renew_activity(self, business_id: str, session_id: UUID) -> bool:
        self.activity_calls.append(ActivityCall("renew", business_id, session_id))
        mode = self._activity.next()
        if mode == "raise":
            raise self._unavailable()
        return mode == "active"

    async def check_activity(self, business_id: str, session_id: UUID) -> bool:
        """A poll's read (shesha 2026-12-16): the same script as `renew_activity`, recorded as a
        `check`, so a test can tell a poll that renewed from one that only looked."""
        self.activity_calls.append(ActivityCall("check", business_id, session_id))
        mode = self._activity.next()
        if mode == "raise":
            raise self._unavailable()
        return mode == "active"

    async def reserve(self, business_id: str, amount_micro_usd: int) -> Reserved:
        self.calls.append(LimiterCall("reserve", business_id))
        mode = self._budget.next()
        if mode == "raise":
            raise self._unavailable()
        if mode == "refuse":
            raise GuardRefused(RefusalKind.BUDGET)
        key = f"fake:{business_id}"
        self.spent[key] += amount_micro_usd
        return Reserved(key=key, micro_usd=amount_micro_usd)

    async def settle(self, reserved: Reserved, spent_micro_usd: int) -> None:
        self.calls.append(LimiterCall("settle", reserved.key.removeprefix("fake:")))
        if self._budget.peek() == "raise":  # follows the budget's next mode, never consumes it
            raise self._unavailable()
        self.spent[reserved.key] += spent_micro_usd - reserved.micro_usd

    async def remaining(self, business_id: str) -> int:
        self.calls.append(LimiterCall("remaining", business_id))
        mode = self._budget.next()
        if mode == "raise":
            raise self._unavailable()
        return 0 if mode == "refuse" else self.remaining_micro_usd
