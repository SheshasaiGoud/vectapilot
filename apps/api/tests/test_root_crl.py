"""Ledger N13 (zara's review of N8's follow-up, built 2026-12-18): outside local, test and ci no
database connection is opened while `~/.postgresql/root.crl` exists and `PGSSLCRL` is unset.

asyncpg 0.32.0 loads that file exactly as it loads `PGSSLCRL`'s (`connect_utils.py:750-761`):
`load_verify_locations`, so every certificate in it becomes a trusted CA beside `PGSSLROOTCERT`'s.
`PGSSLCRL` itself is refused since N8's follow-up (`tests/test_tls_env.py`); this closes its
default file. The rule (`transport.postgres_root_crl_problem`) asks whether the path exists and
never reads it; the home directory is asyncpg's (`pathlib.Path.home()`, `$HOME` first), injected
in the pure tests. It runs last in `db.require_tls`, so every entry point of
`test_key_log.ENTRIES` inherits it, and a deployed API's Settings report it. Inert in the image:
its user has no home (`useradd --no-create-home`). Every refusal is fixed text, never the path
(a home directory can name a person). Expected texts are written out.
"""

import os
import pwd
import ssl
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from asyncpg import connect_utils  # type: ignore[import-untyped]  # no stubs; read-only use
from pydantic import ValidationError

from tests.conftest import make_settings
from tests.deployed import deployed_settings
from tests.test_key_log import ENTRIES, run_preflight_cli
from tests.test_tls_env import asyncpg_context, subjects
from tests.tls_certs import PROVIDER_CA, TEST_CA
from vectapilot_api import db, db_provision, main
from vectapilot_api.db import InsecureTransport, require_markers, require_tls
from vectapilot_api.transport import (
    CRL_VARIABLE,
    POSTGRES_KEY_LOG_REFUSED,
    POSTGRES_LOCAL_HOST_REFUSED,
    POSTGRES_ROOT_CRL_REFUSED,
    POSTGRES_TLS_ENV_REFUSED,
    POSTGRES_VERIFY_FULL_REQUIRED,
    ROOT_CRL,
    postgres_root_crl_problem,
)

PLAIN: Final = ("local", "test", "ci")
TLS: Final = ("staging", "production")
SECRET: Final = "canary-pw-n13-0123456789abcdef"  # noqa: S105 (a test canary)
REMOTE: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@db-n13.internal:25060/vectapilot"
VERIFIED: Final = REMOTE + "?ssl=verify-full"
LOCAL: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@127.0.0.1:5432/vectapilot"
REFUSED: Final = (
    "~/.postgresql/root.crl must not exist on this environment: with PGSSLCRL unset asyncpg loads"
    " it as PGSSLCRL, so its certificates become trusted CAs (M10 ledger N13): move it out of"
    " ~/.postgresql"
)
HOME_NAME: Final = "n13-canary-home"
"""Part of every test home's path: it must never appear in a refusal."""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """`$HOME` (what `Path.home()` reads first, asyncpg's lookup) an empty directory, and none
    of the TLS variables set but `PGSSLROOTCERT` and its pin, conftest's file outside this home
    (ledger N11 requires them outside local, test and ci)."""
    directory = tmp_path / HOME_NAME
    directory.mkdir()
    monkeypatch.setenv("HOME", str(directory))
    for name in (
        "PGSSLCRL",
        "PGSSLMINPROTOCOLVERSION",
        "PGSSLMAXPROTOCOLVERSION",
        "OPENSSL_CONF",
        "SSLKEYLOGFILE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    yield directory


def plant(directory: Path, text: str = TEST_CA) -> Path:
    """`<directory>/.postgresql/root.crl` holding `text` (another CA's certificate by default)."""
    folder = directory / ".postgresql"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "root.crl"
    path.write_text(text)
    return path


class Reached(Exception):
    """An engine factory was called: the transport check let the process through."""


def reached(*args: object, **kwargs: object) -> Any:
    raise Reached


@pytest.fixture
def factories(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (db, db_provision):
        monkeypatch.setattr(module, "create_async_engine", reached)


# ── The rule's parts, written out ───────────────────────────────────────────────────────────


def test_the_path_variable_and_text_are_written_out() -> None:
    assert ROOT_CRL == (".postgresql", "root.crl")
    assert CRL_VARIABLE == "PGSSLCRL"
    assert POSTGRES_ROOT_CRL_REFUSED == REFUSED


# ── asyncpg 0.32.0: why the file is refused (no network) ────────────────────────────────────


@pytest.fixture
def provider_root(home: Path, monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """The provider's CA in `PGSSLROOTCERT` (outside the home), as section 3 of the runbook sets
    it."""
    root = home.parent / "provider-ca.pem"
    root.write_text(PROVIDER_CA)
    monkeypatch.setenv("PGSSLROOTCERT", str(root))
    return monkeypatch


def test_asyncpg_looks_for_the_file_under_path_home(home: Path) -> None:
    assert (
        connect_utils._dot_postgresql_path("root.crl")
        == (home / ".postgresql" / "root.crl").resolve()
    )


@pytest.mark.parametrize("crl", [None, ""])  # unset, or empty: asyncpg's `if sslcrl:` (750-752)
def test_asyncpg_trusts_the_certificates_of_root_crl_without_pgsslcrl(
    crl: str | None, home: Path, provider_root: pytest.MonkeyPatch
) -> None:
    assert subjects(asyncpg_context()) == {"N8 Test Provider CA"}
    if crl is not None:
        provider_root.setenv("PGSSLCRL", crl)
    plant(home)

    context = asyncpg_context()
    assert subjects(context) == {"N8 Test Provider CA", "N8 Test Attacker CA"}
    assert context.verify_flags & ssl.VERIFY_CRL_CHECK_CHAIN


def test_asyncpg_reads_pgsslcrl_instead_of_root_crl(
    home: Path, provider_root: pytest.MonkeyPatch
) -> None:
    # Why the rule leaves a set PGSSLCRL to its own refusal (N8's follow-up).
    plant(home)
    other = home.parent / "named.crl"
    other.write_text(PROVIDER_CA)
    provider_root.setenv("PGSSLCRL", str(other))

    assert subjects(asyncpg_context()) == {"N8 Test Provider CA"}


# ── The pure rule ───────────────────────────────────────────────────────────────────────────


def at(directory: Path) -> Callable[[], Path]:
    return lambda: directory


def test_nothing_under_home_is_no_problem(tmp_path: Path) -> None:
    assert postgres_root_crl_problem({}, home=at(tmp_path)) is None
    (tmp_path / ".postgresql").mkdir()
    assert postgres_root_crl_problem({}, home=at(tmp_path)) is None
    (tmp_path / ".postgresql" / "root.crt").write_text(PROVIDER_CA)  # the root CA's default file
    assert postgres_root_crl_problem({}, home=at(tmp_path)) is None


@pytest.mark.parametrize("environ", [{}, {"PGSSLCRL": ""}])
def test_the_file_is_refused_naming_no_path(tmp_path: Path, environ: dict[str, str]) -> None:
    directory = tmp_path / HOME_NAME
    plant(directory)

    problem = postgres_root_crl_problem(environ, home=at(directory))
    assert problem == REFUSED
    assert HOME_NAME not in problem and str(tmp_path) not in problem


def test_a_set_pgsslcrl_leaves_the_file_to_its_own_rule(tmp_path: Path) -> None:
    plant(tmp_path)
    assert postgres_root_crl_problem({"PGSSLCRL": "/elsewhere.crl"}, home=at(tmp_path)) is None


def make_dangling_link(path: Path) -> None:
    path.symlink_to(path.parent / "not-there-yet.pem")


def make_directory(path: Path) -> None:
    path.mkdir()


def make_empty(path: Path) -> None:
    path.write_bytes(b"")


def make_unreadable(path: Path) -> None:
    path.write_text(TEST_CA)
    path.chmod(0)


@pytest.mark.parametrize("make", [make_dangling_link, make_directory, make_empty, make_unreadable])
def test_anything_at_the_path_is_refused(
    tmp_path: Path, make: Callable[[Path], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dangling link's target can appear later; a directory or an empty file fails asyncpg's
    connection, still refused (fail closed); an unreadable file is refused unread."""
    (tmp_path / ".postgresql").mkdir()
    path = tmp_path / ".postgresql" / "root.crl"
    make(path)

    def no_reading(*args: object, **kwargs: object) -> Any:
        raise AssertionError("the rule must not open the file")

    with monkeypatch.context() as patched:
        patched.setattr("builtins.open", no_reading)
        problem = postgres_root_crl_problem({}, home=at(tmp_path))
    assert problem == REFUSED


@pytest.mark.parametrize("error", [RuntimeError, KeyError])
def test_no_home_directory_is_no_file(error: type[Exception]) -> None:
    # asyncpg's `_dot_postgresql_path` returns None then, and loads no file (273-278).
    def no_home() -> Path:
        raise error("no home")

    assert postgres_root_crl_problem({}, home=no_home) is None


def test_the_default_home_is_asyncpgs(home: Path) -> None:
    assert postgres_root_crl_problem({}) is None
    plant(home)
    assert postgres_root_crl_problem({}) == REFUSED


def test_without_home_both_read_the_password_databases_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """zara's S1: with `$HOME` unset `Path.home()` falls back to the password database's home
    directory (`pwd.getpwuid(os.getuid()).pw_dir`), for asyncpg and the rule alike; a rule that
    read `$HOME` alone would find no home and miss the file asyncpg loads."""
    directory = tmp_path / HOME_NAME
    path = plant(directory)
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.delenv("PGSSLCRL", raising=False)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(directory)))
    checked: list[str] = []
    lexists = os.path.lexists

    def spy(candidate: str) -> bool:
        checked.append(os.fspath(candidate))
        return lexists(candidate)

    with monkeypatch.context() as patched:
        patched.setattr(os.path, "lexists", spy)
        problem = postgres_root_crl_problem({})

    assert problem == REFUSED
    loaded = connect_utils._dot_postgresql_path("root.crl")
    assert loaded == path.resolve()
    assert [Path(candidate).resolve() for candidate in checked] == [loaded]


# ── `require_tls`, the one place every connecting path goes through ─────────────────────────


@pytest.mark.parametrize("environment", TLS)
def test_staging_and_production_refuse_the_file(environment: str, home: Path) -> None:
    require_tls(VERIFIED, environment)  # control: no file, no refusal
    plant(home)
    with pytest.raises(InsecureTransport) as refused:
        require_tls(VERIFIED, environment)

    assert str(refused.value) == REFUSED
    assert HOME_NAME not in str(refused.value) and SECRET not in str(refused.value)
    assert refused.value.__context__ is None


@pytest.mark.parametrize("environment", PLAIN)
def test_local_test_and_ci_keep_the_file(environment: str, home: Path) -> None:
    plant(home)
    require_tls(LOCAL, environment)
    with pytest.raises(InsecureTransport) as refused:  # the local-host rule still applies
        require_tls(VERIFIED, environment)
    assert str(refused.value) == POSTGRES_LOCAL_HOST_REFUSED


@pytest.mark.parametrize("environment", TLS)
def test_the_file_is_named_after_the_url_and_the_variables(
    environment: str, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Last in `require_tls`: after the URL, the key log and the other variables. `PGSSLCRL`
    stays unset here (the file's own rule would step aside for it), so each step shows the
    order: every one of these would also see the file."""
    plant(home)
    monkeypatch.setenv("SSLKEYLOGFILE", "/private/var/n13-canary/keys.log")
    monkeypatch.setenv("OPENSSL_CONF", "/private/var/n13-canary/openssl.cnf")
    steps = [
        (REMOTE, "SSLKEYLOGFILE", POSTGRES_VERIFY_FULL_REQUIRED),
        (VERIFIED, "SSLKEYLOGFILE", POSTGRES_KEY_LOG_REFUSED),
        (VERIFIED, "OPENSSL_CONF", POSTGRES_TLS_ENV_REFUSED.format(names="OPENSSL_CONF")),
        (VERIFIED, None, REFUSED),
    ]
    for url, then_unset, text in steps:
        with pytest.raises(InsecureTransport) as refused:
            require_tls(url, environment)
        assert str(refused.value) == text
        if then_unset is not None and url == VERIFIED:
            monkeypatch.delenv(then_unset)


@pytest.mark.parametrize("environment", TLS)
def test_an_empty_pgsslcrl_is_its_own_rules_refusal_first(
    environment: str, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Empty counts as unset for asyncpg (the file would load), and as set for N8's rule: that
    # rule names it first.
    plant(home)
    monkeypatch.setenv("PGSSLCRL", "")
    with pytest.raises(InsecureTransport) as refused:
        require_tls(VERIFIED, environment)
    assert str(refused.value) == POSTGRES_TLS_ENV_REFUSED.format(names="PGSSLCRL")


# ── Every entry point that connects ─────────────────────────────────────────────────────────


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
@pytest.mark.parametrize("entry", ENTRIES)
async def test_every_entry_refuses_the_file_before_its_engine(
    entry: str, environment: str, factories: None, home: Path
) -> None:
    plant(home)
    with pytest.raises(InsecureTransport) as refused:
        await ENTRIES[entry](VERIFIED, environment)

    assert str(refused.value) == REFUSED


@pytest.mark.anyio
@pytest.mark.parametrize("environment", PLAIN)
@pytest.mark.parametrize("entry", ENTRIES)
async def test_every_entry_reaches_its_engine_with_it_on_local_test_and_ci(
    entry: str, environment: str, factories: None, home: Path
) -> None:
    plant(home)
    with pytest.raises(Reached):
        await ENTRIES[entry](LOCAL, environment)


@pytest.mark.parametrize("environment", TLS)
def test_evalruns_entry_check_refuses_it(environment: Any, factories: None, home: Path) -> None:
    plant(home)
    with pytest.raises(InsecureTransport) as refused:
        require_markers([VERIFIED], environment, 1.0)
    assert str(refused.value) == REFUSED


@pytest.mark.parametrize("environment", TLS)
def test_the_preflight_refuses_it_before_any_connection(environment: str, home: Path) -> None:
    plant(home)
    code, text, targets = run_preflight_cli(environment)

    assert (code, targets) == (1, [])
    assert text == f"preflight refused: {REFUSED}\n"
    assert HOME_NAME not in text


# ── The API (`Settings._transport_errors`, from `create_app`) ───────────────────────────────


@pytest.mark.parametrize("environment", TLS)
def test_a_deployed_api_reports_the_file(
    environment: str, home: Path, deployed_process: pytest.MonkeyPatch
) -> None:
    settings = deployed_settings(environment)
    settings.require_deployed_settings()  # control
    plant(home)
    with pytest.raises(ValidationError) as refused:
        settings.require_deployed_settings()

    errors = [(str(e["loc"][0]), e["msg"]) for e in refused.value.errors(include_input=False)]
    assert errors == [("database_url", REFUSED)]
    assert HOME_NAME not in str(refused.value)


def test_a_staging_api_stops_in_create_app(
    home: Path, deployed_process: pytest.MonkeyPatch, factories: None
) -> None:
    plant(home)
    with pytest.raises(ValidationError) as refused:
        main.create_app(deployed_settings("staging"))

    assert [e["msg"] for e in refused.value.errors()] == [REFUSED]


@pytest.mark.parametrize("environment", PLAIN)
def test_a_plain_api_does_not_report_it(environment: str, home: Path) -> None:
    plant(home)
    make_settings(environment=environment).require_deployed_settings()
