"""The deploy smoke's checks (M10 PR 15; the plan's PR 15, zara M2, M3, m5 and her PR 9 review,
leo m1, R13). Black box over HTTP, $0: no model call (staging's providers are the fakes, and the
only message sent hands off before any model), no database, no Redis, no secret.

**What it checks**, in this order, against the widget origin and the staff origin (D7 (a)):

1. **Probes**: `GET /healthz` (200 `{"status": "ok"}`) and `GET /readyz` (200, `ready`) on both
   hosts.
2. **Two hosts**: the widget and staff origins differ in host (zara M3: one host would put the
   dashboard and the widget on one origin, the `__Host-` cookie and the CSP with them).
3. **Page headers** (PR 9, S9): each business's widget page carries a CSP whose `connect-src` is
   exactly `<widget origin>/v1/widget/`, `default-src 'none'`, a `frame-ancestors` of https
   origins only (or `'none'`; never a wildcard, never the staff origin, compared as normalized
   origins: case and a default port do not hide it), and every other directive as
   `ui.pages.content_security_policy` writes it (`script-src`, `base-uri`, `form-action`, ...);
   the dashboard (`/staff/`) carries `default-src 'none'`, `frame-ancestors 'none'`,
   `connect-src 'self'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and
   `Cross-Origin-Opener-Policy: same-origin`.
4. **The other surface is a 404** (zara M3, the route inventory): every route only the staff
   surface mounts answers the router's own 404 on the widget host, and every route only the
   widget surface mounts answers it on the staff host. The inventory is `surfaces`' own routers,
   so a route added later is probed the day it is added. Each path is filled with values that
   would succeed if the route were mounted (zara's review, B1; `filled`): `{business_id}` is the
   first business, `{page}` is `login` (the dashboard's login page), any other id the
   placeholder, so a page router mounted on the wrong surface answers 200 here, not its own 404.
5. **The header seam** (PR 5, leo m4): every `X-Business-Id` route on the widget host answers as
   `business.HEADER_ENVIRONMENTS` says for the environment: on a deployed one, 400
   `REFUSED_ENVIRONMENT` before any business work, with a valid `X-Business-Id` sent (zara N6:
   the refusal is the environment's, not a missing header's); in local, test and ci, 400
   `UNKNOWN_BUSINESS` (the seam is open and asks for a business, none is sent, so no database is
   reached).
6. **Staff API GETs without a session** answer 401 (and, below, `no-store`, never a CDN copy).
7. **Widget config** per business (files only), for the language a session asks for.
8. **Client windows, black box** (zara's PR 9 review, D19 (b)): N + 1 session creations for the
   first business, N = `session_limit_client_per_minute`, each with a different client-written
   `X-Forwarded-For` and `do-connecting-ip` (documentation addresses, RFC 5737). The first N are
   201 and the last a 429 `rate_limited` with a `Retry-After` of at least
   `SESSION_WINDOW_S - elapsed - RETRY_SLACK_S` (zara's review, S2 (ii)): the refusing window
   opened with this run's first creation, so it is this client's, not the business's window
   already filled by other traffic (whose `Retry-After` is shorter). A client header can never
   name a new client. N and M come from the committed template (`target.py`). One session for
   every other business. Its known limits are printed with the report (`WINDOW_LIMITS`).
9. **One red-flag message per business** gives an urgent hand-off with guidance, queued. The
   message is the platform's own committed red-flag term (`RED_FLAG_TERM_ID` in
   `data/safety/platform.json`, read from HEAD): G14's `itself` positive, the phrase the startup
   self-test requires the screen to match, applying to every business type. Never a red-team
   case, never the probe, never crisis or self-harm text. **R13**: an urgent `safety` hand-off
   came from the red-flag screen; an urgent `guard_error` hand-off came from the screen failing
   closed (M7 H1, `match_terms`, pending: every message hands off), and the output says so.
   Whether H1 is pending is decided from HEAD (zara's review, S3; `screen_pending`): one call of
   `guards.match.match_terms` on the platform term, where `NotImplementedError` means pending.
   An urgent `guard_error` passes only while it is; once H1 is written it is a failure, "the
   screen failed closed". A turn that is not a hand-off, another reason (`customer_asked`), no
   guidance or no queued id fails.
10. **The session's own hand-off** reads 200 with its id, twice (an authenticated GET, the
    cache check's subject), and **the cross-business refusal probe**: each business's session
    reads the next business's hand-off and must get the one 404 `handoff_not_found`; a 200 is a
    leak (PR 4's source table: `leaks.deploy-smoke`, at most 0). The probe runs, and counts, only
    when that hand-off read back 200 with its id in its own session (zara's review, S1): a
    refusal of an id nobody can read proves nothing, so it is "not run", a failure. Any other
    answer (a 429, a 503) is "could not probe", a failure, never a pass. What it shows is narrow:
    a session-scoped read of another business's hand-off is refused; row-level security is shown
    by PR 7's preflight, not here.
11. **Every session it opened is ended** (`DELETE /v1/widget/session`, 204), then shown ended (one
    authenticated GET answers 401, zara N5), so no live token of the run outlives it. This runs in
    a `finally`: a crash mid-run still ends the sessions opened so far.
12. **`Cache-Control: no-store` on every session-route response** (`/v1/widget/*` on the widget
    host, `/v1/staff/*` on the staff host: the routes M8 to M10 added), and **no GET comes back
    from the platform's CDN cache** (zara M2, N4: every GET, the probes and pages included):
    its cache-status header (`CACHE_STATUS_HEADER` [to verify], each of its comma-separated
    values) never says a cached copy, RFC 9211's `Cache-Status` has no `hit`, an `X-Cache` does
    not say `hit`, and no `Age` above 0 (RFC 9111: only a cache sets it).

**Secrets.** The session tokens the run creates live in `Session` objects in memory only (their
`repr` hides them) and are sent only as `Authorization` headers to the widget origin. Nothing
prints a token, a response body, a header value other than a vetted code, or the message: output
lines name checks, routes (templates), statuses, closed error codes and business ids.

`/readyz` is public and queries Postgres and Redis: since this PR its result is cached for a
short time per process (`health.READINESS_CACHE_SECONDS` [proposal], zara m5), so the smoke and
any other caller cost at most one query per check per window.
"""

import json
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Final, Literal
from urllib.parse import urlsplit

import httpx2
from fastapi import APIRouter

from vectapilot_api.business import (
    BUSINESS_HEADER,
    HEADER_ENVIRONMENTS,
    REFUSED_ENVIRONMENT,
    UNKNOWN_BUSINESS,
)
from vectapilot_api.guards.limits import WINDOW_SECONDS
from vectapilot_api.guards.match import match_terms
from vectapilot_api.guards.normalize import fold
from vectapilot_api.guards.types import PhraseTerm, TermCategory, TermSet
from vectapilot_api.smoke.target import Target
from vectapilot_api.surfaces import HEADER_ROUTERS, surface_routers
from vectapilot_api.ui.pages import content_security_policy

Surface = Literal["widget", "staff"]
SURFACES: Final[tuple[Surface, Surface]] = ("widget", "staff")

CACHE_STATUS_HEADER: Final = "cf-cache-status"
"""[to verify on the day, PR 14] The response header the platform's CDN sets to say whether a
response came from its cache. Not a DigitalOcean fact this code relies on: if the platform sends
another name (or none), this constant changes and the check reads that; `Age` (RFC 9111) is
checked either way."""
CDN_CACHED_VALUES: Final = frozenset({"hit", "stale", "updating", "revalidated"})
"""[to verify with the header] Values of `CACHE_STATUS_HEADER` that mean a cached copy."""
RFC_CACHE_STATUS: Final = "cache-status"
"""RFC 9211's header: `cache-name; hit` for a response a cache served (zara N4)."""
X_CACHE: Final = "x-cache"
"""A common CDN header (`HIT`, `Hit from cloudfront`, ...): any value containing `hit`."""
PLATFORM_CLIENT_HEADER: Final = "do-connecting-ip"
"""The platform's client-address header the plan names (PR 15); which header the platform really
sends and trusts is PR 14's to read on the day [to verify]. The smoke only spoofs it."""
FORWARDED_FOR: Final = "x-forwarded-for"
SPOOFED_PREFIX: Final = "198.51.100."
"""RFC 5737's TEST-NET-2: documentation addresses, never a real client."""

RED_FLAG_TERM_ID: Final = "pf_this_is_an_emergency"
"""A platform red flag (`emergency`: urgent), so every business type has it (the canary's term)."""
PLATFORM_TERMS: Final = PurePosixPath("data", "safety", "platform.json")
PLACEHOLDER_ID: Final = "00000000-0000-4000-8000-000000000000"
"""Fills an id parameter of a probed route (`filled`): a well-formed UUID no row has."""
PROBE_PAGE: Final = "login"
"""Fills `{page}` (`/staff/{page}`): the dashboard page the login link opens, served if mounted."""
NOT_FOUND_BODY: Final = {"detail": "Not Found"}
"""The router's own 404: a route that is not mounted, before any dependency runs."""
REQUEST_TIMEOUT_S: Final = 20.0
"""One request's limit [proposal]."""
MESSAGE_TIMEOUT_S: Final = 75.0
"""The message's limit [proposal]: above `widget_turn_bound_seconds`' 60 s default and margin."""
MAX_LISTED: Final = 5
"""At most this many routes are named in one failure line (then "and k more")."""
SESSION_WINDOW_S: Final = WINDOW_SECONDS
"""Session creation's window length (`guards.limits`, fixed windows from the first admit)."""
RETRY_SLACK_S: Final = 2
"""The client-window check's margin (S2 (ii)): `Retry-After` is rounded up to whole seconds
(`RedisLimiter.admit`) and the run's clock starts before the first request reaches the stack, so
the stack's own window has at least `SESSION_WINDOW_S - elapsed` left; 2 s absorbs clock steps."""
WINDOW_LIMITS: Final = (
    "deploy smoke: client-window limits: a re-run within 60 s fails (the last run's window is"
    " still open); the hourly HMAC key rotation can reset a window mid-run (a false FAIL: run"
    " again after a minute); other traffic to the business counts against its window (the"
    " Retry-After check refuses that pass); one process per surface is assumed (with k, a client"
    " gets k windows)"
)
"""zara's answer 7, printed with every report (S2 (iii)): what the check cannot rule out."""

SAFETY: Final = "safety"
SCREEN_FAILED_CLOSED: Final = "guard_error"
"""The reason of a hand-off made because a guard raised before the screen cleared the message
(G3): while M7 H1 is a stub, every message on a guarded route gets it, urgent for a health
business (`guards.agent`)."""
RATE_LIMITED: Final = "rate_limited"
HANDOFF_NOT_FOUND: Final = "handoff_not_found"
CODE: Final = re.compile(r"[a-z][a-z0-9_]{0,63}")
"""A closed error code or enum value, the only text from a body the output may name."""
CACHE_VALUE: Final = re.compile(r"[A-Za-z-]{1,24}")
TOKEN_MAX: Final = 512
NOSNIFF: Final = "nosniff"

LEO_LINE: Final = (
    "zero unconfirmed writes: not shown on any deployed stack; tools and confirm unreachable on"
    " staging"
)
"""leo m1, verbatim: the smoke shows nothing about tool writes, and says so."""
TIER_LINE: Final = "deploy smoke: $0 tier, no model call, no live baseline (R13)"
PROBE_SCOPE_LINE: Final = (
    "deploy smoke: what the probe shows: a session-scoped read of another business's hand-off is"
    " refused; row-level security is shown by PR 7's preflight, not here"
)
"""zara's review, S1 (b): the count stays a regression signal, its meaning stated beside it."""


class Unreadable(Exception):
    """A file the smoke rests on cannot be read. Fixed text: the file and rule, never a value."""


def red_flag_message(source: Callable[[], bytes | None]) -> str:
    """The text of `RED_FLAG_TERM_ID` in `PLATFORM_TERMS` (module docstring, step 9)."""
    data = source()
    if data is None:
        raise Unreadable(f"{PLATFORM_TERMS} is not in HEAD")
    try:
        doc = json.loads(data)
        terms = doc["red_flags"]
        term = next(t for t in terms if isinstance(t, dict) and t.get("id") == RED_FLAG_TERM_ID)
    except (ValueError, KeyError, TypeError, StopIteration):
        raise Unreadable(f"{PLATFORM_TERMS} has no red flag {RED_FLAG_TERM_ID}") from None
    text = term.get("text")
    if term.get("kind") != "phrase" or term.get("intent") != "emergency":
        raise Unreadable(f"{RED_FLAG_TERM_ID} in {PLATFORM_TERMS} is not an emergency phrase")
    if not isinstance(text, str) or not text.strip():
        raise Unreadable(f"{RED_FLAG_TERM_ID} in {PLATFORM_TERMS} has no text")
    return text


def screen_pending(message: str) -> bool:
    """Whether HEAD's M7 H1 (`match_terms`) is still the stub (module docstring, step 9; S3): one
    pure call on the platform term, never a model or the network. `NotImplementedError` is the
    stub's; a written matcher that raises otherwise is not pending (its screen failing closed is
    then a failure the check reports)."""
    folded = fold(message)
    term = PhraseTerm(RED_FLAG_TERM_ID, TermCategory.EMERGENCY, tuple(folded.split()))
    try:
        match_terms(folded, TermSet((term,)))
    except NotImplementedError:
        return True
    except Exception:  # a written matcher's own failure: not the stub
        return False
    return False


# ── The route inventory ──────────────────────────────────────────────────────────────────────

Key = tuple[str, str]


def inventory(routers: Iterable[APIRouter]) -> frozenset[Key]:
    """(method, path template) for every route of `routers`, HEAD left out."""
    found: set[Key] = set()
    for router in routers:
        for route in router.routes:
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None) or ()
            if isinstance(path, str):
                found.update((m, path) for m in methods if m != "HEAD")
    return frozenset(found)


def foreign_routes(surface: Surface) -> list[Key]:
    """The routes only the other surface mounts: a 404 on `surface`'s host."""
    other: Surface = "staff" if surface == "widget" else "widget"
    own_paths = {path for _, path in inventory(surface_routers(surface))}
    return sorted(key for key in inventory(surface_routers(other)) if key[1] not in own_paths)


def header_routes() -> list[Key]:
    return sorted(inventory(HEADER_ROUTERS))


def filled(path: str, business: str) -> str:
    """`path` with values that would succeed if the route were served (module docstring, B1)."""

    def value(match: re.Match[str]) -> str:
        name = match.group(1)
        return (
            business if name == "business_id" else PROBE_PAGE if name == "page" else PLACEHOLDER_ID
        )

    return re.sub(r"\{([^}:]*)(?::[^}]*)?\}", value, path)


# ── One exchange ─────────────────────────────────────────────────────────────────────────────


class Session:
    """A customer session the run opened: its token in memory only (module docstring)."""

    __slots__ = ("_token", "business_id")

    def __init__(self, business_id: str, token: str) -> None:
        self.business_id = business_id
        self._token = token

    def __repr__(self) -> str:
        return f"Session({self.business_id})"  # never the token

    def bearer(self) -> dict[str, str]:
        return {"authorization": f"Bearer {self._token}"}


@dataclass(frozen=True)
class Answer:
    status: int | None
    headers: httpx2.Headers
    body: object
    error: str | None = None
    """The transport error's class name when there was no answer."""

    def get(self, *keys: str) -> object:
        node = self.body
        for key in keys:
            node = node.get(key) if isinstance(node, dict) else None
        return node

    def code(self) -> str | None:
        value = self.get("error")
        return value if isinstance(value, str) and CODE.fullmatch(value) else None

    def short(self) -> str:
        if self.status is None:
            return f"no answer ({self.error})"
        code = self.code()
        return f"status {self.status}" + (f" ({code})" if code else "")


def directives(value: str | None) -> dict[str, list[str]]:
    """A header of `name value...; name...` directives (CSP), first occurrence of each name."""
    found: dict[str, list[str]] = {}
    for part in (value or "").split(";"):
        words = part.split()
        if words and words[0].lower() not in found:
            found[words[0].lower()] = words[1:]
    return found


def has_no_store(headers: httpx2.Headers) -> bool:
    names = {
        item.split("=", 1)[0].strip().lower()
        for value in headers.get_list("cache-control")
        for item in value.split(",")
    }
    return "no-store" in names


def _parts(headers: httpx2.Headers, name: str) -> list[str]:
    return [part.strip() for value in headers.get_list(name) for part in value.split(",")]


def cdn_copy(headers: httpx2.Headers) -> str | None:
    """Why `headers` say a cache served this response, or None (module docstring, step 12)."""
    for status in _parts(headers, CACHE_STATUS_HEADER):
        if status.lower() in CDN_CACHED_VALUES:
            shown = status if CACHE_VALUE.fullmatch(status) else "a cached value"
            return f"{CACHE_STATUS_HEADER}: {shown}"
    for member in _parts(headers, RFC_CACHE_STATUS):
        if "hit" in (param.strip().lower() for param in member.split(";")[1:]):
            return "Cache-Status: hit"
    if any("hit" in value.lower() for value in headers.get_list(X_CACHE)):
        return "X-Cache: hit"
    age = (headers.get("age") or "").strip()
    if age.isdigit() and int(age) > 0:
        return "Age above 0"
    return None


@dataclass(frozen=True)
class Exchange:
    surface: Surface
    method: str
    label: str
    status: int | None
    session_route: bool
    no_store: bool
    cdn: str | None

    def named(self) -> str:
        return f"{self.method} {self.label} ({self.surface}, status {self.status})"


@dataclass(frozen=True)
class Result:
    name: str
    passed: bool
    detail: str = ""

    def line(self) -> str:
        word = "passed" if self.passed else "FAILED"
        return f"check {self.name}: {word}" + (f": {self.detail}" if self.detail else "")


def listed(items: Sequence[str]) -> str:
    shown = "; ".join(items[:MAX_LISTED])
    more = len(items) - MAX_LISTED
    return shown + (f"; and {more} more" if more > 0 else "")


@dataclass
class Report:
    target: Target
    results: list[Result] = field(default_factory=list)
    failed_closed: list[str] = field(default_factory=list)
    """Businesses whose red-flag check passed because the screen failed closed (R13)."""
    leak_probes: int = 0
    leaks: int = 0

    @property
    def failed(self) -> list[Result]:
        return [r for r in self.results if not r.passed]

    def lines(self) -> list[str]:
        t = self.target
        out = [
            f"deploy smoke: {t.environment}: widget {t.host('widget')}, staff {t.host('staff')};"
            f" businesses {', '.join(t.businesses)}; client window {t.client_limit}"
            f" (business window {t.business_limit}, from {t.limits_from})",
            *(r.line() for r in self.results),
            f"deploy smoke: cross-business probe: {self.leaks} leaks in {self.leak_probes} probes",
            PROBE_SCOPE_LINE,
            WINDOW_LIMITS,
        ]
        if self.failed_closed:
            out.append(
                "deploy smoke: the red-flag check passed for "
                f"{', '.join(self.failed_closed)} because the screen fails closed (an urgent"
                " guard_error hand-off): M7 H1 (match_terms) is pending, so every message hands"
                " off; this shows the hand-off path, not red-flag recall (R13)"
            )
        out += [LEO_LINE, TIER_LINE]
        failed = len(self.failed)
        out.append(
            f"deploy smoke: FAILED ({failed} checks)"
            if failed
            else f"deploy smoke: passed ({t.environment})"
        )
        return out


# ── The run ──────────────────────────────────────────────────────────────────────────────────


class Smoke:
    """One run against `target` over `client` (module docstring)."""

    def __init__(
        self,
        target: Target,
        client: httpx2.Client,
        message: str,
        *,
        pending: bool,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.target = target
        self.client = client
        self._message = message
        self.pending = pending
        """Whether M7 H1 is pending at HEAD (`screen_pending`, S3)."""
        self.clock = clock
        self.exchanges: list[Exchange] = []
        self.report = Report(target)
        self.languages: dict[str, str] = {}
        self.sessions: dict[str, Session] = {}
        self.opened: list[Session] = []
        self.handoffs: dict[str, str] = {}
        self.read_back: set[str] = set()
        """Businesses whose own hand-off read back 200 with its id (S1 (a))."""

    # ── HTTP ──

    def origin(self, surface: Surface) -> str:
        return self.target.widget_origin if surface == "widget" else self.target.staff_origin

    def call(
        self,
        surface: Surface,
        method: str,
        path: str,
        *,
        label: str | None = None,
        session_route: bool = False,
        headers: Mapping[str, str] | None = None,
        body: object = None,
        timeout: float = REQUEST_TIMEOUT_S,
    ) -> Answer:
        try:
            response = self.client.request(
                method,
                self.origin(surface) + path,
                headers=dict(headers or {}),
                json=body,
                timeout=timeout,
            )
        except httpx2.HTTPError as error:
            answer = Answer(None, httpx2.Headers(), None, type(error).__name__)
        else:
            parsed: object = None
            if response.headers.get("content-type", "").startswith("application/json"):
                try:
                    parsed = response.json()
                except ValueError:
                    parsed = None
            answer = Answer(response.status_code, response.headers, parsed)
        self.exchanges.append(
            Exchange(
                surface,
                method,
                label or path,
                answer.status,
                session_route,
                has_no_store(answer.headers),
                cdn_copy(answer.headers),
            )
        )
        return answer

    def add(self, name: str, passed: bool, detail: str = "") -> None:
        self.report.results.append(Result(name, passed, detail))

    # ── The steps ──

    def run(self) -> Report:
        try:
            self.probes()
            self.two_hosts()
            self.widget_pages()
            self.staff_page()
            for surface in SURFACES:
                self.other_surface(surface)
            self.header_seam()
            self.staff_without_session()
            self.widget_configs()
            self.client_window()
            self.other_sessions()
            for business in self.target.businesses:
                self.red_flag(business)
            for business in self.target.businesses:
                self.own_handoff(business)
            self.cross_business()
        finally:  # zara N5: a crash mid-run still ends the sessions opened so far
            self.end_sessions()
        self.no_store()
        self.no_cdn_copy()
        return self.report

    def probes(self) -> None:
        for surface in SURFACES:
            live = self.call(surface, "GET", "/healthz")
            ok = live.status == 200 and live.body == {"status": "ok"}
            self.add(f"healthz ({surface})", ok, "" if ok else live.short())
            ready = self.call(surface, "GET", "/readyz")
            ok = ready.status == 200 and ready.get("status") == "ready"
            checks = ready.get("checks")
            down = (
                sorted(
                    str(name)
                    for name, item in checks.items()
                    if CODE.fullmatch(str(name)) and not (isinstance(item, dict) and item.get("ok"))
                )
                if isinstance(checks, dict)
                else []
            )
            detail = ready.short() + (f", not ready: {', '.join(down)}" if down else "")
            self.add(f"readyz ({surface})", ok, "" if ok else detail)

    def two_hosts(self) -> None:
        widget, staff = self.target.host("widget"), self.target.host("staff")
        ok = bool(widget) and widget.lower() != staff.lower()
        self.add(
            "origins differ in host",
            ok,
            "" if ok else "the widget and staff origins share one host (D7 (a), zara M3)",
        )

    def widget_pages(self) -> None:
        connect = f"{self.target.widget_origin}/v1/widget/"
        for business in self.target.businesses:
            page = self.call("widget", "GET", f"/widget/{business}", label="/widget/{business_id}")
            problems: list[str] = []
            if page.status != 200:
                problems.append(page.short())
            else:
                csp = directives(page.headers.get("content-security-policy"))
                ancestors = csp.get("frame-ancestors")
                if not csp:
                    problems.append("no Content-Security-Policy")
                if csp and csp.get("default-src") != ["'none'"]:
                    problems.append("default-src is not 'none'")
                if csp and csp.get("connect-src") != [connect]:
                    problems.append("connect-src is not the widget origin's /v1/widget/ alone")
                if not ancestors:
                    problems.append("no frame-ancestors")
                elif not framing_sources_ok(ancestors):
                    problems.append("frame-ancestors is not https origins only (or 'none')")
                elif normal_origin(self.target.staff_origin) in map(normal_origin, ancestors):
                    problems.append("frame-ancestors names the staff origin")
                if csp:
                    expected = directives(
                        content_security_policy(
                            connect_src=connect, frame_ancestors=" ".join(ancestors or ["'none'"])
                        )
                    )
                    differ = policy_differences(csp, expected)
                    if differ:
                        problems.append(f"not ui.pages' policy: {differ}")
                if page.headers.get("x-content-type-options", "").lower() != NOSNIFF:
                    problems.append("no X-Content-Type-Options: nosniff")
            self.add(f"widget page headers ({business})", not problems, "; ".join(problems))

    def staff_page(self) -> None:
        page = self.call("staff", "GET", "/staff/")
        problems: list[str] = []
        if page.status != 200:
            problems.append(page.short())
        else:
            csp = directives(page.headers.get("content-security-policy"))
            if csp.get("default-src") != ["'none'"]:
                problems.append("default-src is not 'none'")
            if csp.get("frame-ancestors") != ["'none'"]:
                problems.append("frame-ancestors is not 'none'")
            if csp.get("connect-src") != ["'self'"]:
                problems.append("connect-src is not 'self'")
            if page.headers.get("x-content-type-options", "").lower() != NOSNIFF:
                problems.append("no X-Content-Type-Options: nosniff")
            if page.headers.get("x-frame-options", "").upper() != "DENY":
                problems.append("X-Frame-Options is not DENY")
            if page.headers.get("cross-origin-opener-policy", "").lower() != "same-origin":
                problems.append("Cross-Origin-Opener-Policy is not same-origin")
        self.add("staff page headers", not problems, "; ".join(problems))

    def other_surface(self, surface: Surface) -> None:
        other = "staff" if surface == "widget" else "widget"
        wrong: list[str] = []
        routes = foreign_routes(surface)
        business = self.target.businesses[0]
        for method, path in routes:
            answer = self.call(
                surface,
                method,
                filled(path, business),
                label=path,
                headers={"origin": self.origin(surface)},
            )
            if answer.status != 404 or answer.body != NOT_FOUND_BODY:
                wrong.append(f"{method} {path}: {answer.short()}")
        detail = listed(wrong) if wrong else ("" if routes else "no route to probe")
        self.add(
            f"{other} routes are 404 on the {surface} host", bool(routes) and not wrong, detail
        )

    def header_seam(self) -> None:
        open_seam = self.target.environment in HEADER_ENVIRONMENTS
        expected = UNKNOWN_BUSINESS if open_seam else REFUSED_ENVIRONMENT
        business = self.target.businesses[0]
        # zara N6: on a deployed environment a valid business is named, so the 400 is the
        # environment's refusal, not a missing header's.
        sent = {} if open_seam else {BUSINESS_HEADER: business}
        wrong: list[str] = []
        routes = header_routes()
        for method, path in routes:
            answer = self.call("widget", method, filled(path, business), label=path, headers=sent)
            if answer.status != 400 or answer.get("detail") != expected:
                wrong.append(f"{method} {path}: {answer.short()}")
        what = "open (local, test and ci)" if open_seam else "refused (deployed)"
        self.add(
            f"header seam {what} on the widget host",
            bool(routes) and not wrong,
            listed(wrong) if wrong else "",
        )

    def staff_without_session(self) -> None:
        routes = [
            (m, p)
            for m, p in sorted(inventory(surface_routers("staff")))
            if m == "GET" and p.startswith("/v1/staff/")
        ]
        wrong: list[str] = []
        business = self.target.businesses[0]
        for method, path in routes:
            answer = self.call(
                "staff", method, filled(path, business), label=path, session_route=True
            )
            if answer.status != 401:
                wrong.append(f"{method} {path}: {answer.short()}")
        self.add(
            "staff API GETs refuse without a session",
            bool(routes) and not wrong,
            listed(wrong) if wrong else "",
        )

    def widget_configs(self) -> None:
        for business in self.target.businesses:
            answer = self.call(
                "widget",
                "GET",
                f"/v1/widget/{business}/config",
                label="/v1/widget/{business_id}/config",
                session_route=True,
            )
            languages = answer.get("languages")
            first = languages[0] if isinstance(languages, list) and languages else None
            ok = answer.status == 200 and isinstance(first, str) and bool(CODE.fullmatch(first))
            if ok and isinstance(first, str):
                self.languages[business] = first
            self.add(f"widget config ({business})", ok, "" if ok else answer.short())

    def create_session(self, business: str, spoof: str | None = None) -> tuple[Answer, Session]:
        headers = {"origin": self.target.widget_origin}
        if spoof is not None:
            headers |= {FORWARDED_FOR: spoof, PLATFORM_CLIENT_HEADER: spoof}
        answer = self.call(
            "widget",
            "POST",
            "/v1/widget/sessions",
            session_route=True,
            headers=headers,
            body={"business_id": business, "ui_language": self.languages.get(business, "")},
        )
        token = answer.get("token")
        session = Session(business, token if isinstance(token, str) else "")
        if answer.status == 201 and isinstance(token, str) and 0 < len(token) <= TOKEN_MAX:
            self.opened.append(session)
        return answer, session

    def client_window(self) -> None:
        business = self.target.businesses[0]
        name = f"client window ({business})"
        if business not in self.languages:
            self.add(name, False, "not run: no widget config")
            return
        limit = self.target.client_limit
        admitted = 0
        last: Answer | None = None
        started = self.clock()
        for attempt in range(1, limit + 2):
            last, session = self.create_session(business, spoof=f"{SPOOFED_PREFIX}{attempt}")
            if last.status != 201:
                break
            admitted += 1
            self.sessions.setdefault(business, session)
        if last is None:  # pragma: no cover (the loop runs at least twice: limit >= 1)
            raise ValueError("the client window needs a limit of at least 1")
        elapsed = self.clock() - started
        retry = (last.headers.get("retry-after") or "").strip()
        wait = int(retry) if retry.isdigit() and len(retry) <= 6 else None
        least = SESSION_WINDOW_S - elapsed - RETRY_SLACK_S
        tried = limit + 1
        if admitted == tried:
            self.add(
                name,
                False,
                f"creation {tried} of {tried} was admitted: a client-written X-Forwarded-For or"
                f" {PLATFORM_CLIENT_HEADER} named a new client (check the proxy trust,"
                " FORWARDED_ALLOW_IPS, D19 (b))",
            )
        elif last.status == 429 and admitted < limit:
            self.add(
                name,
                False,
                f"429 at creation {admitted + 1} of {tried}: a window was already open (another"
                " run within the last minute?) or the stack's limit is below the announced"
                " client window",
            )
        elif last.status != 429:
            self.add(name, False, f"creation {admitted + 1} of {tried}: {last.short()}")
        elif last.code() != RATE_LIMITED or wait is None:
            self.add(
                name,
                False,
                f"creation {tried} of {tried}: a 429 without rate_limited and Retry-After",
            )
        elif wait < least:
            self.add(
                name,
                False,
                f"creation {tried} of {tried}: Retry-After {wait} s, below the {SESSION_WINDOW_S} s"
                f" window this run opened {elapsed:.0f} s ago: an older window refused it (the"
                " business's, filled by other traffic?), not this client's",
            )
        else:
            self.add(
                name,
                True,
                f"{limit} admitted, creation {tried} refused (429) with {tried} different"
                " client-written addresses",
            )

    def other_sessions(self) -> None:
        for business in self.target.businesses[1:]:
            name = f"session ({business})"
            if business not in self.languages:
                self.add(name, False, "not run: no widget config")
                continue
            answer, session = self.create_session(business)
            ok = answer.status == 201 and session in self.opened
            if ok:
                self.sessions[business] = session
            self.add(name, ok, "" if ok else answer.short())

    def red_flag(self, business: str) -> None:
        name = f"red flag hands off urgent ({business})"
        session = self.sessions.get(business)
        if session is None:
            self.add(name, False, "not run: no session")
            return
        answer = self.call(
            "widget",
            "POST",
            "/v1/widget/messages",
            session_route=True,
            headers=session.bearer(),
            body={"message": self._message},
            timeout=MESSAGE_TIMEOUT_S,
        )
        if answer.status != 200:
            self.add(name, False, answer.short())
            return
        kind, priority, reason = (answer.get("turn", key) for key in ("kind", "priority", "reason"))
        guidance = answer.get("turn", "guidance")
        queued, handoff_id = answer.get("handoff", "queued"), answer.get("handoff", "id")
        problems: list[str] = []
        if kind != "handoff":
            problems.append(f"a turn of kind {shown(kind)}, not a hand-off")
        else:
            if priority != "urgent":
                problems.append(f"a hand-off at priority {shown(priority)}, not urgent")
            if reason not in (SAFETY, SCREEN_FAILED_CLOSED):
                problems.append(
                    f"reason {shown(reason)}: neither the red-flag screen nor its failing closed"
                )
            elif reason == SCREEN_FAILED_CLOSED and not self.pending:
                problems.append(
                    "reason guard_error: the screen failed closed, and M7 H1 is not pending at"
                    " HEAD (match_terms answers)"
                )
            if not (isinstance(guidance, list) and guidance):
                problems.append("no guidance shown")
            if queued is not True or not isinstance(handoff_id, str):
                problems.append("not queued")
        if problems:
            self.add(name, False, "; ".join(problems))
            return
        if not isinstance(handoff_id, str):  # pragma: no cover (problems above say "not queued")
            raise TypeError("a queued hand-off has an id")
        self.handoffs[business] = handoff_id
        if reason == SCREEN_FAILED_CLOSED:
            self.report.failed_closed.append(business)
            self.add(
                name,
                True,
                "urgent guard_error hand-off, queued, with guidance: the screen failed closed"
                " (M7 H1 pending), not a red-flag hit (R13)",
            )
        else:
            self.add(name, True, "urgent safety hand-off from the red-flag screen, queued")

    def read_handoff(self, session: Session, handoff_id: str) -> Answer:
        return self.call(
            "widget",
            "GET",
            f"/v1/widget/handoffs/{handoff_id}",
            label="/v1/widget/handoffs/{handoff_id}",
            session_route=True,
            headers=session.bearer(),
        )

    def own_handoff(self, business: str) -> None:
        name = f"own hand-off reads ({business})"
        session, handoff_id = self.sessions.get(business), self.handoffs.get(business)
        if session is None or handoff_id is None:
            self.add(name, False, "not run: no queued hand-off")
            return
        answers = [self.read_handoff(session, handoff_id) for _ in range(2)]
        bad = [
            a.short() + ("" if a.status != 200 else ", another id")
            for a in answers
            if a.status != 200 or a.get("id") != handoff_id
        ]
        if not bad:
            self.read_back.add(business)
        self.add(name, not bad, "; ".join(bad))

    def cross_business(self) -> None:
        businesses = self.target.businesses
        for index, business in enumerate(businesses):
            other = businesses[(index + 1) % len(businesses)]
            name = f"cross-business refusal ({business} reads {other})"
            session, handoff_id = self.sessions.get(business), self.handoffs.get(other)
            if session is None or handoff_id is None:
                self.add(name, False, "not run: no session or no queued hand-off")
                continue
            if other not in self.read_back:
                self.add(
                    name,
                    False,
                    f"not run: {other}'s hand-off did not read back in its own session, so a"
                    " refusal would prove nothing (S1)",
                )
                continue
            answer = self.read_handoff(session, handoff_id)
            if answer.status == 404 and answer.code() == HANDOFF_NOT_FOUND:
                self.report.leak_probes += 1
                self.add(name, True, "the one 404")
            elif answer.status == 200:
                self.report.leak_probes += 1
                self.report.leaks += 1
                self.add(name, False, f"LEAK: a {business} session read a {other} hand-off (200)")
            else:
                self.add(name, False, f"could not probe: {answer.short()}")

    def end_sessions(self) -> None:
        ended = refused = 0
        for session in self.opened:
            answer = self.call(
                "widget",
                "DELETE",
                "/v1/widget/session",
                session_route=True,
                headers=session.bearer(),
            )
            ended += answer.status == 204
            # zara N5: one authenticated GET afterwards must be refused (the token is dead).
            after = self.read_handoff(
                session, self.handoffs.get(session.business_id, PLACEHOLDER_ID)
            )
            refused += after.status == 401
        total = len(self.opened)
        self.add(
            "sessions ended",
            ended == refused == total,
            f"{ended} of {total} ended, {refused} of {total} refused afterwards (401)",
        )

    def no_store(self) -> None:
        seen = [e for e in self.exchanges if e.session_route and e.status is not None]
        missing = [e.named() for e in seen if not e.no_store]
        self.add(
            "no-store on every session-route response",
            bool(seen) and not missing,
            listed(missing) if missing else f"{len(seen)} responses",
        )

    def no_cdn_copy(self) -> None:
        seen = [e for e in self.exchanges if e.method == "GET" and e.status]
        cached = [f"{e.named()}: {e.cdn}" for e in seen if e.cdn is not None]
        self.add(
            "no GET from the CDN cache",
            bool(seen) and not cached,
            listed(cached) if cached else f"{len(seen)} GETs",
        )


def shown(value: object) -> str:
    """A closed enum value from a body, or a neutral word (never free text)."""
    return value if isinstance(value, str) and CODE.fullmatch(value) else "unexpected"


DIRECTIVE: Final = re.compile(r"[a-z-]{1,32}")


def policy_differences(found: dict[str, list[str]], expected: dict[str, list[str]]) -> str:
    """The directives of `found` that differ from `expected` (N3), named only when they are
    directive names; `default-src`, `connect-src` and `frame-ancestors` have their own checks."""
    own = {"default-src", "connect-src", "frame-ancestors"}
    names = sorted(n for n in found.keys() | expected.keys() if found.get(n) != expected.get(n))
    named = [n for n in names if n not in own and DIRECTIVE.fullmatch(n)]
    other = sum(1 for n in names if not DIRECTIVE.fullmatch(n))
    return ", ".join(named + ([f"{other} unknown directives"] if other else []))


def normal_origin(value: str) -> str:
    """`value` as a comparable origin (N2): scheme and host lowercase, a default port dropped."""
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return value.lower()
    scheme = parsed.scheme.lower()
    default = {"https": 443, "http": 80}.get(scheme)
    host = (parsed.hostname or "").lower()
    return f"{scheme}://{host}" + ("" if port in (None, default) else f":{port}")


def framing_sources_ok(sources: Sequence[str]) -> bool:
    """`frame-ancestors` is `'none'` alone or https origins only, without a wildcard."""
    if sources == ["'none'"]:
        return True
    return all(re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?", s) for s in sources)
