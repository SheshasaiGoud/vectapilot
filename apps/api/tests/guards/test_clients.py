"""M10 PR 9 (D19 (b)): the client a per-client window counts. Unit: no database, no Redis.

- **A spoofed header from outside the allowed proxy is ignored.** The app is wrapped in uvicorn's
  own `ProxyHeadersMiddleware` (what `--forwarded-allow-ips` configures, uvicorn 0.54.0), and the
  window's client is read from what reaches the route: from an untrusted peer, `X-Forwarded-For`
  changes nothing; from the trusted proxy, the client it names is counted. On session creation
  and on staff login alike.
- **No raw address is stored or logged**: the limiter receives 16 hex characters, which are not
  the address's SHA-256, differ per business and change when the process's key rotates; nothing
  is logged with the address or the hash.
- **Normalization**: IPv4 as written, IPv4-mapped IPv6 as IPv4, other IPv6 as its /64, anything
  else one `unknown` client.
"""

import ast
import hashlib
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from tests.auth.fakes import TOKEN, ScriptedConnection, ScriptedDatabase
from tests.staff.test_routes import used_link
from tests.widget.helpers import widget_settings
from tests.widget.served import SAME_ORIGIN, inserted
from vectapilot_api.guards import clients
from vectapilot_api.guards.clients import (
    CLIENT_HASH_PATTERN,
    UNKNOWN_CLIENT,
    ClientHasher,
    normalize_address,
)
from vectapilot_api.guards.fake_limiter import FakeLimiter
from vectapilot_api.guards.types import RouteSlug
from vectapilot_api.main import create_app

PROXY: Final = "10.0.0.7"
"""The platform's proxy, the one address `--forwarded-allow-ips` trusts here."""
PEER: Final = "203.0.113.9"
"""A client that connects directly (documentation range, RFC 5737)."""
SPOOFED: Final = "198.51.100.77"
"""What a client claims in `X-Forwarded-For`."""
REAL: Final = "192.0.2.44"
"""The client the trusted proxy names."""
BUSINESS: Final = "paws-and-co"


# ── Normalization ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("192.0.2.44", "192.0.2.44"),
        ("::ffff:192.0.2.44", "192.0.2.44"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff::1", "2001:db8:1:2::/64"),  # the same /64: one client
        ("testclient", UNKNOWN_CLIENT),
        ("", UNKNOWN_CLIENT),
        (None, UNKNOWN_CLIENT),
        ("192.0.2.44, 10.0.0.7", UNKNOWN_CLIENT),  # a raw header value is never parsed here
    ],
)
def test_an_address_is_normalized_before_it_is_hashed(host: str | None, address: str) -> None:
    assert normalize_address(host) == address


# ── The hash ─────────────────────────────────────────────────────────────────────────────────


@dataclass
class Clock:
    now: float = 0.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Salts:
    drawn: list[int] = field(default_factory=list)

    def __call__(self, size: int) -> bytes:
        self.drawn.append(size)
        return bytes([len(self.drawn)]) * size


def test_the_hash_is_16_hex_per_business_and_never_the_address_or_its_sha256() -> None:
    hasher = ClientHasher(salt=Salts())

    first = hasher.hash(BUSINESS, REAL)

    assert CLIENT_HASH_PATTERN.fullmatch(first)
    assert hasher.hash(BUSINESS, REAL) == first  # stable within a key's life
    assert hasher.hash("sunrise-clinic", REAL) != first  # the business is in the hash
    assert hasher.hash(BUSINESS, SPOOFED) != first
    assert REAL not in first
    assert first not in hashlib.sha256(f"{BUSINESS}\n{REAL}".encode()).hexdigest()
    assert repr(hasher) == "ClientHasher()"  # never the key


def test_the_key_rotates_so_an_old_hash_cannot_be_linked_to_a_new_one() -> None:
    clock, salts = Clock(), Salts()
    hasher = ClientHasher(rotation_s=3_600, clock=clock, salt=salts)

    before = hasher.hash(BUSINESS, REAL)
    clock.now = 3_599.9
    same = hasher.hash(BUSINESS, REAL)
    clock.now = 3_600.0
    after = hasher.hash(BUSINESS, REAL)

    assert before == same and after != before
    assert salts.drawn == [32, 32]  # one fresh 256-bit key per period, drawn lazily


def test_a_key_lives_at_least_one_second() -> None:
    with pytest.raises(ValueError, match="at least one second"):
        ClientHasher(rotation_s=0)


def test_two_apps_never_share_a_key() -> None:
    a, b = create_app(widget_settings()), create_app(widget_settings())

    assert a.state.client_hasher.hash(BUSINESS, REAL) != b.state.client_hasher.hash(BUSINESS, REAL)


# ── Behind uvicorn's proxy middleware: the spoofed header is ignored ────────────────────────


@dataclass
class RecordingLimiter(FakeLimiter):
    """`FakeLimiter` that also keeps each `admit`'s client hash (this test's only reader)."""

    clients: list[str | None] = field(default_factory=list)

    async def admit(
        self,
        business_id: str,
        route: RouteSlug,
        customer_ref: str | None = None,
        *,
        client: str | None = None,
    ) -> None:
        self.clients.append(client)
        await super().admit(business_id, route, customer_ref, client=client)


@dataclass
class Proxied:
    app: FastAPI
    limiter: RecordingLimiter

    def client(self, peer: str) -> TestClient:
        # uvicorn's own middleware, as `--forwarded-allow-ips` configures it; its ASGI types are
        # uvicorn's, narrower than Starlette's, hence the casts (the protocol is the same).
        wrapped = ProxyHeadersMiddleware(cast(Any, self.app), trusted_hosts=PROXY)
        return TestClient(cast(Any, wrapped), base_url="https://testserver", client=(peer, 40_000))

    def expected(self, address: str) -> str:
        hasher: ClientHasher = self.app.state.client_hasher
        return hasher.hash(BUSINESS, address)


@pytest.fixture
def proxied() -> Iterator[Proxied]:
    limiter = RecordingLimiter()
    yield Proxied(create_app(widget_settings(), limiter=limiter), limiter)


def create_session(client: TestClient, app: FastAPI, **headers: str) -> int:
    app.state.database = ScriptedDatabase(ScriptedConnection([[inserted()]]))
    response = client.post(
        "/v1/widget/sessions",
        json={"business_id": BUSINESS, "ui_language": "en"},
        headers={**SAME_ORIGIN, **headers},
    )
    return response.status_code


SPOOF_HEADERS: Final = [
    pytest.param({"x-forwarded-for": SPOOFED}, id="x-forwarded-for"),
    pytest.param({"x-real-ip": SPOOFED}, id="x-real-ip"),
    pytest.param({"forwarded": f"for={SPOOFED}"}, id="forwarded"),
    pytest.param({"do-connecting-ip": SPOOFED}, id="do-connecting-ip"),
    pytest.param({"true-client-ip": SPOOFED}, id="true-client-ip"),
    pytest.param({"cf-connecting-ip": SPOOFED}, id="cf-connecting-ip"),
]
"""Every header a platform or CDN uses to name a client (zara's PR 9 review: a mutant that preferred
`X-Real-IP` passed every test before this list). Only uvicorn's middleware may change the client."""


CLIENT_HEADER_PARTS: Final = ("forwarded", "real-ip", "connecting-ip", "client-ip")


@pytest.mark.parametrize("headers", SPOOF_HEADERS)
def test_session_creation_ignores_a_client_header_from_an_untrusted_peer(
    proxied: Proxied, headers: dict[str, str]
) -> None:
    with proxied.client(PEER) as client:
        status = create_session(client, proxied.app, **headers)

    assert status == 201
    assert proxied.limiter.clients == [proxied.expected(PEER)]  # the peer, never the claim
    assert proxied.limiter.clients != [proxied.expected(SPOOFED)]


@pytest.mark.parametrize("headers", [h for h in SPOOF_HEADERS if h.id != "x-forwarded-for"])
def test_even_the_trusted_proxy_names_a_client_only_by_x_forwarded_for(
    proxied: Proxied, headers: dict[str, str]
) -> None:
    # The platform's proxy itself: uvicorn reads `X-Forwarded-For` only, so any other header is
    # ignored and the connection's own peer (the proxy) is counted.
    with proxied.client(PROXY) as client:
        status = create_session(client, proxied.app, **headers)

    assert status == 201
    assert proxied.limiter.clients == [proxied.expected(PROXY)]


def test_the_client_module_never_reads_a_request_header() -> None:
    # Static (zara's PR 9 review): `guards/clients.py` reads `request.client` only; any read of
    # `.headers` (or a raw scope's headers) would let a client choose its own window.
    source = Path(clients.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    reads = [
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr in {"headers", "scope", "get_header"}
    ]
    documented = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    texts = [
        node.value.lower()
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        if id(node) not in documented  # the docstrings name the headers to say they are not read
    ]
    named = [t for t in texts if t == "headers" or any(h in t for h in CLIENT_HEADER_PARTS)]
    assert reads == [] and named == []


def test_session_creation_counts_the_client_the_trusted_proxy_names(proxied: Proxied) -> None:
    with proxied.client(PROXY) as client:
        # The right-most untrusted entry: the client's own claim on the left is not believed.
        status = create_session(client, proxied.app, **{"x-forwarded-for": f"{SPOOFED}, {REAL}"})

    assert status == 201
    assert proxied.limiter.clients == [proxied.expected(REAL)]


@pytest.mark.parametrize("headers", SPOOF_HEADERS)
def test_staff_login_ignores_a_client_header_from_an_untrusted_peer(
    proxied: Proxied, headers: dict[str, str]
) -> None:
    with proxied.client(PEER) as client:
        proxied.app.state.database = ScriptedDatabase(
            ScriptedConnection([[used_link()], [inserted()]])
        )
        response = client.post(
            "/v1/staff/login",
            json={"token": TOKEN},
            headers={**SAME_ORIGIN, **headers},
        )

    assert response.status_code == 204
    assert proxied.limiter.clients == [proxied.expected(PEER)]


def test_neither_the_address_nor_its_hash_is_logged(
    proxied: Proxied, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG), proxied.client(PROXY) as client:
        create_session(client, proxied.app, **{"x-forwarded-for": REAL})

    [hashed] = proxied.limiter.clients
    assert hashed is not None
    for record in caplog.records:
        text = f"{record.getMessage()} {record.__dict__}"
        assert REAL not in text and hashed not in text


# ── Ledger N5: the queue's network key (`ClientHasher.network_key`) ───────────────────────────────


@pytest.mark.parametrize(
    ("host", "network"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),  # IPv4-mapped: the IPv4 address
        ("2001:db8:aaaa:1::1", "2001:db8:aaaa::/48"),  # Q-N5-1 (a): the /48, not the /64
        ("2001:db8:aaaa:ffff:1:2:3:4", "2001:db8:aaaa::/48"),
        ("2001:db8:aaab::1", "2001:db8:aaab::/48"),
        # zara N8: forms that carry an IPv4 address in their low bits fold more, never less (one
        # /48 for many clients; they only move each other later, never a flood earlier).
        ("::ffff:0:203.0.113.7", "::/48"),  # IPv4-translated (RFC 2765): not "mapped"
        ("::203.0.113.7", "::/48"),  # IPv4-compatible (deprecated): the same /48
        ("64:ff9b::203.0.113.7", "64:ff9b::/48"),  # NAT64 (RFC 6052): every client of it
        ("2001:0:4136:e378:8000:63bf:3fff:fdd2", "2001:0:4136::/48"),  # Teredo: by server
        (None, None),
        ("testclient", None),  # no IP client: no key (a group of one), never a shared one
        ("", None),
    ],
)
def test_a_networks_key_names_its_ipv4_address_or_ipv6_48(host: str | None, network: str) -> None:
    assert clients.group_network(host) == network


def test_a_network_key_is_16_hex_per_business_and_one_per_48() -> None:
    hasher = ClientHasher(clock=lambda: 0.0, salt=lambda size: b"k" * size)

    first = hasher.network_key("paws-and-co", "2001:db8:aaaa:1::1")
    same_48 = hasher.network_key("paws-and-co", "2001:db8:aaaa:ffff::9")
    other_48 = hasher.network_key("paws-and-co", "2001:db8:aaab::1")
    other_business = hasher.network_key("sunrise-clinic", "2001:db8:aaaa:1::1")
    mapped = hasher.network_key("paws-and-co", "::ffff:203.0.113.7")

    assert first is not None and clients.CLIENT_GROUP_PATTERN.fullmatch(first)
    assert first == same_48  # a flood from one /48's 65,536 /64s is one group
    assert len({first, other_48, other_business}) == 3
    assert mapped == hasher.network_key("paws-and-co", "203.0.113.7")
    assert hasher.network_key("paws-and-co", "testclient") is None


@pytest.mark.parametrize(
    "host", ["203.0.113.7", "::ffff:203.0.113.7", "2001:db8:aaaa:1::1", "2001:db8:aaaa::"]
)
def test_a_network_key_is_never_the_limiters_hash_of_the_same_client(host: str) -> None:
    # Domain-separated (`group` first): one address, its /48 and its IPv4-mapped form never give
    # the window's hash, under the same hourly key, for any of the normalizations either uses.
    hasher = ClientHasher(clock=lambda: 0.0, salt=lambda size: b"k" * size)
    group = hasher.network_key("paws-and-co", host)
    network = clients.group_network(host)
    assert group is not None and network is not None

    limiter_side = {
        hasher.hash("paws-and-co", normalize_address(host)),
        hasher.hash("paws-and-co", network),
        hasher.hash("paws-and-co", host),
        hasher.hash(clients.GROUP_DOMAIN, normalize_address(host)),  # a business named "group"
    }
    assert str(group) not in {str(window) for window in limiter_side}
    assert group != hashlib.sha256(network.encode()).hexdigest()[:16]


@pytest.mark.parametrize(
    "host", ["203.0.113.7\npaws-and-co", "paws-and-co\n203.0.113.7", "::1\n", "\n"]
)
def test_no_window_address_holds_a_line_feed_so_no_business_can_forge_a_key(host: str) -> None:
    # The one shape in which a window's message `<business> LF <address>` could equal a key's
    # `group LF <business> LF <network>` is a business named "group" with an address holding a
    # line feed. Neither normalization ever returns one.
    assert "\n" not in normalize_address(host)
    assert clients.group_network(host) is None


def test_a_network_key_rotates_with_the_limiters_key() -> None:
    now = [0.0]
    salts = iter([b"a" * 32, b"b" * 32])
    hasher = ClientHasher(rotation_s=3_600, clock=lambda: now[0], salt=lambda size: next(salts))

    before = hasher.network_key("paws-and-co", "203.0.113.7")
    window_before = hasher.hash("paws-and-co", "203.0.113.7")
    now[0] = 3_600.0
    after = hasher.network_key("paws-and-co", "203.0.113.7")

    assert before != after  # a new group each hour: more groups, never fewer
    assert window_before != hasher.hash("paws-and-co", "203.0.113.7")  # one key for both
