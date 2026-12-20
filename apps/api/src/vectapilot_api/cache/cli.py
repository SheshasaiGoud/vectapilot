"""`uv run python -m vectapilot_api.cache purge --business <id> [--dry-run]` (M9 PR 7, O14).

The owner's per-business purge of the response cache: `SCAN MATCH vp:{business_id}:llmcache:*`
and `UNLINK` in batches (`RedisResponseCache.purge`) on the cache's own Redis
(`VECTAPILOT_CACHE_REDIS_URL`). `--dry-run` only counts. It prints the business and a count,
never a key (a key is a hash of customer text, zara Z10), and works whether or not the business is
still allowed (a business switched off is purged too). P4's cadence: by hand, weekly while local.

**Refused** (exit 1, before any connection): no cache URL; in local, test and ci (the default
when `VECTAPILOT_ENVIRONMENT` is unset) a cache URL that is not `redis://` to a host of this
machine or the compose stack (M10 ledger N14, `transport.redis_local_problem`); elsewhere a cache
URL that is not D15 (a')'s `rediss://` with a password (M10 PR 6, N5), or a process environment
that holds `SSL_CERT_FILE`, `SSL_CERT_DIR`, `SSLKEYLOGFILE` or `OPENSSL_CONF`, which change
redis-py's TLS context (M10 ledger N8, `transport.redis_tls_env_problem`); a cache URL naming the
limiter's server (`VECTAPILOT_REDIS_URL`, when set: the same rule as `create_app`'s URL check);
an invalid business id. Without `VECTAPILOT_REDIS_URL` that check cannot run: one stderr line
says it was skipped (zara, PR 7 review 5), and the purge goes on, since it only ever removes keys
in the cache's own grammar, which the limiter never holds. A Redis error prints its class name
only, never its message (it names host and port). The whole purge is bounded by
`PURGE_TIMEOUT_S`. Exit codes: 0 done · 1 refused or failed · 2 invalid arguments.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Final, TextIO

from pydantic import Field, RedisDsn, Secret, ValidationError

from vectapilot_api.cache.config import connect_cache, redis_server
from vectapilot_api.cache.store import AllowSet, RedisResponseCache
from vectapilot_api.config import PLAIN_TRANSPORT_ENVIRONMENTS, Environment, VectaPilotSettings
from vectapilot_api.db import InvalidBusinessId, parse_business_id
from vectapilot_api.transport import (
    redis_local_problem,
    redis_tls_env_problem,
    redis_tls_problem,
)

if TYPE_CHECKING:
    from redis.asyncio import Redis

PURGE_TIMEOUT_S: Final = 30.0
"""A bound on one whole purge [proposal, not a measurement]: 64 MB of entries is a few thousand
keys, SCAN and UNLINK in batches of 500."""
SOCKET_TIMEOUT_S: Final = 2.0
LIMITER_CHECK_SKIPPED: Final = (
    "cache purge: VECTAPILOT_REDIS_URL is not set, so the check that the cache URL is not the"
    " limiter's Redis server was skipped"
)


class CacheCliSettings(VectaPilotSettings):
    """What the purge reads: the cache's URL and, to refuse it, the limiter's."""

    environment: Environment = "local"
    """M10 PR 6 (zara's N5): outside `PLAIN_TRANSPORT_ENVIRONMENTS` the cache URL must be D15
    (a')'s transport (`transport.redis_tls_problem`), and the process's environment must not
    change redis-py's TLS (`transport.redis_tls_env_problem`, N8), as `create_app` requires.
    Inside them, this default included, it must be a local one (`transport.redis_local_problem`,
    N14), so an unset `VECTAPILOT_ENVIRONMENT` never reaches a deployed Valkey unchecked."""
    cache_redis_url: Secret[RedisDsn] | None = None
    redis_url: Secret[RedisDsn] | None = None
    cache_namespace_version: int = Field(default=1, ge=1, le=10_000)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m vectapilot_api.cache")
    commands = parser.add_subparsers(dest="command", required=True)
    purge = commands.add_parser("purge", help="remove one business's cache entries")
    purge.add_argument("--business", required=True)
    purge.add_argument("--dry-run", action="store_true", help="count only, remove nothing")
    return parser


async def run_purge(client: "Redis", business_id: str, *, dry_run: bool, namespace: int) -> int:
    store = RedisResponseCache(
        client, allow=AllowSet(), ttl_s=1, timeout_s=SOCKET_TIMEOUT_S, namespace_version=namespace
    )
    try:
        async with asyncio.timeout(PURGE_TIMEOUT_S):
            return await store.purge(business_id, dry_run=dry_run)
    finally:
        await store.aclose()


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Callable[[], CacheCliSettings] = CacheCliSettings,
    connect: Callable[[str, float], "Redis"] = connect_cache,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    arguments = build_parser().parse_args(argv)

    def refuse(message: str) -> int:
        print(f"cache purge refused: {message}", file=stderr)
        return 1

    try:
        cli_settings = settings()
    except ValidationError:
        return refuse("VECTAPILOT_CACHE_REDIS_URL or VECTAPILOT_REDIS_URL is not a valid URL")
    try:
        business_id = parse_business_id(arguments.business)
    except InvalidBusinessId:
        return refuse("--business is not a valid business id")
    if cli_settings.cache_redis_url is None:
        return refuse("set VECTAPILOT_CACHE_REDIS_URL (the cache's own Redis)")
    url = str(cli_settings.cache_redis_url.get_secret_value())
    if cli_settings.environment in PLAIN_TRANSPORT_ENVIRONMENTS:
        problem = redis_local_problem(url, "cache_redis_url")  # N14
    else:
        problem = redis_tls_problem(url, "cache_redis_url") or redis_tls_env_problem(os.environ)
    if problem is not None:
        return refuse(problem)  # D15 (a'), N8, N14: fixed text, never the URL or a value (N5)
    if cli_settings.redis_url is None:
        print(LIMITER_CHECK_SKIPPED, file=stderr)
    elif redis_server(url) == redis_server(str(cli_settings.redis_url.get_secret_value())):
        return refuse("VECTAPILOT_CACHE_REDIS_URL names the limiter's Redis server")
    dry_run: bool = arguments.dry_run
    try:
        count = asyncio.run(
            run_purge(
                connect(url, SOCKET_TIMEOUT_S),
                business_id,
                dry_run=dry_run,
                namespace=cli_settings.cache_namespace_version,
            )
        )
    except Exception as error:
        print(f"cache purge failed: {type(error).__name__}", file=stderr)
        return 1
    verb = "would remove" if dry_run else "removed"
    print(f"cache purge {business_id}: {verb} {count} entries", file=stdout)
    return 0
