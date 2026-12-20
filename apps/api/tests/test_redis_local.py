"""Ledger N14 (zara's L1 on N8's follow-up, built 2026-12-18): in local, test and ci every Redis
URL is `redis://` to a host of this machine or the compose stack, as N3 requires of the database.

Without it a shell whose `VECTAPILOT_ENVIRONMENT` is unset says `local` (Settings' and
`CacheCliSettings`' default), so a deployed Valkey URL with `SSLKEYLOGFILE` set skipped both D15
(a')'s URL rule and N8's TLS variables. The rule (`transport.redis_local_problem`) binds the API
(`Settings._transport_errors`, from `create_app`, before any Redis client) and `cache purge`.

The host is read as redis-py 8.1.0 reads it (`transport.redis_host`, shared with
`cache.config.redis_server`), then compared exactly: pinned here against redis-py's own client,
against the repo's own local URLs, which must all pass and between them use exactly the
allowlisted hosts, and through Settings, where pydantic writes the URL first. Every refusal is
fixed text, never the URL, its host or its password. Expected texts and sets are written out.
"""

import io
import os
import re
import socket
from pathlib import Path
from typing import Any, Final

import pytest
from pydantic import BaseModel, RedisDsn, Secret, TypeAdapter, ValidationError
from redis.asyncio import Redis

from tests.cache.helpers import SHOP_A, FakeRedis, as_redis
from tests.conftest import make_settings
from vectapilot_api import db, db_provision, main
from vectapilot_api.cache import config as cache_config
from vectapilot_api.cache.cli import CacheCliSettings
from vectapilot_api.cache.cli import main as cache_main
from vectapilot_api.cache.config import redis_server
from vectapilot_api.config import Settings
from vectapilot_api.transport import (
    LOCAL_REDIS_HOSTS,
    LOCAL_REDIS_SCHEME,
    REDIS_DEFAULT_HOST,
    REDIS_LOCAL_HOST_REFUSED,
    REDIS_REDIRECT_KEYS,
    redis_host,
    redis_local_problem,
)

PLAIN: Final = ("local", "test", "ci")
REPO: Final = Path(__file__).resolve().parents[3]
SECRET: Final = "canary-pw-n14-0123456789abcdef"  # noqa: S105 (a test canary)
VALKEY_HOST: Final = "valkey-n14.db.ondigitalocean.example"
VALKEY: Final = f"rediss://default:{SECRET}@{VALKEY_HOST}:25061/0"
"""A deployed Valkey URL as D15 (a') writes it (fictional host, unreachable)."""
LOCAL_DATABASE: Final = "postgresql+asyncpg://vectapilot:not-a-real-secret@127.0.0.1:1/vectapilot"
REFUSED: Final = (
    "on local, test and ci redis_url must be a redis:// URL naming a host of this machine or the"
    " compose stack (127.0.0.1, localhost, redis or redis-cache, written so), with no host in its"
    " query: a remote Redis needs its own VECTAPILOT_ENVIRONMENT and TLS (M10 ledger N14)"
)
CACHE_REFUSED: Final = REFUSED.replace("ci redis_url", "ci cache_redis_url")


# ── The rule's parts, written out ───────────────────────────────────────────────────────────


def test_the_allowlist_and_its_parts_are_written_out() -> None:
    assert frozenset({"127.0.0.1", "localhost", "redis", "redis-cache"}) == LOCAL_REDIS_HOSTS
    assert LOCAL_REDIS_SCHEME == "redis"
    assert frozenset({"host"}) == REDIS_REDIRECT_KEYS
    assert REDIS_DEFAULT_HOST == "localhost"
    assert REDIS_LOCAL_HOST_REFUSED.format(setting="redis_url") == REFUSED


PRUNED: Final = frozenset(
    {".git", "node_modules", ".venv", ".next", "out", "out-ui", "__pycache__", ".mypy_cache"}
    | {".ruff_cache", ".pytest_cache"}
)
"""Folders the `.env.example` walk never enters: dependencies, builds and caches."""
URL_IN_TEXT: Final = re.compile(r"redis://[^\s\"'`]+")


def local_secret_file(path: Path) -> bool:
    """A git-ignored environment file (`infra/.env`): never read, it can hold passwords."""
    return path.name.startswith(".env") and path.name != ".env.example"


def env_examples() -> list[Path]:
    found: list[Path] = []
    for root, folders, files in os.walk(REPO):
        folders[:] = sorted(folder for folder in folders if folder not in PRUNED)
        found += [Path(root) / name for name in files if name == ".env.example"]
    return sorted(found)


def sources() -> dict[str, list[Path]]:
    """Where the repo writes its own local Redis URLs, by glob (zara's N3): everything under
    `infra/`, the workflows, every `.env.example`, the Makefile and the MCP tests."""
    return {
        "infra/**": sorted(
            path
            for path in (REPO / "infra").rglob("*")
            if path.is_file() and not local_secret_file(path)
        ),
        ".github/workflows/*.yml": sorted(
            [*REPO.glob(".github/workflows/*.yml"), *REPO.glob(".github/workflows/*.yaml")]
        ),
        "**/.env.example": env_examples(),
        "Makefile": [REPO / "Makefile"],
        "packages/mcp_server/tests/**/*.py": sorted(
            (REPO / "packages" / "mcp_server" / "tests").rglob("*.py")
        ),
    }


def test_the_repos_own_local_urls_pass_and_use_exactly_the_allowlist() -> None:
    """The allowlist is what the repo needs, no more: each local Redis URL the repo writes
    passes, and together they use exactly `LOCAL_REDIS_HOSTS`. A new local host in one of them
    fails here first (widen the allowlist in a reviewed change, or use a listed host), and so
    does a listed host no source uses any more (narrow it)."""
    found = {
        glob: [url for path in paths for url in URL_IN_TEXT.findall(path.read_text("utf-8"))]
        for glob, paths in sources().items()
    }
    urls = [url for listed in found.values() for url in listed]

    assert [url for url in urls if redis_local_problem(url, "redis_url") is not None] == []
    assert {redis_host(url) for url in urls} == LOCAL_REDIS_HOSTS
    for glob in ("infra/**", ".github/workflows/*.yml", "**/.env.example", "Makefile"):
        assert found[glob], glob  # positive control: each glob finds URLs
    assert found["packages/mcp_server/tests/**/*.py"]


def test_the_scan_never_reads_a_local_env_file() -> None:
    assert local_secret_file(Path("infra/.env"))
    assert local_secret_file(Path("apps/api/.env.local"))
    assert not local_secret_file(Path("infra/.env.example"))
    assert not any(local_secret_file(path) for paths in sources().values() for path in paths)


# ── The pure rule ───────────────────────────────────────────────────────────────────────────

ACCEPTED: Final = (
    "redis://127.0.0.1:6379/0",  # the Makefile, .env.example
    "redis://localhost:6379/0",  # CI's api jobs
    "redis://redis:6379/0",  # compose
    "redis://redis-cache:6379/0",  # compose (the cache profile)
    "redis://:not-a-real-secret@127.0.0.1:1/0",  # the tests' URL: a password and any port
    "redis://127.0.0.1:1/0?db=3",  # other query keys are the pool rule's (every environment)
    "redis://",  # no host: redis-py connects to localhost
    "redis:///0",
    "REDIS://127.0.0.1:6379/0",  # urlsplit lower-cases the scheme, as redis-py's urlparse
    "redis://LOCALHOST:6379",  # and the host
    "redis://%52EDIS:6379/1",  # redis-py hands the resolver `REDIS`: the name redis
    "redis://%4Cocalhost:6379",
    "redis://%31%32%37.0.0.1:6379",  # 127.0.0.1, percent-encoded
    "redis://evil.example@127.0.0.1:6379/0",  # user info is not the host
)
"""What redis-py hands the resolver, lower-cased, is exactly an allowlisted host."""


@pytest.mark.parametrize("url", ACCEPTED)
def test_local_urls_are_accepted(url: str) -> None:
    assert redis_local_problem(url, "redis_url") is None


REFUSED_URLS: Final = (
    # Hosts the repo's tests used before N14, and a deployed Valkey.
    "redis://h:6379/0",
    "redis://cache:6379/0",
    "redis://cache.example:6379/0",
    "redis://valkey:6379/0",
    "redis://10.0.0.5:6379/0",
    f"redis://:{SECRET}@{VALKEY_HOST}:25061/0",
    VALKEY,  # rediss:// is not the plain environments' scheme, whatever the host
    "rediss://:not-a-real-secret@127.0.0.1:1/0",
    "unix:///tmp/redis.sock",  # no repo source uses a socket
    "http://127.0.0.1:6379",
    "redis://127.0.0.1@evil.example:6379/0",  # the host is after the @
    "redis://redis.example:6379/0",
    "redis://redis-cache.internal:6379/0",
    # Other spellings of a local address: refused on purpose (module docstring). The resolver,
    # not this rule, would read them, and resolvers disagree on some (`0177.0.0.1`).
    "redis://2130706433:6379/0",  # 127.0.0.1 as one decimal number
    "redis://167772165:6379/0",  # 10.0.0.5 as one decimal number
    "redis://127.1:6379/0",
    "redis://0x7f.1:6379/0",
    "redis://0177.0.0.1:6379/0",  # 127.0.0.1 to inet_aton, 177.0.0.1 to this Mac's getaddrinfo
    "redis://127.0.0.2:6379/0",  # loopback, but not a listed host (as N3)
    "redis://0.0.0.0:6379/0",
    "redis://[::]:6379/0",
    "redis://[::1]:6379/0",  # not listed (zara, 2026-12-18): no repo URL uses it
    "redis://[::ffff:127.0.0.1]:6379/0",
    "redis://[::ffff:7f00:1]:6379/0",  # what pydantic writes for the line above
    "redis://[0:0:0:0:0:0:0:1]:6379/0",  # pydantic writes it as [::1]: refused either way
    "redis://[::1%25lo0]:6379/0",
    # A trailing dot makes the resolver treat the host as a DNS name.
    "redis://localhost.:6379/0",
    "redis://redis.:6379/0",
    "redis://127.0.0.1.:6379/0",
    # Percent-encoding that decodes to something else than a listed host.
    "redis://127.0.0.1%20evil.example:6379/0",  # inet_aton reads 127.0.0.1; the resolver, a name
    "redis://redis%2Eevil.example:6379/0",
    "redis://%20localhost:6379/0",  # redis-py hands the resolver " localhost": never stripped
    "redis://localhost%20:6379/0",
    # A `host` in the query: redis-py connects there when the URL names none (pinned below).
    "redis:///0?host=evil.example",
    "redis://?host=evil.example",
    "redis://127.0.0.1:6379/0?host=evil.example",  # dead for redis-py today; refused as N3 does
    "redis://127.0.0.1:6379/0?host=",
    "redis://127.0.0.1:6379/0?%68ost=evil.example",  # parse_qs decodes the key
    # Unreadable.
    "redis://[::1:6379/0",
    "redis://[evil.example]:6379/0",
)


@pytest.mark.parametrize("url", REFUSED_URLS)
def test_everything_else_is_refused_naming_no_value(url: str) -> None:
    problem = redis_local_problem(url, "redis_url")

    assert problem == REFUSED
    for value in (SECRET, VALKEY_HOST, "evil", "10.0.0.5", "2130706433"):
        assert value not in problem


def test_the_refusal_names_its_setting() -> None:
    assert redis_local_problem("redis://h:6379/0", "cache_redis_url") == CACHE_REFUSED


# ── The reading is redis-py's, and shared with redis_server ─────────────────────────────────

READ_AS_REDIS_PY: Final = (
    *ACCEPTED,
    "redis://h:6379/0",
    VALKEY,
    "redis://127.0.0.1@evil.example:6379/0",
    "redis://2130706433:6379/0",
    "redis://0177.0.0.1:6379/0",
    "redis://[::ffff:127.0.0.1]:6379/0",
    "redis://[::1%25lo0]:6379/0",
    "redis://[::1]:6379/0",
    "redis://localhost.:6379/0",
    "redis://127.0.0.1%20evil.example:6379/0",
    "redis://redis%2Eevil.example:6379/0",
    "redis://%20localhost:6379/0",
    "redis://localhost%20:6379/0",
)
"""Accepted and refused URLs whose query names no host: the rule sees the host redis-py uses."""


def connects_to(url: str) -> str:
    """The host of the connection redis-py builds for `url`: the object only, no socket and no
    lookup (`make_connection` connects nothing)."""
    pool: Any = Redis.from_url(url).connection_pool
    return str(pool.make_connection().host)


@pytest.mark.parametrize("url", READ_AS_REDIS_PY)
def test_redis_host_is_where_redis_py_connects(url: str) -> None:
    assert redis_host(url) == connects_to(url).lower()


@pytest.mark.parametrize(
    "url",
    [
        "redis:///0?host=evil.example",
        "redis://?host=evil.example",
        "redis:///0?%68ost=evil.example",
    ],
)
def test_redis_py_connects_to_a_query_host_when_the_url_names_none(url: str) -> None:
    """Why `host` in the query is refused: redis-py passes unknown query keys to the connection
    as they are, and sets the URL's host only when there is one (8.1.0 `parse_url`)."""
    assert connects_to(url) == "evil.example"
    assert redis_host(url) == "localhost"  # what the URL alone says: hence the separate rule


def test_inet_aton_reads_more_than_the_resolvers_numeric_parse() -> None:
    """Why the allowlist folds no address spelling: Python's `inet_aton` (`redis_server`'s
    fallback) ignores trailing text after a space, where `getaddrinfo`'s numeric parse refuses
    it, so the resolver would look the host up as a name. Parsing only: no lookup, no network."""
    host = "127.0.0.1 evil.example"
    assert socket.inet_ntoa(socket.inet_aton(host)) == "127.0.0.1"
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo(host, 6379, type=socket.SOCK_STREAM, flags=socket.AI_NUMERICHOST)


def test_redis_server_reads_its_host_through_redis_host(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def spy(url: str) -> str:
        seen.append(url)
        return "spied"

    monkeypatch.setattr(cache_config, "redis_host", spy)
    assert redis_server("redis://anything:1/0") == ("tcp", "spied", "1")
    assert seen == ["redis://anything:1/0"]


# ── The API: Settings and create_app ────────────────────────────────────────────────────────


def refusals(settings: Settings) -> list[tuple[str, str]]:
    with pytest.raises(ValidationError) as refused:
        settings.require_deployed_settings()
    for value in (SECRET, VALKEY_HOST):
        assert value not in str(refused.value)
    return [(str(e["loc"][0]), e["msg"]) for e in refused.value.errors(include_input=False)]


DSN: Final = TypeAdapter(Secret[RedisDsn])
"""What Settings and `CacheCliSettings` validate a Redis URL with."""


def pydantic_reads(url: str) -> bool:
    try:
        DSN.validate_python(url)
    except ValidationError:
        return False
    return True


PYDANTIC_REFUSES: Final = (
    "unix:///tmp/redis.sock",
    "http://127.0.0.1:6379",
    "redis://[::1%25lo0]:6379/0",
    "redis://[::1:6379/0",
    "redis://[evil.example]:6379/0",
)
"""The refused URLs no Settings ever holds: `RedisDsn` refuses them itself."""


def test_pydantic_refuses_exactly_these_of_the_refused_urls() -> None:
    assert tuple(url for url in REFUSED_URLS if not pydantic_reads(url)) == PYDANTIC_REFUSES
    assert all(pydantic_reads(url) for url in ACCEPTED)


@pytest.mark.parametrize("setting", ["redis_url", "cache_redis_url"])
@pytest.mark.parametrize("url", [url for url in REFUSED_URLS if url not in PYDANTIC_REFUSES])
def test_settings_refuse_each_refused_url_as_pydantic_writes_it(setting: str, url: str) -> None:
    """zara's N2: Settings hand the rule pydantic's rendering of the URL, not the text given
    (`[::ffff:127.0.0.1]` becomes `[::ffff:7f00:1]`, `[0:0:0:0:0:0:0:1]` becomes `[::1]`,
    `redis:///0?host=...` gains `localhost:6379`): each is still refused."""
    settings = make_settings(environment="test", **{setting: url})
    expected = REFUSED if setting == "redis_url" else CACHE_REFUSED

    assert refusals(settings) == [(setting, expected)]


@pytest.mark.parametrize("setting", ["redis_url", "cache_redis_url"])
@pytest.mark.parametrize("url", ACCEPTED)
def test_settings_keep_each_accepted_url_as_pydantic_writes_it(setting: str, url: str) -> None:
    make_settings(environment="test", **{setting: url}).require_deployed_settings()


def redis_url_fields(model: type[BaseModel]) -> set[str]:
    """The fields whose annotation holds `RedisDsn` (`Secret[RedisDsn]`, optional or not)."""
    return {
        name for name, field in model.model_fields.items() if "RedisDsn" in str(field.annotation)
    }


def test_every_redis_url_field_of_settings_is_checked() -> None:
    """zara's N4: a Redis URL field added to Settings without joining `_redis_urls()` would skip
    every transport rule (N14 here; D15 (a') and the pool rule elsewhere)."""
    settings = make_settings(cache_redis_url="redis://redis-cache:6379/0")
    checked = {setting for setting, _ in settings._redis_urls()}

    assert redis_url_fields(Settings) == checked == {"redis_url", "cache_redis_url"}


def test_cache_purge_connects_only_to_the_url_it_checks() -> None:
    """zara's N4 for `cache purge`: of its two Redis URLs it checks and connects to
    `cache_redis_url` only; `redis_url`, the limiter's, is compared (`redis_server`) and never
    connected, so no rule needs to bind it here."""
    assert redis_url_fields(CacheCliSettings) == {"cache_redis_url", "redis_url"}
    seen: list[str] = []
    fake = FakeRedis()

    def connect(url: str, timeout: float) -> Any:
        seen.append(url)
        return as_redis(fake)

    cli = CacheCliSettings(
        _env_file=None,
        environment="test",
        cache_redis_url="redis://redis-cache:6379/0",
        redis_url=f"redis://:{SECRET}@{VALKEY_HOST}:6379/0",
    )
    code = cache_main(
        ["purge", "--business", SHOP_A, "--dry-run"],
        settings=lambda: cli,
        connect=connect,
        out=io.StringIO(),
        err=io.StringIO(),
    )

    assert (code, seen) == (0, ["redis://redis-cache:6379/0"])


@pytest.mark.parametrize("environment", PLAIN)
@pytest.mark.parametrize("url", ["redis://h:6379/0", VALKEY, f"redis://:{SECRET}@{VALKEY_HOST}/0"])
def test_a_plain_api_refuses_a_remote_redis_url(environment: str, url: str) -> None:
    settings = make_settings(environment=environment, redis_url=url)

    assert refusals(settings) == [("redis_url", REFUSED)]


@pytest.mark.parametrize("environment", PLAIN)
def test_a_plain_api_names_both_redis_urls(environment: str) -> None:
    settings = make_settings(
        environment=environment, redis_url="redis://valkey:6379/0", cache_redis_url=VALKEY
    )

    assert refusals(settings) == [("redis_url", REFUSED), ("cache_redis_url", CACHE_REFUSED)]


@pytest.mark.parametrize("environment", PLAIN)
def test_a_plain_api_keeps_local_redis_urls(environment: str) -> None:
    make_settings(
        environment=environment,
        redis_url="redis://redis:6379/0",
        cache_redis_url="redis://redis-cache:6379/0",
    ).require_deployed_settings()


def test_an_unset_environment_is_local_and_refuses_a_deployed_valkey(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """zara's L1, the case N14 closes: no `VECTAPILOT_ENVIRONMENT`, a deployed Valkey URL and a
    key log. Before N14 nothing refused it (the TLS rules bind outside the plain environments)."""
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT", raising=False)
    monkeypatch.setenv("SSLKEYLOGFILE", "/private/var/n14-canary/keys.log")
    settings = Settings(_env_file=None, database_url=LOCAL_DATABASE, redis_url=VALKEY)

    assert settings.environment == "local"
    assert refusals(settings) == [("redis_url", REFUSED)]


class Reached(Exception):
    """An engine factory was called: create_app got past its Settings checks."""


def reached(*args: object, **kwargs: object) -> Any:
    raise Reached


@pytest.mark.parametrize("environment", PLAIN)
def test_create_app_stops_before_any_client(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The Redis clients are built in the lifespan, which a refused create_app never reaches.
    for module in (db, db_provision):
        monkeypatch.setattr(module, "create_async_engine", reached)
    with pytest.raises(ValidationError) as refused:
        main.create_app(make_settings(environment=environment, redis_url=VALKEY))

    assert [e["msg"] for e in refused.value.errors()] == [REFUSED]
    assert SECRET not in str(refused.value) and VALKEY_HOST not in str(refused.value)


# ── cache purge ─────────────────────────────────────────────────────────────────────────────


def purge(cli: CacheCliSettings) -> tuple[int, str, list[Any]]:
    fake = FakeRedis()
    out, err = io.StringIO(), io.StringIO()
    code = cache_main(
        ["purge", "--business", SHOP_A, "--dry-run"],
        settings=lambda: cli,
        connect=lambda url, timeout: as_redis(fake),
        out=out,
        err=err,
    )
    return code, err.getvalue(), fake.calls


@pytest.mark.parametrize("environment", PLAIN)
@pytest.mark.parametrize(
    "cache_url", [VALKEY, "redis://cache.example:6379/0", "rediss://:pw@127.0.0.1:6379/0"]
)
def test_a_plain_purge_refuses_a_cache_url_off_this_machine_before_connecting(
    environment: str, cache_url: str
) -> None:
    cli = CacheCliSettings(
        _env_file=None,
        environment=environment,
        cache_redis_url=cache_url,
        redis_url="redis://redis:6379/0",
    )
    code, err, calls = purge(cli)

    assert (code, calls) == (1, [])
    assert err == f"cache purge refused: {CACHE_REFUSED}\n"
    assert SECRET not in err and VALKEY_HOST not in err


def test_an_unset_environment_purge_refuses_a_deployed_valkey(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VECTAPILOT_ENVIRONMENT", raising=False)
    monkeypatch.setenv("SSLKEYLOGFILE", "/private/var/n14-canary/keys.log")
    cli = CacheCliSettings(_env_file=None, cache_redis_url=VALKEY)

    assert cli.environment == "local"
    code, err, calls = purge(cli)
    assert (code, calls) == (1, [])
    assert err == f"cache purge refused: {CACHE_REFUSED}\n"


@pytest.mark.parametrize("environment", PLAIN)
def test_a_plain_purge_runs_on_the_compose_cache(environment: str) -> None:
    cli = CacheCliSettings(
        _env_file=None,
        environment=environment,
        cache_redis_url="redis://redis-cache:6379/0",
        redis_url="redis://redis:6379/0",
    )
    code, err, calls = purge(cli)

    assert (code, err) == (0, "")
    assert calls  # it reached the (fake) server
