"""M10 PR 9 (D19 (b), D12 (a)): the limiter's per-client windows and the staff activity window,
without Redis (`test_limits.py`'s stub client). Against real Redis, on the isolated database:
`test_limits_redis.py`.

- **Keys**: a client's window is `vp:{business}:rl:{route}:ip-{16 hex}`, an activity window
  `vp:{business}:idle:{32 hex}`; both are in the closed grammar (G12's scan), and a key never
  takes an address.
- **Windows**: session creation checks the business's window and the client's in one script;
  staff login checks the client's only (no per-business login window, step B3); a client on a
  route without a client window, or a client-only route without a client, is a programming error.
- **Activity**: login sets the window with the idle TTL; a request renews it with one `PEXPIRE`,
  which never recreates an expired key; a Redis failure or hang fails closed.
"""

import asyncio
from typing import Final, cast
from uuid import UUID

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from tests.conftest import make_settings
from tests.guards.test_limits import HANG, NOON, StubRedis
from vectapilot_api.guards.limits import (
    KEY_GRAMMAR,
    GuardRefused,
    LimitPolicy,
    RedisLimiter,
    RefusalKind,
    Window,
    activity_key,
    client_rate_key,
    key_business,
)
from vectapilot_api.guards.types import RouteSlug

pytestmark = pytest.mark.anyio

CLIENT: Final = "0123456789abcdef"
SESSION: Final = UUID("0f0e0d0c-0b0a-4908-8706-050403020100")
POLICY: Final = LimitPolicy(
    business=Window(5, 60),
    customer=Window(2, 60),
    budget_micro_usd=1_000,
    routes={RouteSlug.SESSION: Window(60, 60)},
    clients={RouteSlug.SESSION: Window(10, 60), RouteSlug.STAFF_LOGIN: Window(3, 60)},
    client_only=frozenset({RouteSlug.STAFF_LOGIN}),
    staff_idle_s=1_800,
)


class ActivityRedis(StubRedis):
    """The stub client with `set`, `pexpire` and `pttl` (each scripted under its own name)."""

    async def set(self, key: str, value: object, *, px: int) -> object:
        self.calls.append(("set", [key], [value, px]))
        return await self.answer("set")

    async def pexpire(self, key: str, ms: int) -> object:
        self.calls.append(("pexpire", [key], [ms]))
        return await self.answer("pexpire")

    async def pttl(self, key: str) -> object:
        self.calls.append(("pttl", [key], []))
        return await self.answer("pttl")


def limiter(stub: StubRedis, policy: LimitPolicy = POLICY) -> RedisLimiter:
    return RedisLimiter(cast(Redis, stub), policy, timeout_s=0.25, clock=lambda: NOON)


# ── Keys ─────────────────────────────────────────────────────────────────────────────────────


def test_a_client_window_and_an_activity_window_are_in_the_grammar_business_first() -> None:
    client = client_rate_key("paws-and-co", RouteSlug.STAFF_LOGIN, CLIENT)
    activity = activity_key("paws-and-co", SESSION)

    assert client == f"vp:paws-and-co:rl:staff_login:ip-{CLIENT}"
    assert activity == f"vp:paws-and-co:idle:{SESSION.hex}"
    assert key_business(client) == key_business(activity) == "paws-and-co"


@pytest.mark.parametrize(
    "address", ["192.0.2.44", "2001:db8::1", "0123456789abcde", "0123456789ABCDEF", ""]
)
def test_a_client_key_takes_only_a_16_hex_hash_never_an_address(address: str) -> None:
    with pytest.raises(ValueError, match="16-hex hash"):
        client_rate_key("paws-and-co", RouteSlug.SESSION, address)


@pytest.mark.parametrize(
    "key",
    [
        "vp:paws-and-co:rl:session:ip-192.0.2.44",  # an address
        "vp:paws-and-co:rl:session:ip-0123456789abcde",  # 15 hex
        "vp:paws-and-co:rl:session:ip:0123456789abcdef",
        "vp:paws-and-co:idle:0f0e0d0c-0b0a-4908-8706-050403020100",  # the dashed form
        "vp:paws-and-co:idle:" + "0" * 31,
        "vp::idle:" + "0" * 32,
        "vp:paws-and-co:rl:staff-login:ip-0123456789abcdef",  # not the slug
    ],
)
def test_the_grammar_refuses_every_other_client_or_activity_shape(key: str) -> None:
    assert KEY_GRAMMAR.fullmatch(key) is None and key_business(key) is None


# ── Windows ──────────────────────────────────────────────────────────────────────────────────


def test_the_settings_give_both_client_windows_and_login_no_business_window() -> None:
    policy = LimitPolicy.from_settings(
        make_settings(
            session_limit_business_per_minute=60,
            session_limit_client_per_minute=10,
            staff_login_limit_client_per_minute=5,
            staff_idle_timeout_seconds=1_800,
        )
    )

    assert dict(policy.clients) == {
        RouteSlug.SESSION: Window(10, 60),
        RouteSlug.STAFF_LOGIN: Window(5, 60),
    }
    assert policy.client_only == {RouteSlug.STAFF_LOGIN}
    assert policy.staff_idle_s == 1_800
    with pytest.raises(TypeError):
        policy.clients[RouteSlug.AGENT] = Window(1, 1)  # type: ignore[index]  # read-only


async def test_session_creation_checks_the_business_and_the_client_in_one_script() -> None:
    stub = StubRedis(rate=[1, 0])

    await limiter(stub).admit("paws-and-co", RouteSlug.SESSION, client=CLIENT)

    assert stub.calls == [
        (
            "rate",
            ["vp:paws-and-co:rl:session:all", f"vp:paws-and-co:rl:session:ip-{CLIENT}"],
            [60, 60_000, 10, 60_000],
        )
    ]


async def test_staff_login_checks_the_client_window_only() -> None:
    stub = StubRedis(rate=[1, 0])

    await limiter(stub).admit("paws-and-co", RouteSlug.STAFF_LOGIN, client=CLIENT)

    assert stub.calls == [("rate", [f"vp:paws-and-co:rl:staff_login:ip-{CLIENT}"], [3, 60_000])]


async def test_a_full_client_window_is_a_limit_with_its_retry_after() -> None:
    stub = StubRedis(rate=[0, 41_200])

    with pytest.raises(GuardRefused) as refused:
        await limiter(stub).admit("paws-and-co", RouteSlug.STAFF_LOGIN, client=CLIENT)

    assert (refused.value.kind, refused.value.retry_after_s) == (RefusalKind.LIMIT, 42)


async def test_a_client_where_none_is_counted_or_none_where_one_must_be_is_refused() -> None:
    stub = StubRedis(rate=[1, 0])

    with pytest.raises(ValueError, match="no client window"):
        await limiter(stub).admit("paws-and-co", RouteSlug.AGENT, client=CLIENT)
    with pytest.raises(ValueError, match="counts clients only"):
        await limiter(stub).admit("paws-and-co", RouteSlug.STAFF_LOGIN)
    assert stub.calls == []


def test_a_client_only_route_needs_a_client_window_and_activity_a_length() -> None:
    with pytest.raises(ValueError, match="needs a client window"):
        LimitPolicy(
            Window(1, 1), Window(1, 1), budget_micro_usd=1, client_only=frozenset({RouteSlug.AGENT})
        )
    with pytest.raises(ValueError, match="at least one second"):
        LimitPolicy(Window(1, 1), Window(1, 1), budget_micro_usd=1, staff_idle_s=0)


# ── The activity window ──────────────────────────────────────────────────────────────────────


async def test_login_opens_the_window_with_the_idle_ttl() -> None:
    stub = ActivityRedis(set=True)

    await limiter(stub).open_activity("paws-and-co", SESSION)

    assert stub.calls == [("set", [f"vp:paws-and-co:idle:{SESSION.hex}"], [1, 1_800_000])]


@pytest.mark.parametrize(("reply", "active"), [(True, True), (1, True), (False, False), (0, False)])
async def test_a_request_renews_the_window_and_never_recreates_an_expired_one(
    reply: object, active: bool
) -> None:
    stub = ActivityRedis(pexpire=reply)

    assert await limiter(stub).renew_activity("paws-and-co", SESSION) is active
    # PEXPIRE only: a key that has expired stays gone (no SET, no script that could create it).
    assert stub.calls == [("pexpire", [f"vp:paws-and-co:idle:{SESSION.hex}"], [1_800_000])]


@pytest.mark.parametrize(
    ("left", "open_"), [(1_799_000, True), (1, True), (0, False), (-2, False), (-1, False)]
)
async def test_a_poll_reads_the_window_and_never_renews_or_creates_it(
    left: int, open_: bool
) -> None:
    # shesha 2026-12-16: PTTL only, so a poll never extends the idle clock. A key without an
    # expiry (-1) was never written by `open_activity`: closed, as a missing one (-2).
    stub = ActivityRedis(pttl=left)

    assert await limiter(stub).check_activity("paws-and-co", SESSION) is open_
    assert stub.calls == [("pttl", [f"vp:paws-and-co:idle:{SESSION.hex}"], [])]


@pytest.mark.parametrize(
    ("operation", "reply", "error_type"),
    [
        ("check", RedisConnectionError("down"), "ConnectionError"),
        ("check", HANG, "TimeoutError"),
        ("check", b"5", "UnexpectedReply"),
        ("check", True, "UnexpectedReply"),
        ("renew", RedisConnectionError("down"), "ConnectionError"),
        ("renew", HANG, "TimeoutError"),
        ("renew", b"1", "UnexpectedReply"),
        ("open", RedisConnectionError("down"), "ConnectionError"),
        ("open", HANG, "TimeoutError"),
        ("open", None, "UnexpectedReply"),
    ],
)
async def test_a_redis_failure_fails_closed(operation: str, reply: object, error_type: str) -> None:
    stub = ActivityRedis(set=reply, pexpire=reply, pttl=reply)
    built = limiter(stub)

    with pytest.raises(GuardRefused) as refused:
        if operation == "renew":
            await built.renew_activity("paws-and-co", SESSION)
        elif operation == "check":
            await built.check_activity("paws-and-co", SESSION)
        else:
            await built.open_activity("paws-and-co", SESSION)

    assert (refused.value.kind, refused.value.error_type) == (RefusalKind.UNAVAILABLE, error_type)
    assert "down" not in str(refused.value)  # the class name only, never the error's text


async def test_a_cancel_from_outside_propagates() -> None:
    stub = ActivityRedis(pexpire=HANG)
    task = asyncio.ensure_future(limiter(stub).renew_activity("paws-and-co", SESSION))
    await asyncio.sleep(0.01)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
