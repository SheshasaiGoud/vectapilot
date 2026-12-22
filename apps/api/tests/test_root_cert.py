"""Ledger N11 (zara's review of N8's follow-up, built 2026-12-21): outside local, test and ci no
database connection is opened unless `PGSSLROOTCERT` names, by an absolute path, a regular file
of PEM certificates every one of which matches `VECTAPILOT_DATABASE_CA_SHA256`.

asyncpg 0.32.0 reads `PGSSLROOTCERT` when the URL names no `sslrootcert`
(`connect_utils.py:704-705`), treats an empty value as unset (`if sslrootcert:`, 706) and then
loads `~/.postgresql/root.crt` (709-713); it hands the text to `load_verify_locations` unchanged
(no `~`, no special value such as libpq's `system`), and trusts every certificate of the file.
Each of those is pinned below without a network. The rule
(`transport.postgres_root_cert_problem`) runs last in `db.require_tls`, so every entry point of
`test_key_log.ENTRIES` inherits it, and a deployed API's Settings report it. Every refusal is
fixed text, never the path, the file's contents or the pin. Expected texts are written out.

The session fixture `pinned_database_ca` (conftest) gives every test the test provider CA and its
pin; the tests here unset or replace them. The certificates are public test certificates whose
keys were never committed (`tests/tls_certs.py`).
"""

import base64
import hashlib
import hmac
import os
import pwd
import ssl
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from pydantic import ValidationError

from tests.conftest import make_settings
from tests.deployed import deployed_settings
from tests.test_key_log import ENTRIES, provision_urls, run_preflight_cli
from tests.test_tls_env import asyncpg_context, subjects
from tests.tls_certs import PROVIDER_CA, PROVIDER_CA_SHA256, TEST_CA, TEST_CA_SHA256
from vectapilot_api import db, db_provision, main, transport
from vectapilot_api.db import InsecureTransport, require_markers, require_tls
from vectapilot_api.db_provision import ProvisionError, provision
from vectapilot_api.transport import (
    CA_PIN,
    CA_PIN_VARIABLE,
    MAX_ROOT_CERT_BYTES,
    POSTGRES_CA_PIN_REQUIRED,
    POSTGRES_ROOT_CERT_FILE_REFUSED,
    POSTGRES_ROOT_CERT_NOT_PEM,
    POSTGRES_ROOT_CERT_REQUIRED,
    POSTGRES_ROOT_CERT_UNPINNED,
    POSTGRES_ROOT_CRL_REFUSED,
    POSTGRES_VERIFY_FULL_REQUIRED,
    ROOT_CERT_VARIABLE,
    postgres_root_cert_problem,
)

PLAIN: Final = ("local", "test", "ci")
TLS: Final = ("staging", "production")
SECRET: Final = "canary-pw-n11-0123456789abcdef"  # noqa: S105 (a test canary)
REMOTE: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@db-n11.internal:25060/vectapilot"
VERIFIED: Final = REMOTE + "?ssl=verify-full"
LOCAL: Final = f"postgresql+asyncpg://vectapilot:{SECRET}@127.0.0.1:5432/vectapilot"
FOLDER: Final = "n11-canary-folder"
"""Part of every test file's path: it must never appear in a refusal."""

REQUIRED: Final = (
    "PGSSLROOTCERT must name the provider's CA file by an absolute path on this environment:"
    " unset or empty, asyncpg falls back to ~/.postgresql/root.crt, and a relative path depends on"
    " the working directory (M10 ledger N11)"
)
PIN_REQUIRED: Final = (
    "VECTAPILOT_DATABASE_CA_SHA256 must be the SHA-256 fingerprint of the provider's CA"
    " certificate on this environment, 64 lowercase hex digits, as in deploy/env/<environment>.env"
    " (empty there until shesha fills it on the day) (M10 ledger N11)"
)
FILE: Final = (
    "PGSSLROOTCERT must name a regular file this process can read, at most 65536 bytes, never a"
    " symbolic link and writable by neither its group nor others: {reason} (M10 ledger N11)"
)
NOT_PEM: Final = (
    "PGSSLROOTCERT's file must hold PEM certificates and nothing else (BEGIN CERTIFICATE blocks"
    " and whitespace, at least one) (M10 ledger N11)"
)
UNPINNED: Final = (
    "every certificate in PGSSLROOTCERT's file must match VECTAPILOT_DATABASE_CA_SHA256 (the"
    " SHA-256 of its DER): asyncpg trusts each one it loads (M10 ledger N11)"
)
MISSING: Final = FILE.format(reason="nothing is there")
LINK: Final = FILE.format(reason="it is a symbolic link")
SPECIAL: Final = FILE.format(reason="it is not a regular file")
UNREADABLE: Final = FILE.format(reason="it cannot be read")
LARGE: Final = FILE.format(reason="it is larger than that")
WRITABLE: Final = FILE.format(reason="its group or others can write it")


def folder(tmp_path: Path) -> Path:
    directory = tmp_path / FOLDER
    directory.mkdir(exist_ok=True)
    return directory


def ca_file(tmp_path: Path, content: str | bytes = PROVIDER_CA, name: str = "ca.pem") -> Path:
    path = folder(tmp_path) / name
    if isinstance(content, str):
        path.write_text(content)
    else:
        path.write_bytes(content)
    return path


def env(path: Path | str | None, pin: str | None = PROVIDER_CA_SHA256) -> dict[str, str]:
    environ: dict[str, str] = {}
    if path is not None:
        environ[ROOT_CERT_VARIABLE] = str(path)
    if pin is not None:
        environ[CA_PIN_VARIABLE] = pin
    return environ


def checked(environ: dict[str, str]) -> str | None:
    problem = postgres_root_cert_problem(environ)
    assert FOLDER not in (problem or "")
    assert PROVIDER_CA_SHA256 not in (problem or "") and TEST_CA_SHA256 not in (problem or "")
    return problem


# ── The rule's parts, written out ───────────────────────────────────────────────────────────


def test_the_variables_texts_and_limits_are_written_out() -> None:
    assert ROOT_CERT_VARIABLE == "PGSSLROOTCERT"
    assert CA_PIN_VARIABLE == "VECTAPILOT_DATABASE_CA_SHA256"
    assert CA_PIN.pattern == "[0-9a-f]{64}"
    assert MAX_ROOT_CERT_BYTES == 65536
    assert (POSTGRES_ROOT_CERT_REQUIRED, POSTGRES_CA_PIN_REQUIRED) == (REQUIRED, PIN_REQUIRED)
    assert (POSTGRES_ROOT_CERT_FILE_REFUSED, POSTGRES_ROOT_CERT_NOT_PEM) == (FILE, NOT_PEM)
    assert POSTGRES_ROOT_CERT_UNPINNED == UNPINNED


def test_the_pins_are_the_sha256_of_each_certificates_der() -> None:
    for pem, pin in ((PROVIDER_CA, PROVIDER_CA_SHA256), (TEST_CA, TEST_CA_SHA256)):
        assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest() == pin


def test_every_test_starts_pinned_to_the_test_provider_ca() -> None:
    # conftest's `pinned_database_ca`: what the deployed tests elsewhere stand on.
    assert os.environ[CA_PIN_VARIABLE] == PROVIDER_CA_SHA256
    assert Path(os.environ[ROOT_CERT_VARIABLE]).read_text() == PROVIDER_CA
    assert postgres_root_cert_problem(os.environ) is None


# ── asyncpg 0.32.0: why the rule says what it says (no network) ─────────────────────────────


@pytest.fixture
def asyncpg_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`$HOME` with the attacker CA at `~/.postgresql/root.crt` (asyncpg's fallback), no
    `PGSSLCRL` and no `root.crl`."""
    home = tmp_path / "home"
    (home / ".postgresql").mkdir(parents=True)
    (home / ".postgresql" / "root.crt").write_text(TEST_CA)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PGSSLCRL", raising=False)
    return home


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_asyncpg_falls_back_to_root_crt_when_pgsslrootcert_is_unset_or_empty(
    value: str | None, asyncpg_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if value is None:
        monkeypatch.delenv(ROOT_CERT_VARIABLE)
    else:
        monkeypatch.setenv(ROOT_CERT_VARIABLE, value)
    assert subjects(asyncpg_context()) == {"N8 Test Attacker CA"}


def test_asyncpg_loads_pgsslrootcert_instead_of_root_crt(asyncpg_home: Path) -> None:
    assert subjects(asyncpg_context()) == {"N8 Test Provider CA"}  # conftest's pinned file


@pytest.mark.parametrize("value", ["system", "~/ca.pem"])
def test_asyncpg_reads_the_value_as_a_plain_path_with_no_special_word_or_tilde(
    value: str, asyncpg_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """libpq's `sslrootcert=system` (the OS trust store) is not asyncpg's: `system` is a file in
    the working directory, and `~` is a directory there too."""
    work = tmp_path / "work"
    (work / "~").mkdir(parents=True)
    (work / value).write_text(TEST_CA)
    monkeypatch.chdir(work)
    monkeypatch.setenv(ROOT_CERT_VARIABLE, value)
    assert subjects(asyncpg_context()) == {"N8 Test Attacker CA"}


def test_asyncpg_trusts_every_certificate_of_the_file(
    asyncpg_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Why every certificate must match the pin, not any one of them.
    monkeypatch.setenv(ROOT_CERT_VARIABLE, str(ca_file(tmp_path, PROVIDER_CA + TEST_CA)))
    assert subjects(asyncpg_context()) == {"N8 Test Provider CA", "N8 Test Attacker CA"}


# ── The pure rule: the variable ─────────────────────────────────────────────────────────────


def test_a_pinned_file_is_no_problem(tmp_path: Path) -> None:
    assert checked(env(ca_file(tmp_path))) is None


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_an_unset_or_empty_variable_is_refused(value: str | None) -> None:
    assert checked(env(value)) == REQUIRED


@pytest.mark.parametrize("value", ["system", "ca.pem", "./ca.pem", "~/ca.pem", "n11/ca.pem"])
def test_a_relative_path_or_special_word_is_refused(
    value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even when the working directory holds the pinned CA under that name: what a relative path
    names depends on the directory asyncpg connects from."""
    work = tmp_path / "work"
    (work / "~").mkdir(parents=True)
    (work / "n11").mkdir()
    (work / value).write_text(PROVIDER_CA)
    monkeypatch.chdir(work)
    assert checked(env(value)) == REQUIRED


def test_the_home_directory_never_stands_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pinned `~/.postgresql/root.crt` (asyncpg's fallback) does not satisfy the rule, with
    `HOME` set or unset (then `Path.home()` reads the password database, as for N13)."""
    home = tmp_path / "home"
    (home / ".postgresql").mkdir(parents=True)
    (home / ".postgresql" / "root.crt").write_text(PROVIDER_CA)
    monkeypatch.setenv("HOME", str(home))
    assert checked(env(None)) == REQUIRED
    monkeypatch.delenv("HOME")
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(home)))
    assert checked(env(None)) == REQUIRED
    assert checked(env("")) == REQUIRED


# ── The pure rule: the pin ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "pin",
    [
        None,
        "",
        PROVIDER_CA_SHA256.upper(),
        PROVIDER_CA_SHA256[:-1],
        PROVIDER_CA_SHA256 + "0",
        ":".join(PROVIDER_CA_SHA256[i : i + 2] for i in range(0, 64, 2)),
        f" {PROVIDER_CA_SHA256}",
        f"{PROVIDER_CA_SHA256}\n",
        "g" * 64,
    ],
    ids=["unset", "empty", "upper", "63", "65", "colons", "space", "newline", "not-hex"],
)
def test_a_pin_that_is_not_64_lowercase_hex_is_refused(pin: str | None, tmp_path: Path) -> None:
    assert checked(env(ca_file(tmp_path), pin)) == PIN_REQUIRED


def test_the_variable_is_named_before_the_pin() -> None:
    assert checked(env(None, None)) == REQUIRED


def test_the_wrong_fingerprint_is_refused(tmp_path: Path) -> None:
    assert checked(env(ca_file(tmp_path), TEST_CA_SHA256)) == UNPINNED
    assert checked(env(ca_file(tmp_path, TEST_CA), PROVIDER_CA_SHA256)) == UNPINNED


def test_the_fingerprint_is_compared_in_constant_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compared: list[tuple[str, str]] = []
    original = hmac.compare_digest

    def spy(a: str, b: str) -> bool:
        compared.append((a, b))
        return original(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    assert checked(env(ca_file(tmp_path))) is None
    assert compared == [(PROVIDER_CA_SHA256, PROVIDER_CA_SHA256)]


# ── The pure rule: several certificates ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (PROVIDER_CA + PROVIDER_CA, None),  # copies of the pinned CA add nothing
        (PROVIDER_CA + TEST_CA, UNPINNED),
        (TEST_CA + PROVIDER_CA, UNPINNED),
        (PROVIDER_CA + "\n\n" + TEST_CA, UNPINNED),
    ],
    ids=["pinned-twice", "pinned-then-other", "other-then-pinned", "blank-lines-between"],
)
def test_every_certificate_must_match_the_pin(
    content: str, problem: str | None, tmp_path: Path
) -> None:
    assert checked(env(ca_file(tmp_path, content))) == problem


# ── The pure rule: what the file holds ──────────────────────────────────────────────────────

BODY: Final = PROVIDER_CA.removeprefix("-----BEGIN CERTIFICATE-----\n").removesuffix(
    "-----END CERTIFICATE-----\n"
)


@pytest.mark.parametrize(
    "content",
    [
        PROVIDER_CA.replace("\n", "\r\n"),
        f"\n  \t\n{PROVIDER_CA}\n\n",
        PROVIDER_CA.removesuffix("\n"),
    ],
    ids=["crlf", "surrounding-whitespace", "no-final-newline"],
)
def test_whitespace_around_and_crlf_line_ends_are_accepted(content: str, tmp_path: Path) -> None:
    assert checked(env(ca_file(tmp_path, content))) is None


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"  \n\t\n",
        ssl.PEM_cert_to_DER_cert(PROVIDER_CA),
        b"not a certificate\n",
        ("subject=CN = N8 Test Provider CA\n" + PROVIDER_CA).encode(),
        (PROVIDER_CA + "trailing text\n").encode(),
        PROVIDER_CA.replace("CERTIFICATE", "TRUSTED CERTIFICATE").encode(),
        PROVIDER_CA.replace("CERTIFICATE", "X509 CRL").encode(),
        (PROVIDER_CA + PROVIDER_CA.replace("CERTIFICATE", "X509 CRL")).encode(),
        PROVIDER_CA.replace("-----END CERTIFICATE-----\n", "").encode(),
        PROVIDER_CA.replace("MIIC5D", "MIIC5*", 1).encode(),
        PROVIDER_CA.replace(
            "BEGIN CERTIFICATE-----\n", "BEGIN CERTIFICATE-----\nProc-Type: 4\n"
        ).encode(),
        b"-----BEGIN CERTIFICATE-----\naGVsbG8=\n-----END CERTIFICATE-----\n",
        (
            "-----BEGIN CERTIFICATE-----\n"
            + base64.b64encode(
                ssl.PEM_cert_to_DER_cert(PROVIDER_CA) + ssl.PEM_cert_to_DER_cert(TEST_CA)
            ).decode()
            + "\n-----END CERTIFICATE-----\n"
        ).encode(),
        (BODY.replace("\n", "") + "\n").encode(),
        # zara's N1: the END line ends the line or the file.
        (PROVIDER_CA.removesuffix("\n") + PROVIDER_CA).encode(),
        (PROVIDER_CA.removesuffix("\n") + TEST_CA).encode(),
        (PROVIDER_CA.removesuffix("\n") + " trailing\n").encode(),
        (PROVIDER_CA.removesuffix("\n") + "\x0c").encode(),
        # zara's N2: her surviving mutants, one case each.
        (
            "-----BEGIN CERTIFICATE-----\n="
            + base64.b64encode(ssl.PEM_cert_to_DER_cert(PROVIDER_CA)).decode()
            + "\n-----END CERTIFICATE-----\n"
        ).encode(),
        (
            "-----BEGIN CERTIFICATE-----\n"
            + base64.b64encode(ssl.PEM_cert_to_DER_cert(PROVIDER_CA)).decode()
            + "==\n-----END CERTIFICATE-----\n"
        ).encode(),
        (PROVIDER_CA + "\x0c" + PROVIDER_CA).encode(),
        (PROVIDER_CA + "\x0b\n" + PROVIDER_CA).encode(),
        PROVIDER_CA.replace(
            "-----END CERTIFICATE-----", "-----END TRUSTED CERTIFICATE-----"
        ).encode(),
        PROVIDER_CA.replace("-----END CERTIFICATE-----", "-----END X509 CRL-----").encode(),
        PROVIDER_CA.replace(
            "-----BEGIN CERTIFICATE-----", "-----BEGIN CERTIFICATE----- x"
        ).encode(),
    ],
    ids=[
        "empty",
        "whitespace-only",
        "der",
        "text",
        "text-before",
        "text-after",
        "trusted-certificate",
        "crl-block",
        "certificate-then-crl",
        "no-end-line",
        "bad-base64",
        "pem-header",
        "not-a-certificate",
        "two-ders-in-one-block",
        "no-begin-line",
        "end-glued-to-the-same-begin",
        "end-glued-to-another-begin",
        "text-after-end-on-its-line",
        "form-feed-after-end",
        "leading-padding",
        "excess-padding",
        "form-feed-between-blocks",
        "vertical-tab-between-blocks",
        "other-end-name",
        "crl-end-name",
        "text-after-begin-on-its-line",
    ],
)
def test_anything_but_pem_certificates_is_refused(content: bytes, tmp_path: Path) -> None:
    assert checked(env(ca_file(tmp_path, content))) == NOT_PEM


def test_only_canonical_base64_is_read_on_every_python_patch_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`b64decode(validate=True)` accepts excess `=` on CPython 3.12.3 (CI) but not 3.12.15, and
    unused bits set on both: the round trip refuses either on any patch release. `_one_certificate`
    is stubbed so the base64 rule alone decides; the canonical spelling is the positive control."""
    monkeypatch.setattr(transport, "_one_certificate", lambda der: True)

    def block(text: str) -> bytes:
        return f"-----BEGIN CERTIFICATE-----\n{text}\n-----END CERTIFICATE-----\n".encode()

    assert transport._pem_certificates(block("aGVsbG8=")) == [b"hello"]
    assert transport._pem_certificates(block("aGVsbG9=")) == []  # unused bits set
    assert transport._pem_certificates(block("aGVsbG8==")) == []  # excess padding
    assert transport._pem_certificates(block("aGVsbG8=====")) == []


def test_a_file_at_the_size_limit_is_read_and_one_byte_more_is_refused(tmp_path: Path) -> None:
    padding = MAX_ROOT_CERT_BYTES - len(PROVIDER_CA.encode())
    assert checked(env(ca_file(tmp_path, PROVIDER_CA + "\n" * padding))) is None
    assert checked(env(ca_file(tmp_path, PROVIDER_CA + "\n" * (padding + 1)))) == LARGE


# ── The pure rule: what sits at the path ────────────────────────────────────────────────────


def make_link(path: Path) -> None:
    path.symlink_to(path.parent / "ca.pem")  # the pinned file itself


def make_dangling_link(path: Path) -> None:
    path.symlink_to(path.parent / "not-there.pem")


def make_directory(path: Path) -> None:
    path.mkdir()


def make_fifo(path: Path) -> None:
    os.mkfifo(path)


def make_unreadable(path: Path) -> None:
    path.write_text(PROVIDER_CA)
    path.chmod(0)


@pytest.mark.parametrize(
    ("make", "problem"),
    [
        (make_link, LINK),
        (make_dangling_link, LINK),
        (make_directory, SPECIAL),
        (make_fifo, SPECIAL),
        (make_unreadable, UNREADABLE),
    ],
    ids=["link-to-the-pinned-file", "dangling-link", "directory", "fifo", "unreadable"],
)
def test_only_a_regular_readable_file_counts(
    make: Callable[[Path], None], problem: str, tmp_path: Path
) -> None:
    ca_file(tmp_path)  # the pinned file a link points at
    path = folder(tmp_path) / "named.pem"
    make(path)
    if make is make_fifo:
        assert within_timeout(lambda: checked(env(path)), unblock=path) == problem
    else:
        assert checked(env(path)) == problem


@pytest.mark.parametrize(
    "make", [make_directory, make_fifo, make_link], ids=["dir", "fifo", "link"]
)
def test_a_link_or_special_file_is_refused_without_being_opened(
    make: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`lstat` decides first: no device, FIFO or link target is ever opened by the check."""
    ca_file(tmp_path)
    path = folder(tmp_path) / "named.pem"
    make(path)

    def no_open(*args: object, **kwargs: object) -> int:
        raise AssertionError("opened")

    monkeypatch.setattr(os, "open", no_open)
    assert checked(env(path)) in (SPECIAL, LINK)


@pytest.mark.parametrize("mode", [0o664, 0o646, 0o666, 0o620, 0o602, 0o777])
def test_a_file_its_group_or_others_can_write_is_refused(mode: int, tmp_path: Path) -> None:
    """zara's N5: anyone else who can write the file can swap the trust anchor in."""
    path = ca_file(tmp_path)
    path.chmod(mode)
    assert checked(env(path)) == WRITABLE


@pytest.mark.parametrize("mode", [0o644, 0o600, 0o444, 0o400, 0o640])
def test_a_file_only_its_owner_can_write_is_read(mode: int, tmp_path: Path) -> None:
    path = ca_file(tmp_path)
    path.chmod(mode)
    assert checked(env(path)) is None


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    assert checked(env(folder(tmp_path) / "absent.pem")) == MISSING
    assert checked(env(folder(tmp_path) / "absent" / "ca.pem")) == MISSING


def test_a_file_under_a_file_cannot_be_inspected(tmp_path: Path) -> None:
    assert checked(env(ca_file(tmp_path) / "ca.pem")) == UNREADABLE  # ENOTDIR


def test_a_link_swapped_in_after_lstat_is_never_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The `lstat` that names a link is advice; `O_NOFOLLOW` on the open is the guarantee."""
    real = ca_file(tmp_path)
    path = folder(tmp_path) / "swapped.pem"
    path.write_text(PROVIDER_CA)
    lstat = os.lstat

    def swap(candidate: Any) -> os.stat_result:
        result = lstat(candidate)
        path.unlink()
        path.symlink_to(real)
        return result

    monkeypatch.setattr(os, "lstat", swap)
    assert checked(env(path)) == UNREADABLE


def test_a_special_file_swapped_in_after_lstat_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = ca_file(tmp_path)
    lstat = os.lstat

    def swap(candidate: Any) -> os.stat_result:
        result = lstat(candidate)
        path.unlink()
        os.mkfifo(path)
        return result

    monkeypatch.setattr(os, "lstat", swap)
    assert within_timeout(lambda: checked(env(path)), unblock=path) == SPECIAL


def within_timeout(call: Callable[[], Any], *, unblock: Path, seconds: float = 5.0) -> Any:
    """`call()` in a thread with a join timeout (zara's N2): an open of a FIFO without
    `O_NONBLOCK` waits for a writer forever, so the test fails instead of hanging. On a timeout
    the FIFO at `unblock` gets a writer (which releases the stuck open) before the failure."""
    results: list[Any] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(call())
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        os.close(os.open(unblock, os.O_WRONLY | os.O_NONBLOCK))
        worker.join(seconds)
        pytest.fail(f"the check blocked on a FIFO for more than {seconds} s")
    if errors:
        raise errors[0]
    return results[0]


def test_a_read_error_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Failing:
        def __init__(self, descriptor: int, mode: str) -> None:
            self.descriptor = descriptor

        def __enter__(self) -> "Failing":
            return self

        def __exit__(self, *exc: object) -> None:
            os.close(self.descriptor)

        def fileno(self) -> int:
            return self.descriptor

        def read(self, size: int) -> bytes:
            raise OSError("EIO")

    monkeypatch.setattr(os, "fdopen", Failing)
    assert checked(env(ca_file(tmp_path))) == UNREADABLE


def test_the_file_is_opened_once_and_never_by_its_text_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = ca_file(tmp_path)
    opened: list[tuple[str, int]] = []
    real_open = os.open

    def spy(candidate: Any, flags: int, *args: Any) -> int:
        opened.append((os.fspath(candidate), flags))
        return real_open(candidate, flags, *args)

    def no_builtin_open(*args: object, **kwargs: object) -> Any:
        raise AssertionError("the rule must read through its one descriptor")

    monkeypatch.setattr(os, "open", spy)
    monkeypatch.setattr("builtins.open", no_builtin_open)
    assert checked(env(path)) is None
    assert [candidate for candidate, _ in opened] == [str(path)]
    assert opened[0][1] & os.O_NOFOLLOW and opened[0][1] & os.O_NONBLOCK


# ── `require_tls`, the one place every connecting path goes through ─────────────────────────


@pytest.mark.parametrize("environment", TLS)
@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_staging_and_production_refuse_without_the_root_certificate(
    environment: str, value: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    require_tls(VERIFIED, environment)  # control: conftest's pinned file
    if value is None:
        monkeypatch.delenv(ROOT_CERT_VARIABLE)
    else:
        monkeypatch.setenv(ROOT_CERT_VARIABLE, value)
    with pytest.raises(InsecureTransport) as refused:
        require_tls(VERIFIED, environment)

    assert str(refused.value) == REQUIRED
    assert SECRET not in str(refused.value)
    assert refused.value.__context__ is None


@pytest.mark.parametrize("environment", TLS)
def test_staging_and_production_refuse_the_wrong_fingerprint(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CA_PIN_VARIABLE, TEST_CA_SHA256)
    with pytest.raises(InsecureTransport) as refused:
        require_tls(VERIFIED, environment)
    assert str(refused.value) == UNPINNED


@pytest.mark.parametrize("environment", PLAIN)
def test_local_test_and_ci_need_neither(
    environment: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for root in (None, "", "system", str(tmp_path / "absent.pem")):
        if root is None:
            monkeypatch.delenv(ROOT_CERT_VARIABLE, raising=False)
        else:
            monkeypatch.setenv(ROOT_CERT_VARIABLE, root)
        monkeypatch.delenv(CA_PIN_VARIABLE, raising=False)
        require_tls(LOCAL, environment)
    with pytest.raises(InsecureTransport) as refused:  # the local-host rule still applies
        require_tls(VERIFIED, environment)
    assert "on local, test and ci the database URL must name a host" in str(refused.value)


@pytest.mark.parametrize("environment", TLS)
def test_the_root_certificate_is_named_last(
    environment: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the URL and N13's `root.crl` (and so after the key log and the variables, which
    come before `root.crl`): each step would also see the missing root certificate."""
    home = tmp_path / "home"
    (home / ".postgresql").mkdir(parents=True)
    (home / ".postgresql" / "root.crl").write_text(TEST_CA)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PGSSLCRL", raising=False)
    monkeypatch.delenv(ROOT_CERT_VARIABLE)
    for url, text in (
        (REMOTE, POSTGRES_VERIFY_FULL_REQUIRED),
        (VERIFIED, POSTGRES_ROOT_CRL_REFUSED),
    ):
        with pytest.raises(InsecureTransport) as refused:
            require_tls(url, environment)
        assert str(refused.value) == text
    (home / ".postgresql" / "root.crl").unlink()
    with pytest.raises(InsecureTransport) as refused:
        require_tls(VERIFIED, environment)
    assert str(refused.value) == REQUIRED


# ── Every entry point that connects ─────────────────────────────────────────────────────────


class Reached(Exception):
    """An engine factory was called: the transport check let the process through."""


def reached(*args: object, **kwargs: object) -> Any:
    raise Reached


@pytest.fixture
def factories(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (db, db_provision):
        monkeypatch.setattr(module, "create_async_engine", reached)


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
@pytest.mark.parametrize("entry", ENTRIES)
async def test_every_entry_refuses_an_unpinned_root_before_its_engine(
    entry: str, environment: str, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CA_PIN_VARIABLE, TEST_CA_SHA256)
    with pytest.raises(InsecureTransport) as refused:
        await ENTRIES[entry](VERIFIED, environment)
    assert str(refused.value) == UNPINNED


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
@pytest.mark.parametrize("entry", ENTRIES)
async def test_every_entry_reaches_its_engine_when_pinned(
    entry: str, environment: str, factories: None
) -> None:
    with pytest.raises(Reached):
        await ENTRIES[entry](VERIFIED, environment)


@pytest.mark.anyio
@pytest.mark.parametrize("environment", PLAIN)
@pytest.mark.parametrize("entry", ENTRIES)
async def test_every_entry_reaches_its_engine_without_them_on_local_test_and_ci(
    entry: str, environment: str, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ROOT_CERT_VARIABLE)
    monkeypatch.delenv(CA_PIN_VARIABLE)
    with pytest.raises(Reached):
        await ENTRIES[entry](LOCAL, environment)


@pytest.mark.parametrize("environment", TLS)
def test_evalruns_entry_check_refuses_it(
    environment: Any, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(CA_PIN_VARIABLE)
    with pytest.raises(InsecureTransport) as refused:
        require_markers([VERIFIED], environment, 1.0)
    assert str(refused.value) == PIN_REQUIRED


@pytest.mark.anyio
@pytest.mark.parametrize("environment", TLS)
async def test_provisioning_refuses_it_before_connecting(
    environment: str, factories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ROOT_CERT_VARIABLE, "")
    with pytest.raises(ProvisionError) as refused:
        await provision(*provision_urls(environment), environment)
    assert str(refused.value) == REQUIRED


@pytest.mark.parametrize("environment", TLS)
def test_the_preflight_refuses_it_before_any_connection(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CA_PIN_VARIABLE, "")
    code, text, targets = run_preflight_cli(environment)
    assert (code, targets) == (1, [])
    assert text == f"preflight refused: {PIN_REQUIRED}\n"


# ── The API (`Settings._transport_errors`, from `create_app`) ───────────────────────────────


@pytest.mark.parametrize("environment", TLS)
def test_a_deployed_api_reports_it(
    environment: str, tmp_path: Path, deployed_process: pytest.MonkeyPatch
) -> None:
    settings = deployed_settings(environment)
    settings.require_deployed_settings()  # control
    deployed_process.setenv(ROOT_CERT_VARIABLE, str(ca_file(tmp_path, TEST_CA)))
    with pytest.raises(ValidationError) as refused:
        settings.require_deployed_settings()

    errors = [(str(e["loc"][0]), e["msg"]) for e in refused.value.errors(include_input=False)]
    assert errors == [("database_url", UNPINNED)]
    assert FOLDER not in str(refused.value)


def test_a_staging_api_stops_in_create_app(
    deployed_process: pytest.MonkeyPatch, factories: None
) -> None:
    deployed_process.delenv(ROOT_CERT_VARIABLE)
    with pytest.raises(ValidationError) as refused:
        main.create_app(deployed_settings("staging"))
    assert [e["msg"] for e in refused.value.errors()] == [REQUIRED]


@pytest.mark.parametrize("environment", PLAIN)
def test_a_plain_api_does_not_report_it(environment: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ROOT_CERT_VARIABLE)
    monkeypatch.delenv(CA_PIN_VARIABLE)
    make_settings(environment=environment).require_deployed_settings()
