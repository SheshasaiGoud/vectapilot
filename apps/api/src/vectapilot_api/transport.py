"""Transport rules for database and Redis URLs (M10 PR 6; ADR 0021 D15 (a'), ananya m6).

Pure functions over a URL's text: each returns None or a fixed refusal that names settings and
rules, never the URL, a host or a password (R7). Which environments they bind is decided by the
callers through `config.PLAIN_TRANSPORT_ENVIRONMENTS`, an allowlist: local, test and ci keep their
plain URLs (their servers have no certificates) but must name a host of this machine or of the
compose stack; every other environment, deployed or added later, needs verified TLS.

**Postgres** (asyncpg through SQLAlchemy 2.1.4): SQLAlchemy hands the URL's query to
`asyncpg.connect` as keyword arguments (`create_connect_args`), so a query key can change where
and how asyncpg connects (`host=`, `dsn=`, `direct_tls=`...). Outside the plain environments:
- the query is an allowlist, `ssl` alone (zara's PR 6 review, S1): any other key (`sslmode`,
  `SSLMODE`, `host`, `dsn`, `ssl+`...) is refused;
- `ssl` appears once (a repeated key reaches asyncpg as a tuple, which asyncpg 0.32.0 reads as
  `disable`) and says `verify-full`: the server's certificate chains to a trusted CA and names the
  host. Every deployed URL needs it, the API's own included (shesha, 2026-12-11, S3): asyncpg
  reads the provider's CA certificate (public, not a secret) from `PGSSLROOTCERT` or
  `~/.postgresql/root.crt`, and without one refuses to connect, so the rule fails closed.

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
OpenSSL's security level 2 still refuses TLS 1.0 and 1.1 today, measured with OpenSSL 3.5.9);
`PGSSLMAXPROTOCOLVERSION` caps the version (`TLSv1.2` switches TLS 1.3 off). Each is pinned in
`tests/test_tls_env.py` without a network; the handshakes (the CRL file's CA accepted, TLS 1.3
off) were measured by hand on 2026-12-18 with throwaway keys that were never committed.
`OPENSSL_CONFIG_ENV_VARS` too (zara's review S1): OpenSSL reads `OPENSSL_CONF` once, at process
start, and its `system_default` section applies to every context, asyncpg's and redis-py's
included (`MaxProtocol = TLSv1.2` caps both at TLS 1.2; measured, and pinned in a subprocess).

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
"""

from collections.abc import Mapping, Sequence
from typing import Final
from urllib.parse import parse_qs, urlsplit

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
REDIS_TLS_ENV_REFUSED: Final = (
    "{names} must not be set on this environment, empty included: they change redis-py's TLS"
    " context (they replace the trust store, write the TLS session keys or change OpenSSL's TLS"
    " settings) (M10 ledger N8): unset them"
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
    """Why `url` is not a verified TLS connection with nothing else in its query, or None."""
    try:
        query = make_url(url).query
    except (ArgumentError, ValueError):
        return POSTGRES_URL_UNREADABLE
    if set(query) - POSTGRES_QUERY_KEYS:
        return POSTGRES_QUERY_REFUSED
    if query.get("ssl") != POSTGRES_VERIFIED_MODE:  # a tuple (repeated key) never equals it
        return POSTGRES_VERIFY_FULL_REQUIRED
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
