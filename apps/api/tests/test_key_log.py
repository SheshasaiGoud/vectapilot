"""Ledger N8 (zara's runbook review S6, built 2026-12-17): outside local, test and ci no database
connection is opened while `SSLKEYLOGFILE` is set, since asyncpg would write every TLS session
key of it to that file.

The rule lives in `db.require_tls`, the one transport check every connecting path goes through.
These tests pin it there (the pure rule, its place in `require_tls`) and at every entry point that
connects: each refuses before an engine exists on staging and production, and reaches its engine
on local, test and ci. The engine factory is replaced by one that raises `Reached`, so a refusal
that came too late would show as `Reached`, never as a pass. Every refusal is fixed text: never
the variable's value (a path that may name a person or a machine). Expected texts are the module's
constants; expected sets are written out.
"""

import io
import ssl
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from asyncpg import connect_utils  # type: ignore[import-untyped]  # no stubs; read-only use
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tests.conftest import make_settings
from tests.deployed import deployed_settings
from vectapilot_api import db, db_provision, main
from vectapilot_api.db import InsecureTransport, create_api_engine, require_markers, require_tls
from vectapilot_api.db_provision import ProvisionError, provision, require_transport
from vectapilot_api.deploy import cli as deploy_cli
from vectapilot_api.deploy.checks import Finding, Status
from vectapilot_api.deploy.preflight import Target
from vectapilot_api.extraction import cli as extraction_cli
from vectapilot_api.guards import cli as guards_cli
from vectapilot_api.kb import cli as kb_cli
from vectapilot_api.opsreport import cli as opsreport_cli
from vectapilot_api.opsreport.rows import ReportWindow
from vectapilot_api.owner import audit as owner_audit
from vectapilot_api.owner import cli as owner_cli
from vectapilot_api.owner import stop as owner_stop
from vectapilot_api.retention import cli as retention_cli
from vectapilot_api.staff import cli as staff_cli
from vectapilot_api.tools import cli as tools_cli
from vectapilot_api.trace import cli as trace_cli
from vectapilot_api.trace.writer import open_trace_store
from vectapilot_api.transport import (
    KEY_LOG_VARIABLE,
    POSTGRES_KEY_LOG_REFUSED,
    POSTGRES_LOCAL_HOST_REFUSED,
    POSTGRES_VERIFY_FULL_REQUIRED,
    postgres_key_log_problem,
)

PLAIN: Final = ("local", "test", "ci")
TLS: Final = ("staging", "production")
CANARY: Final = "/private/var/n8-canary-keylog/dev-laptop.keys"
"""A value that must never appear in a refusal: a path can name a person or a machine."""
SECRET: Final = "canary-pw-n8-0123456789abcdef-xyz"  # noqa: S105 (a test canary)
REMOTE: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@db-n8.internal:25060/vectapilot"
VERIFIED: Final = REMOTE + "?ssl=verify-full"
LOCAL: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@127.0.0.1:5432/vectapilot"
BUSINESS: Final = "paws-and-co"
ACTOR: Final = "n8-test"
REDIS_TLS_ENV_REFUSED_KEY_LOG: Final = (
    "SSLKEYLOGFILE must not be set on this environment, empty included: they change redis-py's"
    " TLS context (they replace the trust store, write the TLS session keys or change OpenSSL's"
    " TLS settings) (M10 ledger N8): unset them"
)
WINDOW: Final = ReportWindow(
    since=datetime(2026, 12, 1, tzinfo=UTC), until=datetime(2026, 12, 2, tzinfo=UTC)
)


class Reached(Exception):
    """The engine factory was called: the transport check let the URL through."""


def reached(*args: object, **kwargs: object) -> Any:
    raise Reached


@pytest.fixture
def factories(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every module that builds an engine itself (the static list in `test_environments.py`,
    outside evalrun's fence): building one raises `Reached`."""
    for module in (db, db_provision):
        monkeypatch.setattr(module, "create_async_engine", reached)


# ── The pure rule ───────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("environ", "problem"),
    [
        ({}, None),
        ({"SSLKEYLOGFILE": CANARY}, POSTGRES_KEY_LOG_REFUSED),
        ({"SSLKEYLOGFILE": ""}, POSTGRES_KEY_LOG_REFUSED),  # empty is refused too (fail closed)
        ({"SSLKEYLOGFILE": " "}, POSTGRES_KEY_LOG_REFUSED),
        # The exact name, as asyncpg and OpenSSL read it: other names are not the key log.
        ({"sslkeylogfile": CANARY}, None),
        ({"SSLKEYLOGFILE_OFF": CANARY}, None),
        ({"SSL_CERT_FILE": CANARY, "SSL_CERT_DIR": CANARY}, None),  # asyncpg never reads them
    ],
)
def test_the_key_log_rule(environ: dict[str, str], problem: str | None) -> None:
    assert postgres_key_log_problem(environ) == problem


def test_the_variable_and_the_text_are_written_out() -> None:
    assert KEY_LOG_VARIABLE == "SSLKEYLOGFILE"
    assert "SSLKEYLOGFILE" in POSTGRES_KEY_LOG_REFUSED


def test_asyncpg_writes_the_session_keys_where_the_variable_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Why the rule exists, measured on the installed asyncpg, without a network: its TLS context
    takes `keylog_filename` from the variable (0.32.0 `connect_utils.py:795-799`). If an upgrade
    stops doing so, this fails and the rule's docstrings need a re-read (the rule stays)."""
    keys = tmp_path / "keys.log"
    monkeypatch.setenv("HOME", str(tmp_path))  # no ~/.postgresql: ssl=require needs no CA file
    monkeypatch.delenv("PGSSLROOTCERT", raising=False)
    monkeypatch.setenv(KEY_LOG_VARIABLE, str(keys))
    _, params = connect_utils._parse_connect_dsn_and_args(
        dsn=REMOTE.replace("+asyncpg", ""),
        host=None,
        port=None,
        user=None,
        password=None,
        passfile=None,
        database=None,
        ssl="require",
        service=None,
        servicefile=None,
        direct_tls=None,
        server_settings=None,
        target_session_attrs=None,
        krbsrvname=None,
        gsslib=None,
    )

    assert isinstance(params.ssl, ssl.SSLContext)
    assert params.ssl.keylog_filename == str(keys)


# ── `require_tls`: the one place ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", [CANARY, ""])
@pytest.mark.parametrize("environment", TLS)
def test_staging_and_production_refuse_the_key_log_naming_no_value(
    environment: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, value)
    with pytest.raises(InsecureTransport) as refused:
        require_tls(VERIFIED, environment)

    assert str(refused.value) == POSTGRES_KEY_LOG_REFUSED
    assert CANARY not in str(refused.value) and SECRET not in str(refused.value)
    assert refused.value.__context__ is None


@pytest.mark.parametrize("environment", TLS)
def test_staging_and_production_accept_a_verified_url_without_the_key_log(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY_LOG_VARIABLE, raising=False)
    monkeypatch.setenv("sslkeylogfile", CANARY)  # not the name asyncpg reads
    require_tls(VERIFIED, environment)


@pytest.mark.parametrize("environment", PLAIN)
def test_local_test_and_ci_keep_the_key_log(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A developer may decrypt their own local stack's traffic (Wireshark); the stack has no TLS.
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    require_tls(LOCAL, environment)
    with pytest.raises(InsecureTransport) as refused:  # the local-host rule still applies
        require_tls(VERIFIED, environment)
    assert str(refused.value) == POSTGRES_LOCAL_HOST_REFUSED


@pytest.mark.parametrize("environment", TLS)
def test_an_unverified_url_is_named_before_the_key_log(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    with pytest.raises(InsecureTransport) as refused:
        require_tls(REMOTE, environment)
    assert str(refused.value) == POSTGRES_VERIFY_FULL_REQUIRED


# ── Every entry point that connects ─────────────────────────────────────────────────────────

Entry = Callable[[str, Any], Awaitable[object]]


async def command_engine(url: str, environment: Any) -> object:
    return db.create_command_engine(url, environment=environment)


async def api_engine(url: str, environment: Any) -> object:
    return create_api_engine(url, environment=environment)


async def trace_store(url: str, environment: Any) -> object:
    return open_trace_store(url, statement_timeout_s=1.0, environment=environment)


NONE: Final[Any] = None
"""For arguments the entry never reaches when it refuses or builds its engine first."""


async def kb_job(url: str, environment: Any) -> object:
    job: Any = SimpleNamespace(environment=environment)  # all `run_job_async` reads first
    return await kb_cli.run_job_async(url, job, NONE)


ENTRIES: Final[dict[str, Entry]] = {
    "db.create_command_engine": command_engine,
    "db.create_api_engine": api_engine,
    "trace store (the API's writer)": trace_store,
    "opsreport": lambda u, e: opsreport_cli._read_async(u, BUSINESS, WINDOW, e),
    "owner business register": lambda u, e: owner_cli.register_with_owner(
        u, BUSINESS, e, actor=ACTOR
    ),
    "owner switch": lambda u, e: owner_cli.switch_with_owner(
        u, BUSINESS, e, actor=ACTOR, name="paid_calls", value="disabled"
    ),
    "owner global stop": lambda u, e: owner_stop.stop_with_owner(
        u, (BUSINESS,), e, actor=ACTOR, name="paid_calls"
    ),
    "owner refusal audit": lambda u, e: owner_audit.record_refusal(
        u, e, business_id=BUSINESS, command="business-register", actor=ACTOR
    ),
    "staff": lambda u, e: staff_cli.run_with_owner(
        u, staff_cli.PurgeHandoffs(BUSINESS), e, actor=ACTOR
    ),
    "kb ingest|reindex": kb_job,
    "retention purge (the purge job)": lambda u, e: retention_cli.purge_with_role(
        u, (), dry_run=True, environment=e
    ),
    "tools sandbox reset": lambda u, e: tools_cli.reset_with_owner(u, NONE, e, actor=ACTOR),
    "trace purge": lambda u, e: trace_cli.purge_with_owner(
        u, BUSINESS, dry_run=True, environment=e
    ),
    "extraction purge": lambda u, e: extraction_cli.purge_with_owner(u, BUSINESS, e),
    "guards scan": lambda u, e: guards_cli.scan_as_app(u, BUSINESS, NONE, NONE, e),
}


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
@pytest.mark.parametrize("entry", ENTRIES)
async def test_every_entry_refuses_the_key_log_before_its_engine(
    entry: str, environment: str, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    with pytest.raises(InsecureTransport) as refused:
        await ENTRIES[entry](VERIFIED, environment)

    assert str(refused.value) == POSTGRES_KEY_LOG_REFUSED
    assert CANARY not in str(refused.value)


@pytest.mark.anyio
@pytest.mark.parametrize("environment", PLAIN)
@pytest.mark.parametrize("entry", ENTRIES)
async def test_every_entry_reaches_its_engine_with_the_key_log_on_local_test_and_ci(
    entry: str, environment: str, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    with pytest.raises(Reached):
        await ENTRIES[entry](LOCAL, environment)


@pytest.mark.parametrize("environment", TLS)
def test_evalruns_entry_check_refuses_the_key_log(
    environment: Any, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The harness's own engines (M3's fence) are built only after this check passed.
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    with pytest.raises(InsecureTransport) as refused:
        require_markers([VERIFIED], environment, 1.0)
    assert str(refused.value) == POSTGRES_KEY_LOG_REFUSED


@pytest.mark.parametrize("environment", PLAIN)
def test_evalruns_entry_check_reaches_its_engine_on_local_test_and_ci(
    environment: Any, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    with pytest.raises(Reached):
        require_markers([LOCAL], environment, 1.0)


# ── Provisioning and `deploy preflight` (`db_provision.require_transport`) ─────────────────

APP_PASSWORD: Final = "canary-app-pw-n8-0123456789abcdef-x"  # noqa: S105 (a test canary)


def provision_urls(environment: str) -> tuple[str, str]:
    host = "127.0.0.1:5432" if environment in PLAIN else "db-n8.internal:25060"
    query = "" if environment in PLAIN else "?ssl=verify-full"
    owner = f"postgresql+asyncpg://vectapilot:{SECRET}@{host}/vectapilot{query}"
    app = f"postgresql+asyncpg://vectapilot_app:{APP_PASSWORD}@{host}/vectapilot{query}"
    return owner, app


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
async def test_provisioning_refuses_the_key_log_before_connecting(
    environment: str, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    owner, app = provision_urls(environment)
    with pytest.raises(ProvisionError) as refused:
        await provision(owner, app, environment)

    assert str(refused.value) == POSTGRES_KEY_LOG_REFUSED
    assert CANARY not in str(refused.value) and APP_PASSWORD not in str(refused.value)
    assert refused.value.__context__ is None


@pytest.mark.anyio
@pytest.mark.parametrize("environment", PLAIN)
async def test_provisioning_reaches_its_engine_on_local_test_and_ci(
    environment: str, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    with pytest.raises(Reached):
        await provision(*provision_urls(environment), environment)


@pytest.mark.parametrize("environment", TLS)
def test_require_transport_refuses_the_key_log(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, "")
    with pytest.raises(ProvisionError) as refused:
        require_transport(*provision_urls(environment), environment)
    assert str(refused.value) == POSTGRES_KEY_LOG_REFUSED


def run_preflight_cli(environment: str) -> tuple[int, str, list[Target]]:
    out, err = io.StringIO(), io.StringIO()
    targets: list[Target] = []

    def run(owner_url: str, app_url: str, target: Target) -> list[Finding]:
        targets.append(target)
        return [Finding("server version", Status.OK, "PostgreSQL major 18")]

    code = deploy_cli.main(
        ["preflight"],
        settings=lambda: deploy_cli.PreflightSettings(_env_file=None, environment=environment),
        urls=lambda: provision_urls(environment),
        run=run,
        out=out,
        err=err,
    )
    return code, out.getvalue() + err.getvalue(), targets


@pytest.mark.parametrize("environment", TLS)
def test_the_preflight_refuses_the_key_log_before_any_connection(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    code, text, targets = run_preflight_cli(environment)

    assert (code, targets) == (1, [])
    assert text == f"preflight refused: {POSTGRES_KEY_LOG_REFUSED}\n"
    assert CANARY not in text and SECRET not in text


@pytest.mark.parametrize("environment", PLAIN)
def test_the_preflight_runs_with_the_key_log_on_local_test_and_ci(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    code, _, targets = run_preflight_cli(environment)

    assert code == 0
    assert [target.environment for target in targets] == [environment]


# ── The API's startup ───────────────────────────────────────────────────────────────────────


def test_a_staging_api_stops_in_create_app_with_the_key_log(
    deployed_process: pytest.MonkeyPatch, factories: None
) -> None:
    # Staging runs the fakes, so no provider rule (`config.TLS_ENV_VARS`) catches it: N8's gap.
    # Since N8's Redis part (2026-12-18) Settings stop it in `create_app`, before the lifespan's
    # engine (whose own refusal is pinned by `ENTRIES["db.create_api_engine"]`), naming both
    # clients' rules at once.
    deployed_process.setenv(KEY_LOG_VARIABLE, CANARY)
    with pytest.raises(ValidationError) as refused:
        main.create_app(deployed_settings("staging"))

    assert [e["msg"] for e in refused.value.errors()] == [
        POSTGRES_KEY_LOG_REFUSED,
        REDIS_TLS_ENV_REFUSED_KEY_LOG,
    ]
    assert CANARY not in str(refused.value)


def test_a_production_api_is_refused_by_its_provider_rule_first(
    deployed_process: pytest.MonkeyPatch,
) -> None:
    # Production is never fake (anthropic and voyage), whose rule refuses it in Settings already;
    # `require_tls` is the second line there, and the only one on staging.
    deployed_process.setenv(KEY_LOG_VARIABLE, CANARY)
    with pytest.raises(ValidationError) as refused:
        deployed_settings("production")
    assert "SSLKEYLOGFILE must not be set" in str(refused.value)
    assert CANARY not in str(refused.value)


@pytest.mark.parametrize("environment", PLAIN)
def test_a_local_api_reaches_its_engine_with_the_key_log(
    environment: str, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_LOG_VARIABLE, CANARY)
    app = main.create_app(make_settings(environment=environment))
    with pytest.raises(Reached), TestClient(app):
        pass  # pragma: no cover (startup raises)
