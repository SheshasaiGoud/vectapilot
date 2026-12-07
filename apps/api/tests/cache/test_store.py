"""`RedisResponseCache` over a fake Redis (M9 PR 7, O14): keys, allow-set, values, bounds, purge.

Every test states what the store holds and what a `get`, `set` or purge must do. No network: the
same store against real Redis is `test_store_redis.py` (integration only).
"""

import asyncio
import hashlib
import logging
import re
from typing import Final

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from tests.cache.helpers import (
    ALLOW,
    DIGEST,
    SHOP_A,
    SHOP_B,
    VET,
    FakeRedis,
    as_redis,
    entry,
    gateway_key,
    store_on,
)
from vectapilot_api.cache.store import (
    CACHE_KEY_GRAMMAR,
    CACHE_STORE,
    AllowSet,
    CacheConfigError,
    RedisResponseCache,
    cache_key_business,
    purge_pattern,
    server_problem,
    store_key,
    value_business,
)
from vectapilot_api.db import InvalidBusinessId
from vectapilot_api.gateway.cache import cache_key
from vectapilot_api.gateway.providers.base import ProviderRequest
from vectapilot_api.gateway.types import Message
from vectapilot_api.intents.policy import HEALTH_TYPES, BusinessType

pytestmark = pytest.mark.anyio

REDIS_SECRET: Final = "redis-host-canary-6379"  # noqa: S105 (a planted canary, not a secret)
"""Planted in a Redis error's message: it must never reach a log line."""


def stored(business_id: str, digest: str = DIGEST, version: int = 1) -> str:
    target = store_key(gateway_key(business_id, digest), version)
    assert target is not None
    return target[1]


# ── Keys ─────────────────────────────────────────────────────────────────────────────────────


def test_a_stored_key_is_business_first_and_in_the_grammar() -> None:
    key = stored(SHOP_A)
    expected = hashlib.sha256(f"v1:{SHOP_A}:{DIGEST}".encode()).hexdigest()

    assert key == f"vp:{SHOP_A}:llmcache:{expected}"
    assert cache_key_business(key) == SHOP_A
    assert CACHE_KEY_GRAMMAR.fullmatch(key)


def test_the_gateways_own_key_maps_into_the_grammar() -> None:
    request = ProviderRequest(
        model="claude-test-1",
        effort="low",
        max_tokens=100,
        system="system",
        messages=(Message(role="user", content="When do you open?"),),
    )
    key = cache_key(business_id=SHOP_A, catalog_version="1", request=request, schema=None)

    target = store_key(key, 1)

    assert target is not None
    assert target[0] == SHOP_A
    assert cache_key_business(target[1]) == SHOP_A
    assert "When do you open" not in target[1]


def test_the_namespace_version_changes_every_key() -> None:
    assert stored(SHOP_A, version=1) != stored(SHOP_A, version=2)
    assert cache_key_business(stored(SHOP_A, version=2)) == SHOP_A


@pytest.mark.parametrize(
    "key",
    [
        "",
        DIGEST,
        f"{SHOP_A}:{DIGEST[:-1]}",
        f"{SHOP_A}:{DIGEST.upper()}",
        f"Shop-A:{DIGEST}",
        f"ab:{DIGEST}",  # shorter than a business id
        f"{SHOP_A}:{DIGEST}:extra",
        f"vp:{SHOP_A}:{DIGEST}",
        f"{SHOP_A}*:{DIGEST}",
    ],
)
def test_any_other_key_maps_to_nothing(key: str) -> None:
    assert store_key(key, 1) is None


@pytest.mark.parametrize(
    "key",
    [
        "vp:rl:agent:all",
        f"vp:{SHOP_A}:budget:20261201",
        f"vp:{SHOP_A}:llmcache:{DIGEST[:-2]}",
        f"vp::llmcache:{DIGEST}",
        f"xp:{SHOP_A}:llmcache:{DIGEST}",
    ],
)
def test_the_grammar_refuses_every_other_key(key: str) -> None:
    assert cache_key_business(key) is None


def test_the_purge_pattern_is_one_business_and_refuses_a_glob() -> None:
    assert purge_pattern(SHOP_A) == f"vp:{SHOP_A}:llmcache:*"
    for bad in ("*", "shop-*", "shop-a:*", "a"):
        with pytest.raises(InvalidBusinessId):
            purge_pattern(bad)


# ── The allow-set ────────────────────────────────────────────────────────────────────────────


def test_the_allow_set_is_closed_by_default() -> None:
    assert not AllowSet()
    assert not AllowSet().allows(SHOP_A)
    assert ALLOW.allows(SHOP_A) and ALLOW.allows(SHOP_B) and not ALLOW.allows(VET)


@pytest.mark.parametrize("health", sorted(HEALTH_TYPES))
def test_a_health_type_can_never_enter_the_allow_set(health: BusinessType) -> None:
    with pytest.raises(CacheConfigError, match="health business is never cached"):
        AllowSet.of({VET: {health}})
    # Either source naming a health type is enough (W11's stricter rule).
    with pytest.raises(CacheConfigError, match="health business is never cached"):
        AllowSet.of({VET: {BusinessType.RETAIL, health}})


def test_an_unresolved_or_invalid_business_can_never_enter_the_allow_set() -> None:
    with pytest.raises(CacheConfigError, match="unresolved"):
        AllowSet.of({SHOP_A: set()})
    with pytest.raises(CacheConfigError, match="invalid business id"):
        AllowSet.of({"Not A Slug": {BusinessType.RETAIL}})


def test_the_allow_set_cannot_be_changed_after_it_is_built() -> None:
    types = {SHOP_A: {BusinessType.RETAIL}}
    allow = AllowSet.of(types)
    types[VET] = {BusinessType.VETERINARY}

    assert not allow.allows(VET)
    with pytest.raises(TypeError):
        allow.types[VET] = frozenset({BusinessType.RETAIL})  # type: ignore[index]


@pytest.mark.parametrize("business", [VET, "unlisted-shop"])
async def test_a_health_or_unlisted_business_is_a_miss_and_a_no_op_set(business: str) -> None:
    fake = FakeRedis()
    fake.data[stored(business).encode()] = entry(business).encode()  # planted all the same
    store = store_on(fake)

    assert await store.get(gateway_key(business)) is None
    await store.set(gateway_key(business), entry(business))

    assert fake.calls == []  # neither touched Redis
    assert fake.stored_keys() == [stored(business)]


async def test_an_empty_allow_set_never_reaches_redis() -> None:
    fake = FakeRedis()
    store = store_on(fake, AllowSet())

    await store.set(gateway_key(SHOP_A), entry(SHOP_A))

    assert await store.get(gateway_key(SHOP_A)) is None
    assert fake.calls == []


# ── Values ───────────────────────────────────────────────────────────────────────────────────


async def test_a_set_then_get_round_trips_with_the_ttl() -> None:
    fake = FakeRedis()
    store = store_on(fake)

    await store.set(gateway_key(SHOP_A), entry(SHOP_A))

    assert await store.get(gateway_key(SHOP_A)) == entry(SHOP_A)
    assert fake.ttl == {stored(SHOP_A).encode(): 86_400}
    assert fake.stored_keys() == [stored(SHOP_A)]


async def test_a_value_of_another_business_is_a_miss_and_is_overwritten() -> None:
    fake = FakeRedis()
    fake.data[stored(SHOP_A).encode()] = entry(SHOP_B).encode()  # B's value under A's key
    store = store_on(fake)

    assert await store.get(gateway_key(SHOP_A)) is None
    await store.set(gateway_key(SHOP_A), entry(SHOP_A, "fresh"))

    assert await store.get(gateway_key(SHOP_A)) == entry(SHOP_A, "fresh")


async def test_a_set_naming_another_business_than_its_key_is_dropped() -> None:
    fake = FakeRedis()
    fake.data[stored(SHOP_B).encode()] = entry(SHOP_B).encode()
    store = store_on(fake)

    await store.set(gateway_key(SHOP_B), entry(SHOP_A))  # A's answer handed B's key

    assert fake.data[stored(SHOP_B).encode()] == entry(SHOP_B).encode()
    assert ("set", stored(SHOP_B)) not in fake.calls


@pytest.mark.parametrize("raw", [b"not json", b"\xff\xfe", b'{"business_id": "shop-a"}', b"{}"])
async def test_an_invalid_value_is_a_miss(raw: bytes) -> None:
    fake = FakeRedis()
    fake.data[stored(SHOP_A).encode()] = raw

    assert await store_on(fake).get(gateway_key(SHOP_A)) is None


def test_value_business_reads_only_a_valid_entry() -> None:
    assert value_business(entry(SHOP_A)) == SHOP_A
    assert value_business("{}") is None


async def test_a_str_reply_is_read_as_well() -> None:
    class StrRedis(FakeRedis):
        async def get(self, name: str) -> str | None:  # type: ignore[override]
            raw = await super().get(name)
            return None if raw is None else raw.decode()

    fake = StrRedis()
    store = store_on(fake)
    await store.set(gateway_key(SHOP_A), entry(SHOP_A))

    assert await store.get(gateway_key(SHOP_A)) == entry(SHOP_A)


async def test_a_reply_of_another_type_is_a_miss() -> None:
    class IntRedis(FakeRedis):
        async def get(self, name: str) -> int:  # type: ignore[override]
            await super().get(name)
            return 7

    assert await store_on(IntRedis()).get(gateway_key(SHOP_A)) is None


# ── Fails open, bounded, logged without the key or the message ───────────────────────────────


async def test_an_error_is_a_miss_and_a_dropped_write_logged_by_class_name_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="vectapilot_api.cache")
    fake = FakeRedis(fail=RedisConnectionError(f"Error connecting to {REDIS_SECRET}"))
    store = store_on(fake)

    assert await store.get(gateway_key(SHOP_A)) is None
    await store.set(gateway_key(SHOP_A), entry(SHOP_A))

    warnings = [r for r in caplog.records if r.getMessage() == CACHE_STORE]
    assert [(r.op, r.business_id, r.error) for r in warnings] == [  # type: ignore[attr-defined]
        ("get", SHOP_A, "ConnectionError"),
        ("set", SHOP_A, "ConnectionError"),
    ]
    text = "\n".join(str(vars(r)) for r in caplog.records)
    assert REDIS_SECRET not in text
    assert stored(SHOP_A) not in text and DIGEST not in text
    assert re.search(r"[0-9a-f]{64}", text) is None  # no key hash at all


async def test_a_hanging_redis_is_cut_off_at_the_bound(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="vectapilot_api.cache")
    store = store_on(FakeRedis(hang=True), timeout_s=0.01)

    async with asyncio.timeout(2):  # the test's own backstop: the store's bound must come first
        assert await store.get(gateway_key(SHOP_A)) is None
        await store.set(gateway_key(SHOP_A), entry(SHOP_A))

    errors = [r.error for r in caplog.records if r.getMessage() == CACHE_STORE]  # type: ignore[attr-defined]
    assert errors == ["TimeoutError", "TimeoutError"]


async def test_a_callers_cancel_always_propagates() -> None:
    store = store_on(FakeRedis(hang=True), timeout_s=60)
    task = asyncio.create_task(store.get(gateway_key(SHOP_A)))
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


def test_the_store_refuses_bounds_that_are_not_positive() -> None:
    for ttl, timeout, version in ((0, 0.1, 1), (1, 0, 1), (1, 0.1, 0)):
        with pytest.raises(ValueError, match="positive"):
            RedisResponseCache(
                as_redis(FakeRedis()),
                allow=ALLOW,
                ttl_s=ttl,
                timeout_s=timeout,
                namespace_version=version,
            )


# ── The purge ────────────────────────────────────────────────────────────────────────────────


async def test_a_businesss_purge_leaves_every_other_business_and_other_keys() -> None:
    fake = FakeRedis()
    store = store_on(fake)
    for index in range(3):
        await store.set(gateway_key(SHOP_A, f"{index:02x}" * 32), entry(SHOP_A))
    await store.set(gateway_key(SHOP_B), entry(SHOP_B))
    fake.data[b"vp:shop-a:budget:20261201"] = b"5"  # never the cache's, never purged
    fake.data[b"vp:shop-a:llmcache:not-a-hash"] = b"x"  # the glob matches; the grammar refuses

    assert await store.purge(SHOP_A, dry_run=True) == 3
    assert len(fake.stored_keys()) == 6  # the dry run counted only

    assert await store.purge(SHOP_A, dry_run=False) == 3
    assert fake.stored_keys() == sorted(
        [stored(SHOP_B), "vp:shop-a:budget:20261201", "vp:shop-a:llmcache:not-a-hash"]
    )


async def test_the_purge_works_for_a_business_outside_the_allow_set_and_in_batches() -> None:
    fake = FakeRedis()
    for index in range(1_201):
        fake.data[stored(VET, f"{index:064x}").encode()] = b"x"
    store = store_on(fake)

    assert await store.purge(VET, dry_run=False) == 1_201
    assert fake.stored_keys() == []
    assert [call for call in fake.calls if call[0] == "unlink"] == [
        ("unlink", "500"),
        ("unlink", "500"),
        ("unlink", "201"),
    ]


async def test_the_purge_refuses_an_invalid_business_before_redis() -> None:
    fake = FakeRedis()
    with pytest.raises(InvalidBusinessId):
        await store_on(fake).purge("*", dry_run=True)
    assert fake.calls == []


async def test_aclose_closes_the_client() -> None:
    fake = FakeRedis()
    await store_on(fake).aclose()
    assert fake.closed


# ── The server's policy (D11 (a)) ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("config", "problem"),
    [
        ({"maxmemory": "67108864", "maxmemory-policy": "allkeys-lru"}, None),
        ({"maxmemory": "67108864", "maxmemory-policy": "volatile-lru"}, None),
        ({"maxmemory": "0", "maxmemory-policy": "allkeys-lru"}, "maxmemory 0"),
        ({"maxmemory": "67108864", "maxmemory-policy": "noeviction"}, "noeviction"),
        ({"maxmemory": "67108864", "maxmemory-policy": "NoEviction"}, "noeviction"),
        ({"maxmemory-policy": "allkeys-lru"}, "did not report"),
        ({}, "did not report"),
    ],
)
async def test_the_server_check_refuses_an_unbounded_or_non_evicting_server(
    config: dict[str, str], problem: str | None
) -> None:
    found = await server_problem(as_redis(FakeRedis(config=config)), 0.1)

    assert found is None if problem is None else problem in (found or "")


async def test_the_server_check_reads_a_reply_that_is_not_a_mapping_as_unreported() -> None:
    class ListRedis(FakeRedis):
        async def config_get(self, pattern: str) -> list[str]:  # type: ignore[override]
            return [pattern]

    assert await server_problem(as_redis(ListRedis()), 0.1) == (
        "the cache server did not report maxmemory and maxmemory-policy"
    )


async def test_the_server_check_is_bounded_and_raises_for_the_caller() -> None:
    with pytest.raises(TimeoutError):
        await server_problem(as_redis(FakeRedis(hang=True)), 0.01)
