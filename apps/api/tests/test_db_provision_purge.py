"""M10 PR 11: provisioning sets the purge role's login as it sets the app role's (D13 (a); M10
PR 6's rules carried over: the SCRAM verifier, never the password; 32 characters and `IN DATABASE`
limits on deployed databases; every URL's transport before connecting). Without a database: the
recording engine of tests/test_db_provision_hardening.py."""

from pathlib import Path
from typing import Any, Final, cast

import pytest
from sqlalchemy import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.test_db_provision_hardening import (
    LIMITS,
    OWNER_FULL,
    PASSWORD,
    Connection,
    Engine,
    Recorder,
    engine_for,
    forbidden,
    url,
    verifies,
)
from vectapilot_api import db_provision
from vectapilot_api.config import AppRoleLimits, MigrationSettings
from vectapilot_api.db import APP_ROLE, PURGE_ROLE
from vectapilot_api.db_provision import (
    PURGE_CREDENTIAL_REUSED,
    PURGE_CREDENTIAL_TOO_SHORT,
    PURGE_URL_REQUIRED,
    ProvisionError,
    PurgeLogin,
    provision,
    provision_database,
    purge_password,
)
from vectapilot_api.transport import POSTGRES_VERIFY_FULL_REQUIRED

pytestmark = pytest.mark.anyio

PURGE_PW: Final = "purge-canary-7f3a:q'z-0123456789abcdef"
"""38 characters, with a colon and a quote, and not the app role's."""
PURGE_LIMITS: Final = AppRoleLimits(
    statement_timeout_ms=60_000, idle_in_transaction_timeout_ms=30_000, connection_limit=2
)
OWNER: Final = url("vectapilot", "owner-pw")
APP: Final = url("vectapilot_app", PASSWORD)
PURGE: Final = url("vectapilot_purge", PURGE_PW)
APP_TLS: Final = url("vectapilot_app", PASSWORD, "?ssl=verify-full")
PURGE_TLS: Final = url("vectapilot_purge", PURGE_PW, "?ssl=verify-full")


def alters(recorder: Recorder, role: str) -> list[str]:
    return [sql for sql in recorder.driver_sql if sql.startswith(f'ALTER ROLE "{role}"')]


# ── The purge URL is the purge role's ────────────────────────────────────────────────────────


def test_the_purge_password_comes_from_the_purge_roles_url() -> None:
    assert purge_password(OWNER, PURGE, PASSWORD) == PURGE_PW


@pytest.mark.parametrize(
    ("purge_url", "message"),
    [
        (url("vectapilot", PURGE_PW), "must log in as vectapilot_purge"),
        (url("vectapilot_app", PURGE_PW), "must log in as vectapilot_purge"),
        ("postgresql+asyncpg://vectapilot_purge@127.0.0.1:1/vectapilot", "purge role's password"),
        (
            "postgresql+asyncpg://vectapilot_purge:x@127.0.0.1:1/elsewhere",
            "the purge URL must point to the owner's database",
        ),
        (url("vectapilot_purge", PASSWORD), PURGE_CREDENTIAL_REUSED),
        (url("vectapilot_purge", "owner-pw"), PURGE_CREDENTIAL_REUSED),  # zara N3: the owner's
    ],
    ids=["owner", "app", "no-password", "other-database", "reused", "owners-reused"],
)
def test_a_purge_url_for_anything_else_is_refused(purge_url: str, message: str) -> None:
    with pytest.raises(ProvisionError) as refused:
        purge_password(OWNER, purge_url, PASSWORD)

    assert message in str(refused.value)
    assert PURGE_PW not in str(refused.value) and PASSWORD not in str(refused.value)


def test_the_login_never_shows_its_password() -> None:
    login = PurgeLogin(PURGE_PW, PURGE_LIMITS)

    assert PURGE_PW not in repr(login) and PURGE_PW not in str(login)


# ── One owner transaction: the verifier, the limits, the marker last ─────────────────────────


async def test_a_deployed_provision_sets_both_roles_then_marks_the_database() -> None:
    recorder = Recorder()

    await provision_database(
        engine_for(recorder),
        APP_ROLE,
        PASSWORD,
        "staging",
        limits=LIMITS,
        purge=PurgeLogin(PURGE_PW, PURGE_LIMITS),
    )

    assert recorder.began == 1  # one transaction
    purge = alters(recorder, PURGE_ROLE)
    assert len(purge) == 4  # the password, then the three limits
    verifier = purge[0].rsplit(" ", 1)[1].strip("'")
    assert verifies(verifier, PURGE_PW) and not verifies(verifier, PASSWORD)
    assert purge[1] == f'ALTER ROLE "{PURGE_ROLE}" WITH CONNECTION LIMIT 2'
    assert "statement_timeout = '60000'" in purge[2]
    assert "idle_in_transaction_session_timeout = '30000'" in purge[3]
    order = recorder.driver_sql
    assert order.index(alters(recorder, APP_ROLE)[-1]) < order.index(purge[0])
    assert order[-1].startswith("COMMENT ON DATABASE")
    assert PURGE_PW not in recorder.everything()


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
async def test_locally_the_purge_role_gets_its_verifier_and_no_limits(environment: str) -> None:
    recorder = Recorder()

    await provision_database(
        engine_for(recorder),
        APP_ROLE,
        "short",
        environment,
        purge=PurgeLogin("also-short", PURGE_LIMITS),
    )

    [purge] = alters(recorder, PURGE_ROLE)
    assert "PASSWORD" in purge
    assert "also-short" not in recorder.everything()


@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_a_deployed_purge_password_needs_32_characters(environment: str) -> None:
    recorder = Recorder()

    with pytest.raises(ProvisionError) as refused:
        await provision_database(
            engine_for(recorder),
            APP_ROLE,
            PASSWORD,
            environment,
            limits=LIMITS,
            purge=PurgeLogin("x" * 31, PURGE_LIMITS),
        )

    assert str(refused.value) == PURGE_CREDENTIAL_TOO_SHORT
    assert recorder.began == 0  # refused before connecting


async def test_without_a_purge_login_the_purge_role_is_never_touched() -> None:
    recorder = Recorder()

    await provision_database(engine_for(recorder), APP_ROLE, PASSWORD, "staging", limits=LIMITS)

    assert alters(recorder, PURGE_ROLE) == []


# ── provision(): required when deployed, and every URL's transport first ─────────────────────


@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_a_deployed_provision_requires_the_purge_url(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db_provision, "create_async_engine", forbidden)

    with pytest.raises(ProvisionError) as refused:
        await provision(OWNER_FULL, APP_TLS, environment, limits=LIMITS)

    assert str(refused.value) == PURGE_URL_REQUIRED


@pytest.mark.parametrize("environment", ["staging", "production"])
async def test_a_deployed_purge_url_needs_verify_full(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db_provision, "create_async_engine", forbidden)
    plain = url("vectapilot_purge", PURGE_PW, "?ssl=require")
    owner = url("vectapilot", "owner-pw", "?ssl=require")

    with pytest.raises(ProvisionError) as refused:
        await provision(OWNER_FULL, APP_TLS, environment, limits=LIMITS, purge_url=plain)

    assert str(refused.value) == POSTGRES_VERIFY_FULL_REQUIRED
    assert owner not in str(refused.value) and PURGE_PW not in str(refused.value)


async def test_the_purge_login_reaches_the_provisioning_step_with_its_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[PurgeLogin | None] = []

    async def provisioned(*args: object, purge: PurgeLogin | None = None, **_: object) -> None:
        seen.append(purge)

    monkeypatch.setattr(db_provision, "provision_database", provisioned)
    await provision(
        OWNER_FULL,
        APP_TLS,
        "staging",
        limits=LIMITS,
        purge_url=PURGE_TLS,
        purge_limits=PURGE_LIMITS,
    )
    await provision(OWNER, APP, "local")  # no purge URL locally: allowed, nothing set

    assert seen == [PurgeLogin(PURGE_PW, PURGE_LIMITS), None]


async def test_without_limits_given_the_purge_role_gets_the_settings_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[PurgeLogin | None] = []

    async def provisioned(*args: object, purge: PurgeLogin | None = None, **_: object) -> None:
        seen.append(purge)

    monkeypatch.setattr(db_provision, "provision_database", provisioned)
    await provision(OWNER_FULL, APP_TLS, "staging", limits=LIMITS, purge_url=PURGE_TLS)

    [login] = seen
    assert login is not None
    assert login.limits == MigrationSettings.model_construct().purge_role_limits()
    assert login.limits == PURGE_LIMITS  # the proposals: 60 s, 30 s, 2 connections


def test_main_passes_the_purge_url_and_limits_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("VECTAPILOT_ENVIRONMENT", "staging")
    monkeypatch.setenv("VECTAPILOT_MIGRATION_DATABASE_URL", OWNER_FULL)
    monkeypatch.setenv("VECTAPILOT_DATABASE_URL", APP_TLS)
    monkeypatch.setenv("VECTAPILOT_PURGE_DATABASE_URL", PURGE_TLS)
    monkeypatch.setenv("VECTAPILOT_PURGE_CONNECTION_LIMIT", "3")
    seen: list[tuple[str | None, AppRoleLimits | None]] = []

    async def provisioned(
        owner: str,
        app: str,
        environment: str = "local",
        *,
        limits: AppRoleLimits | None = None,
        purge_url: str | None = None,
        purge_limits: AppRoleLimits | None = None,
    ) -> None:
        seen.append((purge_url, purge_limits))

    monkeypatch.setattr(db_provision, "provision", provisioned)
    db_provision.main()

    [(purge_url, purge_limits)] = seen
    assert purge_url is not None
    parsed = make_url(purge_url)  # pydantic re-encodes the colon: compare the decoded parts
    assert (parsed.username, parsed.password) == (PURGE_ROLE, PURGE_PW)
    assert purge_limits is not None and purge_limits.connection_limit == 3
    out = capsys.readouterr().out
    assert "vectapilot_purge: login enabled, password set" in out
    assert PURGE_PW not in out


# ── zara N2: a failure names the role (or step) it stopped at ────────────────────────────────


class FailingConnection(Connection):
    """Fails the `ALTER ROLE` of `fail_role`, as a server error would."""

    fail_role = PURGE_ROLE

    async def execute(self, clause: Any, params: dict[str, Any] | None = None) -> Any:
        if clause is db_provision._ALTER_ROLE and (params or {}).get("role") == self.fail_role:
            raise OperationalError("ALTER ROLE ...", {}, Exception("secret detail"))
        return await super().execute(clause, params)


@pytest.mark.parametrize(("role", "step"), [(PURGE_ROLE, PURGE_ROLE), (APP_ROLE, APP_ROLE)])
async def test_a_failed_step_names_its_role_and_nothing_else(role: str, step: str) -> None:
    recorder = Recorder()

    class Failing(FailingConnection):
        fail_role = role

    class FailingEngine(Engine):
        def begin(self) -> Connection:
            self.recorder.began += 1
            return Failing(self.recorder)

    with pytest.raises(ProvisionError) as failed:
        await provision_database(
            cast(AsyncEngine, FailingEngine(recorder)),
            APP_ROLE,
            PASSWORD,
            "staging",
            limits=LIMITS,
            purge=PurgeLogin(PURGE_PW, PURGE_LIMITS),
        )

    assert str(failed.value) == f"could not provision {step} (OperationalError)"
    assert "secret detail" not in str(failed.value)
