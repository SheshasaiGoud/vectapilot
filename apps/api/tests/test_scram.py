"""The client-side SCRAM-SHA-256 verifier (M10 PR 6, B1; RFC 5802, RFC 7677).

The known answer is RFC 7677 section 3's exchange (user "user", password "pencil"): a server that
holds only our verifier's StoredKey and ServerKey, as Postgres does, must accept the RFC's
ClientProof and produce the RFC's ServerSignature. The second known answer, a verifier Postgres
itself produced, is in `test_hardening_db.py` (integration).
"""

import base64
import hashlib
import hmac
import string
from typing import Final

import pytest

from vectapilot_api.scram import (
    NOT_PRINTABLE_ASCII,
    SALT_BYTES,
    SCRAM_ITERATIONS,
    PasswordRefused,
    parse_verifier,
    scram_sha256_verifier,
)

RFC_SALT: Final = base64.b64decode("W22ZaJ0SNY7soEsUEjb6gQ==")
RFC_AUTH_MESSAGE: Final = (
    b"n=user,r=rOprNGfwEbeRWgbNEkqO,"
    b"r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096,"
    b"c=biws,r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
)
"""client-first-message-bare, server-first-message, client-final-message-without-proof."""
RFC_CLIENT_PROOF: Final = base64.b64decode("dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")
RFC_SERVER_SIGNATURE: Final = "6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4="


def test_rfc_7677_known_answer() -> None:
    verifier = parse_verifier(scram_sha256_verifier("pencil", salt=RFC_SALT, iterations=4096))

    # The server's side of the exchange, from the stored keys alone (RFC 5802 section 3).
    client_signature = hmac.digest(verifier.stored_key, RFC_AUTH_MESSAGE, "sha256")
    client_key = bytes(a ^ b for a, b in zip(RFC_CLIENT_PROOF, client_signature, strict=True))
    assert hashlib.sha256(client_key).digest() == verifier.stored_key
    server_signature = hmac.digest(verifier.server_key, RFC_AUTH_MESSAGE, "sha256")
    assert base64.b64encode(server_signature).decode() == RFC_SERVER_SIGNATURE


def test_a_wrong_password_does_not_verify() -> None:
    verifier = parse_verifier(scram_sha256_verifier("pencils", salt=RFC_SALT, iterations=4096))

    client_signature = hmac.digest(verifier.stored_key, RFC_AUTH_MESSAGE, "sha256")
    client_key = bytes(a ^ b for a, b in zip(RFC_CLIENT_PROOF, client_signature, strict=True))
    assert hashlib.sha256(client_key).digest() != verifier.stored_key


def test_postgres_format_with_a_fresh_salt() -> None:
    first = scram_sha256_verifier("pencil")
    second = scram_sha256_verifier("pencil")

    assert first.startswith(f"SCRAM-SHA-256${SCRAM_ITERATIONS}:")
    assert first.count("$") == 2 and first.count(":") == 2
    parsed = parse_verifier(first)
    assert parsed.iterations == 4096
    assert len(parsed.salt) == SALT_BYTES == 16
    assert len(parsed.stored_key) == len(parsed.server_key) == 32
    assert first != second  # a new random salt each time
    assert parse_verifier(second).salt != parsed.salt


def test_the_verifier_never_contains_the_password() -> None:
    password = "Sup3r-Secret-Canary-0042"  # noqa: S105 (a test canary)

    assert password not in scram_sha256_verifier(password)
    assert base64.b64encode(password.encode()).decode() not in scram_sha256_verifier(password)


@pytest.mark.parametrize(
    "password",
    ["", "naïve", "pass\tword", "pass\nword", "\x00", "\uff50\uff41\uff53\uff53", "pass\x7f"],
    ids=["empty", "accent", "tab", "newline", "nul", "fullwidth", "del"],
)
def test_a_password_outside_printable_ascii_is_refused_without_its_text(password: str) -> None:
    with pytest.raises(PasswordRefused) as refused:
        scram_sha256_verifier(password)

    assert str(refused.value) == NOT_PRINTABLE_ASCII
    if password:
        assert password not in str(refused.value)


def test_every_printable_ascii_character_is_accepted() -> None:
    printable = "".join(c for c in string.printable if " " <= c <= "~")

    assert len(printable) == 95
    parse_verifier(scram_sha256_verifier(printable))


@pytest.mark.parametrize(("salt", "iterations"), [(b"", 4096), (RFC_SALT, 4095)])
def test_a_salt_and_rfc_7677s_iteration_floor_are_required(salt: bytes, iterations: int) -> None:
    with pytest.raises(ValueError, match="at least 4096 iterations"):
        scram_sha256_verifier("pencil", salt=salt, iterations=iterations)


@pytest.mark.parametrize(
    "text",
    [
        "md5abcdef",
        "SCRAM-SHA-256$4096:c2FsdA==$AAAA:AAAA",  # keys of 3 bytes
        "SCRAM-SHA-256$0:c2FsdA==$" + "A" * 44 + ":" + "A" * 44,
        "SCRAM-SHA-256$4096:c2Fsd!==$" + "A" * 43 + "=:" + "A" * 43 + "=",
        "SCRAM-SHA-256$4096:c2FsdA=$" + "A" * 43 + "=:" + "A" * 43 + "=",  # bad padding
    ],
    ids=["md5", "short-keys", "zero-iterations", "bad-alphabet", "bad-padding"],
)
def test_parse_refuses_anything_but_the_exact_shape(text: str) -> None:
    with pytest.raises(ValueError, match="not a SCRAM-SHA-256 verifier"):
        parse_verifier(text)
