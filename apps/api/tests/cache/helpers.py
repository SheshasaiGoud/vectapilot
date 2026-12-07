"""Test doubles for the response cache (M9 PR 7): a fake Redis and folder builders.

`FakeRedis` is NOT redis-py: it implements only what `RedisResponseCache` and the startup checks
call (`get`, `set` with `ex`, `scan_iter` with a glob `match`, `unlink`, `config_get`, `info`,
`aclose`), records every call, and can fail or hang on purpose. Each fake is its own server: its
`run_id` is random unless a test names one (None: an `INFO` reply without it). Real Redis
semantics are tested by `test_store_redis.py` (integration only, on its own logical database).
"""

import asyncio
import fnmatch
import json
import secrets
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any, Final, cast

from redis.asyncio import Redis

from vectapilot_api.cache.store import AllowSet, RedisResponseCache
from vectapilot_api.gateway.cache import CachedResponse
from vectapilot_api.gateway.types import TextBlock
from vectapilot_api.intents.policy import BusinessType

SHOP_A: Final = "shop-a"
SHOP_B: Final = "shop-b"
VET: Final = "vet-c"
"""A health business (veterinary): never in an allow-set."""
DIGEST: Final = "ab" * 32
ALLOW: Final = AllowSet.of({SHOP_A: {BusinessType.ECOMMERCE}, SHOP_B: {BusinessType.RETAIL}})
GOOD_CONFIG: Final[dict[str, str]] = {"maxmemory": "67108864", "maxmemory-policy": "allkeys-lru"}


def entry(business_id: str, text: str = "We open at 10.") -> str:
    """A valid `CachedResponse` value for `business_id`."""
    return CachedResponse(
        business_id=business_id,
        model_answered="claude-test-1",
        stop_reason="end_turn",
        content=(TextBlock(text=text),),
    ).model_dump_json()


def gateway_key(business_id: str, digest: str = DIGEST) -> str:
    return f"{business_id}:{digest}"


class FakeRedis:
    """Module docstring. Keys and values are stored as bytes, as redis-py returns them."""

    def __init__(
        self,
        *,
        config: Mapping[str, str] | None = None,
        fail: Exception | None = None,
        hang: bool = False,
        run_id: str | None = "",
    ) -> None:
        self.data: dict[bytes, bytes] = {}
        self.ttl: dict[bytes, int | None] = {}
        self.calls: list[tuple[str, ...]] = []
        self.config = dict(GOOD_CONFIG if config is None else config)
        self.fail = fail
        self.hang = hang
        self.closed = False
        self.run_id = secrets.token_hex(20) if run_id == "" else run_id

    async def _io(self, *call: str) -> None:
        self.calls.append(call)
        if self.hang:
            await asyncio.sleep(3600)
        if self.fail is not None:
            raise self.fail

    async def get(self, name: str) -> bytes | None:
        await self._io("get", name)
        return self.data.get(name.encode())

    async def set(self, name: str, value: str, ex: int | None = None) -> bool:
        await self._io("set", name)
        self.data[name.encode()] = value.encode()
        self.ttl[name.encode()] = ex
        return True

    async def scan_iter(self, match: str, count: int) -> AsyncIterator[bytes]:
        await self._io("scan", match)
        for key in list(self.data):
            if fnmatch.fnmatchcase(key.decode(), match):
                yield key

    async def unlink(self, *names: bytes | str) -> int:
        await self._io("unlink", str(len(names)))
        removed = 0
        for name in names:
            key = name if isinstance(name, bytes) else name.encode()
            removed += self.data.pop(key, None) is not None
            self.ttl.pop(key, None)
        return removed

    async def config_get(self, pattern: str) -> dict[bytes, bytes]:
        await self._io("config_get", pattern)
        return {k.encode(): v.encode() for k, v in self.config.items() if k == pattern}

    async def info(self, section: str) -> dict[str, object]:
        await self._io("info", section)
        reply: dict[str, object] = {"redis_version": "8.0.0"}
        if self.run_id is not None:
            reply["run_id"] = self.run_id
        return reply

    async def aclose(self) -> None:
        self.closed = True

    def stored_keys(self) -> list[str]:
        return sorted(key.decode() for key in self.data)


def as_redis(fake: FakeRedis) -> Redis:
    return cast(Redis, fake)


def store_on(
    fake: FakeRedis,
    allow: AllowSet = ALLOW,
    *,
    namespace_version: int = 1,
    timeout_s: float = 0.1,
) -> RedisResponseCache:
    return RedisResponseCache(
        as_redis(fake),
        allow=allow,
        ttl_s=86_400,
        timeout_s=timeout_s,
        namespace_version=namespace_version,
    )


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), "utf-8")


def cache_folder(tmp_path: Path, files: Mapping[str, Any]) -> Path:
    """`<tmp>/cache/businesses/<id>.json` for each entry (a dict is written as JSON)."""
    folder = tmp_path / "cache"
    (folder / "businesses").mkdir(parents=True, exist_ok=True)
    for business_id, data in files.items():
        write_json(folder / "businesses" / f"{business_id}.json", data)
    return folder


def corpus_folder(tmp_path: Path, types: Mapping[str, str]) -> Path:
    """A corpus folder whose manifests name each business's type (one approved FAQ source)."""
    corpus = tmp_path / "corpus"
    for business_id, business_type in types.items():
        write_json(
            corpus / business_id / "manifest.json",
            {
                "business_id": business_id,
                "name": f"Test {business_id}",
                "business_type": business_type,
                "synthetic": True,
                "created": "2026-12-01",
                "authored_by": "tests (M9 PR 7)",
                "languages": ["en"],
                "default_language": "en",
                "sources": [
                    {
                        "file": "faq.md",
                        "format": "markdown",
                        "source_id": "faq",
                        "version": "1",
                        "title": "FAQ",
                        "content_kind": "faq",
                        "language": "en",
                        "status": "approved",
                        "audience": "public",
                    }
                ],
            },
        )
    return corpus
