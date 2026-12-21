"""The client a per-client window counts (M10 PR 9, D19 (b)): a short-lived hash of its IP address.

**Where the address comes from.** Only the ASGI scope's `client`, which the server fills: uvicorn's
`ProxyHeadersMiddleware` (on by default, `proxy_headers=True`) replaces the TCP peer with the
right-most untrusted address of `X-Forwarded-For` **only when the peer is one of
`--forwarded-allow-ips`** (uvicorn's default: `127.0.0.1`). From any other peer the header is
ignored, so a client cannot choose its own address by sending one (`tests/guards/test_clients.py`
drives uvicorn's own middleware to prove it). This module never reads `X-Forwarded-For`,
`Forwarded` or a platform's header itself: one reader, with one trust rule. Which header the
platform sends and which proxy addresses to trust are PR 14's to set and check [to verify on the
day]: behind a proxy that uvicorn does not trust, every client shares the proxy's address, and its
window becomes one more per-business window (the per-business windows stay the ceiling either
way).

**What a window is keyed by.** `ClientHasher.hash(business_id, address)`: the first 16 hex
characters of HMAC-SHA256 over `business_id` and the address, under a random key that lives in this
process's memory only and is replaced every `SALT_ROTATION_SECONDS` [proposal: one hour, not a
measurement]. So:
- **no raw address is stored or logged** by the limiter: Redis holds the hash, inside a key that
  names the business first (`guards.limits`), for one window (60 s), and nothing here logs;
- **the hash is short-lived**: once the key is replaced, nobody (this process included) can tell
  whether an old hash and a new one are the same client, and without the key a hash cannot be
  reversed by trying every IPv4 address, as a plain SHA-256 could;
- **the business is in the hash**, so one address has unrelated hashes in two businesses.

Known limits [proposal, stated rather than hidden]: the key is per process, so with N API processes
behind one hostname a client gets up to N windows (staging and production run one process per
surface under D1 (a): `db_api_instances`); at a rotation a client's window starts again (at most
twice the window once an hour); clients behind one NAT share a window.

**Normalization.** An IPv4 address as written; an IPv4-mapped IPv6 address as its IPv4 address;
any other IPv6 address as its /64 network (one subscriber usually holds a whole /64, so per-address
windows would be free to evade [proposal]); anything else (no client, a unix socket, the test
client's `testclient`) as `UNKNOWN_CLIENT`, one shared window per business.

**The queue's network key** (ledger N5, Q-N5-1 (a), decided by shesha 2026-12-18): a hand-off
row's `client_group` (migration 0019), which `staff.handoffs` groups the urgent queue by so a
flood from one network cannot bury another network's item. `ClientHasher.network_key(business_id,
host)`: the first 16 hex characters of HMAC-SHA256 under **the same hourly key**, over
`GROUP_DOMAIN` LF `business_id` LF the network (`group_network`): an IPv4 address as written, an
IPv4-mapped IPv6 address as its IPv4 address, any other IPv6 address as its **/48**
(`IPV6_GROUP_PREFIX`: one site's allocation, so a flood from one /48's 65,536 /64s is one group),
and **no key at all** (None, stored as NULL, a group of one) for anything else, never a shared
"unknown" group. Some IPv6 forms carry an IPv4 address in their low bits and so fold more than
one client into one /48 (zara N8): IPv4-translated `::ffff:0:a.b.c.d` and IPv4-compatible
`::a.b.c.d` (both `::/48`), NAT64's `64:ff9b::/96` (`64:ff9b::/48`: every IPv4 client of the
gateway) and Teredo `2001:0::/32` (by the server address's high 16 bits). More grouping, never
less: such clients only move each other later in the queue, never a flood earlier. The domain
comes first, so a key never equals the limiter's hash of the same address (an address never
holds LF, so no business id can make the two messages equal). It
inherits the window hash's properties: never an address, unlinkable once the key is replaced
(at most an hour, and every restart: a network gets a new group each hour and process, so more
groups, never fewer), and the business inside. Never sent, logged, traced, exported or counted
in a metric (`tests/staff/test_group_sweep.py`).

Standard library only: `hmac`, `hashlib`, `secrets`, `ipaddress`.
"""

import hashlib
import hmac
import ipaddress
import re
import secrets
import time
from collections.abc import Callable
from typing import Final, NewType

from fastapi import Request

CLIENT_HASH_HEX: Final = 16
"""As `guards.limits.CUSTOMER_HASH_HEX`: 64 bits, enough to tell clients of one business apart."""
SALT_BYTES: Final = 32
SALT_ROTATION_SECONDS: Final = 3_600
"""How long one HMAC key lives [proposal: one hour, not a measurement] (module docstring)."""
IPV6_PREFIX: Final = 64
UNKNOWN_CLIENT: Final = "unknown"
"""The address of a request without a parseable IP peer (module docstring)."""

ClientHash = NewType("ClientHash", str)
"""`ClientHasher.hash`'s output: 16 lowercase hex characters."""
CLIENT_HASH_PATTERN: Final = re.compile(rf"[0-9a-f]{{{CLIENT_HASH_HEX}}}")

GROUP_DOMAIN: Final = "group"
"""The first line of a network key's HMAC message (module docstring): never the limiter's."""
IPV6_GROUP_PREFIX: Final = 48
"""An IPv6 network key's prefix (Q-N5-1 (a)): one /48, not the limiter's /64."""
ClientGroup = NewType("ClientGroup", str)
"""`ClientHasher.network_key`'s output: 16 lowercase hex characters (migration 0019's CHECK)."""
CLIENT_GROUP_PATTERN: Final = re.compile(rf"[0-9a-f]{{{CLIENT_HASH_HEX}}}")


def group_network(host: str | None) -> str | None:
    """The network a queue key names (module docstring): an IPv4 address, an IPv4-mapped IPv6
    address as its IPv4 address, any other IPv6 address as its /48; None for anything else."""
    if host is None:
        return None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((address, IPV6_GROUP_PREFIX), strict=False))
    return str(address)


def normalize_address(host: str | None) -> str:
    """The address a window counts (module docstring, "Normalization")."""
    if host is None:
        return UNKNOWN_CLIENT
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return UNKNOWN_CLIENT
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((address, IPV6_PREFIX), strict=False))
    return str(address)


def client_address(request: Request) -> str:
    """The request's normalized client address, from the ASGI scope only (module docstring)."""
    client = request.client
    return normalize_address(None if client is None else client.host)


class ClientHasher:
    """The process's rotating HMAC key and the hash it gives (module docstring). One per app
    (`create_app`): building it makes no call; the first key is drawn on first use.

    `clock` and `salt` are test seams: a monotonic clock in seconds and the key source."""

    def __init__(
        self,
        *,
        rotation_s: int = SALT_ROTATION_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        salt: Callable[[int], bytes] = secrets.token_bytes,
    ) -> None:
        if rotation_s < 1:
            raise ValueError("a key lives at least one second")
        self._rotation_s = rotation_s
        self._clock = clock
        self._salt = salt
        self._epoch: int | None = None
        self._key = b""

    def __repr__(self) -> str:
        return "ClientHasher()"  # never the key

    def _current_key(self) -> bytes:
        epoch = int(self._clock() // self._rotation_s)
        if epoch != self._epoch:
            self._epoch, self._key = epoch, self._salt(SALT_BYTES)
        return self._key

    def hash(self, business_id: str, address: str) -> ClientHash:
        """16 hex characters of HMAC-SHA256(key, `business_id` LF `address`)."""
        message = f"{business_id}\n{address}".encode()
        digest = hmac.new(self._current_key(), message, hashlib.sha256).hexdigest()
        return ClientHash(digest[:CLIENT_HASH_HEX])

    def of(self, request: Request, business_id: str) -> ClientHash:
        """The hash of `request`'s client in `business_id` (`client_address`)."""
        return self.hash(business_id, client_address(request))

    def network_key(self, business_id: str, host: str | None) -> ClientGroup | None:
        """The queue's network key of `host` in `business_id` (module docstring): 16 hex
        characters of HMAC-SHA256(key, `GROUP_DOMAIN` LF `business_id` LF network) under the
        current hourly key, or None when `host` is no IP address."""
        network = group_network(host)
        if network is None:
            return None
        message = f"{GROUP_DOMAIN}\n{business_id}\n{network}".encode()
        digest = hmac.new(self._current_key(), message, hashlib.sha256).hexdigest()
        return ClientGroup(digest[:CLIENT_HASH_HEX])


def get_client_hasher(request: Request) -> ClientHasher:
    """The app's hasher (`app.state.client_hasher`, built by `create_app`)."""
    hasher: ClientHasher = request.app.state.client_hasher
    return hasher
