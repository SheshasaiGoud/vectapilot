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


CANONICAL_SALT: Final = "W22ZaJ0SNY7soEsUEjb6gQ=="
"""RFC 7677's salt: 16 bytes, so 22 characters, the last with 4 unused bits, and `==`."""
CANONICAL_KEY: Final = base64.b64encode(bytes(32)).decode("ascii")
"""32 bytes: 43 characters, the last with 2 unused bits, and `=`."""


def verifier_text(salt: str = CANONICAL_SALT, key: str = CANONICAL_KEY) -> str:
    return f"SCRAM-SHA-256$4096:{salt}${key}:{key}"


def test_the_canonical_spelling_is_read() -> None:
    """The positive control for the two below: the same parts, spelled as `_b64` writes them."""
    assert CANONICAL_KEY == "A" * 43 + "="
    parts = parse_verifier(verifier_text())
    assert parts.salt == RFC_SALT
    assert parts.stored_key == parts.server_key == bytes(32)


@pytest.mark.parametrize(
    ("salt", "key"),
    [
        ("W22ZaJ0SNY7soEsUEjb6gR==", CANONICAL_KEY),  # the salt's unused bits set (Q -> R)
        (CANONICAL_SALT, "A" * 42 + "B="),  # a key's unused bits set
        ("W22ZaJ0SNY7soEsUEjb6gQ===", CANONICAL_KEY),  # excess padding on the salt
        (CANONICAL_SALT, CANONICAL_KEY + "="),  # excess padding on a key
    ],
    ids=["salt-unused-bits", "key-unused-bits", "salt-excess-padding", "key-excess-padding"],
)
def test_only_canonical_base64_is_read_on_every_python_patch_release(salt: str, key: str) -> None:
    """Ledger N18: `b64decode(validate=True)` accepts unused bits set on every 3.12 release and
    excess `=` on CPython 3.12.3 (CI's runner until N18) but not 3.12.15; the round trip refuses
    both on any release. Nothing is stubbed: these are whole verifiers, as Postgres would hold."""
    with pytest.raises(ValueError, match="not a SCRAM-SHA-256 verifier"):
        parse_verifier(verifier_text(salt, key))


def test_unused_bits_pass_the_decoder_so_only_the_round_trip_refuses_them() -> None:
    """Why the rule exists on this release too: the decoder alone reads these as the same bytes."""
    assert base64.b64decode("W22ZaJ0SNY7soEsUEjb6gR==", validate=True) == RFC_SALT
    assert base64.b64decode("A" * 42 + "B=", validate=True) == bytes(32)
