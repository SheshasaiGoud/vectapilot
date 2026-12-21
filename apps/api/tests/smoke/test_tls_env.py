"""Ledger N12 (zara's review of N8's follow-up, built 2026-12-21): outside local, test and ci the
deploy smoke refuses `SSL_CERT_FILE`, `SSL_CERT_DIR` and `OPENSSL_CONF` in its environment.

Its client passes `trust_env=False`, so httpx2 never reads the first two itself, but on Linux
(PR 14's runner) truststore loads OpenSSL's default verify paths (`truststore/_openssl.py:36-38`),
which those two replace, and OpenSSL applies `OPENSSL_CONF` to every context: a planted CA could
fake a green smoke. `SSLKEYLOGFILE` is not refused: only `ssl.create_default_context()` copies it
into a context, and the smoke's client never builds one (pinned below). Every refusal is exit 2
with one `deploy smoke: refused: ...` line naming variables, never a value, before any request.
Expected texts are written out.
"""

import os
import ssl
from pathlib import Path
from typing import Final

import pytest
import truststore._openssl as truststore_openssl

from tests.smoke.stack import LOCAL_STAFF, LOCAL_WIDGET, HostRouter, argv, no_provider_keys
from tests.smoke.test_target import committed
from tests.test_tls_env import subjects
from tests.tls_certs import TEST_CA
from vectapilot_api.smoke import cli
from vectapilot_api.smoke.target import (
    PROVIDER_KEYS,
    SMOKE_TLS_ENV_REFUSED,
    SMOKE_TLS_ENV_VARS,
    tls_env_problem,
)

VARIABLES: Final = ("SSL_CERT_FILE", "SSL_CERT_DIR", "OPENSSL_CONF")
CANARY: Final = "/private/var/n12-canary/runner-ca.pem"
"""A value that must never appear in a refusal (a path can name a machine)."""
PLAIN: Final = ("local", "test", "ci")


def refusal(*names: str) -> str:
    return (
        f"deploy smoke: refused: {', '.join(names)} must not be set when --environment is not"
        " local, test or ci, empty included: on Linux the smoke's HTTPS client trusts a CA they"
        " name and applies OpenSSL's configuration, so a green smoke could be faked (M10 ledger"
        " N12): unset them"
    )


def run(
    args: list[str], environ: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> tuple[int, list[str], list[str], str]:
    transport = HostRouter({})
    code = cli.main(
        args, transport=transport, environ=no_provider_keys() | environ, templates=committed
    )
    text = capsys.readouterr().out
    return code, text.splitlines(), transport.hosts, text


# ── The rule's parts, written out ───────────────────────────────────────────────────────────


def test_the_variables_and_text_are_written_out() -> None:
    assert SMOKE_TLS_ENV_VARS == VARIABLES
    assert "SSLKEYLOGFILE" not in SMOKE_TLS_ENV_VARS
    assert f"deploy smoke: refused: {SMOKE_TLS_ENV_REFUSED.format(names='X')}" == refusal("X")


# ── The libraries: why these three, and why not the key log (no network) ───────────────────


def test_truststores_linux_path_trusts_a_ca_named_by_ssl_cert_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """truststore's OpenSSL backend (Linux) loads `ssl.get_default_verify_paths()`, which reads
    `SSL_CERT_FILE`: run here directly (this Mac's truststore uses the Security framework)."""
    planted = tmp_path / "planted.pem"
    planted.write_text(TEST_CA)
    monkeypatch.setenv("SSL_CERT_FILE", str(planted))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with truststore_openssl._configure_context(context):
        assert "N8 Test Attacker CA" in subjects(context)


def test_openssls_default_dir_comes_from_ssl_cert_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))
    assert ssl.get_default_verify_paths().openssl_capath_env == "SSL_CERT_DIR"
    assert ssl.get_default_verify_paths().capath == str(tmp_path)


def test_the_smokes_client_never_writes_a_key_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Why `SSLKEYLOGFILE` is not refused: `create_default_context()` copies it (the control), the
    smoke's client (httpx2, `trust_env=False`: a `truststore.SSLContext`) does not."""
    keys = tmp_path / "keys.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(keys))
    with cli.smoke_client(None) as client:
        context = client._transport._pool._ssl_context  # type: ignore[attr-defined]
    assert type(context).__module__ == "truststore._api"
    assert context.keylog_filename is None
    assert not keys.exists()
    # The control, last (setting a key log creates the file): the default context copies it.
    assert ssl.create_default_context().keylog_filename == str(keys)
    assert keys.exists()


# ── The pure rule ───────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", VARIABLES)
@pytest.mark.parametrize("value", [CANARY, ""], ids=["set", "empty"])
def test_staging_refuses_each_variable_naming_no_value(name: str, value: str) -> None:
    problem = tls_env_problem("staging", {name: value})
    assert f"deploy smoke: refused: {problem}" == refusal(name)
    assert CANARY not in (problem or "")


def test_every_variable_set_is_named_in_order() -> None:
    environ = dict.fromkeys(reversed(VARIABLES), CANARY)
    assert f"deploy smoke: refused: {tls_env_problem('staging', environ)}" == refusal(*VARIABLES)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_the_key_log_and_other_names_are_not_refused(environment: str) -> None:
    environ = {"SSLKEYLOGFILE": CANARY, "ssl_cert_file": CANARY, "PGSSLROOTCERT": CANARY}
    assert tls_env_problem(environment, environ) is None


@pytest.mark.parametrize("environment", PLAIN)
def test_local_test_and_ci_keep_them(environment: str) -> None:
    assert tls_env_problem(environment, dict.fromkeys(VARIABLES, CANARY)) is None


# ── The command: exit 2, one refusal line, no request ───────────────────────────────────────


@pytest.mark.parametrize("name", VARIABLES)
def test_a_staging_smoke_refuses_before_any_request(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, lines, hosts, text = run(argv(), {name: CANARY}, capsys)
    assert (code, lines, hosts) == (2, [refusal(name)], [])
    assert CANARY not in text


def test_a_target_problem_is_named_first(capsys: pytest.CaptureFixture[str]) -> None:
    args = argv("staging", "http://widget.vectapilot.example")
    code, [line], hosts, _ = run(args, {"SSL_CERT_FILE": CANARY}, capsys)
    assert (code, hosts) == (2, [])
    assert line.startswith("deploy smoke: refused: --widget-origin must be an https origin")


def test_a_local_smoke_is_not_refused_for_them(capsys: pytest.CaptureFixture[str]) -> None:
    """Past the TLS rule a local smoke sends requests (here to an empty router: it cannot run)."""
    args = argv("test", LOCAL_WIDGET, LOCAL_STAFF, client_limit=2, business_limit=5)
    code, lines, hosts, _ = run(args, dict.fromkeys(VARIABLES, CANARY), capsys)
    assert hosts != []
    assert not any("ledger N12" in line for line in lines)
    assert code in (1, 2)


def test_the_process_environment_is_the_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name in list(os.environ):
        if name.upper() in PROVIDER_KEYS:
            monkeypatch.delenv(name)
    monkeypatch.setenv("OPENSSL_CONF", CANARY)
    code = cli.main(argv(), transport=HostRouter({}), templates=committed)
    assert (code, capsys.readouterr().out.splitlines()) == (2, [refusal("OPENSSL_CONF")])
