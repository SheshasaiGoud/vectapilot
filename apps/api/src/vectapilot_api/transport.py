"""Transport rules for database and Redis URLs (M10 PR 6; ADR 0021 D15 (a'), ananya m6).

Functions over a URL's text or the process's environment (one also asks whether a path exists,
N13): each returns None or a fixed refusal that names settings and rules, never the URL, a host,
a password or a path (R7). Which environments they bind is decided by the callers through
`config.PLAIN_TRANSPORT_ENVIRONMENTS`, an allowlist: local, test and ci keep their plain URLs
(their servers have no certificates) but must name a host of this machine or of the compose stack
(the database and, since N14, Redis); every other environment, deployed or added later, needs
verified TLS.

**Postgres** (asyncpg through SQLAlchemy 2.1.4): SQLAlchemy hands the URL's query to
`asyncpg.connect` as keyword arguments (`create_connect_args`), so a query key can change where
and how asyncpg connects (`host=`, `dsn=`, `direct_tls=`...). Outside the plain environments:
- the query is an allowlist, `ssl` alone (zara's PR 6 review, S1): any other key (`sslmode`,
  `SSLMODE`, `host`, `dsn`, `ssl+`...) is refused;
- `ssl` appears once (a repeated key reaches asyncpg as a tuple, which asyncpg 0.32.0 reads as
  `disable`) and says `verify-full`: the server's certificate chains to a trusted CA and names the
  host. Every deployed URL needs it, the API's own included (shesha, 2026-12-11, S3): asyncpg
  reads the provider's CA certificate (public, not a secret) from `PGSSLROOTCERT` or
  `~/.postgresql/root.crt`, and without one refuses to connect, so the rule fails closed;
- the URL names a network host: not empty and not a path (zara's S1 on N11, 2026-12-21). Without a
  host asyncpg 0.32.0 reads `PGHOST` (`connect_utils.py:562-565`) and else tries its socket
  directories `/run/postgresql`, `/var/run/postgresql`, `/tmp` and `/private/tmp` before
  `localhost` (567-574); a host starting with `/` is a socket too (644-648). A Unix socket never
  starts TLS (`__connect_addr`, 1142-1144; no SSL retry for one, 1079-1080), so verify-full and
  N11's pin would not apply and the password would go to whatever listens there. With a host
  named, `PGHOST` is never read (`if not host:`, 562), so it is not refused. SQLAlchemy keeps a
  percent-encoded `%2Ftmp` literal (a DNS name that resolves nowhere, not a socket).

Outside the plain environments the process's environment must also not hold `SSLKEYLOGFILE`
(ledger N8, zara's runbook review S6): asyncpg 0.32.0 copies it into its verify-full context's
`keylog_filename` (`connect_utils.py:795-799`), so every database TLS session key would be
written to that file, and the file plus a capture decrypts the traffic. `SSL_CERT_FILE` and
`SSL_CERT_DIR` are not refused here: asyncpg's context loads only `PGSSLROOTCERT` (or
`~/.postgresql/root.crt`), never the default verify paths those two variables change.
Nor may it hold `POSTGRES_TLS_ENV_VARS` (N8's follow-up, 2026-12-18), which asyncpg reads into
the same context when the URL does not name them (and the query allowlist keeps them out of it):
`PGSSLCRL`'s file goes through `load_verify_locations` (`connect_utils.py:750-753`), so every
certificate in it becomes a trusted CA beside `PGSSLROOTCERT`'s, and a file holding another CA
and a CRL that CA signed makes verify-full accept that CA's certificates;
`PGSSLMINPROTOCOLVERSION` replaces asyncpg's own TLS 1.2 floor (`connect_utils.py:801-808`;
OpenSSL's security level 2 still refuses TLS 1.0 and 1.1 today, measured with OpenSSL 3.5.9,
python-build-standalone's under the local CPython 3.12.15: ledger N18 pins one CPython release,
not one OpenSSL, and the images link Debian's, which CI's deploy image check prints);
`PGSSLMAXPROTOCOLVERSION` caps the version (`TLSv1.2` switches TLS 1.3 off). Each is pinned in
`tests/test_tls_env.py` without a network; the handshakes (the CRL file's CA accepted, TLS 1.3
off) were measured by hand on 2026-12-18 with throwaway keys that were never committed.
`OPENSSL_CONFIG_ENV_VARS` too (zara's review S1): OpenSSL reads `OPENSSL_CONF` once, at process
start, and its `system_default` section applies to every context, asyncpg's and redis-py's
included (`MaxProtocol = TLSv1.2` caps both at TLS 1.2; measured, and pinned in a subprocess).

Nor may `~/.postgresql/root.crl` exist while `PGSSLCRL` is unset (ledger N13, zara's review of
N8's follow-up, 2026-12-18): asyncpg 0.32.0 then loads that file exactly as it loads `PGSSLCRL`'s
(`connect_utils.py:750-761`, the path from `pathlib.Path.home()` at `connect_utils.py:273-278`),
so its certificates become trusted CAs too (`postgres_root_crl_problem`: the path's existence
only, never its contents). Inert in the image: its user has no home directory
(`useradd --no-create-home`, `apps/api/Dockerfile:26`), so the rule binds an owner's machine.

And the trust anchor itself is required and pinned (ledger N11, zara's review of N8's follow-up,
built 2026-12-21; `postgres_root_cert_problem`): asyncpg 0.32.0 reads `PGSSLROOTCERT` only when
the URL names no `sslrootcert` (`connect_utils.py:704-705`; the query allowlist keeps it out), and
`if sslrootcert:` (706) treats an empty value as unset, falling back to `~/.postgresql/root.crt`
(709-713). It passes the text to `load_verify_locations(cafile=...)` unchanged: no `~` expansion
and no special value (libpq's `sslrootcert=system` is not asyncpg's: `system` is a relative file
name there). So outside the plain environments `PGSSLROOTCERT` must be an absolute path to a
regular file of PEM certificates, and every certificate in it must be the one whose DER's SHA-256
is `VECTAPILOT_DATABASE_CA_SHA256` (`CA_PIN_VARIABLE`, committed in `deploy/env/<environment>.env`
and rendered into the platform spec by PR 14; shesha exports it in section 3 of the runbook).

In the plain environments (zara's N3): the URL's host is one of `LOCAL_POSTGRES_HOSTS` (or none:
a local socket), and the query names no `host` or `dsn`, so a shell that says `local` never opens a
plain-text connection to a remote server; it reaches the deployment marker check only on a
database of this machine or of the compose stack.

**Redis** (redis-py 8.1.0), D15 (a') as decided under D1 (a): DigitalOcean's Managed Valkey has
no ACL users, so a deployed Redis URL is `rediss://` with the default user's password (a named
ACL user, D15 (a) on another platform, passes too: the rule asks for a password, not a name), and
the platform's trusted sources limit the server to the app (a setting of the platform, not of
this code). The query is an allowlist, `db` alone (S2): redis-py's defaults verify the
certificate against the system's trust store and the host name, and no key may change them (not
`ssl_cert_reqs`, not `ssl_ca_*`, not `ssl_ciphers`). Whether DigitalOcean's Valkey certificate
chains to a public CA is [to verify]: if it does not, PR 14 adds a CA-file setting.

Nor may the process's environment change them (ledger N8's Redis part, 2026-12-18): redis-py
8.1.0 builds its TLS context with `ssl.create_default_context()` (`redis/asyncio/connection.py:
1661`), which reads `DEFAULT_CONTEXT_ENV_VARS`: the key log, and through `load_default_certs`
OpenSSL's default verify paths, which `SSL_CERT_FILE` and `SSL_CERT_DIR` replace (a CA planted
there is trusted), and `OPENSSL_CONF` (above). Outside the plain environments none may be set,
an empty value included (`redis_tls_env_problem`). redis-py itself reads no environment
variable.

In the plain environments (ledger N14, zara's L1 on N8's follow-up, as N3 for Postgres): each
Redis URL is `redis://` to one of `LOCAL_REDIS_HOSTS`, with no `host` in its query
(`redis_local_problem`). Without it a shell whose `VECTAPILOT_ENVIRONMENT` is unset (`local` by
default, `cache purge`'s included) could reach a deployed Valkey with none of the rules above.
The host is read as redis-py reads it (`redis_host`, which `cache.config.redis_server` shares)
and then compared exactly, as N3, the smoke and the convoeval driver compare theirs: no
`inet_aton` spelling (`2130706433`, `127.1`), no trailing dot, no other loopback address. Those
foldings suit `redis_server`, where folding more refuses more, but an allowlist must not accept
a spelling the resolver reads differently: on this Mac (2026-12-18, `AI_NUMERICHOST`, no network)
`inet_aton` read `0177.0.0.1` as 127.0.0.1 where `getaddrinfo` read 177.0.0.1, and read
`127.0.0.1 evil.example` as 127.0.0.1 where `getaddrinfo` saw a name to look up. `::1` is not
listed (zara's review, 2026-12-18): no repo URL uses it, the compose stack publishes on 127.0.0.1
only, and pydantic writes `[0:0:0:0:0:0:0:1]` as `[::1]`, so Settings would have accepted a
spelling the rule refuses.

Accepted risk (zara's N7): outside compose, `redis` and `redis-cache`, like N3's `postgres`, are
names the resolver looks up, with its search list, so on a network where one of them resolves a
plain-environment process sends its plaintext Redis traffic there. That traffic is local and
synthetic; a deployed URL never passes, since its host is none of these names. A local forward to
a deployed server (`socat`, `ssh -L`, `stunnel`) passes every check: the runbook forbids it.
"""

import base64
import binascii
import hashlib
import hmac
import os
import re
import ssl
import stat
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Final
from urllib.parse import parse_qs, unquote, urlsplit

from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError

POSTGRES_VERIFIED_MODE: Final = "verify-full"
POSTGRES_QUERY_KEYS: Final = frozenset({"ssl"})
"""The only query key a deployed Postgres URL may carry (S1)."""
LOCAL_POSTGRES_HOSTS: Final = frozenset({"127.0.0.1", "::1", "localhost", "postgres"})
"""This machine, and the compose stack's Postgres service (`infra/compose.yaml`) (N3)."""
LOCAL_REDIRECT_KEYS: Final = frozenset({"host", "dsn"})
"""Query keys that would send asyncpg to another server than the URL's host (N3)."""
REDIS_QUERY_KEYS: Final = frozenset({"db"})
"""The only query key a deployed Redis URL may carry (S2)."""
LOCAL_REDIS_HOSTS: Final = frozenset({"127.0.0.1", "localhost", "redis", "redis-cache"})
"""This machine, and the compose stack's two Redis services (N14): exactly the hosts the repo's
own URLs use (`tests/test_redis_local.py` scans them): `127.0.0.1` (the Makefile,
`apps/api/.env.example`, CI's image runs, the MCP tests), `localhost` (CI's `api` jobs), `redis`
and `redis-cache` (`infra/compose.yaml`). No `::1` (module docstring)."""
LOCAL_REDIS_SCHEME: Final = "redis"
"""The only scheme in the plain environments (N14): what every local URL of the repo uses."""
REDIS_REDIRECT_KEYS: Final = frozenset({"host"})
"""A query key redis-py 8.1.0 passes to the connection as is: it connects to the query's `host`
when the URL names none (`parse_url` sets the URL's host only when there is one) (N14)."""
REDIS_DEFAULT_HOST: Final = "localhost"
"""Where redis-py connects when a URL names no host (its connection's default)."""

POSTGRES_VERIFY_FULL_REQUIRED: Final = (
    "the database URL must verify the server's certificate on this environment: ssl=verify-full"
    " once in its query, with the provider's CA certificate in PGSSLROOTCERT (D15 (a'), shesha"
    " 2026-12-11)"
)
POSTGRES_QUERY_REFUSED: Final = (
    "the database URL's query may name ssl alone on this environment (D15 (a')): any other key"
    " could change where or how asyncpg connects"
)
POSTGRES_URL_UNREADABLE: Final = "the database URL could not be read (D15 (a')): refused"
POSTGRES_HOST_REQUIRED: Final = (
    "the database URL must name a network host on this environment (not empty, not a /path):"
    " without one asyncpg connects over a Unix socket, which never starts TLS, so verify-full and"
    " the CA pin would not apply (M10 ledger N11, zara's S1)"
)
POSTGRES_LOCAL_HOST_REFUSED: Final = (
    "on local, test and ci the database URL must name a host of this machine or the compose stack"
    " (127.0.0.1, ::1, localhost or postgres), with no host or dsn in its query: a remote database"
    " needs its own VECTAPILOT_ENVIRONMENT and TLS (M10 PR 6)"
)

KEY_LOG_VARIABLE: Final = "SSLKEYLOGFILE"
"""The variable asyncpg reads for its TLS key log (N8): this exact name, as asyncpg and OpenSSL
read it."""
POSTGRES_KEY_LOG_REFUSED: Final = (
    "SSLKEYLOGFILE must not be set on this environment, empty included: asyncpg would write every"
    " database TLS session key to that file (M10 ledger N8): unset it"
)

DEFAULT_CONTEXT_ENV_VARS: Final = ("SSL_CERT_FILE", "SSL_CERT_DIR", "SSLKEYLOGFILE")
"""What Python's `ssl.create_default_context()` reads from the process environment (N8): OpenSSL's
default CA file and directory (each replaces the system trust store) and the key log. The Redis
rule refuses them; `config.TLS_ENV_VARS` (the providers' HTTP client) is this tuple."""
OPENSSL_CONFIG_ENV_VARS: Final = ("OPENSSL_CONF",)
"""OpenSSL's configuration file, read once at process start; its `system_default` section changes
every TLS context of the process (versions, ciphers). Both rules below refuse it (zara's S1).
`OPENSSL_MODULES` and `OPENSSL_ENGINES` are not measured: a proposal in the plan's ledger."""
REDIS_TLS_ENV_VARS: Final = (*DEFAULT_CONTEXT_ENV_VARS, *OPENSSL_CONFIG_ENV_VARS)
"""What the Redis rule refuses (N8's Redis part)."""
POSTGRES_TLS_ENV_VARS: Final = (
    "PGSSLCRL",
    "PGSSLMINPROTOCOLVERSION",
    "PGSSLMAXPROTOCOLVERSION",
    *OPENSSL_CONFIG_ENV_VARS,
)
"""What could weaken asyncpg 0.32.0's verify-full context beside `SSLKEYLOGFILE` (N8's
follow-up, module docstring): three variables asyncpg reads, and OpenSSL's configuration."""
POSTGRES_TLS_ENV_REFUSED: Final = (
    "{names} must not be set on this environment, empty included: they change asyncpg's"
    " verify-full context (a CRL file's certificates become trusted CAs; the TLS versions or"
    " ciphers change) (M10 ledger N8): unset them"
)
CRL_VARIABLE: Final = "PGSSLCRL"
ROOT_CRL: Final = (".postgresql", "root.crl")
"""The file asyncpg loads under the home directory when `PGSSLCRL` is unset or empty (N13)."""
POSTGRES_ROOT_CRL_REFUSED: Final = (
    "~/.postgresql/root.crl must not exist on this environment: with PGSSLCRL unset asyncpg loads"
    " it as PGSSLCRL, so its certificates become trusted CAs (M10 ledger N13): move it out of"
    " ~/.postgresql"
)
"""Fixed text: the path as `~`, never the expanded home (it can name a person)."""
ROOT_CERT_VARIABLE: Final = "PGSSLROOTCERT"
"""The trust anchor asyncpg loads for verify-full (N11): this exact name, as asyncpg reads it."""
CA_PIN_VARIABLE: Final = "VECTAPILOT_DATABASE_CA_SHA256"
"""The pin (N11): the SHA-256 of the provider's CA certificate's DER, 64 lowercase hex digits.
Read from the process environment by this exact name, as `PGSSLROOTCERT` is, so every command
reads the one value the API reads (a deployed `Settings` reads no `.env` either). Not a secret: a
CA certificate is public, and so is its fingerprint."""
CA_PIN: Final = re.compile(r"[0-9a-f]{64}")
"""What a pin looks like (also `deploy.envtemplate`'s rule for the template's value)."""
MAX_ROOT_CERT_BYTES: Final = 64 * 1024
"""The most `PGSSLROOTCERT`'s file may hold [proposal]: a CA certificate is about 1.5 KB."""
PEM_CERTIFICATE: Final = re.compile(
    rb"-----BEGIN CERTIFICATE-----\r?\n((?:[A-Za-z0-9+/=]+\r?\n)+)-----END CERTIFICATE-----"
    rb"(?:\r?\n|\Z)"
)
"""One PEM certificate block, as `openssl x509` writes it: nothing else may sit inside it or on
its BEGIN or END line, and the END line ends the line or the file (zara's N1: no next block or
text glued to it)."""
PEM_WHITESPACE: Final = b" \t\r\n"
POSTGRES_ROOT_CERT_REQUIRED: Final = (
    "PGSSLROOTCERT must name the provider's CA file by an absolute path on this environment:"
    " unset or empty, asyncpg falls back to ~/.postgresql/root.crt, and a relative path depends on"
    " the working directory (M10 ledger N11)"
)
POSTGRES_CA_PIN_REQUIRED: Final = (
    "VECTAPILOT_DATABASE_CA_SHA256 must be the SHA-256 fingerprint of the provider's CA"
    " certificate on this environment, 64 lowercase hex digits, as in deploy/env/<environment>.env"
    " (empty there until shesha fills it on the day) (M10 ledger N11)"
)
POSTGRES_ROOT_CERT_FILE_REFUSED: Final = (
    "PGSSLROOTCERT must name a regular file this process can read, at most 65536 bytes, never a"
    " symbolic link and writable by neither its group nor others: {reason} (M10 ledger N11)"
)
"""Fixed text with one of `ROOT_CERT_FILE_REASONS`, never the path (it can name a person)."""
ROOT_CERT_FILE_REASONS: Final = {
    "missing": "nothing is there",
    "link": "it is a symbolic link",
    "special": "it is not a regular file",
    "unreadable": "it cannot be read",
    "large": "it is larger than that",
    "writable": "its group or others can write it",
}
POSTGRES_ROOT_CERT_NOT_PEM: Final = (
    "PGSSLROOTCERT's file must hold PEM certificates and nothing else (BEGIN CERTIFICATE blocks"
    " and whitespace, at least one) (M10 ledger N11)"
)
POSTGRES_ROOT_CERT_UNPINNED: Final = (
    "every certificate in PGSSLROOTCERT's file must match VECTAPILOT_DATABASE_CA_SHA256 (the"
    " SHA-256 of its DER): asyncpg trusts each one it loads (M10 ledger N11)"
)
REDIS_TLS_ENV_REFUSED: Final = (
    "{names} must not be set on this environment, empty included: they change redis-py's TLS"
    " context (they replace the trust store, write the TLS session keys or change OpenSSL's TLS"
    " settings) (M10 ledger N8): unset them"
)

REDIS_LOCAL_HOST_REFUSED: Final = (
    "on local, test and ci {setting} must be a redis:// URL naming a host of this machine or the"
    " compose stack (127.0.0.1, localhost, redis or redis-cache, written so), with no host in its"
    " query: a remote Redis needs its own VECTAPILOT_ENVIRONMENT and TLS (M10 ledger N14)"
)
REDIS_TLS_REQUIRED: Final = (
    "{setting} must be a rediss:// URL on this environment (D15 (a'): TLS everywhere)"
)
REDIS_AUTH_REQUIRED: Final = (
    "{setting} must carry the server's password on this environment (D15 (a'): the default"
    " user's password on DigitalOcean Valkey, or a named ACL user's where the platform has them)"
)
REDIS_QUERY_REFUSED: Final = (
    "{setting}'s query may name db alone on this environment: redis-py's defaults verify the"
    " certificate and the host name, and no query key may change them (D15 (a'))"
)

REDIS_POOL_KEYS: Final = ("max_connections", "socket_timeout", "socket_connect_timeout")
"""Query keys that would replace the explicit pool settings: redis-py's `from_url` lets the URL's
query override the keyword arguments it is given (8.1.0, `ConnectionPool.from_url`)."""
REDIS_POOL_KEYS_REFUSED: Final = (
    "{setting} may not set max_connections, socket_timeout or socket_connect_timeout in its"
    " query: they would replace redis_max_connections and the Redis socket timeouts (M10 PR 6)"
)


def postgres_tls_problem(url: str) -> str | None:
    """Why `url` is not a verified TLS connection to a network host with nothing else in its
    query, or None (module docstring)."""
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        return POSTGRES_URL_UNREADABLE
    query = parsed.query
    if set(query) - POSTGRES_QUERY_KEYS:
        return POSTGRES_QUERY_REFUSED
    if query.get("ssl") != POSTGRES_VERIFIED_MODE:  # a tuple (repeated key) never equals it
        return POSTGRES_VERIFY_FULL_REQUIRED
    if not parsed.host or parsed.host.startswith("/"):  # zara's S1: a socket never starts TLS
        return POSTGRES_HOST_REQUIRED
    return None


def postgres_key_log_problem(environ: Mapping[str, str]) -> str | None:
    """Why `environ` (the process's) would log the database's TLS session keys, or None (N8).
    Present at all is refused, an empty value included: asyncpg skips an empty one today, but
    the rule should not depend on that. The fixed text names the variable, never its value."""
    if KEY_LOG_VARIABLE in environ:
        return POSTGRES_KEY_LOG_REFUSED
    return None


def variables_set(environ: Mapping[str, str], names: Sequence[str]) -> list[str]:
    """Those of `names` that `environ` holds, in `names`' order: the exact name, as OpenSSL,
    Python's `ssl` and asyncpg read it, an empty value included (fail closed). Only names from
    `names` come back, never a value, so a refusal built from them names no path."""
    return [name for name in names if name in environ]


def postgres_tls_env_problem(environ: Mapping[str, str]) -> str | None:
    """Why `environ` (the process's) would weaken asyncpg's verify-full context, or None (N8's
    follow-up): any of `POSTGRES_TLS_ENV_VARS` set. Fixed text naming the variables only."""
    if found := variables_set(environ, POSTGRES_TLS_ENV_VARS):
        return POSTGRES_TLS_ENV_REFUSED.format(names=", ".join(found))
    return None


def postgres_root_crl_problem(
    environ: Mapping[str, str], home: Callable[[], Path] = Path.home
) -> str | None:
    """Why asyncpg would trust the certificates of `~/.postgresql/root.crl`, or None (N13): it
    loads that file when `environ` (the process's) has no non-empty `PGSSLCRL` (a set one is its
    own rule's refusal, `postgres_tls_env_problem`), from the directory `home` returns: asyncpg's
    own `pathlib.Path.home()` by default (`$HOME`, else the password database), and no file when
    it raises `RuntimeError` or `KeyError`, as asyncpg reads none then. Anything at the path
    counts, a dangling link included (its target can appear later); its contents are never read.
    A file created after this check is outside it, as with every check made before a connection.
    Inert in the image (no home directory, `--no-create-home`). Fixed text, never the path."""
    if environ.get(CRL_VARIABLE):
        return None
    try:
        directory = home()
    except (RuntimeError, KeyError):
        return None
    if os.path.lexists(directory.joinpath(*ROOT_CRL)):
        return POSTGRES_ROOT_CRL_REFUSED
    return None


def postgres_root_cert_problem(environ: Mapping[str, str]) -> str | None:
    """Why asyncpg's verify-full context would not trust exactly the pinned CA, or None (N11).

    In order: `PGSSLROOTCERT` set, non-empty and absolute (`ROOT_CERT_VARIABLE`: empty is unset
    for asyncpg, which then reads `~/.postgresql/root.crt`; the home directory is never consulted
    here, so `HOME` makes no difference); `VECTAPILOT_DATABASE_CA_SHA256` 64 lowercase hex digits
    (`CA_PIN_VARIABLE`); the file read once (`_read_root_cert`: a regular file, never a symbolic
    link, writable by neither its group nor others, at most `MAX_ROOT_CERT_BYTES`); PEM
    certificate blocks and whitespace only, each block one certificate OpenSSL parses
    (`_pem_certificates`); and **every** certificate's DER hashing
    to the pin, compared with `hmac.compare_digest`. Every, not any: asyncpg's
    `load_verify_locations` trusts each certificate of the file, so one extra CA beside the pinned
    one would be trusted too. Copies of the pinned certificate pass (they add nothing).

    **Why no symbolic link** (the last path component; the directories above it resolve as the
    OS resolves them, macOS's `/tmp` is one): the check and asyncpg each open the path, and a link
    adds a second thing, its target, that can change between the two without the file itself
    being written. Neither an owner's downloaded CA file nor PR 14's mounted one needs a link.

    **What it cannot see** (TOCTOU): asyncpg re-reads the file at every new connection, and this
    check runs when an engine is built (`db.require_tls`) or when the API starts (`Settings`). A
    file replaced after the check is outside it, as with N13's `root.crl` and every check made
    before a connection; the file's permissions (read-only, never the app user's to write) are
    the control there. Handing asyncpg the bytes checked here (`cadata`) would close the gap; a
    proposal for PR 14, not built (it changes how every engine is built).

    Fixed text: never the path, its contents or the pin."""
    root = environ.get(ROOT_CERT_VARIABLE)
    if not root or not os.path.isabs(root):
        return POSTGRES_ROOT_CERT_REQUIRED
    pin = environ.get(CA_PIN_VARIABLE)
    if pin is None or not CA_PIN.fullmatch(pin):
        return POSTGRES_CA_PIN_REQUIRED
    data = _read_root_cert(root)
    if isinstance(data, str):
        return data
    certificates = _pem_certificates(data)
    if not certificates:
        return POSTGRES_ROOT_CERT_NOT_PEM
    if not all(hmac.compare_digest(hashlib.sha256(der).hexdigest(), pin) for der in certificates):
        return POSTGRES_ROOT_CERT_UNPINNED
    return None


def _file_refused(reason: str) -> str:
    return POSTGRES_ROOT_CERT_FILE_REFUSED.format(reason=ROOT_CERT_FILE_REASONS[reason])


def _read_root_cert(path: str) -> bytes | str:
    """`path`'s bytes, read once, or the refusal. `lstat` names a link or a special file;
    `O_NOFOLLOW` and `fstat` on the opened descriptor make sure what is read is a regular file
    that was no link when it was opened (`O_NONBLOCK`: opening a FIFO never waits), and that
    neither its group nor others may write (zara's N5: the file is the trust anchor; the
    directories above it are not checked)."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return _file_refused("missing")
    except OSError:
        return _file_refused("unreadable")
    if stat.S_ISLNK(info.st_mode):
        return _file_refused("link")
    if not stat.S_ISREG(info.st_mode):
        return _file_refused("special")
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return _file_refused("unreadable")
    with os.fdopen(descriptor, "rb") as opened:
        mode = os.fstat(opened.fileno()).st_mode
        if not stat.S_ISREG(mode):
            return _file_refused("special")
        if mode & (stat.S_IWGRP | stat.S_IWOTH):  # zara's N5: anyone else could swap the CA in
            return _file_refused("writable")
        try:
            data = opened.read(MAX_ROOT_CERT_BYTES + 1)
        except OSError:
            return _file_refused("unreadable")
    if len(data) > MAX_ROOT_CERT_BYTES:
        return _file_refused("large")
    return data


def _pem_certificates(data: bytes) -> list[bytes]:
    """The DER of each certificate block in `data`, or [] when `data` is anything but one or more
    `PEM_CERTIFICATE` blocks and whitespace, or a block's base64 is not canonical, or its DER is not
    exactly one certificate OpenSSL parses. Stricter than OpenSSL's own PEM reader (which skips
    text between blocks and reads CRLs and keys too), so both always see the same certificates."""
    found: list[bytes] = []
    position = 0
    while True:
        while position < len(data) and data[position] in PEM_WHITESPACE:
            position += 1
        if position == len(data):
            return found
        block = PEM_CERTIFICATE.match(data, position)
        if block is None:
            return []
        text = block.group(1).replace(b"\r", b"").replace(b"\n", b"")
        try:
            der = base64.b64decode(text, validate=True)
        except binascii.Error:
            return []
        # Canonical base64 only: how strict `validate=True` is about padding changed within
        # Python 3.12's patch releases (3.12.3 accepts excess `=`), so the round trip decides.
        if base64.b64encode(der) != text:
            return []
        if not _one_certificate(der):
            return []
        found.append(der)
        position = block.end()


def _one_certificate(der: bytes) -> bool:
    """Whether `der` is exactly one X.509 certificate, as OpenSSL parses it (an empty store, so
    nothing but `der` is counted)."""
    probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        probe.load_verify_locations(cadata=der)
    except (ssl.SSLError, ValueError):
        return False
    return probe.cert_store_stats()["x509"] == 1


def redis_tls_env_problem(environ: Mapping[str, str]) -> str | None:
    """Why `environ` (the process's) would weaken redis-py's TLS or log its session keys, or None
    (N8's Redis part): any of `REDIS_TLS_ENV_VARS` set. Fixed text naming the variables."""
    if found := variables_set(environ, REDIS_TLS_ENV_VARS):
        return REDIS_TLS_ENV_REFUSED.format(names=", ".join(found))
    return None


def postgres_local_problem(url: str) -> str | None:
    """Why `url`, in a plain environment, could reach a server outside this machine and the
    compose stack, or None (N3)."""
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        return POSTGRES_URL_UNREADABLE
    if parsed.host is not None and parsed.host not in LOCAL_POSTGRES_HOSTS:
        return POSTGRES_LOCAL_HOST_REFUSED
    if set(parsed.query) & LOCAL_REDIRECT_KEYS:
        return POSTGRES_LOCAL_HOST_REFUSED
    return None


def redis_host(url: str) -> str:
    """The host redis-py 8.1.0 connects to for a `redis://` or `rediss://` URL whose query names
    no `host`, in lower case: `parse_url` hands the resolver `unquote(hostname)`, where
    `urlsplit` lower-cases the hostname before the percent-decoding (`%52EDIS` reaches the
    resolver as `REDIS`), or `localhost` when the URL names none. Lower-cased again here: names
    compare without case in DNS and in the hosts file. Nothing more is folded (module docstring):
    `cache.config.redis_server` folds further for its own comparison. `ValueError` for text
    `urlsplit` cannot read (an unclosed `[`)."""
    return unquote(urlsplit(url).hostname or REDIS_DEFAULT_HOST).lower()


def redis_local_problem(url: str, setting: str) -> str | None:
    """Why the Redis URL `url` of `setting`, in a plain environment, could reach a server outside
    this machine and the compose stack, or None (N14): a scheme other than `redis://`, a host not
    exactly one of `LOCAL_REDIS_HOSTS` (`redis_host`), or a `host` in its query. A URL that
    cannot be read is refused too. Fixed text, never the URL."""
    refused = REDIS_LOCAL_HOST_REFUSED.format(setting=setting)
    try:
        parts = urlsplit(url)
        host = redis_host(url)
    except ValueError:
        return refused
    if parts.scheme != LOCAL_REDIS_SCHEME or host not in LOCAL_REDIS_HOSTS:
        return refused
    if set(parse_qs(parts.query, keep_blank_values=True)) & REDIS_REDIRECT_KEYS:
        return refused
    return None


def redis_tls_problem(url: str, setting: str) -> str | None:
    """Why the Redis URL `url` of `setting` is not D15 (a')'s transport, or None."""
    parts = urlsplit(url)
    if parts.scheme != "rediss":
        return REDIS_TLS_REQUIRED.format(setting=setting)
    if not parts.password:
        return REDIS_AUTH_REQUIRED.format(setting=setting)
    if set(parse_qs(parts.query, keep_blank_values=True)) - REDIS_QUERY_KEYS:
        return REDIS_QUERY_REFUSED.format(setting=setting)
    return None


def redis_pool_problem(url: str, setting: str) -> str | None:
    """Why the Redis URL `url` of `setting` would override the explicit pool settings, or None
    (every environment)."""
    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    if any(key in query for key in REDIS_POOL_KEYS):
        return REDIS_POOL_KEYS_REFUSED.format(setting=setting)
    return None
