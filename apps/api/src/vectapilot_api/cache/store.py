"""`RedisResponseCache`: the gateway's `ResponseCache` over the cache's own Redis (M9 PR 7, O14).

**Keys.** The gateway's key is `<business_id>:<sha256 hex>` over everything that shapes the answer
(`gateway/cache.py`: business, catalog version, model, effort, `max_tokens`, system prompt,
messages, schema). The store maps it to `vp:{business_id}:llmcache:{sha256}`, where this sha256
is over the namespace version and the gateway's key: raising `cache_namespace_version` makes every
earlier entry unreachable at once. Exact match only. The key is a hash of customer text, the one
allowed hash of text (zara Z10): it lives only in the cache's Redis and never appears in a log
line, a warning or the purge's output (which prints counts).

**The allow-set** (`AllowSet`) is read from the key's own business segment and is closed by
default: a business outside it (health, unknown and unresolved types can never be in it) is a
miss on `get` and a no-op `set`, before any Redis call.

**Values are untrusted** (rule 5). A value is returned only if it parses as `CachedResponse` and
names the key's business; anything else is a miss, which the gateway then overwrites with a fresh
answer. A `set` whose value names another business than its key is dropped, so a key that reached
the wrong request can never overwrite another business's entry.

**Fails open, bounded** (P3). Each `get` and `set` is limited by `asyncio.timeout`; any error
(timeout, connection, protocol) is a miss or a dropped write, logged once as the fixed-code
`cache_store` warning with the operation, the business and the error's class name only: never
the key, the value or the error's message (a redis-py message names host and port). A
`CancelledError` from outside always propagates (it is not an `Exception`).
"""

import asyncio
import hashlib
import logging
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from vectapilot_api.db import InvalidBusinessId, parse_business_id
from vectapilot_api.gateway.cache import CachedResponse
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.intents.policy import HEALTH_TYPES, BusinessType

if TYPE_CHECKING:
    from redis.asyncio import Redis

logger = logging.getLogger("vectapilot_api.cache")

CACHE_STORE: Final = "cache_store"
"""The one warning this package logs (a fixed code; its extras are `op`, `business_id` and
`error`, the exception's class name)."""
KEY_PREFIX: Final = "vp"
CACHE_SEGMENT: Final = "llmcache"
DIGEST_HEX: Final = 64
PURGE_BATCH: Final = 500
"""SCAN's count hint and the most keys one UNLINK removes."""

_BUSINESS_ID: Final = r"[a-z0-9]+(?:-[a-z0-9]+)*"
CACHE_KEY_GRAMMAR: Final = re.compile(
    rf"^{KEY_PREFIX}:(?P<business>{_BUSINESS_ID}):{CACHE_SEGMENT}:[0-9a-f]{{{DIGEST_HEX}}}$"
)
"""Every key this store writes: `vp:{business_id}:llmcache:{sha256}`, business first (G12)."""
GATEWAY_KEY: Final = re.compile(rf"^(?P<business>{_BUSINESS_ID}):[0-9a-f]{{{DIGEST_HEX}}}$")
"""The gateway's key (`gateway.cache.cache_key`): `<business_id>:<sha256 hex>`."""


class CacheOp(StrEnum):
    """What the `cache_store` warning was doing (a closed code)."""

    GET = "get"
    SET = "set"
    VERIFY = "verify"


class CacheConfigError(ValueError):
    """The cache's configuration cannot be used: startup stops. Fixed text; names a business, a
    file or a setting, never a URL or a value."""


class ServerUnidentified(Exception):
    """A server's `run_id` could not be read (no `run_id` in `INFO server`, a proxy): the caller
    builds no store, as for any other unreadable server (`same_server`)."""


@dataclass(frozen=True)
class AllowSet:
    """The businesses whose answers may be cached, each with every type its configuration names
    (O14). Closed by default (empty). A health type, or a business without any resolved type, is
    refused here, so no later change can put one in."""

    types: Mapping[BusinessId, frozenset[BusinessType]] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def __post_init__(self) -> None:
        for business_id, types in self.types.items():
            try:
                parse_business_id(business_id)
            except InvalidBusinessId:
                raise CacheConfigError("the cache allow-set holds an invalid business id") from None
            if not types:
                raise CacheConfigError(f"{business_id}: its business type is unresolved")
            if types & HEALTH_TYPES:
                raise CacheConfigError(f"{business_id}: a health business is never cached")
        object.__setattr__(self, "types", MappingProxyType(dict(self.types)))

    @classmethod
    def of(cls, types: Mapping[BusinessId, Collection[BusinessType]]) -> "AllowSet":
        return cls({business: frozenset(found) for business, found in types.items()})

    def allows(self, business_id: str) -> bool:
        return business_id in self.types

    def __bool__(self) -> bool:
        return bool(self.types)


def store_key(gateway_key: str, namespace_version: int) -> tuple[BusinessId, str] | None:
    """The business and the stored key for a gateway key, or None for any other text."""
    found = GATEWAY_KEY.fullmatch(gateway_key)
    if found is None:
        return None
    try:
        business = parse_business_id(found["business"])
    except InvalidBusinessId:
        return None
    digest = hashlib.sha256(f"v{namespace_version}:{gateway_key}".encode("ascii")).hexdigest()
    return business, f"{KEY_PREFIX}:{business}:{CACHE_SEGMENT}:{digest}"


def cache_key_business(key: str) -> str | None:
    """The business segment of a key in `CACHE_KEY_GRAMMAR`, or None for any other key."""
    found = CACHE_KEY_GRAMMAR.fullmatch(key)
    return None if found is None else found["business"]


def purge_pattern(business_id: str) -> str:
    """`vp:{business_id}:llmcache:*` for a valid business id (a slug: no glob character)."""
    return f"{KEY_PREFIX}:{parse_business_id(business_id)}:{CACHE_SEGMENT}:*"


def value_business(value: str) -> str | None:
    """The business a stored value names, or None if it is not a valid `CachedResponse`."""
    try:
        return CachedResponse.model_validate_json(value).business_id
    except ValidationError:
        return None


def warn(op: CacheOp, business_id: str | None, error: BaseException) -> None:
    """The `cache_store` warning: the operation, the business and the error's class name only."""
    logger.warning(
        CACHE_STORE,
        extra={"op": op.value, "business_id": business_id, "error": type(error).__name__},
    )


def _text(raw: object) -> str | None:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, bytes):
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return None


class RedisResponseCache:
    """The gateway's `ResponseCache` on the cache's own Redis (module docstring)."""

    def __init__(
        self,
        redis: "Redis",
        *,
        allow: AllowSet,
        ttl_s: int,
        timeout_s: float,
        namespace_version: int,
    ) -> None:
        if ttl_s <= 0 or timeout_s <= 0 or namespace_version < 1:
            raise ValueError("the cache needs a positive TTL, timeout and namespace version")
        self._redis = redis
        self._allow = allow
        self._ttl_s = ttl_s
        self._timeout_s = timeout_s
        self._namespace_version = namespace_version

    @property
    def allow(self) -> AllowSet:
        return self._allow

    def _target(self, key: str) -> tuple[BusinessId, str] | None:
        target = store_key(key, self._namespace_version)
        if target is None or not self._allow.allows(target[0]):
            return None
        return target

    async def get(self, key: str) -> str | None:
        """The value stored for `key`, or None: a miss (outside the allow-set, absent, invalid,
        another business's, or any error)."""
        target = self._target(key)
        if target is None:
            return None
        business, stored = target
        try:
            async with asyncio.timeout(self._timeout_s):
                raw = await self._redis.get(stored)
        except Exception as error:  # fails open: a miss
            warn(CacheOp.GET, business, error)
            return None
        text = _text(raw)
        if text is None or value_business(text) != business:
            return None
        return text

    async def set(self, key: str, value: str) -> None:
        """Store `value` under `key` for the TTL; a no-op outside the allow-set or for a value
        of another business, and dropped on any error."""
        target = self._target(key)
        if target is None:
            return
        business, stored = target
        if value_business(value) != business:
            return
        try:
            async with asyncio.timeout(self._timeout_s):
                await self._redis.set(stored, value, ex=self._ttl_s)
        except Exception as error:  # fails open: the write is dropped
            warn(CacheOp.SET, business, error)

    async def purge(self, business_id: str, *, dry_run: bool) -> int:
        """Remove every entry of one business (allowed or not: a business switched off is purged
        too) and return how many matched; `dry_run` only counts. Errors propagate to the caller
        (the owner's CLI), which prints their class name."""
        business = parse_business_id(business_id)
        count = 0
        batch: list[bytes | str] = []
        async for key in self._redis.scan_iter(match=purge_pattern(business), count=PURGE_BATCH):
            if cache_key_business(_text(key) or "") != business:
                continue  # the pattern's glob is wider than the grammar: never a foreign key
            count += 1
            if not dry_run:
                batch.append(key)
                if len(batch) >= PURGE_BATCH:
                    await self._redis.unlink(*batch)
                    batch.clear()
        if batch:
            await self._redis.unlink(*batch)
        return count

    async def aclose(self) -> None:
        await self._redis.aclose()


REFUSED_POLICIES: Final = frozenset({"noeviction"})
RUN_ID: Final = "run_id"


async def server_problem(redis: "Redis", timeout_s: float) -> str | None:
    """Why the cache's server may not hold the cache (D11 (a)), or None: `maxmemory 0`
    (unbounded) or a `noeviction` policy (a full cache would refuse writes instead of evicting).
    Errors (unreachable, CONFIG disabled, a timeout) propagate to the caller."""
    async with asyncio.timeout(timeout_s):
        memory = await redis.config_get("maxmemory")
        policy = await redis.config_get("maxmemory-policy")
    maxmemory = _config_value(memory, "maxmemory")
    eviction = _config_value(policy, "maxmemory-policy")
    if maxmemory is None or eviction is None:
        return "the cache server did not report maxmemory and maxmemory-policy"
    if maxmemory.strip() in {"", "0"}:
        return "the cache server has no memory limit (maxmemory 0)"
    if eviction.strip().lower() in REFUSED_POLICIES:
        return "the cache server does not evict (maxmemory-policy noeviction)"
    return None


async def same_server(cache: "Redis", limiter: "Redis", timeout_s: float) -> bool:
    """Whether the cache's client and the limiter's reach one Redis server, whatever the URLs
    say (zara, PR 7 review 1 (b) [proposal]): `INFO server`'s `run_id` is random per server
    process, so another name, an address alias or a proxy to the limiter all compare equal.
    Bounded by `timeout_s`; errors (unreachable, a timeout, INFO refused) propagate, and a
    reply without a `run_id` raises `ServerUnidentified`, so the caller builds no store."""
    async with asyncio.timeout(timeout_s):
        cache_id = _run_id(await cache.info("server"))
        limiter_id = _run_id(await limiter.info("server"))
    if cache_id is None or limiter_id is None:
        raise ServerUnidentified("a Redis server did not report its run_id")
    return cache_id == limiter_id


def _run_id(reply: object) -> str | None:
    """`run_id` from a parsed `INFO` reply. redis-py turns an all-digit value into an int (40
    hex digits can be all decimal), so an int is read back as its text."""
    if not isinstance(reply, Mapping):
        return None
    value = reply.get(RUN_ID)
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    text = _text(value)
    return text or None


def _config_value(reply: object, name: str) -> str | None:
    if not isinstance(reply, Mapping):
        return None
    for key, value in reply.items():
        if _text(key) == name:
            return _text(value)
    return None
