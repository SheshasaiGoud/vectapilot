"""A Postgres SCRAM-SHA-256 verifier built on the client (M10 PR 6, B1; RFC 5802, RFC 7677).

`vectapilot-db-provision` sends this verifier in `ALTER ROLE ... PASSWORD`, never the password:
Postgres stores a string already in SCRAM format as it is, whatever `password_encryption` says.
So the plain password is never in a statement's text, where a server log (`log_statement`,
`log_min_error_statement`), `pg_stat_statements` or a proxy could keep it. The verifier is still
sensitive (an offline guessing target, like the hash Postgres stores), so it is never logged
either.

Postgres's format (`src/backend/libpq/auth-scram.c`, `scram_build_secret`):

    SCRAM-SHA-256$<iterations>:<base64 salt>$<base64 StoredKey>:<base64 ServerKey>

with RFC 5802 section 3:

    SaltedPassword = PBKDF2-HMAC-SHA-256(password, salt, iterations)   (32 bytes)
    ClientKey      = HMAC(SaltedPassword, "Client Key")
    StoredKey      = SHA-256(ClientKey)
    ServerKey      = HMAC(SaltedPassword, "Server Key")

**The password must be printable ASCII.** Both sides normalise it with SASLprep (RFC 4013)
before PBKDF2, and both skip that for pure ASCII (Postgres `pg_saslprep`, asyncpg
`_normalize_password`), so for ASCII the bytes hashed here are the bytes a client logs in with.
SASLprep itself is not implemented here (no new package, rule 11): a password outside printable
ASCII is refused, never hashed differently from what Postgres would.
"""

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from typing import Final

SCRAM_ITERATIONS: Final = 4096
"""Postgres's default `scram_iterations` and RFC 7677's floor (section 4: at least 4096)."""
SALT_BYTES: Final = 16
"""Postgres's `SCRAM_DEFAULT_SALT_LEN`."""
KEY_BYTES: Final = 32
"""SHA-256's output: every key in the verifier."""

NOT_PRINTABLE_ASCII: Final = (
    "the app role's password must be 1 or more printable ASCII characters (SCRAM-SHA-256 without"
    " SASLprep, M10 PR 6): change it in VECTAPILOT_DATABASE_URL"
)
"""Fixed text: it never contains the password or any part of it."""

_VERIFIER: Final = re.compile(
    r"SCRAM-SHA-256\$(?P<iterations>[1-9][0-9]*):(?P<salt>[A-Za-z0-9+/=]+)"
    r"\$(?P<stored>[A-Za-z0-9+/=]+):(?P<server>[A-Za-z0-9+/=]+)"
)


class PasswordRefused(ValueError):
    """The password cannot be hashed the way Postgres would hash it. Fixed text."""


@dataclass(frozen=True)
class Verifier:
    """A verifier's parts, as `parse_verifier` reads them."""

    iterations: int
    salt: bytes
    stored_key: bytes
    server_key: bytes


def _printable_ascii(password: str) -> bool:
    return password != "" and all(" " <= character <= "~" for character in password)


def salted_password(password: str, salt: bytes, iterations: int) -> bytes:
    """RFC 5802's SaltedPassword: PBKDF2-HMAC-SHA-256, one 32-byte block."""
    if not _printable_ascii(password):
        raise PasswordRefused(NOT_PRINTABLE_ASCII)
    if iterations < SCRAM_ITERATIONS or not salt:
        raise ValueError("a SCRAM verifier needs a salt and at least 4096 iterations (RFC 7677)")
    return hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, iterations, KEY_BYTES)


def client_key(salted: bytes) -> bytes:
    return hmac.digest(salted, b"Client Key", "sha256")


def server_key(salted: bytes) -> bytes:
    return hmac.digest(salted, b"Server Key", "sha256")


def scram_sha256_verifier(
    password: str, *, salt: bytes | None = None, iterations: int = SCRAM_ITERATIONS
) -> str:
    """Postgres's SCRAM-SHA-256 verifier for `password`, with a fresh random 16-byte salt unless
    `salt` is given (tests). `PasswordRefused` outside printable ASCII (module docstring)."""
    used_salt = secrets.token_bytes(SALT_BYTES) if salt is None else salt
    salted = salted_password(password, used_salt, iterations)
    stored = hashlib.sha256(client_key(salted)).digest()
    return f"SCRAM-SHA-256${iterations}:{_b64(used_salt)}${_b64(stored)}:{_b64(server_key(salted))}"


def parse_verifier(verifier: str) -> Verifier:
    """A verifier's parts; `ValueError` (fixed text) unless it has Postgres's exact shape and
    32-byte keys."""
    match = _VERIFIER.fullmatch(verifier)
    if match is None:
        raise ValueError("not a SCRAM-SHA-256 verifier")
    try:
        parts = Verifier(
            iterations=int(match["iterations"]),
            salt=_canonical_b64(match["salt"]),
            stored_key=_canonical_b64(match["stored"]),
            server_key=_canonical_b64(match["server"]),
        )
    except ValueError:
        raise ValueError("not a SCRAM-SHA-256 verifier") from None
    if len(parts.stored_key) != KEY_BYTES or len(parts.server_key) != KEY_BYTES:
        raise ValueError("not a SCRAM-SHA-256 verifier")
    return parts


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _canonical_b64(text: str) -> bytes:
    """`text` decoded, or `ValueError` unless it is canonical base64: the spelling `_b64` writes.
    How strict `b64decode(validate=True)` is about padding changed within Python 3.12's patch
    releases (3.12.3 accepts excess `=`, ledger N18), and no release refuses unused bits set, so
    the round trip decides on every release (as `transport._pem_certificates`, ledger N11)."""
    data = base64.b64decode(text, validate=True)
    if _b64(data) != text:
        raise ValueError("not canonical base64")
    return data
