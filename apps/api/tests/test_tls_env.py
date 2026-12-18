"""Ledger N8's follow-up (built 2026-12-18): outside local, test and ci no TLS variable of the
process's environment may weaken a database or Redis connection, or log its session keys.

- **Redis** (redis-py 8.1.0): its TLS context is `ssl.create_default_context()`, which reads
  `SSLKEYLOGFILE`, and through `load_default_certs` OpenSSL's `SSL_CERT_FILE` and `SSL_CERT_DIR`.
  `Settings._transport_errors` refuses them for the API (every Redis client the API builds comes
  from its URLs in `create_app`), and `cache purge` for itself.
- **Postgres** (asyncpg 0.32.0): beside `SSLKEYLOGFILE` (`tests/test_key_log.py`),
  `db.require_tls` refuses `PGSSLCRL` (its file's certificates become trusted CAs),
  `PGSSLMINPROTOCOLVERSION` (replaces asyncpg's TLS 1.2 floor) and `PGSSLMAXPROTOCOLVERSION`
  (caps the version), so every entry point of `test_key_log.ENTRIES` inherits it.
- **Both** (zara's review S1): `OPENSSL_CONF`, OpenSSL's configuration file, read once at process
  start; its `system_default` section changes every context (pinned in a subprocess). A deployed
  API's Settings report the database's rules too, so `create_app` names every problem at once.

Each library behaviour is pinned here without a network: if an upgrade changes it, the pin fails
and the rule's docstrings need a re-read (the rule stays). The certificates below are public
test certificates of two throwaway CAs whose keys were never committed; they are trusted nowhere.
Every refusal is fixed text naming variables, never a value. Expected texts are written out.
"""

import io
import ssl
import subprocess
import sys
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from asyncpg import connect_utils  # type: ignore[import-untyped]  # no stubs; read-only use
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.asyncio.connection import SSLConnection

from tests.cache.helpers import SHOP_A, FakeRedis, as_redis
from tests.conftest import make_settings
from tests.deployed import TLS_REDIS_URL, deployed_settings
from tests.test_key_log import ENTRIES, provision_urls, run_preflight_cli
from vectapilot_api import db, db_provision, main
from vectapilot_api.cache.cli import CacheCliSettings
from vectapilot_api.cache.cli import main as cache_main
from vectapilot_api.config import TLS_ENV_VARS
from vectapilot_api.db import InsecureTransport, require_markers, require_tls
from vectapilot_api.db_provision import ProvisionError, provision
from vectapilot_api.transport import (
    DEFAULT_CONTEXT_ENV_VARS,
    OPENSSL_CONFIG_ENV_VARS,
    POSTGRES_KEY_LOG_REFUSED,
    POSTGRES_LOCAL_HOST_REFUSED,
    POSTGRES_TLS_ENV_REFUSED,
    POSTGRES_TLS_ENV_VARS,
    POSTGRES_VERIFY_FULL_REQUIRED,
    REDIS_TLS_ENV_REFUSED,
    REDIS_TLS_ENV_VARS,
    REDIS_TLS_REQUIRED,
    postgres_tls_env_problem,
    redis_tls_env_problem,
    variables_set,
)

PLAIN: Final = ("local", "test", "ci")
TLS: Final = ("staging", "production")
CANARY: Final = "/private/var/n8-canary-tls/dev-laptop.pem"
"""A value that must never appear in a refusal: a path can name a person or a machine."""
SECRET: Final = "canary-pw-n8b-0123456789abcdef-xyz"  # noqa: S105 (a test canary)
REMOTE: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@db-n8.internal:25060/vectapilot"
VERIFIED: Final = REMOTE + "?ssl=verify-full"
LOCAL: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@127.0.0.1:5432/vectapilot"
DEFAULT_CONTEXT: Final = ("SSL_CERT_FILE", "SSL_CERT_DIR", "SSLKEYLOGFILE")
REDIS_VARIABLES: Final = ("SSL_CERT_FILE", "SSL_CERT_DIR", "SSLKEYLOGFILE", "OPENSSL_CONF")
POSTGRES_VARIABLES: Final = (
    "PGSSLCRL",
    "PGSSLMINPROTOCOLVERSION",
    "PGSSLMAXPROTOCOLVERSION",
    "OPENSSL_CONF",
)
EVERY_VARIABLE: Final = (*DEFAULT_CONTEXT, *POSTGRES_VARIABLES)

TEST_CA: Final = """-----BEGIN CERTIFICATE-----
MIIC5DCCAcygAwIBAgIJAPdGhvpIfW4sMA0GCSqGSIb3DQEBCwUAMB4xHDAaBgNV
BAMME044IFRlc3QgQXR0YWNrZXIgQ0EwIBcNMjYxMjE4MDU1NjI2WhgPMjEyNjEx
MjQwNTU2MjZaMB4xHDAaBgNVBAMME044IFRlc3QgQXR0YWNrZXIgQ0EwggEiMA0G
CSqGSIb3DQEBAQUAA4IBDwAwggEKAoIBAQCW+tdfNc2OYUODLJE9pn2z3T8/AJf3
mLX4EQbumYe5h+nocPJDX33anheNV1viO2v9Gsf8LOdeSGO45Wv2MHUqGHqt5NdM
FeRMt6wG5b0pL248OMglIF5+1X6I9FwKyF/9cXzigiov/TJiG2g4dgWKmZernaqj
ZP0f8JAv4O7TLOhtORuLzOyAWUkTXeuzn1be65b+BualUFS+DTz/7TygZv0gzbGJ
/71u6i2Awhihb9B0fG7GD4wnfPkzDXAwDn/J2JIiKsrpcJ8aoYMd84UORTah6A8P
LhHFvNIA8TVhzvdQie68akRKyKqY+e5S/p98cQgw3PZnXZjV1PBn5oVRAgMBAAGj
IzAhMA8GA1UdEwEB/wQFMAMBAf8wDgYDVR0PAQH/BAQDAgEGMA0GCSqGSIb3DQEB
CwUAA4IBAQAaId4o3eTyxJdofOKobB5atALRMj4fMbB1pbdf9wync9JiLQsAhUsL
VM/ECjHudn/GZmNEYgv86ShvEGTxzc3Kd+tPjSXMUacN7Cb65rH0rW/r4N0nLLWS
vK6MDwoGddojkXKYn0B/ObbKVynt4qf69FWh5UTBIA0jpJGtZc84fQY/rzkBKn5w
hKAPThgkANBOmOsuvKeB7yu+KWz3Er4KnIGWpJXXkqt+sw+KYq82X9HLJ7HMtPFl
Z5y/8OE03PDyYNYehs0rF8XJkNsqkJfxKZP90JRZh6JWV2A9tMFrfMLjI1QNJa0P
h+XiBySGaP50wCu/YigDL6QpnQJtDHHB
-----END CERTIFICATE-----
"""
"""A CA nobody should trust (CN "N8 Test Attacker CA", CA:TRUE, valid to 2126)."""
PROVIDER_CA: Final = """-----BEGIN CERTIFICATE-----
MIIC5DCCAcygAwIBAgIJALsSY8JzgU7DMA0GCSqGSIb3DQEBCwUAMB4xHDAaBgNV
BAMME044IFRlc3QgUHJvdmlkZXIgQ0EwIBcNMjYxMjE4MDYwMDM5WhgPMjEyNjEx
MjQwNjAwMzlaMB4xHDAaBgNVBAMME044IFRlc3QgUHJvdmlkZXIgQ0EwggEiMA0G
CSqGSIb3DQEBAQUAA4IBDwAwggEKAoIBAQClhXbgbzmwtGEvtOccPS8m5EFr0YKS
1IgixmHFCIFcdnCjehaxGejoO0KNXeV9Mx9Ip0xZ0cpchLM6eJzycFOF3dvcJR4e
GH5C4tS1KogVuVYFXPBV6ySKBhL1GbFZEbVmZSfye+6adzi8Zc399XkVl5dRrcFD
WLgVNT/BuLdENZ1nmflkXcb2Qus5KhSh8ajTZCue7+g83yZ8o1wsGTpJ6TNqS4BH
0Nat9+c70W38TOOThTbCXvdhLPXLfcU3LW3cw6pKb7vlHjNqcVt0jT+XJiBqMDqH
AljMXUb8iwjsEPduyoTrzrQD0jAVy22/hTcpwG8xyBPlNkYupIw9LhklAgMBAAGj
IzAhMA8GA1UdEwEB/wQFMAMBAf8wDgYDVR0PAQH/BAQDAgEGMA0GCSqGSIb3DQEB
CwUAA4IBAQBLLQE5fE/kj8MzcL1VJUBcrHGgAgpoEz8mbA05fHUygbxmbgU7Tlg1
uURr+b0IN8ejM5A/lA20ufv2ltN7REay4cYHQtxMoLFsC7rqIyEIi2ZAMGk9lXWn
yjFhwRzuGVExot54tDydM9JyTfwH3NwKngwYO8koEQy+Kqq1xXI2r+1Uq0s6mzdp
f7SVSIC8/uPvOzAT7AZ/JnOOrGxWkuu+snBq8WBqtxzBXyx768GNECEFY/pbqe4c
cnxxDZN2K4jYJ/mLZ7QuKR24c11DqdqoGQV5WpD67HsJh6hNqFW421nSguGTugWR
a52d19QI3pg/ku1ot1Gsr78EhfZX/uxS
-----END CERTIFICATE-----
"""
"""The stand-in for the database provider's CA in `PGSSLROOTCERT` (CN "N8 Test Provider CA")."""


class Reached(Exception):
    """An engine factory was called: the transport check let the process through."""


def reached(*args: object, **kwargs: object) -> Any:
    raise Reached


@pytest.fixture
def factories(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every module that builds an engine itself: building one raises `Reached`."""
    for module in (db, db_provision):
        monkeypatch.setattr(module, "create_async_engine", reached)


@pytest.fixture
def clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """None of the variables under test (nor the key log, nor asyncpg's root CA) is set."""
    for name in (*EVERY_VARIABLE, "PGSSLROOTCERT"):
        monkeypatch.delenv(name, raising=False)
    yield monkeypatch


def subjects(context: ssl.SSLContext) -> set[str]:
    """The common names of the CAs `context` trusts (loaded eagerly, from files)."""
    cas: list[dict[str, Any]] = context.get_ca_certs()  # typeshed's value type is a union
    return {
        value for ca in cas for rdn in ca["subject"] for key, value in rdn if key == "commonName"
    }


# ── The pure rules ──────────────────────────────────────────────────────────────────────────


def test_the_variables_are_written_out() -> None:
    assert DEFAULT_CONTEXT_ENV_VARS == DEFAULT_CONTEXT
    assert REDIS_TLS_ENV_VARS == REDIS_VARIABLES
    assert POSTGRES_TLS_ENV_VARS == POSTGRES_VARIABLES
    assert OPENSSL_CONFIG_ENV_VARS == ("OPENSSL_CONF",)
    assert TLS_ENV_VARS is DEFAULT_CONTEXT_ENV_VARS  # the providers' rule: one tuple, not a copy


@pytest.mark.parametrize(
    ("environ", "found"),
    [
        ({}, []),
        ({"SSL_CERT_DIR": CANARY, "SSL_CERT_FILE": ""}, ["SSL_CERT_FILE", "SSL_CERT_DIR"]),
        ({"ssl_cert_file": CANARY, "SSL_CERT_FILE_X": CANARY}, []),  # the exact name only
    ],
)
def test_variables_set_names_the_set_ones_in_order(
    environ: dict[str, str], found: list[str]
) -> None:
    assert variables_set(environ, DEFAULT_CONTEXT) == found


@pytest.mark.parametrize("name", REDIS_VARIABLES)
@pytest.mark.parametrize("value", [CANARY, ""])  # empty is refused too (fail closed)
def test_the_redis_rule_refuses_each_variable_naming_no_value(name: str, value: str) -> None:
    problem = redis_tls_env_problem({name: value})

    assert problem == (
        f"{name} must not be set on this environment, empty included: they change redis-py's"
        " TLS context (they replace the trust store, write the TLS session keys or change"
        " OpenSSL's TLS settings) (M10 ledger N8): unset them"
    )
    assert CANARY not in problem


@pytest.mark.parametrize("name", POSTGRES_VARIABLES)
@pytest.mark.parametrize("value", [CANARY, ""])
def test_the_postgres_rule_refuses_each_variable_naming_no_value(name: str, value: str) -> None:
    problem = postgres_tls_env_problem({name: value})

    assert problem == (
        f"{name} must not be set on this environment, empty included: they change asyncpg's"
        " verify-full context (a CRL file's certificates become trusted CAs; the TLS versions or"
        " ciphers change) (M10 ledger N8): unset them"
    )
    assert CANARY not in problem


def test_each_rule_names_every_variable_set_and_no_other() -> None:
    every = dict.fromkeys(EVERY_VARIABLE, CANARY)

    assert redis_tls_env_problem(every) == REDIS_TLS_ENV_REFUSED.format(
        names="SSL_CERT_FILE, SSL_CERT_DIR, SSLKEYLOGFILE, OPENSSL_CONF"
    )
    assert postgres_tls_env_problem(every) == POSTGRES_TLS_ENV_REFUSED.format(
        names="PGSSLCRL, PGSSLMINPROTOCOLVERSION, PGSSLMAXPROTOCOLVERSION, OPENSSL_CONF"
    )
    # They share only OPENSSL_CONF; neither reads asyncpg's root CA (the trust anchor itself).
    others = {"PGSSLROOTCERT": CANARY, "PGSSLMODE": "disable", "PGSSLNEGOTIATION": "direct"}
    postgres_only = dict.fromkeys(("PGSSLCRL", "PGSSLMINPROTOCOLVERSION"), CANARY)
    assert redis_tls_env_problem(postgres_only | others) is None
    assert postgres_tls_env_problem(dict.fromkeys(DEFAULT_CONTEXT, CANARY) | others) is None


# ── The libraries: why each variable is refused (no network) ────────────────────────────────


def redis_context() -> ssl.SSLContext:
    """The context redis-py builds for a rediss:// connection with our URL's defaults."""
    return SSLConnection(host="valkey-n8.internal").ssl_context.get()


def test_redis_py_verifies_by_default(clean: pytest.MonkeyPatch) -> None:
    # The baseline the variables change: certificate and host name checked.
    context = redis_context()
    assert (context.verify_mode, context.check_hostname) == (ssl.CERT_REQUIRED, True)
    assert context.keylog_filename is None


def test_redis_py_writes_the_session_keys_where_the_key_log_says(
    clean: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    keys = tmp_path / "keys.log"
    clean.setenv("SSLKEYLOGFILE", str(keys))
    assert redis_context().keylog_filename == str(keys)


def test_redis_py_trusts_a_ca_named_by_ssl_cert_file(
    clean: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bundle = tmp_path / "planted.pem"
    bundle.write_text(TEST_CA)
    assert "N8 Test Attacker CA" not in subjects(redis_context())

    clean.setenv("SSL_CERT_FILE", str(bundle))
    assert "N8 Test Attacker CA" in subjects(redis_context())


def test_redis_py_loads_openssls_default_paths_which_read_both_variables(
    clean: pytest.MonkeyPatch,
) -> None:
    """`SSL_CERT_DIR` is looked up lazily, at verification, so no loaded list shows it: pinned by
    the call (`load_default_certs` -> `set_default_verify_paths`) and OpenSSL's names. A
    handshake against a planted hashed directory was measured by hand (2026-12-18)."""
    calls: list[ssl.SSLContext] = []
    original = ssl.SSLContext.set_default_verify_paths

    def spy(self: ssl.SSLContext) -> None:
        calls.append(self)
        original(self)

    clean.setattr(ssl.SSLContext, "set_default_verify_paths", spy)
    context = redis_context()

    assert calls == [context]
    paths = ssl.get_default_verify_paths()
    assert (paths.openssl_cafile_env, paths.openssl_capath_env) == ("SSL_CERT_FILE", "SSL_CERT_DIR")


def asyncpg_context() -> ssl.SSLContext:
    """asyncpg's context for `ssl=verify-full` (what our URL rule pins), as SQLAlchemy calls it:
    keyword arguments, no dsn."""
    _, params = connect_utils._parse_connect_dsn_and_args(
        dsn=None,
        host="db-n8.internal",
        port=25060,
        user="vectapilot",
        password=SECRET,
        passfile=None,
        database="vectapilot",
        ssl="verify-full",
        service=None,
        servicefile=None,
        direct_tls=None,
        server_settings=None,
        target_session_attrs=None,
        krbsrvname=None,
        gsslib=None,
    )
    context: ssl.SSLContext = params.ssl
    return context


@pytest.fixture
def provider_root(clean: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    """The provider's CA in `PGSSLROOTCERT`, and a HOME without `~/.postgresql`."""
    root = tmp_path / "provider-ca.pem"
    root.write_text(PROVIDER_CA)
    clean.setenv("HOME", str(tmp_path))
    clean.setenv("PGSSLROOTCERT", str(root))
    return clean


def test_asyncpg_trusts_only_the_root_and_floors_at_tls_1_2_by_default(
    provider_root: pytest.MonkeyPatch,
) -> None:
    context = asyncpg_context()
    assert subjects(context) == {"N8 Test Provider CA"}
    assert (context.verify_mode, context.check_hostname) == (ssl.CERT_REQUIRED, True)
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert context.maximum_version == ssl.TLSVersion.MAXIMUM_SUPPORTED


def test_asyncpg_trusts_the_certificates_of_a_crl_file(
    provider_root: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # `load_verify_locations(cafile=PGSSLCRL)`: a CA in the file is trusted beside the root. With
    # a CRL that CA signed in the same file, a handshake to that CA's certificate for the
    # database's host name succeeded under verify-full (measured by hand, 2026-12-18).
    crl = tmp_path / "planted.crl"
    crl.write_text(TEST_CA)
    provider_root.setenv("PGSSLCRL", str(crl))

    context = asyncpg_context()
    assert subjects(context) == {"N8 Test Provider CA", "N8 Test Attacker CA"}
    assert context.verify_flags & ssl.VERIFY_CRL_CHECK_CHAIN


def test_asyncpg_replaces_its_tls_floor_from_the_environment(
    provider_root: pytest.MonkeyPatch,
) -> None:
    provider_root.setenv("PGSSLMINPROTOCOLVERSION", "TLSv1")
    with warnings.catch_warnings():  # Python warns about the deprecated version: that is the point
        warnings.simplefilter("ignore", DeprecationWarning)
        context = asyncpg_context()
    assert context.minimum_version == ssl.TLSVersion.TLSv1


def test_openssls_security_level_still_refuses_tls_1_0_and_1_1_today(
    provider_root: pytest.MonkeyPatch,
) -> None:
    # Why the floor's removal is not a downgrade today (the rule stays: it is the only floor of
    # ours): with both variables at TLS 1.0-1.1, OpenSSL has no protocol to offer.
    provider_root.setenv("PGSSLMINPROTOCOLVERSION", "TLSv1")
    provider_root.setenv("PGSSLMAXPROTOCOLVERSION", "TLSv1.1")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        context = asyncpg_context()
    tls = context.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), server_hostname="db-n8.internal")
    with pytest.raises(ssl.SSLError) as refused:
        tls.do_handshake()
    assert refused.value.reason == "NO_PROTOCOLS_AVAILABLE"
    assert context.security_level >= 2


def test_asyncpg_caps_the_tls_version_from_the_environment(
    provider_root: pytest.MonkeyPatch,
) -> None:
    provider_root.setenv("PGSSLMAXPROTOCOLVERSION", "TLSv1.2")  # TLS 1.3 off
    assert asyncpg_context().maximum_version == ssl.TLSVersion.TLSv1_2


PROBE: Final = """
from asyncpg import connect_utils
from redis.asyncio.connection import SSLConnection

redis = SSLConnection(host="valkey-n8.internal").ssl_context.get()
_, params = connect_utils._parse_connect_dsn_and_args(
    dsn=None, host="db-n8.internal", port=25060, user="u", password="p", passfile=None,
    database="d", ssl="verify-full", service=None, servicefile=None, direct_tls=None,
    server_settings=None, target_session_attrs=None, krbsrvname=None, gsslib=None,
)
print(int(redis.maximum_version), int(params.ssl.maximum_version))
"""
"""Both clients' contexts, built in a fresh process: OpenSSL reads `OPENSSL_CONF` once, at start."""
CAPPED_CONF: Final = """openssl_conf = openssl_init
[openssl_init]
ssl_conf = ssl_sect
[ssl_sect]
system_default = system_default_sect
[system_default_sect]
MaxProtocol = TLSv1.2
"""


def probe(tmp_path: Path, conf: Path | None) -> str:
    """`PROBE` in `python -I` with only what it needs: no network, no inherited variable."""
    root = tmp_path / "provider-ca.pem"
    root.write_text(PROVIDER_CA)
    environ = {"HOME": str(tmp_path), "PGSSLROOTCERT": str(root)}
    if conf is not None:
        environ["OPENSSL_CONF"] = str(conf)
    done = subprocess.run(  # noqa: S603 (this interpreter, a fixed script)
        [sys.executable, "-I", "-c", PROBE],
        env=environ,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return done.stdout.strip()


def test_openssl_conf_caps_the_tls_version_of_both_clients(tmp_path: Path) -> None:
    """zara's S1, measured: the configuration's `system_default` section reaches redis-py's
    `create_default_context()` and asyncpg's verify-full context alike (771 is TLS 1.2, -1 no
    cap). A CA file in it did not plant a CA (her measurement): today a version and cipher change,
    the reason `PGSSLMAXPROTOCOLVERSION` is refused too."""
    conf = tmp_path / "openssl.cnf"
    conf.write_text(CAPPED_CONF)

    assert probe(tmp_path, None) == "-1 -1"
    assert probe(tmp_path, conf) == "771 771"


# ── Postgres: `require_tls`, the one place ──────────────────────────────────────────────────


@pytest.mark.parametrize("name", POSTGRES_VARIABLES)
@pytest.mark.parametrize("value", [CANARY, ""])
@pytest.mark.parametrize("environment", TLS)
def test_staging_and_production_refuse_each_postgres_variable(
    environment: str, value: str, name: str, clean: pytest.MonkeyPatch
) -> None:
    clean.setenv(name, value)
    with pytest.raises(InsecureTransport) as refused:
        require_tls(VERIFIED, environment)

    assert str(refused.value) == POSTGRES_TLS_ENV_REFUSED.format(names=name)
    assert CANARY not in str(refused.value) and SECRET not in str(refused.value)
    assert refused.value.__context__ is None


@pytest.mark.parametrize("environment", PLAIN)
def test_local_test_and_ci_keep_the_postgres_variables(
    environment: str, clean: pytest.MonkeyPatch
) -> None:
    for name in POSTGRES_VARIABLES:
        clean.setenv(name, CANARY)
    require_tls(LOCAL, environment)
    with pytest.raises(InsecureTransport) as refused:  # the local-host rule still applies
        require_tls(VERIFIED, environment)
    assert str(refused.value) == POSTGRES_LOCAL_HOST_REFUSED


@pytest.mark.parametrize("environment", TLS)
def test_the_url_then_the_key_log_are_named_first(
    environment: str, clean: pytest.MonkeyPatch
) -> None:
    clean.setenv("PGSSLCRL", CANARY)
    clean.setenv("SSLKEYLOGFILE", CANARY)
    with pytest.raises(InsecureTransport) as refused:
        require_tls(REMOTE, environment)
    assert str(refused.value) == POSTGRES_VERIFY_FULL_REQUIRED
    with pytest.raises(InsecureTransport) as refused:
        require_tls(VERIFIED, environment)
    assert str(refused.value) == POSTGRES_KEY_LOG_REFUSED


@pytest.mark.parametrize("environment", TLS)
def test_the_redis_variables_are_not_the_databases(
    environment: str, clean: pytest.MonkeyPatch
) -> None:
    # asyncpg never loads the default verify paths (test_key_log): no refusal for the database.
    clean.setenv("SSL_CERT_FILE", CANARY)
    clean.setenv("SSL_CERT_DIR", CANARY)
    require_tls(VERIFIED, environment)


# ── Postgres: every entry point that connects ───────────────────────────────────────────────

POSTGRES_ALL: Final = POSTGRES_TLS_ENV_REFUSED.format(
    names="PGSSLCRL, PGSSLMINPROTOCOLVERSION, PGSSLMAXPROTOCOLVERSION, OPENSSL_CONF"
)


def set_postgres_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in POSTGRES_VARIABLES:
        monkeypatch.setenv(name, CANARY)


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
@pytest.mark.parametrize("entry", ENTRIES)
async def test_every_entry_refuses_the_postgres_variables_before_its_engine(
    entry: str, environment: str, factories: None, clean: pytest.MonkeyPatch
) -> None:
    set_postgres_variables(clean)
    with pytest.raises(InsecureTransport) as refused:
        await ENTRIES[entry](VERIFIED, environment)

    assert str(refused.value) == POSTGRES_ALL
    assert CANARY not in str(refused.value)


@pytest.mark.anyio
@pytest.mark.parametrize("environment", PLAIN)
@pytest.mark.parametrize("entry", ENTRIES)
async def test_every_entry_reaches_its_engine_with_them_on_local_test_and_ci(
    entry: str, environment: str, factories: None, clean: pytest.MonkeyPatch
) -> None:
    set_postgres_variables(clean)
    with pytest.raises(Reached):
        await ENTRIES[entry](LOCAL, environment)


@pytest.mark.parametrize("environment", TLS)
def test_evalruns_entry_check_refuses_them(
    environment: Any, factories: None, clean: pytest.MonkeyPatch
) -> None:
    set_postgres_variables(clean)
    with pytest.raises(InsecureTransport) as refused:
        require_markers([VERIFIED], environment, 1.0)
    assert str(refused.value) == POSTGRES_ALL


@pytest.mark.parametrize("environment", PLAIN)
def test_evalruns_entry_check_reaches_its_engine_on_local_test_and_ci(
    environment: Any, factories: None, clean: pytest.MonkeyPatch
) -> None:
    set_postgres_variables(clean)
    with pytest.raises(Reached):
        require_markers([LOCAL], environment, 1.0)


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
async def test_provisioning_refuses_them_before_connecting(
    environment: str, factories: None, clean: pytest.MonkeyPatch
) -> None:
    set_postgres_variables(clean)
    with pytest.raises(ProvisionError) as refused:
        await provision(*provision_urls(environment), environment)
    assert str(refused.value) == POSTGRES_ALL
    assert refused.value.__context__ is None


@pytest.mark.anyio
@pytest.mark.parametrize("environment", PLAIN)
async def test_provisioning_reaches_its_engine_on_local_test_and_ci(
    environment: str, factories: None, clean: pytest.MonkeyPatch
) -> None:
    set_postgres_variables(clean)
    with pytest.raises(Reached):
        await provision(*provision_urls(environment), environment)


@pytest.mark.parametrize("environment", TLS)
def test_the_preflight_refuses_them_before_any_connection(
    environment: str, clean: pytest.MonkeyPatch
) -> None:
    set_postgres_variables(clean)
    code, text, targets = run_preflight_cli(environment)

    assert (code, targets) == (1, [])
    assert text == f"preflight refused: {POSTGRES_ALL}\n"
    assert CANARY not in text


@pytest.mark.parametrize("environment", PLAIN)
def test_the_preflight_runs_with_them_on_local_test_and_ci(
    environment: str, clean: pytest.MonkeyPatch
) -> None:
    set_postgres_variables(clean)
    code, _, targets = run_preflight_cli(environment)
    assert (code, [target.environment for target in targets]) == (0, [environment])


# ── The API (`Settings._transport_errors`, from `create_app`): Redis' rule and the database's ─


def redis_refusals(settings: Any) -> list[tuple[str, str]]:
    with pytest.raises(ValidationError) as refused:
        settings.require_deployed_settings()
    assert CANARY not in str(refused.value)
    return [(str(e["loc"][0]), e["msg"]) for e in refused.value.errors(include_input=False)]


def redis_text(name: str) -> str:
    return REDIS_TLS_ENV_REFUSED.format(names=name)


def postgres_text(name: str) -> str:
    return POSTGRES_TLS_ENV_REFUSED.format(names=name)


API_REFUSALS: Final[dict[str, list[tuple[str, str]]]] = {
    "SSL_CERT_FILE": [("environment", redis_text("SSL_CERT_FILE"))],
    "SSL_CERT_DIR": [("environment", redis_text("SSL_CERT_DIR"))],
    "SSLKEYLOGFILE": [
        ("database_url", POSTGRES_KEY_LOG_REFUSED),
        ("environment", redis_text("SSLKEYLOGFILE")),
    ],
    "OPENSSL_CONF": [
        ("database_url", postgres_text("OPENSSL_CONF")),
        ("environment", redis_text("OPENSSL_CONF")),
    ],
    "PGSSLCRL": [("database_url", postgres_text("PGSSLCRL"))],
    "PGSSLMINPROTOCOLVERSION": [("database_url", postgres_text("PGSSLMINPROTOCOLVERSION"))],
    "PGSSLMAXPROTOCOLVERSION": [("database_url", postgres_text("PGSSLMAXPROTOCOLVERSION"))],
}
"""What a deployed API's Settings report for each variable alone: the database's rules (key log,
then the others), then Redis'. Written out."""


def test_the_api_table_covers_every_variable() -> None:
    assert set(API_REFUSALS) == {*EVERY_VARIABLE}


@pytest.mark.parametrize("name", API_REFUSALS)
@pytest.mark.parametrize("value", [CANARY, ""])
@pytest.mark.parametrize("environment", TLS)
def test_a_deployed_api_refuses_each_variable(
    environment: str, value: str, name: str, deployed_process: pytest.MonkeyPatch
) -> None:
    # Built first: production's provider rule refuses the default context's names at construction
    # already (`config.TLS_ENV_VARS`); these rules hold on staging, which runs the fakes.
    settings = deployed_settings(environment, cache_redis_url=TLS_REDIS_URL)
    deployed_process.setenv(name, value)

    assert redis_refusals(settings) == API_REFUSALS[name]


@pytest.mark.parametrize("environment", TLS)
def test_a_deployed_api_names_every_variable_at_once(
    environment: str, deployed_process: pytest.MonkeyPatch
) -> None:
    settings = deployed_settings(environment)
    for name in EVERY_VARIABLE:
        deployed_process.setenv(name, CANARY)

    assert redis_refusals(settings) == [
        ("database_url", POSTGRES_KEY_LOG_REFUSED),
        ("database_url", POSTGRES_ALL),
        (
            "environment",
            redis_text("SSL_CERT_FILE, SSL_CERT_DIR, SSLKEYLOGFILE, OPENSSL_CONF"),
        ),
    ]


@pytest.mark.parametrize("environment", TLS)
def test_the_redis_variables_follow_the_url_rules(
    environment: str, deployed_process: pytest.MonkeyPatch
) -> None:
    settings = deployed_settings(environment, redis_url=f"redis://:{SECRET}@valkey:6379/0")
    deployed_process.setenv("SSL_CERT_DIR", CANARY)

    assert redis_refusals(settings) == [
        ("redis_url", REDIS_TLS_REQUIRED.format(setting="redis_url")),
        ("environment", redis_text("SSL_CERT_DIR")),
    ]


@pytest.mark.parametrize("environment", PLAIN)
def test_local_test_and_ci_keep_the_tls_variables(
    environment: str, clean: pytest.MonkeyPatch
) -> None:
    for name in EVERY_VARIABLE:
        clean.setenv(name, CANARY)
    make_settings(environment=environment).require_deployed_settings()


@pytest.mark.parametrize("name", API_REFUSALS)
def test_a_staging_api_stops_in_create_app_before_any_client(
    name: str, deployed_process: pytest.MonkeyPatch, factories: None
) -> None:
    deployed_process.setenv(name, CANARY)
    with pytest.raises(ValidationError) as refused:
        main.create_app(deployed_settings("staging"))

    assert [e["msg"] for e in refused.value.errors()] == [text for _, text in API_REFUSALS[name]]
    assert CANARY not in str(refused.value)


@pytest.mark.parametrize("environment", PLAIN)
def test_a_local_api_reaches_its_engine_with_them(
    environment: str, factories: None, clean: pytest.MonkeyPatch
) -> None:
    # OPENSSL_CONF set now changes nothing: OpenSSL read it when this process started.
    for name in EVERY_VARIABLE:
        clean.setenv(name, CANARY)
    app = main.create_app(make_settings(environment=environment))
    with pytest.raises(Reached), TestClient(app):
        pass  # pragma: no cover (startup raises)


# ── Redis: `cache purge` ────────────────────────────────────────────────────────────────────

TLS_CACHE_URL: Final = "rediss://:not-a-real-secret@cache.internal:25061/0"
TLS_LIMITER_URL: Final = "rediss://:not-a-real-secret@limiter.internal:25061/0"


def purge(environment: str, cache_url: str, limiter_url: str) -> tuple[int, str, list[Any]]:
    fake = FakeRedis()
    out, err = io.StringIO(), io.StringIO()
    cli = CacheCliSettings(
        _env_file=None, environment=environment, cache_redis_url=cache_url, redis_url=limiter_url
    )
    code = cache_main(
        ["purge", "--business", SHOP_A, "--dry-run"],
        settings=lambda: cli,
        connect=lambda url, timeout: as_redis(fake),
        out=out,
        err=err,
    )
    return code, err.getvalue(), fake.calls


@pytest.mark.parametrize("name", REDIS_VARIABLES)
@pytest.mark.parametrize("value", [CANARY, ""])
@pytest.mark.parametrize("environment", TLS)
def test_a_deployed_purge_refuses_each_redis_variable_before_connecting(
    environment: str, value: str, name: str, clean: pytest.MonkeyPatch
) -> None:
    clean.setenv(name, value)
    code, err, calls = purge(environment, TLS_CACHE_URL, TLS_LIMITER_URL)

    assert (code, calls) == (1, [])
    assert err == f"cache purge refused: {REDIS_TLS_ENV_REFUSED.format(names=name)}\n"
    assert CANARY not in err


@pytest.mark.parametrize("environment", TLS)
def test_a_deployed_purge_names_the_url_first(environment: str, clean: pytest.MonkeyPatch) -> None:
    clean.setenv("SSLKEYLOGFILE", CANARY)
    code, err, _ = purge(environment, "redis://cache.internal:6379/0", TLS_LIMITER_URL)

    assert code == 1
    assert err == f"cache purge refused: {REDIS_TLS_REQUIRED.format(setting='cache_redis_url')}\n"


@pytest.mark.parametrize("environment", PLAIN)
def test_a_local_purge_runs_with_them(environment: str, clean: pytest.MonkeyPatch) -> None:
    for name in REDIS_VARIABLES:
        clean.setenv(name, CANARY)
    code, err, _ = purge(environment, "redis://redis-cache:6379/0", "redis://redis:6379/0")
    assert (code, err) == (0, "")
