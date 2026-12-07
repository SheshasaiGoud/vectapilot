"""`RedisResponseCache` against real Redis (M9 PR 7; sofia 8). Integration only.

CI's `api` job has one Redis (the limiter's); these tests use its logical database
`CACHE_TEST_DB` (14), never the app's 0 nor the limiter canaries' 15: `cache_redis` checks the
client's database before it flushes, and flushes before and after each test. Keys are prefixed by
business anyway. Locally they need `make up` and `RUN_INTEGRATION=1`.

They show what a fake cannot: redis-py's real replies (bytes), the TTL as Redis stores it, SCAN's
glob and UNLINK, that every `vp:` key the store writes is in its grammar with a business segment
(the M7 key-scan canary's rule), and that the server check refuses a server without a memory
limit, which CI's Redis is (`maxmemory 0` by default): the startup refusal on a real server.
It also shows that redis-py 8.1.0's `INFO server` reply carries the `run_id` the identity check
reads, the same for two clients on one server whatever their logical database (zara, PR 7
review 1 (b)).
"""

from collections.abc import AsyncIterator
from typing import Final

import pytest
from redis.asyncio import Redis

from tests.cache.helpers import ALLOW, SHOP_A, SHOP_B, entry, gateway_key
from tests.conftest import integration
from tests.redis_isolation import unique_business
from vectapilot_api.cache.store import (
    AllowSet,
    RedisResponseCache,
    cache_key_business,
    same_server,
    server_problem,
)
from vectapilot_api.config import Settings
from vectapilot_api.intents.policy import BusinessType
from vectapilot_api.redteam.limiter import isolated_redis_url

pytestmark = [pytest.mark.anyio, integration]

CACHE_TEST_DB: Final = 14


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    url = str(Settings().redis_url.get_secret_value())  # as tests/redis_isolation.py reads it
    client = Redis.from_url(isolated_redis_url(url, CACHE_TEST_DB))
    try:
        assert client.connection_pool.connection_kwargs.get("db") == CACHE_TEST_DB
        await client.flushdb()
        yield client
        await client.flushdb()
    finally:
        await client.aclose()


def store(redis: Redis, allow: AllowSet = ALLOW) -> RedisResponseCache:
    return RedisResponseCache(redis, allow=allow, ttl_s=3_600, timeout_s=2.0, namespace_version=1)


async def test_a_round_trip_keeps_the_value_and_sets_the_ttl(redis: Redis) -> None:
    cache = store(redis)
    await cache.set(gateway_key(SHOP_A), entry(SHOP_A))

    assert await cache.get(gateway_key(SHOP_A)) == entry(SHOP_A)
    [key] = [k async for k in redis.scan_iter(match="vp:*")]
    assert 0 < await redis.ttl(key) <= 3_600


async def test_every_vp_key_the_store_writes_has_a_business_segment(redis: Redis) -> None:
    a, b = unique_business("a"), unique_business("b")
    allow = AllowSet.of({a: {BusinessType.RETAIL}, b: {BusinessType.ECOMMERCE}})
    cache = store(redis, allow)
    for business in (a, b):
        for digest in ("ab" * 32, "cd" * 32):
            await cache.set(gateway_key(business, digest), entry(business))

    keys = [key.decode() async for key in redis.scan_iter(match="vp:*", count=500)]
    assert len(keys) == 4
    assert sorted(cache_key_business(key) or "" for key in keys) == sorted([a, a, b, b])


async def test_as_purge_leaves_bs_keys(redis: Redis) -> None:
    cache = store(redis)
    await cache.set(gateway_key(SHOP_A), entry(SHOP_A))
    await cache.set(gateway_key(SHOP_B), entry(SHOP_B))

    assert await cache.purge(SHOP_A, dry_run=True) == 1
    assert await cache.purge(SHOP_A, dry_run=False) == 1
    assert await cache.get(gateway_key(SHOP_A)) is None
    assert await cache.get(gateway_key(SHOP_B)) == entry(SHOP_B)


async def test_another_businesss_value_is_a_miss_on_real_redis(redis: Redis) -> None:
    cache = store(redis)
    await cache.set(gateway_key(SHOP_B), entry(SHOP_B))
    [key] = [k async for k in redis.scan_iter(match=f"vp:{SHOP_B}:*")]
    await redis.set(key, entry(SHOP_A))  # A's value planted under B's key

    assert await cache.get(gateway_key(SHOP_B)) is None


async def config(redis: Redis, name: str) -> str | None:
    """One CONFIG GET value as text (redis-py's stubs say str; without decoding it is bytes)."""
    reply: object = await redis.config_get(name)
    assert isinstance(reply, dict)
    for key, value in reply.items():
        key_text = key.decode() if isinstance(key, bytes) else key
        if key_text == name:
            return value.decode() if isinstance(value, bytes) else str(value)
    return None


async def test_the_server_check_reads_a_real_servers_policy(redis: Redis) -> None:
    # The limiter's Redis has no memory limit: as the cache's server it is refused.
    problem = await server_problem(redis, 2.0)

    if await config(redis, "maxmemory") == "0":
        assert problem == "the cache server has no memory limit (maxmemory 0)"
    else:  # a server configured with a limit: only noeviction may be refused
        assert (problem is None) is (await config(redis, "maxmemory-policy") != "noeviction")


async def test_two_clients_on_one_server_are_the_same_server_whatever_the_database(
    redis: Redis,
) -> None:
    url = str(Settings().redis_url.get_secret_value())
    other = Redis.from_url(url)  # the app's own database (0); nothing is written
    try:
        assert other.connection_pool.connection_kwargs.get("db", 0) != CACHE_TEST_DB
        assert await same_server(redis, other, 2.0) is True
    finally:
        await other.aclose()
