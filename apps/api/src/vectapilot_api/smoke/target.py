"""What the deploy smoke may be pointed at, and what it refuses (M10 PR 15; R2, R6, R7, R13).

A `Target` is the environment, the two origins (D7 (a): the widget app and the staff app, each on
its own hostname), the sample businesses it probes and the client window it expects. `target()`
builds one or raises `Refused`, whose message names rules and arguments, never a value (R7):

- **The environment** is one of `config.SMOKE_ENVIRONMENTS`, written out: local, test, ci and
  staging (the M10 plan's ledger N9; zara S7 on the runbook draft). **Production is refused by
  decision**, first, before an origin is checked or a template read, and whether or not
  `deploy/env/production.env` exists: on production the smoke would queue urgent hand-offs for
  real staff and open real session windows. Until 2026-12-17 it was refused only because no
  production template existed, which PR 14 will change; the allowlist makes it a rule that
  changes only when that ledger row does. **Local, test and ci**
  (`config.LOCAL_ENVIRONMENTS`) need both origins on a loopback host (127.0.0.1, localhost or
  ::1), as the convoeval driver does. A **deployed** one (`config.DEPLOYED_ENVIRONMENTS`) needs
  both on https and on a DNS name (zara's review, S4): letters, digits and hyphens in two or more
  dot-separated labels (`DNS_NAME`), no trailing dot; never an IP address in any form
  `ipaddress` or `inet_aton` reads (`127.1`, `0x7f.1`), never all digits, never `localhost`,
  `*.localhost`, `*.local` or `*.internal`. The smoke's label must say what it ran against: a
  `staging` claim never comes from a laptop or a private address, a `local` run never reaches a
  deployed host.
- **Each origin** is `scheme://host[:port]` only: no user info, path, query or fragment, no
  port 0, and no whitespace or backtick anywhere in the argument.
- **Two or more distinct businesses**, each a valid business id: the cross-business probe needs a
  second business to read across. Which businesses a stack serves is the caller's (PR 14's spec,
  rule 9): nothing here names one.
- **The client window** (zara's review, S2 (i)): on a deployed environment N and M come from the
  environment's committed template, `deploy/env/<environment>.env` at HEAD
  (`envtemplate.SESSION_LIMIT_CLIENT` and `SESSION_LIMIT_BUSINESS`), the file PR 14 renders the
  platform spec from, so the smoke probes the number the stack runs; `--session-client-limit` and
  `--session-business-limit` are then only an assertion, refused on a mismatch. No template is
  refused. On local, test and ci (no template) the two arguments are required.
  N is at most `MAX_CLIENT_WINDOW` [proposal]: the check sends N + 1 session creations. M must be
  larger than N, or a 429 at N + 1 could come from the business's window and prove nothing about
  the client's (Settings already requires client <= business; equal is the case refused here).
- **The database CA pin** (ledger N11): on a deployed environment the same template must hold
  `VECTAPILOT_DATABASE_CA_SHA256` with a value (`envtemplate.database_ca_pin`). The smoke opens no
  database, but PR 14 renders the stack's pin from this file, and with it empty or missing every
  database connection of that stack is refused: the smoke says so first (exit 2) instead of
  reporting the failed checks of a stack that cannot have started.
- **The TLS environment** (ledger N12, zara's review of N8's follow-up): outside
  `config.PLAIN_TRANSPORT_ENVIRONMENTS` none of `SMOKE_TLS_ENV_VARS` may be set, an empty value
  included (`tls_env_problem`, checked by `cli.py` once the target is known). The client passes
  `trust_env=False`, so httpx2 reads neither `SSL_CERT_FILE` nor `SSL_CERT_DIR` itself, but on
  Linux (PR 14's runner) truststore loads OpenSSL's default verify paths
  (`truststore/_openssl.py:36-38`), which those two replace, and OpenSSL applies `OPENSSL_CONF`
  to every context: a CA planted there could fake a green smoke. `SSLKEYLOGFILE` is not refused:
  only `ssl.create_default_context()` copies it into a context, and the smoke's client never
  builds one (httpx2 with `trust_env=False` builds a `truststore.SSLContext`, a plain context);
  a key log would expose the smoke's own synthetic traffic, never make it pass
  (`tests/smoke/test_tls_env.py` pins both).

The paid and live flags (`PAID_FLAGS`) and a provider key in the process environment are refused
before anything else (`cli.py`): the smoke never needs either.
"""

import ipaddress
import re
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, get_args
from urllib.parse import urlsplit

from vectapilot_api.config import (
    DEPLOYED_ENVIRONMENTS,
    LOCAL_ENVIRONMENTS,
    PLAIN_TRANSPORT_ENVIRONMENTS,
    PROCESS_ENV_ONLY,
    PROVIDER_KEY_ENV_VARS,
    SMOKE_ENVIRONMENTS,
    Environment,
)
from vectapilot_api.deploy.envtemplate import (
    SESSION_LIMIT_BUSINESS,
    SESSION_LIMIT_CLIENT,
    TemplateError,
    database_ca_pin,
    parse_template,
    template_path,
)
from vectapilot_api.transport import (
    DEFAULT_CONTEXT_ENV_VARS,
    KEY_LOG_VARIABLE,
    OPENSSL_CONFIG_ENV_VARS,
    variables_set,
)

ENVIRONMENTS: Final[tuple[str, ...]] = get_args(Environment)
NOT_ALLOWED: Final = (
    "--environment must be local, test, ci or staging: production is refused by decision (the M10"
    " plan's ledger N9: the smoke queues urgent hand-offs for staff and opens session windows),"
    " with or without a committed template, until that ledger row changes"
)
LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "localhost", "::1"})
"""As `convoeval.driver.LOOPBACK_HOSTS`: this machine, written three ways."""
DNS_NAME: Final = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
"""A deployed origin's host (S4): LDH labels, at least two, no trailing dot."""
PRIVATE_SUFFIXES: Final = (".localhost", ".local", ".internal")
"""Names that never resolve to a public deployed app (RFC 6761, RFC 6762, the `internal` TLD)."""
MAX_CLIENT_WINDOW: Final = 100
"""The largest `session_limit_client_per_minute` the smoke will probe [proposal]: N + 1 creations
per run, each a session row on the target (ended again at the run's end)."""
MIN_BUSINESSES: Final = 2
BUSINESS_ID: Final = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
"""`guards.limits`' business id grammar (a key segment); `db.parse_business_id` checks the same."""
BUSINESS_ID_MAX: Final = 63
PAID_FLAGS: Final = ("--live", "--max-usd", "--allow-paid", "--paid")
"""Flags another command uses to spend money: refused by name, never parsed (R2)."""
PROVIDER_KEYS: Final = tuple(
    sorted({*PROVIDER_KEY_ENV_VARS, *PROCESS_ENV_ONLY.values(), "ANTHROPIC_AUTH_TOKEN"})
)
"""As the release check's (`evalgate.release.PROVIDER_KEYS`): a provider key under any name the
code or an SDK reads; its presence, even empty, in any letter case, refuses the run."""
FORBIDDEN_CHARACTERS: Final = re.compile(r"[\s`]")
SMOKE_TLS_ENV_VARS: Final = (
    *(name for name in DEFAULT_CONTEXT_ENV_VARS if name != KEY_LOG_VARIABLE),
    *OPENSSL_CONFIG_ENV_VARS,
)
"""Ledger N12: what could change what the smoke's HTTPS client trusts or how it negotiates on
Linux (module docstring): `SSL_CERT_FILE`, `SSL_CERT_DIR` and `OPENSSL_CONF`, never the key log."""
SMOKE_TLS_ENV_REFUSED: Final = (
    "{names} must not be set when --environment is not local, test or ci, empty included: on"
    " Linux the smoke's HTTPS client trusts a CA they name and applies OpenSSL's configuration,"
    " so a green smoke could be faked (M10 ledger N12): unset them"
)

Templates = Callable[[str], bytes | None]
"""`environment` -> its committed template's bytes at HEAD, or None (`envtemplate`)."""


class Refused(Exception):
    """The smoke cannot run as asked. Fixed text: rules and argument names, never a value."""


@dataclass(frozen=True)
class Target:
    environment: str
    widget_origin: str
    staff_origin: str
    businesses: tuple[str, ...]
    client_limit: int
    business_limit: int
    limits_from: str
    """Where N and M came from: the template's path, or the arguments (local, test and ci)."""

    @property
    def deployed(self) -> bool:
        return self.environment in DEPLOYED_ENVIRONMENTS

    def host(self, surface: str) -> str:
        origin = self.widget_origin if surface == "widget" else self.staff_origin
        return urlsplit(origin).hostname or ""


def paid_flags(argv: list[str]) -> list[str]:
    """The paid or live flags in `argv` (exact, or with `=value`), by name only."""
    return sorted(
        {flag for arg in argv for flag in PAID_FLAGS if arg == flag or arg.startswith(flag + "=")}
    )


def provider_keys(environ: dict[str, str]) -> list[str]:
    return sorted(name for name in environ if name.upper() in PROVIDER_KEYS)


def _inet_aton_parses(host: str) -> bool:
    try:
        socket.inet_aton(host)  # parsing only: no lookup, no network
    except (OSError, ValueError):
        return False
    return True


def deployed_host_ok(host: str) -> bool:
    """`host` is a public DNS name a deployed app can have (module docstring, S4)."""
    if not DNS_NAME.fullmatch(host):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    if _inet_aton_parses(host) or host.replace(".", "").isdigit():
        return False
    return host != "localhost" and not host.endswith(PRIVATE_SUFFIXES)


def origin(value: str, what: str, environment: str) -> str:
    """`value` as `scheme://host[:port]` for `environment` (module docstring), or `Refused`."""
    if FORBIDDEN_CHARACTERS.search(value):
        raise Refused(f"{what} must not contain whitespace or a backtick")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise Refused(f"{what} is not a valid URL") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise Refused(f"{what} must be an http or https URL with a host")
    if parsed.username is not None or parsed.password is not None:
        raise Refused(f"{what} must not carry user info")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise Refused(f"{what} must be an origin: no path, query or fragment")
    if port == 0:
        raise Refused(f"{what} must not name port 0")
    host = parsed.hostname
    if environment in LOCAL_ENVIRONMENTS and host not in LOOPBACK_HOSTS:
        raise Refused(
            f"{what} must be a loopback host (127.0.0.1, localhost or ::1) when --environment is"
            " local, test or ci: the smoke never labels a deployed host as local"
        )
    if environment in DEPLOYED_ENVIRONMENTS and (
        parsed.scheme != "https" or not deployed_host_ok(host)
    ):
        raise Refused(
            f"{what} must be an https origin on a public DNS name (letters, digits and hyphens in"
            " two or more labels; never an IP address, localhost, .local or .internal) when"
            " --environment is staging or production"
        )
    if environment not in LOCAL_ENVIRONMENTS | DEPLOYED_ENVIRONMENTS:  # pragma: no cover
        raise Refused("--environment is not a known environment")  # argparse's choices first
    shown = f"[{host}]" if ":" in host else host
    return f"{parsed.scheme}://{shown}" + ("" if port is None else f":{port}")


def _template_limits(environment: str, templates: Templates) -> tuple[int, int, str]:
    where = str(template_path(environment))
    data = templates(environment)
    if data is None:
        raise Refused(
            f"no committed {where} at HEAD: on a deployed environment the client window comes"
            " from its template"
        )
    try:
        parsed = parse_template(data, environment=environment)
    except TemplateError as error:
        raise Refused(str(error)) from None
    values = parsed.values
    limits: list[int] = []
    for name in (SESSION_LIMIT_CLIENT, SESSION_LIMIT_BUSINESS):
        raw = values.get(name)
        if raw is None or not raw.isdigit():
            raise Refused(f"{where} must set {name} to a whole number")
        limits.append(int(raw))
    try:
        database_ca_pin(parsed)  # ledger N11 (module docstring): present and filled
    except TemplateError as error:
        raise Refused(str(error)) from None
    return limits[0], limits[1], where


def tls_env_problem(environment: str, environ: Mapping[str, str]) -> str | None:
    """Why `environ` (the process's) could fake a green smoke against `environment`, or None
    (ledger N12, module docstring): outside `PLAIN_TRANSPORT_ENVIRONMENTS` any of
    `SMOKE_TLS_ENV_VARS` set. Fixed text naming the variables, never a value."""
    if environment in PLAIN_TRANSPORT_ENVIRONMENTS:
        return None
    if found := variables_set(environ, SMOKE_TLS_ENV_VARS):
        return SMOKE_TLS_ENV_REFUSED.format(names=", ".join(found))
    return None


def target(
    *,
    environment: str,
    widget_origin: str,
    staff_origin: str,
    businesses: list[str],
    client_limit: int | None,
    business_limit: int | None,
    templates: Templates,
) -> Target:
    """A checked `Target` (module docstring), or `Refused`."""
    if environment not in ENVIRONMENTS:
        raise Refused("--environment is not a known environment")
    if environment not in SMOKE_ENVIRONMENTS:  # ledger N9: before any origin or template read
        raise Refused(NOT_ALLOWED)
    widget = origin(widget_origin, "--widget-origin", environment)
    staff = origin(staff_origin, "--staff-origin", environment)
    if len(set(businesses)) != len(businesses) or len(businesses) < MIN_BUSINESSES:
        raise Refused(
            f"--business must name at least {MIN_BUSINESSES} distinct businesses: the"
            " cross-business probe reads across two"
        )
    if any(len(b) > BUSINESS_ID_MAX or not BUSINESS_ID.fullmatch(b) for b in businesses):
        raise Refused("--business must be a business id (lowercase letters, digits, hyphens)")
    if environment in DEPLOYED_ENVIRONMENTS:
        client, business, source = _template_limits(environment, templates)
        for given, found, flag, name in (
            (client_limit, client, "--session-client-limit", SESSION_LIMIT_CLIENT),
            (business_limit, business, "--session-business-limit", SESSION_LIMIT_BUSINESS),
        ):
            if given is not None and given != found:
                raise Refused(f"{flag} does not match {source}'s {name}")
    elif client_limit is None or business_limit is None:
        raise Refused(
            "--session-client-limit and --session-business-limit are required when"
            " --environment is local, test or ci (no committed template)"
        )
    else:
        client, business, source = client_limit, business_limit, "the arguments"
    if not 1 <= client <= MAX_CLIENT_WINDOW:
        raise Refused(f"the client window must be between 1 and {MAX_CLIENT_WINDOW} ({source})")
    if business <= client:
        raise Refused(
            f"the business window must be larger than the client window ({source}): otherwise"
            " a 429 at N + 1 could come from the business's window, not the client's"
        )
    return Target(environment, widget, staff, tuple(businesses), client, business, source)
