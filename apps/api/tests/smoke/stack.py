"""Two real apps in-process, one per surface, for the deploy smoke's tests (M10 PR 15). No database,
no Redis, no network: the smoke's `httpx2.Client` gets `HostRouter`, which hands each request to
the started `TestClient` of the app its host names.

- **The apps** are `create_app`'s, each with one surface (D7 (a)): on `staging` through
  `tests.deployed.create_deployed_app` (the real H1 seam: no matcher may be injected there, so the
  route's matcher is patched to raise `NotImplementedError`, H1's stub, whatever H1's state:
  every message hands off `guard_error`, urgent for these health businesses), or on `test` with
  `LookupMatcher` (NOT H1) hitting the platform's red flag for the smoke's message.
- **Postgres** is `SessionsDatabase`: session rows in memory by business, answering the three
  session statements by their text, each inside its business's transaction (a read in another
  business finds nothing, as RLS). **Hand-offs** are `RecordingHandoffStore` (S17's rules, read
  per business and session). **Redis** is `WindowLimiter`: fixed per-minute windows counted per
  business and per client hash, each starting at its first admit, a refusal's `Retry-After` the
  longest full window's remaining time rounded up (as `RATE_SCRIPT` and `RedisLimiter.admit`);
  a count a test sets before the run is a window opened `PRIOR_WINDOW_AGE_S` earlier (other
  traffic). The rest open. `/readyz`'s checks are overridden to answer ok.
- **The env template** (`template`): staging's committed format with the test's N and M, handed
  to the smoke's `templates` seam (the real file holds the Settings defaults, zara S2).
- **The platform edge** (`PlatformEdge`): what a proxy in front of the widget app does, in order:
  the connection comes from the proxy's address, the client's own address is appended to
  `X-Forwarded-For` and written as `do-connecting-ip`; then uvicorn's own
  `ProxyHeadersMiddleware` trusts the proxy only (`trust_all=True`: everything, the broken
  setting `proxy.py` refuses at startup). Test values, never the platform's [to verify].
- **Tampering** (`Tamper`): edits response headers on the way out, for the failure tests (a
  broken CSP, a CDN's cache-status header).
"""

import math
import os
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import TextClause
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from tests.auth.fakes import ScriptedResult
from tests.conftest import (
    TEST_SETTINGS_FIELDS,
    make_settings,
    no_trace_writer,
    trusted_proxy,
    without_owner_url,
)
from tests.deployed import DEPLOYED
from tests.guards.agent_helpers import LookupMatcher, RaisingMatcher
from tests.guards.helpers import SAFETY_DIR, SAMPLE_CORPUS_DIR, SANDBOX_DIR, use_answer_key_selftest
from tests.ui.helpers import write_ui
from tests.widget.guarded import RecordingHandoffStore
from tests.widget.helpers import BUSINESSES, WIDGET_DIR
from vectapilot_api import main
from vectapilot_api.auth.store import CUSTOMER_SESSION, INSERT_SESSION, REVOKE_SESSION
from vectapilot_api.guards.fake_limiter import FakeLimiter, LimiterCall
from vectapilot_api.guards.limits import WINDOW_SECONDS, GuardRefused, RefusalKind
from vectapilot_api.guards.types import Folded, RouteSlug, TermHit, TermSet
from vectapilot_api.health import CheckResult, get_readiness_checks
from vectapilot_api.smoke import checks as smoke_checks
from vectapilot_api.widget.messages import get_handoff_store

WIDGET_ORIGIN: Final = "https://widget.vectapilot.example"
STAFF_ORIGIN: Final = "https://staff.vectapilot.example"
LOCAL_WIDGET: Final = "http://127.0.0.1:8001"
LOCAL_STAFF: Final = "http://localhost:8002"
CLIENT_LIMIT: Final = 3
BUSINESS_LIMIT: Final = 50
PROXY: Final = "10.1.2.3"
"""The platform proxy's address in these tests (inside `tests.conftest.TEST_PROXY_TRUST`)."""
RUNNER: Final = "203.0.113.7"
"""The smoke runner's own address (RFC 5737 TEST-NET-3), as the proxy sees it."""
PRIOR_WINDOW_AGE_S: Final = 30.0
"""How long before its first sight a window a test filled by hand was opened (other traffic)."""
MESSAGE: Final = "this is an emergency"
"""`pf_this_is_an_emergency`'s text in `data/safety/platform.json`, written out (the smoke reads it
from HEAD; `test_checks.py` pins that the two agree)."""


def argv(
    environment: str = "staging",
    widget: str = WIDGET_ORIGIN,
    staff: str = STAFF_ORIGIN,
    businesses: tuple[str, ...] = BUSINESSES,
    client_limit: int = CLIENT_LIMIT,
    business_limit: int = BUSINESS_LIMIT,
) -> list[str]:
    args = [
        "run",
        "--environment",
        environment,
        "--widget-origin",
        widget,
        "--staff-origin",
        staff,
        "--session-client-limit",
        str(client_limit),
        "--session-business-limit",
        str(business_limit),
    ]
    for business in businesses:
        args += ["--business", business]
    return args


TEMPLATE_PIN: Final = "ab" * 32
"""A pin's shape (ledger N11): the smoke checks the template holds one, never its value."""


def template(
    client_limit: int = CLIENT_LIMIT,
    business_limit: int = BUSINESS_LIMIT,
    environment: str = "staging",
) -> bytes:
    """`deploy/env/<environment>.env` in its committed format, with these session windows."""
    return (
        f"VECTAPILOT_ENVIRONMENT={environment}\n"
        "VECTAPILOT_EMBEDDINGS_PROVIDER=fake\n"
        "VECTAPILOT_EMBEDDINGS_MODEL=fake-embedding-1024\n"
        "VECTAPILOT_EMBEDDINGS_DIMENSION=1024\n"
        f"VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE={client_limit}\n"
        f"VECTAPILOT_SESSION_LIMIT_BUSINESS_PER_MINUTE={business_limit}\n"
        f"VECTAPILOT_DATABASE_CA_SHA256={TEMPLATE_PIN}\n"  # ledger N11: a filled pin (TEST-ONLY)
    ).encode()


# ── Postgres: sessions ───────────────────────────────────────────────────────────────────────


@dataclass
class _Row:
    business_id: str
    id: UUID
    ui_language: str
    token_sha256: bytes
    revoked: bool = False


@dataclass
class _Connection:
    business_id: str
    rows: list[_Row]
    fail_revoke: bool = False

    async def execute(
        self, statement: TextClause, params: Mapping[str, Any] | None = None
    ) -> ScriptedResult:
        values = dict(params or {})
        if values.get("business_id") != self.business_id:  # RLS: another business is invisible
            return ScriptedResult([])
        if statement.text == INSERT_SESSION.text:
            row = _Row(self.business_id, uuid4(), values["ui_language"], values["token_sha256"])
            self.rows.append(row)
            expires = datetime.now(UTC) + timedelta(seconds=values["lifetime_s"])
            return ScriptedResult([SimpleNamespace(id=row.id, expires_at=expires)])
        live = [r for r in self.rows if r.business_id == self.business_id and not r.revoked]
        if statement.text == CUSTOMER_SESSION.text:
            found = [r for r in live if r.token_sha256 == values["token_sha256"]]
            return ScriptedResult(found)
        if statement.text == REVOKE_SESSION.text:
            if self.fail_revoke:
                raise OSError("the stand-in database refuses this revoke")
            found = [r for r in live if r.id == values["session_id"]]
            for row in found:
                row.revoked = True
            return ScriptedResult([SimpleNamespace(id=r.id) for r in found])
        raise AssertionError("a statement the smoke's stand-in database does not answer")


@dataclass
class SessionsDatabase:
    """Session rows in memory (module docstring); `fail_revoke` makes "End chat" a 503."""

    rows: list[_Row] = field(default_factory=list)
    opened: list[str] = field(default_factory=list)
    fail_revoke: bool = False

    @asynccontextmanager
    async def business_transaction(self, business_id: str, *, snapshot: bool = False) -> Any:
        self.opened.append(business_id)
        yield _Connection(business_id, self.rows, self.fail_revoke)

    def live(self) -> list[_Row]:
        return [r for r in self.rows if not r.revoked]


# ── Redis: windows ───────────────────────────────────────────────────────────────────────────


Key = tuple[str, str]


@dataclass
class WindowLimiter(FakeLimiter):
    """Session creation's two windows (module docstring); every other window open, as
    `FakeLimiter`'s `allow`. All or none, as the real script."""

    client_limit: int = CLIENT_LIMIT
    business_limit: int = BUSINESS_LIMIT
    counts: dict[Key, int] = field(default_factory=dict)
    started: dict[Key, float] = field(default_factory=dict)
    clock: Callable[[], float] = time.monotonic

    def _start(self, key: Key, now: float) -> float:
        if key not in self.started:  # a count set by the test: a window opened earlier
            self.started[key] = now - (PRIOR_WINDOW_AGE_S if self.counts.get(key) else 0.0)
        return self.started[key]

    async def admit(
        self,
        business_id: str,
        route: RouteSlug,
        customer_ref: str | None = None,
        *,
        client: str | None = None,
    ) -> None:
        self.calls.append(
            LimiterCall("admit", business_id, route, customer_ref is not None, client is not None)
        )
        if route is not RouteSlug.SESSION:
            return
        keys = [((business_id, "all"), self.business_limit)]
        if client is not None:
            keys.append(((business_id, client), self.client_limit))
        now = self.clock()
        for key, _ in keys:
            if key in self.started and now - self.started[key] >= WINDOW_SECONDS:
                del self.started[key]
                self.counts.pop(key, None)
        full = [key for key, limit in keys if self.counts.get(key, 0) >= limit]
        if full:
            wait = max(self._start(key, now) + WINDOW_SECONDS - now for key in full)
            raise GuardRefused(RefusalKind.LIMIT, retry_after_s=max(1, math.ceil(wait)))
        for key, _ in keys:
            self._start(key, now)
            self.counts[key] = self.counts.get(key, 0) + 1


# ── ASGI wrappers ────────────────────────────────────────────────────────────────────────────

Scope = dict[str, Any]
Asgi = Callable[..., Any]


def _set(
    headers: list[tuple[bytes, bytes]], name: bytes, value: bytes
) -> list[tuple[bytes, bytes]]:
    return [*((k, v) for k, v in headers if k.lower() != name), (name, value)]


@dataclass
class PlatformEdge:
    """The proxy in front of an app (module docstring)."""

    app: Asgi
    trust_all: bool = False
    client: str = RUNNER

    def __post_init__(self) -> None:
        trusted = "*" if self.trust_all else PROXY
        self.inner = ProxyHeadersMiddleware(cast(Any, self.app), trusted_hosts=trusted)

    async def __call__(self, scope: Scope, receive: Asgi, send: Asgi) -> None:
        if scope["type"] == "http":
            headers = list(scope["headers"])
            forwarded = [v for k, v in headers if k.lower() == b"x-forwarded-for"]
            chain = b", ".join([*forwarded, self.client.encode()])
            headers = _set(headers, b"x-forwarded-for", chain)
            headers = _set(headers, b"do-connecting-ip", self.client.encode())
            scope = {**scope, "headers": headers, "client": (PROXY, 443)}
        await self.inner(cast(Any, scope), receive, send)


HeaderEdit = Callable[[str, str, list[tuple[bytes, bytes]]], list[tuple[bytes, bytes]]]
"""(method, path, response headers) -> the headers sent instead."""


@dataclass
class Tamper:
    app: Asgi
    edit: HeaderEdit

    async def __call__(self, scope: Scope, receive: Asgi, send: Asgi) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def edited(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = self.edit(scope["method"], scope["path"], list(message["headers"]))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, edited)


def replace_header(name: str, value: str, *, path_prefix: str = "") -> HeaderEdit:
    def edit(
        method: str, path: str, headers: list[tuple[bytes, bytes]]
    ) -> list[tuple[bytes, bytes]]:
        if not path.startswith(path_prefix):
            return headers
        return _set(headers, name.lower().encode(), value.encode())

    return edit


def drop_header(name: str, *, path_prefix: str = "") -> HeaderEdit:
    def edit(
        method: str, path: str, headers: list[tuple[bytes, bytes]]
    ) -> list[tuple[bytes, bytes]]:
        if not path.startswith(path_prefix):
            return headers
        return [(k, v) for k, v in headers if k.lower() != name.lower().encode()]

    return edit


# ── The transport ────────────────────────────────────────────────────────────────────────────


@dataclass
class HostRouter(httpx2.BaseTransport):
    """Each request to the started `TestClient` its host names; any other host is unreachable."""

    clients: dict[str, TestClient]
    hosts: list[str] = field(default_factory=list)

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.hosts.append(request.url.host)
        client = self.clients.get(request.url.host)
        if client is None:
            raise httpx2.ConnectError("no such host in this test", request=request)
        transport: httpx2.BaseTransport = client._transport  # TestClient's own transport
        return transport.handle_request(request)


# ── The stack ────────────────────────────────────────────────────────────────────────────────


@dataclass
class Stack:
    transport: HostRouter
    widget: FastAPI
    staff: FastAPI
    database: SessionsDatabase
    store: RecordingHandoffStore
    limiter: WindowLimiter


def _written_matcher(text: Folded, terms: TermSet) -> tuple[TermHit, ...]:
    """What the smoke's H1 probe sees once H1 is written: an answer, not `NotImplementedError`."""
    return ()


def _ready() -> dict[str, Callable[[], Any]]:
    async def ok(name: str) -> CheckResult:
        return CheckResult(name, ok=True)

    return {"postgres": lambda: ok("postgres"), "redis": lambda: ok("redis")}


@contextmanager
def stack(
    tmp_path: Path,
    *,
    environment: str = "staging",
    widget_surface: str | None = "widget",
    staff_surface: str | None = "staff",
    widget_environment: str | None = None,
    database: SessionsDatabase | None = None,
    redis_url: str | None = None,
    trust_all: bool = False,
    widget_edit: HeaderEdit | None = None,
    staff_edit: HeaderEdit | None = None,
    red_flag_hits: bool = True,
    store: RecordingHandoffStore | None = None,
    client_limit: int = CLIENT_LIMIT,
    h1_pending: bool = True,
) -> Iterator[Stack]:
    """Both apps for `environment`, started (module docstring). `widget_environment` builds the
    widget app for another environment than the smoke is told (a misconfigured deploy);
    `redis_url` uses `create_app`'s own Redis limiter there instead of `WindowLimiter`.
    `h1_pending` is what the smoke's own H1 probe (`checks.screen_pending`, S3) finds, pinned so
    these tests keep their meaning the day H1 lands."""
    deployed = environment in DEPLOYED
    widget_origin, staff_origin = (
        (WIDGET_ORIGIN, STAFF_ORIGIN) if deployed else (LOCAL_WIDGET, LOCAL_STAFF)
    )
    ui = write_ui(tmp_path / "ui")
    common: dict[str, Any] = {
        "widget_config_dir": WIDGET_DIR,
        "corpus_dir": SAMPLE_CORPUS_DIR,
        "guard_config_dir": SAFETY_DIR,
        "tools_config_dir": SANDBOX_DIR,
        "ui_dir": ui,
        "session_lookup_timeout_seconds": 1.0,
        "session_limit_client_per_minute": client_limit,
        "session_limit_business_per_minute": BUSINESS_LIMIT,
    }
    if deployed:
        common = DEPLOYED[environment] | common | {"health_handoff_only_acknowledged": True}
    limiter = WindowLimiter(client_limit=client_limit)
    database = database or SessionsDatabase()
    if redis_url is not None:
        common |= {
            "redis_url": redis_url,
            # conftest's 0.25 s guard timeout stays: Settings requires agent_turn_timeout_seconds
            # >= deadline x steps + 2 x steps x guard_redis_timeout_seconds (35 >= 32 + 8 x 0.25).
            "readiness_timeout_seconds": 1.0,
        }
    handoffs = store or RecordingHandoffStore()
    lookup = LookupMatcher({MESSAGE: {"pf_this_is_an_emergency"}} if red_flag_hits else {})
    with pytest.MonkeyPatch.context() as patch, ExitStack() as opened:
        use_answer_key_selftest(patch)  # startup's self-test independent of H1's state
        patch.setattr(
            smoke_checks, "match_terms", RaisingMatcher() if h1_pending else _written_matcher
        )
        if deployed:
            without_owner_url(patch)
            no_trace_writer(patch)
            trusted_proxy(patch)
            patch.setattr(main, "match_terms", RaisingMatcher())  # H1 pending, on purpose
        seams: dict[str, Any] = {} if redis_url is not None else {"limiter": limiter}
        if not deployed:
            seams["matcher"] = lookup
        widget_fields = common | {"surface": widget_surface, "public_origin": widget_origin}
        widget_seams = dict(seams)
        if widget_environment is not None:
            widget_fields["environment"] = widget_environment
            if widget_environment not in DEPLOYED:
                widget_seams["matcher"] = lookup
                if redis_url is None:
                    # M10 ledger N14: a plain environment takes only `redis://` to this machine
                    # or the compose stack, so the deployed template's `rediss://` would stop
                    # this app in create_app. The same unreachable port; the limiter is a seam.
                    widget_fields["redis_url"] = TEST_SETTINGS_FIELDS["redis_url"]
        widget = main.create_app(make_settings(**widget_fields), **widget_seams)
        staff = main.create_app(
            make_settings(**(common | {"surface": staff_surface, "public_origin": staff_origin})),
            **seams,
        )
        for app in (widget, staff):
            app.dependency_overrides[get_handoff_store] = lambda: handoffs
            app.dependency_overrides[get_readiness_checks] = _ready
        widget_asgi: Asgi = PlatformEdge(widget, trust_all=trust_all)
        staff_asgi: Asgi = PlatformEdge(staff)
        if widget_edit is not None:
            widget_asgi = Tamper(widget_asgi, widget_edit)
        if staff_edit is not None:
            staff_asgi = Tamper(staff_asgi, staff_edit)
        clients: dict[str, TestClient] = {}
        for origin, asgi, app in (
            (widget_origin, widget_asgi, widget),
            (staff_origin, staff_asgi, staff),
        ):
            host = httpx2.URL(origin).host
            if host in clients:
                continue
            # As a real server: an exception in the app is a 500 to the smoke, never raised into
            # it (the header-seam probe on a wrongly open seam reaches the stand-in database).
            client = opened.enter_context(
                TestClient(cast(Any, asgi), base_url=origin, raise_server_exceptions=False)
            )
            app.state.database = database
            clients[host] = client
        yield Stack(HostRouter(clients), widget, staff, database, handoffs, limiter)


def no_provider_keys() -> dict[str, str]:
    """The process environment without any provider key (CI never has one; a developer might)."""
    from vectapilot_api.smoke.target import PROVIDER_KEYS

    return {k: v for k, v in os.environ.items() if k.upper() not in PROVIDER_KEYS}
