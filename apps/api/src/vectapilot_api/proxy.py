"""Which proxies uvicorn trusts for the client address (M10 PR 9, D19 (b); zara's PR 9 review).

The per-client windows (`guards.clients`) count `request.client`, the address uvicorn's
`ProxyHeadersMiddleware` puts in the ASGI scope: the platform proxy's forwarded client when the
connection comes from a proxy uvicorn trusts, the connection's own peer otherwise. Which proxies it
trusts is a uvicorn setting, not ours, read from the process environment:
`UVICORN_FORWARDED_ALLOW_IPS` (the CLI's `--forwarded-allow-ips`, which the image's `uvicorn`
command reads first) or `FORWARDED_ALLOW_IPS` (uvicorn's own fallback, also what `uvicorn.run`
reads). A deployed `create_app` refuses to start unless that trust is a decision
(`require_deployed_settings`):

- **Set explicitly**: unset, uvicorn trusts loopback only, so behind the platform every client is
  the proxy and one client's window is everyone's (a login lockout for a whole business).
- **Never `*`, nor a network that covers every address** (`0.0.0.0/0`, `::/0`): uvicorn then trusts
  every peer and takes the left-most `X-Forwarded-For` entry that is not trusted, which with
  everything trusted is the left-most one, the entry the client writes. Each request could name a
  new client and the windows would count nothing.
- **Not loopback only**: the same as unset, written out.
- **Each entry an IP address or a network**: uvicorn treats any other entry as a literal host
  name, which a typo would silently become.
- **No `UVICORN_UDS` or `UVICORN_FD`**: a Unix socket or an inherited descriptor carries no client
  address, so every client would share `guards.clients.UNKNOWN_CLIENT`'s window.
- **Not `UVICORN_PROXY_HEADERS` off**: without the middleware every client is the proxy.

**What this cannot see** (written in the plan's PR 14 note): flags on the `uvicorn` command line
(`--forwarded-allow-ips`, `--uds`, `--fd`, `--no-proxy-headers`) override these variables and are
invisible to the app. The image's command sets none of them (`apps/api/Dockerfile`), and the deploy
spec must set the trust through the environment only.

Standard library only; fixed text, never a value from the environment (R7).
"""

import ipaddress
from collections.abc import Mapping
from typing import Final

FORWARDED_ALLOW_VARIABLES: Final = ("UVICORN_FORWARDED_ALLOW_IPS", "FORWARDED_ALLOW_IPS")
"""uvicorn's two names for `--forwarded-allow-ips`, in the order its CLI reads them."""
SOCKET_VARIABLES: Final = ("UVICORN_UDS", "UVICORN_FD")
PROXY_HEADERS_VARIABLE: Final = "UVICORN_PROXY_HEADERS"
FALSE_WORDS: Final = frozenset({"0", "false", "f", "no", "n", "off"})
"""What click reads as false for a boolean flag's environment variable (case-insensitive)."""

PROXY_TRUST_UNSET: Final = (
    "FORWARDED_ALLOW_IPS or UVICORN_FORWARDED_ALLOW_IPS must be set on a deployed environment"
    " (D19 (b)): unset, uvicorn trusts loopback only and every client behind the platform counts"
    " as its proxy"
)
PROXY_TRUST_ANY: Final = (
    "FORWARDED_ALLOW_IPS and UVICORN_FORWARDED_ALLOW_IPS must not be '*' or a network covering"
    " every address (D19 (b)): uvicorn would take the client-written X-Forwarded-For entry"
)
PROXY_TRUST_LOOPBACK: Final = (
    "FORWARDED_ALLOW_IPS and UVICORN_FORWARDED_ALLOW_IPS must name the platform's proxy, not"
    " loopback only (D19 (b)): every client behind the platform would count as its proxy"
)
PROXY_TRUST_INVALID: Final = (
    "FORWARDED_ALLOW_IPS and UVICORN_FORWARDED_ALLOW_IPS must list IP addresses or networks only,"
    " separated by commas (D19 (b))"
)
PROXY_SOCKET_REFUSED: Final = (
    "UVICORN_UDS and UVICORN_FD must not be set on a deployed environment (D19 (b)): a socket"
    " carries no client address, so every client would share one window"
)
PROXY_HEADERS_OFF: Final = (
    "UVICORN_PROXY_HEADERS must not turn proxy headers off on a deployed environment (D19 (b)):"
    " every client would count as the platform's proxy"
)


def _trust_problem(value: str) -> str | None:
    entries = [entry.strip() for entry in value.split(",")]
    if any(entry == "*" for entry in entries):
        return PROXY_TRUST_ANY
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for entry in entries:
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            return PROXY_TRUST_INVALID
    if any(network.prefixlen == 0 for network in networks):
        return PROXY_TRUST_ANY
    if all(network.is_loopback for network in networks):
        return PROXY_TRUST_LOOPBACK
    return None


def proxy_trust_problems(environ: Mapping[str, str]) -> list[str]:
    """The module docstring's refusals for `environ` (the process environment), in a fixed
    order, each at most once; an empty value counts as unset."""
    problems: list[str] = []
    values = [environ[name] for name in FORWARDED_ALLOW_VARIABLES if environ.get(name, "").strip()]
    if not values:
        problems.append(PROXY_TRUST_UNSET)
    for value in values:
        if (problem := _trust_problem(value)) is not None and problem not in problems:
            problems.append(problem)
    if any(environ.get(name, "") != "" for name in SOCKET_VARIABLES):
        problems.append(PROXY_SOCKET_REFUSED)
    if environ.get(PROXY_HEADERS_VARIABLE, "").strip().lower() in FALSE_WORDS:
        problems.append(PROXY_HEADERS_OFF)
    return problems
