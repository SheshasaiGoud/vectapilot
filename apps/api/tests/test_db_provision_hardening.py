"""M10 PR 6's provisioning without a database: the SCRAM verifier instead of the password (B1),
the app role's limits on deployed databases only (D16 (a)), and the transport rule (D15 (a')).

A recording engine stands in for Postgres: it records every statement and bound value, and builds
the `format(...)` results the way Postgres would (identifiers and literals as given), so the
"never in a statement" checks read the exact text the server would receive. The same checks
against real Postgres are in `test_hardening_db.py` (integration).
"""

import hashlib
import hmac
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from vectapilot_api import db_provision
from vectapilot_api.config import AppRoleLimits, MigrationSettings
from vectapilot_api.db_provision import (
    APP_CREDENTIAL_TOO_SHORT,
    LIMITS_REQUIRED,
    MIN_DEPLOYED_PASSWORD_CHARS,
    ProvisionError,
    provision,
    provision_database,
    set_login_password,
)
from vectapilot_api.scram import NOT_PRINTABLE_ASCII, parse_verifier, salted_password
from vectapilot_api.transport import (
    POSTGRES_LOCAL_HOST_REFUSED,
    POSTGRES_QUERY_REFUSED,
    POSTGRES_VERIFY_FULL_REQUIRED,
)

pytestmark = pytest.mark.anyio

PASSWORD: Final = "canary-pw-5e1d:x'y-0123456789abcdef"  # noqa: S105 (a test canary)
"""A canary with a colon and a quote (SQL and bind-parameter characters), 35 characters: at least
`MIN_DEPLOYED_PASSWORD_CHARS` (S5)."""
LIMITS: Final = AppRoleLimits(
    statement_timeout_ms=10_000, idle_in_transaction_timeout_ms=30_000, connection_limit=18
)
HOST: Final = "postgresql+asyncpg://{user}:{password}@127.0.0.1:1/vectapilot{query}"


def url(user: str, password: str, query: str = "") -> str:
    return HOST.format(user=user, password=password, query=query)


@dataclass
class Recorder:
    """Every statement's text, every bound value and every raw statement, in order."""

    comment: str | None = None
    texts: list[str] = field(default_factory=list)
    values: list[object] = field(default_factory=list)
    driver_sql: list[str] = field(default_factory=list)
    began: int = 0

    def everything(self) -> str:
        return "\n".join([*self.texts, *map(str, self.values), *self.driver_sql])


class Result:
    def __init__(self, scalar: object = None, row: tuple[str, ...] = ()) -> None:
        self._scalar, self._row = scalar, row

    def scalar_one(self) -> object:
        return self._scalar

    def one(self) -> tuple[str, ...]:
        return self._row


class Connection:
    def __init__(self, recorder: Recorder) -> None:
        self.recorder = recorder

    async def __aenter__(self) -> "Connection":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, clause: Any, params: dict[str, Any] | None = None) -> Result:
        self.recorder.texts.append(str(clause))
        self.recorder.values.extend((params or {}).values())
        p = params or {}
        if clause is db_provision._READ_MARKER:
            return Result(self.recorder.comment)
        if clause is db_provision._ALTER_ROLE:
            return Result(f"ALTER ROLE \"{p['role']}\" WITH LOGIN PASSWORD '{p['verifier']}'")
        if clause is db_provision._LIMIT_ROLE:
            role = p["role"]
            return Result(
                row=(
                    f'ALTER ROLE "{role}" WITH CONNECTION LIMIT {p["connection_limit"]}',
                    f'ALTER ROLE "{role}" IN DATABASE vectapilot SET statement_timeout ='
                    f" '{p['statement_timeout_ms']}'",
                    f'ALTER ROLE "{role}" IN DATABASE vectapilot SET'
                    f" idle_in_transaction_session_timeout = '{p['idle_ms']}'",
                )
            )
        if clause is db_provision._MARK_DATABASE:
            return Result(f"COMMENT ON DATABASE vectapilot IS '{p['comment']}'")
        raise AssertionError("an unexpected statement")  # pragma: no cover

    async def exec_driver_sql(self, sql: str) -> None:
        self.recorder.driver_sql.append(sql)


class Engine:
    def __init__(self, recorder: Recorder) -> None:
        self.recorder = recorder

    def begin(self) -> Connection:
        self.recorder.began += 1
        return Connection(self.recorder)


def engine_for(recorder: Recorder) -> AsyncEngine:
    return cast(AsyncEngine, Engine(recorder))


def verifier_sent(recorder: Recorder) -> str:
    [alter] = [sql for sql in recorder.driver_sql if "PASSWORD" in sql]
    return alter.rsplit(" ", 1)[1].strip("'")


def verifies(verifier: str, password: str) -> bool:
    """Whether `password` logs in against `verifier` (the StoredKey check a server makes)."""
    parsed = parse_verifier(verifier)
    salted = salted_password(password, parsed.salt, parsed.iterations)
    client_key = hmac.digest(salted, b"Client Key", "sha256")
    return hashlib.sha256(client_key).digest() == parsed.stored_key


# ── B1: the password never reaches the server ───────────────────────────────────────────────


@pytest.mark.parametrize("environment", ["local", "test", "ci", "staging", "production"])
async def test_no_statement_or_bound_value_carries_the_password(environment: str) -> None:
    recorder = Recorder()

    await provision_database(
        engine_for(recorder), "vectapilot_app", PASSWORD, environment, limits=LIMITS
    )

    assert PASSWORD not in recorder.everything()
    assert "canary-pw" not in recorder.everything()  # no part of it either
    # Positive control: the verifier was sent, and it is the password's.
    sent = verifier_sent(recorder)
    assert sent.startswith("SCRAM-SHA-256$4096:")
    assert sent in recorder.values
    assert verifies(sent, PASSWORD)
    assert not verifies(sent, PASSWORD + "x")


async def test_set_login_password_sends_the_verifier_too() -> None:
    recorder = Recorder()

    await set_login_password(engine_for(recorder), "vectapilot_test_x", PASSWORD)

    assert PASSWORD not in recorder.everything()
    assert verifies(verifier_sent(recorder), PASSWORD)


async def test_a_password_outside_printable_ascii_is_refused_before_connecting() -> None:
    recorder = Recorder()
    with pytest.raises(ProvisionError) as refused:
        await provision_database(engine_for(recorder), "vectapilot_app", "naïve-pw", "local")

    assert str(refused.value) == NOT_PRINTABLE_ASCII
    assert "naïve" not in str(refused.value)
    assert refused.value.__context__ is None  # raised outside the `except`: nothing chained
    assert recorder.began == 0


# ── D16 (a): the role's limits, deployed databases only ─────────────────────────────────────


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
async def test_local_test_and_ci_never_set_a_timeout_or_a_limit(environment: str) -> None:
    recorder = Recorder()

    await provision_database(
        engine_for(recorder), "vectapilot_app", PASSWORD, environment, limits=LIMITS
    )

    assert db_provision._LIMIT_ROLE.text not in recorder.texts
    sql = "\n".join(recorder.driver_sql)
    for word in ("statement_timeout", "idle_in_transaction", "CONNECTION LIMIT", "COMMENT"):
        assert word not in sql
    assert len(recorder.driver_sql) == 1  # the password's ALTER ROLE alone


@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_a_deployed_provision_sets_the_limits_after_the_password_before_the_marker(
    environment: str,
) -> None:
    recorder = Recorder()

    await provision_database(
        engine_for(recorder), "vectapilot_app", PASSWORD, environment, limits=LIMITS
    )

    assert [sql.split(" ", 4)[:4] for sql in recorder.driver_sql] == [
        ["ALTER", "ROLE", '"vectapilot_app"', "WITH"],  # LOGIN PASSWORD <verifier>
        ["ALTER", "ROLE", '"vectapilot_app"', "WITH"],  # CONNECTION LIMIT
        ["ALTER", "ROLE", '"vectapilot_app"', "IN"],  # statement_timeout
        ["ALTER", "ROLE", '"vectapilot_app"', "IN"],  # idle_in_transaction_session_timeout
        ["COMMENT", "ON", "DATABASE", "vectapilot"],
    ]
    assert "CONNECTION LIMIT 18" in recorder.driver_sql[1]
    assert "statement_timeout = '10000'" in recorder.driver_sql[2]
    assert "idle_in_transaction_session_timeout = '30000'" in recorder.driver_sql[3]
    assert recorder.began == 1  # one transaction: a failure rolls back the password too


@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_a_deployed_provision_without_limits_is_refused_before_connecting(
    environment: str,
) -> None:
    recorder = Recorder()
    with pytest.raises(ProvisionError) as refused:
        await provision_database(engine_for(recorder), "vectapilot_app", PASSWORD, environment)

    assert str(refused.value) == LIMITS_REQUIRED
    assert recorder.began == 0


# ── S5: a deployed app password has at least 32 characters ──────────────────────────────────


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("length", [1, MIN_DEPLOYED_PASSWORD_CHARS - 1])
async def test_a_deployed_provision_refuses_a_short_password_before_connecting(
    environment: str, length: int
) -> None:
    recorder = Recorder()
    short = ("q:'" * 32)[:length]
    with pytest.raises(ProvisionError) as refused:
        await provision_database(
            engine_for(recorder), "vectapilot_app", short, environment, limits=LIMITS
        )

    assert str(refused.value) == APP_CREDENTIAL_TOO_SHORT
    assert str(length) not in str(refused.value)
    assert recorder.began == 0


@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_a_deployed_provision_accepts_exactly_32_characters(environment: str) -> None:
    recorder = Recorder()
    await provision_database(
        engine_for(recorder), "vectapilot_app", "k" * 32, environment, limits=LIMITS
    )

    assert recorder.began == 1


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
async def test_local_test_and_ci_keep_short_passwords(environment: str) -> None:
    # The compose stack's and CI's app passwords are short, fixed and public (ADR 0009).
    recorder = Recorder()
    await provision_database(engine_for(recorder), "vectapilot_app", "x", environment)

    assert recorder.began == 1


def test_the_floor_is_written_out() -> None:
    assert MIN_DEPLOYED_PASSWORD_CHARS == 32


def test_migration_settings_carry_d16s_proposals_and_no_connection_limit() -> None:
    settings = MigrationSettings(_env_file=None, migration_database_url=url("o", "p"))

    assert (settings.app_statement_timeout_ms, settings.app_idle_in_transaction_timeout_ms) == (
        10_000,
        30_000,
    )
    assert settings.app_connection_limit is None
    assert settings.app_role_limits() is None
    limited = settings.model_copy(update={"app_connection_limit": 18})
    assert limited.app_role_limits() == LIMITS


# ── D15 (a'), S3: both URLs verify-full and nothing else, before any connection ─────────────

OWNER_FULL: Final = url("vectapilot", "owner-pw", "?ssl=verify-full")
APP_TLS: Final = url("vectapilot_app", PASSWORD, "?ssl=verify-full")
PURGE_PASSWORD: Final = "purge-canary-pw-0123456789abcdef-x"  # noqa: S105 (a test canary)
PURGE_TLS: Final = url("vectapilot_purge", PURGE_PASSWORD, "?ssl=verify-full")
"""M10 PR 11: a deployed provision sets the purge role's login too (test_db_provision_purge.py)."""


@pytest.mark.parametrize(
    ("owner", "app", "message"),
    [
        (url("vectapilot", "owner-pw"), APP_TLS, POSTGRES_VERIFY_FULL_REQUIRED),
        (url("vectapilot", "owner-pw", "?ssl=require"), APP_TLS, POSTGRES_VERIFY_FULL_REQUIRED),
        (OWNER_FULL, url("vectapilot_app", PASSWORD), POSTGRES_VERIFY_FULL_REQUIRED),
        (
            OWNER_FULL,
            url("vectapilot_app", PASSWORD, "?ssl=require"),
            POSTGRES_VERIFY_FULL_REQUIRED,
        ),
        (OWNER_FULL, APP_TLS + "&host=elsewhere", POSTGRES_QUERY_REFUSED),
    ],
    ids=["owner-plain", "owner-require", "app-plain", "app-require", "app-host"],
)
@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_a_deployed_provision_refuses_the_transport_before_connecting(
    owner: str,
    app: str,
    message: str,
    environment: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db_provision, "create_async_engine", forbidden)
    with pytest.raises(ProvisionError) as refused:
        await provision(owner, app, environment, limits=LIMITS)

    assert str(refused.value) == message
    assert "owner-pw" not in str(refused.value) and PASSWORD not in str(refused.value)
    assert refused.value.__context__ is None


def forbidden(*args: object, **kwargs: object) -> AsyncEngine:  # pragma: no cover
    raise AssertionError("no engine may be built")


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
async def test_a_local_provision_refuses_a_remote_host_before_connecting(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # N3: a shell that says `local` provisions only a database of this machine or the stack.
    monkeypatch.setattr(db_provision, "create_async_engine", forbidden)
    remote = "postgresql+asyncpg://{user}:{password}@db.example:25060/vectapilot"
    owner = remote.format(user="vectapilot", password="owner-pw")  # noqa: S106 (a test canary)
    app = remote.format(user="vectapilot_app", password=PASSWORD)
    with pytest.raises(ProvisionError) as refused:
        await provision(owner, app, environment)

    assert str(refused.value) == POSTGRES_LOCAL_HOST_REFUSED
    assert "db.example" not in str(refused.value)


@pytest.mark.parametrize(
    ("environment", "owner", "app", "purge"),
    [
        ("local", url("vectapilot", "owner-pw"), url("vectapilot_app", PASSWORD), None),
        ("staging", OWNER_FULL, APP_TLS, PURGE_TLS),
    ],
)
async def test_an_allowed_transport_reaches_the_provisioning_step(
    environment: str, owner: str, app: str, purge: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, AppRoleLimits | None]] = []

    async def provisioned(
        engine: AsyncEngine,
        role: str,
        password: str,
        environment: str,
        *,
        limits: AppRoleLimits | None = None,
        purge: object = None,
    ) -> None:
        seen.append((environment, limits))

    monkeypatch.setattr(db_provision, "provision_database", provisioned)
    await provision(owner, app, environment, limits=LIMITS, purge_url=purge)

    assert seen == [(environment, LIMITS)]


def test_main_passes_the_limits_from_the_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "staging")
    monkeypatch.setenv("VECTAPILOT_MIGRATION_DATABASE_URL", OWNER_FULL)
    monkeypatch.setenv("VECTAPILOT_DATABASE_URL", APP_TLS)
    monkeypatch.setenv("VECTAPILOT_APP_CONNECTION_LIMIT", "18")
    monkeypatch.setenv("VECTAPILOT_APP_STATEMENT_TIMEOUT_MS", "10000")
    seen: list[AppRoleLimits | None] = []

    async def provisioned(
        owner: str,
        app: str,
        environment: str = "local",
        *,
        limits: AppRoleLimits | None = None,
        purge_url: str | None = None,
        purge_limits: AppRoleLimits | None = None,
    ) -> None:
        seen.append(limits)

    monkeypatch.setattr(db_provision, "provision", provisioned)
    db_provision.main()

    assert seen == [LIMITS]
    assert capsys.readouterr().out.endswith("; database marked\n")


def test_env_py_checks_the_transport_before_its_engine() -> None:
    env = (Path(__file__).resolve().parents[1] / "migrations" / "env.py").read_text("utf-8")
    check = env.index("require_tls(url, environment())")
    engine = env.index("create_async_engine(url, poolclass=pool.NullPool)")

    assert check < engine
