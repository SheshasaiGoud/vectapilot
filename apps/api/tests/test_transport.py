"""M10 PR 6 (D15 (a'), ananya m6; zara's review S1-S3, N2, N3): verified TLS on every database
URL and D15 (a')'s Redis outside local, test and ci, and local hosts only inside them.

Table-driven over the five environments (an allowlist: only local, test and ci keep plain URLs),
the pure rules (`transport`), the engine constructors every caller goes through (`db`), and the
API's startup (`Settings.require_deployed_settings`). Every refusal is fixed text: never the URL,
its host or its password (R7). Expected texts are the module's constants; expected sets are
written out.
"""

from datetime import UTC, datetime
from typing import Any, Final

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import make_settings, trusted_proxy, without_owner_url
from tests.deployed import TLS_DATABASE_URL, TLS_REDIS_URL, deployed_settings
from vectapilot_api import db
from vectapilot_api.db import (
    DeploymentMismatch,
    InsecureTransport,
    UnsafeDatabaseRole,
    create_api_engine,
    create_command_engine,
    require_tls,
)
from vectapilot_api.opsreport import cli as opsreport_cli
from vectapilot_api.opsreport.rows import ReportWindow
from vectapilot_api.transport import (
    LOCAL_POSTGRES_HOSTS,
    POSTGRES_LOCAL_HOST_REFUSED,
    POSTGRES_QUERY_REFUSED,
    POSTGRES_URL_UNREADABLE,
    POSTGRES_VERIFY_FULL_REQUIRED,
    REDIS_AUTH_REQUIRED,
    REDIS_POOL_KEYS_REFUSED,
    REDIS_QUERY_REFUSED,
    REDIS_TLS_REQUIRED,
    postgres_local_problem,
    postgres_tls_problem,
    redis_pool_problem,
    redis_tls_problem,
)


@pytest.fixture(autouse=True)
def no_owner_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI's `api` job sets the owner URL for the whole job; a deployed API refuses it (R5). A
    deployed API also needs uvicorn's proxy trust named (M10 PR 9, `proxy`)."""
    without_owner_url(monkeypatch)
    trusted_proxy(monkeypatch)


SECRET: Final = "canary-pw-61b0"  # noqa: S105 (a test canary)
HOST: Final = "db-canary.internal"
BASE: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@{HOST}:25060/vectapilot"
VERIFIED: Final = BASE + "?ssl=verify-full"
LOCAL: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@127.0.0.1:5432/vectapilot"
PLAIN: Final = ("local", "test", "ci")
TLS: Final = ("staging", "production")


# ── Postgres: the pure rules ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("query", "problem"),
    [
        ("", POSTGRES_VERIFY_FULL_REQUIRED),
        ("?ssl=disable", POSTGRES_VERIFY_FULL_REQUIRED),
        ("?ssl=allow", POSTGRES_VERIFY_FULL_REQUIRED),
        ("?ssl=prefer", POSTGRES_VERIFY_FULL_REQUIRED),  # falls back to plain
        ("?ssl=true", POSTGRES_VERIFY_FULL_REQUIRED),
        ("?ssl=require", POSTGRES_VERIFY_FULL_REQUIRED),  # S3 (shesha, 2026-12-11)
        ("?ssl=verify-ca", POSTGRES_VERIFY_FULL_REQUIRED),
        ("?ssl=VERIFY-FULL", POSTGRES_VERIFY_FULL_REQUIRED),  # exact names only
        ("?ssl=verify-full", None),
        # asyncpg reads a repeated key as a tuple, and a tuple as `disable`.
        ("?ssl=verify-full&ssl=disable", POSTGRES_VERIFY_FULL_REQUIRED),
        ("?ssl=verify-full&ssl=verify-full", POSTGRES_VERIFY_FULL_REQUIRED),
        # S1: the query is an allowlist of `ssl` alone; every other key reaches asyncpg.connect.
        ("?sslmode=verify-full", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&sslmode=disable", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&SSLMODE=disable", POSTGRES_QUERY_REFUSED),
        ("?SSL=verify-full", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&dsn=postgresql://elsewhere/x", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&host=elsewhere.example", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&port=5432", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&direct_tls=true", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&server_settings=x", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&ssl+=disable", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&ssl%20=disable", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&=x", POSTGRES_QUERY_REFUSED),
        ("?ssl=verify-full&prepared_statement_cache_size=0", POSTGRES_QUERY_REFUSED),
    ],
)
def test_the_postgres_rule(query: str, problem: str | None) -> None:
    assert postgres_tls_problem(BASE + query) == problem


@pytest.mark.parametrize("url", ["not a url", "postgresql+asyncpg://u:p@h:notaport/d"])
def test_an_unreadable_url_is_refused(url: str) -> None:
    # N1: make_url raises ArgumentError for text that is not a URL, ValueError for a bad port.
    assert postgres_tls_problem(url) == POSTGRES_URL_UNREADABLE
    assert postgres_local_problem(url) == POSTGRES_URL_UNREADABLE


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        (LOCAL, None),
        (LOCAL.replace("127.0.0.1", "localhost"), None),
        (LOCAL.replace("127.0.0.1", "[::1]"), None),
        (LOCAL.replace("127.0.0.1", "postgres"), None),  # the compose stack's service
        ("postgresql+asyncpg://vectapilot@/vectapilot", None),  # a local socket
        (LOCAL + "?ssl=disable", None),
        (BASE, POSTGRES_LOCAL_HOST_REFUSED),
        (VERIFIED, POSTGRES_LOCAL_HOST_REFUSED),  # TLS does not make a remote host local
        (LOCAL.replace("127.0.0.1", "127.0.0.2"), POSTGRES_LOCAL_HOST_REFUSED),
        (LOCAL.replace("127.0.0.1", "postgres.example"), POSTGRES_LOCAL_HOST_REFUSED),
        (LOCAL + "?host=db.example", POSTGRES_LOCAL_HOST_REFUSED),
        (LOCAL + "?dsn=postgresql://db.example/x", POSTGRES_LOCAL_HOST_REFUSED),
    ],
)
def test_the_local_host_rule(url: str, problem: str | None) -> None:
    assert postgres_local_problem(url) == problem


def test_the_local_hosts_are_written_out() -> None:
    assert frozenset({"127.0.0.1", "::1", "localhost", "postgres"}) == LOCAL_POSTGRES_HOSTS


# ── Postgres: the engines every caller builds, and the typed refusal ────────────────────────


@pytest.mark.parametrize("environment", PLAIN)
def test_local_test_and_ci_accept_a_plain_local_url(environment: str) -> None:
    require_tls(LOCAL, environment)


@pytest.mark.parametrize("environment", PLAIN)
def test_local_test_and_ci_refuse_a_remote_host_naming_no_value(environment: str) -> None:
    # N3: a shell that says `local` cannot open a plain-text connection to a remote server.
    for url in (BASE, VERIFIED):
        with pytest.raises(InsecureTransport) as refused:
            require_tls(url, environment)

        assert str(refused.value) == POSTGRES_LOCAL_HOST_REFUSED
        assert SECRET not in str(refused.value) and HOST not in str(refused.value)


@pytest.mark.parametrize("environment", TLS)
def test_staging_and_production_refuse_a_plain_url_naming_no_value(environment: str) -> None:
    for url in (BASE, LOCAL, BASE + "?ssl=require"):
        with pytest.raises(InsecureTransport) as refused:
            require_tls(url, environment)

        assert str(refused.value) == POSTGRES_VERIFY_FULL_REQUIRED
        assert SECRET not in str(refused.value) and HOST not in str(refused.value)
        assert refused.value.__context__ is None


def test_an_insecure_transport_is_refused_wherever_a_mismatch_is() -> None:
    # Every owner CLI catches DeploymentMismatch, and create_app stops on UnsafeDatabaseRole.
    assert issubclass(InsecureTransport, DeploymentMismatch)
    assert issubclass(InsecureTransport, UnsafeDatabaseRole)


def forbidden(*args: object, **kwargs: object) -> AsyncEngine:
    raise AssertionError("no engine may be built")


@pytest.mark.parametrize("environment", TLS)
@pytest.mark.parametrize("query", ["", "?ssl=require", "?ssl=verify-ca", "?ssl=verify-full&x=1"])
def test_both_engines_need_verify_full_before_they_exist(
    environment: Any, query: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db, "create_async_engine", forbidden)
    with pytest.raises(InsecureTransport):
        create_command_engine(BASE + query, environment=environment)
    with pytest.raises(InsecureTransport):
        create_api_engine(BASE + query, environment=environment)


@pytest.mark.parametrize("environment", PLAIN)
def test_both_engines_refuse_a_remote_host_on_local_test_and_ci(
    environment: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db, "create_async_engine", forbidden)
    with pytest.raises(InsecureTransport):
        create_command_engine(BASE, environment=environment)
    with pytest.raises(InsecureTransport):
        create_api_engine(BASE, environment=environment)


@pytest.mark.anyio
@pytest.mark.parametrize(("environment", "url"), [*((e, VERIFIED) for e in TLS), ("local", LOCAL)])
async def test_allowed_urls_build_their_engines(environment: Any, url: str) -> None:
    for engine in (
        create_command_engine(url, environment=environment),
        create_api_engine(url, environment=environment),
    ):
        await engine.dispose()


@pytest.mark.anyio
async def test_an_engine_without_an_environment_is_not_checked() -> None:
    # evalrun's fenced call and tests (M10 PR 5): their own entry checks decide.
    engine = create_api_engine(BASE)
    await engine.dispose()


WINDOW: Final = ReportWindow(
    since=datetime(2026, 12, 1, tzinfo=UTC), until=datetime(2026, 12, 2, tzinfo=UTC)
)


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
async def test_the_ops_report_refuses_an_unverified_url_before_an_engine(
    environment: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # N2: behaviour, not source text: the reader the CLI runs.
    monkeypatch.setattr(db, "create_async_engine", forbidden)
    with pytest.raises(InsecureTransport) as refused:
        await opsreport_cli._read_async(BASE + "?ssl=require", "shop-a", WINDOW, environment)

    assert str(refused.value) == POSTGRES_VERIFY_FULL_REQUIRED


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
async def test_the_ops_report_reads_through_a_verified_url(
    environment: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    sentinel: Any = object()

    async def read(database: db.Database, business_id: str, *args: Any, **kwargs: Any) -> Any:
        seen.append(str(database.engine.url.query["ssl"]))
        return sentinel

    monkeypatch.setattr(opsreport_cli, "read_report_rows", read)
    rows = await opsreport_cli._read_async(VERIFIED, "shop-a", WINDOW, environment)

    assert rows is sentinel
    assert seen == ["verify-full"]


# ── Redis: D15 (a') ─────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("redis_url", "problem"),
    [
        (f"redis://:{SECRET}@{HOST}:6379/0", REDIS_TLS_REQUIRED),
        (f"rediss://{HOST}:25061/0", REDIS_AUTH_REQUIRED),
        (f"rediss://default@{HOST}:25061/0", REDIS_AUTH_REQUIRED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_cert_reqs=none", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_cert_reqs=required", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_check_hostname=false", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_exclude_verify_flags=x", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_ca_certs=/tmp/x.pem", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_ca_path=/tmp", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_ca_data=x", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_ciphers=NULL", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_min_version=1", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?ssl_keyfile=/tmp/k", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?protocol=2", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?db=0&ssl_cert_reqs=none", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?DB=0", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?db=0&db=1&x=1", REDIS_QUERY_REFUSED),
        (f"rediss://:{SECRET}@{HOST}:25061/0?db=1", None),  # S2: db alone is allowed
        (f"unix://:{SECRET}@/tmp/redis.sock", REDIS_TLS_REQUIRED),
        (f"rediss://:{SECRET}@{HOST}:25061/0", None),  # D15 (a'): the default user, no name
        (f"rediss://default:{SECRET}@{HOST}:25061/0", None),  # the default user, named
        (f"rediss://vectapilot:{SECRET}@{HOST}:25061/0", None),  # D15 (a): a named ACL user
    ],
)
def test_the_redis_rule(redis_url: str, problem: str | None) -> None:
    expected = None if problem is None else problem.format(setting="redis_url")
    assert redis_tls_problem(redis_url, "redis_url") == expected


@pytest.mark.parametrize(
    "key", ["max_connections=5", "socket_timeout=0", "socket_connect_timeout=1"]
)
def test_a_redis_url_may_not_override_the_pool_settings(key: str) -> None:
    assert redis_pool_problem(f"redis://{HOST}:6379/0?{key}", "redis_url") == (
        REDIS_POOL_KEYS_REFUSED.format(setting="redis_url")
    )
    assert redis_pool_problem(f"redis://{HOST}:6379/0?db=0", "redis_url") is None


# ── The API's startup (create_app reads require_deployed_settings) ──────────────────────────


def refusals(settings: Any) -> list[tuple[str, str]]:
    with pytest.raises(ValidationError) as refused:
        settings.require_deployed_settings()
    assert SECRET not in str(refused.value) and HOST not in str(refused.value)
    return [(str(e["loc"][0]), e["msg"]) for e in refused.value.errors(include_input=False)]


@pytest.mark.parametrize("environment", TLS)
@pytest.mark.parametrize("query", ["", "?ssl=require", "?ssl=verify-full&host=elsewhere"])
def test_a_deployed_api_refuses_an_unverified_database_url(environment: str, query: str) -> None:
    # S3 (shesha, 2026-12-11): the API's own URL says verify-full too.
    settings = deployed_settings(environment, database_url=BASE + query)
    expected = POSTGRES_QUERY_REFUSED if "host=" in query else POSTGRES_VERIFY_FULL_REQUIRED

    assert refusals(settings) == [("database_url", expected)]


@pytest.mark.parametrize("environment", TLS)
@pytest.mark.parametrize("setting", ["redis_url", "cache_redis_url"])
def test_a_deployed_api_refuses_plain_redis(environment: str, setting: str) -> None:
    settings = deployed_settings(environment, **{setting: f"redis://:{SECRET}@{HOST}:6379/0"})

    assert refusals(settings) == [(setting, REDIS_TLS_REQUIRED.format(setting=setting))]


@pytest.mark.parametrize("environment", TLS)
def test_the_deployed_test_settings_pass(environment: str) -> None:
    settings = deployed_settings(environment, cache_redis_url=TLS_REDIS_URL)

    assert str(settings.database_url.get_secret_value()) == TLS_DATABASE_URL
    settings.require_deployed_settings()


@pytest.mark.parametrize("environment", PLAIN)
def test_local_test_and_ci_keep_their_plain_urls(environment: str) -> None:
    make_settings(environment=environment).require_deployed_settings()


@pytest.mark.parametrize("environment", TLS)
def test_every_redis_url_is_checked_in_settings_for_the_pool_keys(environment: str) -> None:
    with pytest.raises(ValidationError, match="may not set max_connections"):
        deployed_settings(environment, redis_url=TLS_REDIS_URL + "?max_connections=1")
    with pytest.raises(ValidationError, match="may not set max_connections"):
        make_settings(cache_redis_url="redis://127.0.0.1:1/0?socket_timeout=1")
