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
- **Each entry an IP address or a network, read as uvicorn reads it**: uvicorn treats any other
  entry as a literal host name, which a typo would silently become, and it parses a network
  strictly (`ipaddress.ip_network(entry)`), so `10.0.0.1/8` (host bits set) becomes such a literal
  and trusts nobody. Here it is refused as invalid (zara's S1 on PR 14b).
- **Narrow** (decided 2026-12-24 by shesha, Q1 (a); the bounds are [proposal], the platform's real
  range is read on the day): no IPv4 network wider than /16 and no IPv6 network wider than /48,
  and all entries together, merged per family (`ipaddress.collapse_addresses`), fewer addresses
  than an IPv4 /8 or an IPv6 /32. Every client whose connection comes from a trusted address may
  write its own `X-Forwarded-For`, so a trust as wide as the internet (`0.0.0.0/1,128.0.0.0/1`,
  two halves no `/0` rule sees) is the same as `*`. An IPv4-mapped IPv6 network
  (`::ffff:0:0/96` and its subnets) is judged as the IPv4 network it maps, and any IPv6 network
  holding all of them as `0.0.0.0/0` [proposal]: uvicorn never matches an IPv4 client against an
  IPv6 network today, so this only tightens.
- **No `UVICORN_UDS` or `UVICORN_FD`**: a Unix socket or an inherited descriptor carries no client
  address, so every client would share `guards.clients.UNKNOWN_CLIENT`'s window.
- **Not `UVICORN_PROXY_HEADERS` off**: without the middleware every client is the proxy.

**One uvicorn process per container** (`worker_problems`, zara's N6 on PR 14b, [proposal],
tighten-only): `UVICORN_WORKERS` and `WEB_CONCURRENCY` unset or exactly `1`. D16 (a)'s connection
budget counts one engine (pool plus overflow) per instance, so a second worker process per
container would open connections past `db_connection_budget` and the app role's limit. The deploy
spec sets neither (its variable allowlist) and the image's command has no `--workers` flag.

**What this cannot see** (written in the plan's PR 14 note): flags on the `uvicorn` command line
(`--forwarded-allow-ips`, `--uds`, `--fd`, `--no-proxy-headers`, `--workers`) override these
variables and are invisible to the app. The image's command sets none of them (`apps/api/Dockerfile`
and `Dockerfile.deploy`), and the deploy spec's services carry no `run_command`, so that command
runs (Q3 (a), `deploy.appspec`): the trust comes from the environment only.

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
    " separated by commas, each network without host bits (D19 (b))"
)
PROXY_TRUST_WIDE: Final = (
    "FORWARDED_ALLOW_IPS and UVICORN_FORWARDED_ALLOW_IPS must name the platform's proxy narrowly"
    " (D19 (b), Q1 (a)): no IPv4 network wider than /16, no IPv6 network wider than /48, and all"
    " of them together less than an IPv4 /8 or an IPv6 /32; any client inside a trusted network"
    " can write its own X-Forwarded-For"
)
WIDEST_PREFIX: Final = {4: 16, 6: 48}
"""[proposal, Q1 (a)] The shortest prefix one entry may have, per IP version."""
WIDEST_MERGED: Final = {4: 8, 6: 32}
"""[proposal, Q1 (a)] All entries of one IP version together must hold fewer addresses than one
network of this prefix (the IPv6 bound is ours: a /32 is a whole provider's allocation)."""
IPV4_MAPPED: Final = ipaddress.IPv6Network("::ffff:0:0/96")
PROXY_SOCKET_REFUSED: Final = (
    "UVICORN_UDS and UVICORN_FD must not be set on a deployed environment (D19 (b)): a socket"
    " carries no client address, so every client would share one window"
)
PROXY_HEADERS_OFF: Final = (
    "UVICORN_PROXY_HEADERS must not turn proxy headers off on a deployed environment (D19 (b)):"
    " every client would count as the platform's proxy"
)
WORKER_VARIABLES: Final = ("UVICORN_WORKERS", "WEB_CONCURRENCY")
"""uvicorn's CLI reads `--workers` as `UVICORN_WORKERS` (its `UVICORN` prefix), and its `Config`
falls back to `WEB_CONCURRENCY` (uvicorn 0.54.0)."""
WORKERS_REFUSED: Final = (
    "UVICORN_WORKERS and WEB_CONCURRENCY must be unset or 1 on a deployed environment (one uvicorn"
    " process per container, D16 (a)) [proposal]: the connection budget counts one engine per"
    " instance, so a second worker would open connections past it"
)


Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _judged(network: Network) -> Network:
    """`network` as the width rules judge it: an IPv4-mapped IPv6 network as the IPv4 network it
    maps, an IPv6 network holding every mapped address as `0.0.0.0/0` (module docstring)."""
    if isinstance(network, ipaddress.IPv6Network):
        if network.subnet_of(IPV4_MAPPED):
            mapped = int(network.network_address) & 0xFFFF_FFFF
            return ipaddress.IPv4Network((mapped, network.prefixlen - IPV4_MAPPED.prefixlen))
        if network.supernet_of(IPV4_MAPPED):
            return ipaddress.IPv4Network("0.0.0.0/0")
    return network


def _too_wide(networks: list[Network]) -> bool:
    if any(network.prefixlen < WIDEST_PREFIX[network.version] for network in networks):
        return True
    v4 = [network for network in networks if isinstance(network, ipaddress.IPv4Network)]
    v6 = [network for network in networks if isinstance(network, ipaddress.IPv6Network)]
    merged4 = sum(network.num_addresses for network in ipaddress.collapse_addresses(v4))
    merged6 = sum(network.num_addresses for network in ipaddress.collapse_addresses(v6))
    return merged4 >= 1 << (32 - WIDEST_MERGED[4]) or merged6 >= 1 << (128 - WIDEST_MERGED[6])


def _trust_problem(value: str) -> str | None:
    entries = [entry.strip() for entry in value.split(",")]
    if any(entry == "*" for entry in entries):
        return PROXY_TRUST_ANY
    networks: list[Network] = []
    for entry in entries:
        try:  # strict, as uvicorn parses a network: host bits set is no network (zara's S1)
            networks.append(ipaddress.ip_network(entry, strict=True))
        except ValueError:
            return PROXY_TRUST_INVALID
    judged = [_judged(network) for network in networks]
    if any(network.prefixlen == 0 for network in judged):
        return PROXY_TRUST_ANY
    if all(network.is_loopback for network in networks):
        return PROXY_TRUST_LOOPBACK
    if _too_wide(judged):
        return PROXY_TRUST_WIDE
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


def worker_problems(environ: Mapping[str, str]) -> list[str]:
    """The module docstring's one-process refusal for `environ` (the process environment): either
    variable present with anything but `1` (an empty value included: fail closed)."""
    if any(name in environ and environ[name].strip() != "1" for name in WORKER_VARIABLES):
        return [WORKERS_REFUSED]
    return []
