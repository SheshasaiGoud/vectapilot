"""M9 PR 1: the never-record canary over the in-memory sink, on every route (O1, zara Z2, Z8, Z9).

Every route of the app, in its success, refusal and forced-exception paths, runs exactly as
G10's log canary runs it (tests/guards/test_log_canary.py: the same builders, the same stand-ins,
the canary in the query, the User-Agent, the body and, for the path cases, the path), with
`trace_store = "on"` and the traces read from memory. Then:

- **Never recorded:** no part of the canary, no session or staff token, no token's SHA-256, no
  staff id or name, and for a staff route no session id, appears anywhere in what the sink got;
  nor on stderr (the sink's and the middleware's failures never print).
- **One root per request (P7):** every request but the probes ends exactly once, as one trace
  whose one root carries the route's template and whose trace id is the response's `X-Trace-Id`,
  or as one count (no trace id, no business, a drop). The probes leave nothing.

In PR 1 no record reaches the buffer yet (PR 2's sink), so a header-seam route (`X-Business-Id`)
names no business and is counted; the widget's message and confirm routes and the staff upload,
which name a session's business and set `X-Trace-Id`, are traced.
"""

from datetime import UTC, datetime
from typing import Final

import pytest

from tests.auth.fakes import OTHER_TOKEN, SECRET, SESSION_ID, STAFF_ID, TOKEN
from tests.conftest import make_settings
from tests.extraction.helpers import EXTRACTION_DIR
from tests.guards.helpers import sample_guard_dir
from tests.guards.test_log_canary import (
    CANARY,
    KINDS,
    MARK,
    PATH_CASES,
    ROUTES,
    Kind,
    parts_in,
    path_exchange,
    registered,
    run,
)
from tests.tools.helpers import CORPUS_DIR, SANDBOX_DIR
from tests.trace.sinks import as_text, use_memory_sink
from tests.ui.helpers import write_ui
from tests.widget.helpers import ORIGIN, WIDGET_DIR
from vectapilot_api.auth.store import customer_ref_for
from vectapilot_api.auth.tokens import token_sha256
from vectapilot_api.config import Settings
from vectapilot_api.trace.types import FinishedTrace, Span, SpanName, SpanStatus, Untraced

__all__ = ["registered"]  # G10's autouse fixture (the registry lookup, the self-test stand-in)

PROBES: Final = {("GET", "/healthz"), ("GET", "/readyz")}
SECRETS: Final = (
    TOKEN,
    OTHER_TOKEN,
    SECRET,
    token_sha256(TOKEN),
    token_sha256(OTHER_TOKEN),
    str(STAFF_ID),
    "Synthetic Reviewer",
    customer_ref_for(SESSION_ID),
)
"""Credentials, staff identity and the customer's `customer_ref` (`s-` and the session's hex, which
the dashed `session_id` does not catch): never in a trace (O1, zara Z8; zara, review of PR 1)."""


@pytest.fixture(scope="module")
def settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    """G10's production-like settings (every folder set), with tracing on."""
    return make_settings(
        tools_config_dir=SANDBOX_DIR,
        extraction_config_dir=EXTRACTION_DIR,
        corpus_dir=CORPUS_DIR,
        guard_config_dir=sample_guard_dir(tmp_path_factory.mktemp("trace-canary") / "guard"),
        widget_config_dir=WIDGET_DIR,
        public_origin=ORIGIN,
        ui_dir=write_ui(tmp_path_factory.mktemp("trace-ui") / "ui"),
        log_level="INFO",
        trace_store="on",
    )


def leaks(text: str, route: tuple[str, str]) -> list[str]:
    found = parts_in(text) + [s for s in SECRETS if s in text]
    if route[1].startswith("/v1/staff/"):
        found += [str(SESSION_ID)] if str(SESSION_ID) in text else []  # staff: business only
    return found


def cases() -> list[object]:
    return [
        pytest.param(route, kind, id=f"{route[0]} {route[1]} {kind}")
        for route in ROUTES
        for kind in KINDS
    ]


@pytest.mark.parametrize(("route", "kind"), cases())
def test_no_trace_holds_the_canary_and_every_request_ends_once(
    route: tuple[str, str],
    kind: Kind,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    sink = use_memory_sink(monkeypatch)
    exchange = ROUTES[route](kind, settings, monkeypatch)

    logged = run(exchange)

    assert logged.response.status_code == exchange.status, logged.response.text
    assert [leaks(as_text(trace), route) for trace in sink.traces] == [[]] * len(sink.traces)
    stderr = capfd.readouterr().err
    assert leaks(stderr, route) == []
    counts = exchange.app.state.trace_counts
    ended = len(sink.traces) + sum(counts.untraced_counts().values())
    ended += sum(counts.dropped().values())
    if route in PROBES:
        assert ended == 0
        return
    assert ended == 1, (sink.traces, counts.untraced_counts(), counts.dropped())
    for trace in sink.traces:
        assert [s.name for s in trace.spans] == [SpanName.HTTP_REQUEST]
        assert trace.trace_id == logged.response.headers["x-trace-id"]
        assert trace.root.attrs["route"] == route[1]
        assert trace.root.attrs["http_status"] == exchange.status
        if route[1].startswith("/v1/staff/"):
            assert trace.session_id is None
    for reason, label in counts.untraced_counts():
        assert label == route[1] or (label, kind) == ("unmatched", "refusal"), label
        if reason == Untraced.NO_TRACE_ID:
            assert "x-trace-id" not in logged.response.headers


@pytest.mark.parametrize("name", PATH_CASES)
def test_with_the_canary_in_the_path_the_route_is_its_template_or_unmatched(
    name: str, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = use_memory_sink(monkeypatch)
    path, status = PATH_CASES[name]
    exchange = path_exchange(path, status, settings)

    logged = run(exchange)

    assert logged.response.status_code == status
    assert sink.traces == []
    [(reason, label)] = exchange.app.state.trace_counts.untraced_counts()
    assert MARK not in label
    assert (reason, label) == (
        Untraced.NO_TRACE_ID,
        {"confirm action id": "/v1/agent/actions/{action_id}/confirm"}.get(name, "unmatched"),
    )


@pytest.mark.parametrize(
    ("route", "business", "session"),
    [
        (("POST", "/v1/widget/messages"), "paws-and-co", SESSION_ID),
        (("POST", "/v1/widget/actions/{action_id}/confirm"), "paws-and-co", SESSION_ID),
        (("POST", "/v1/staff/extractions"), "sunrise-clinic", None),
    ],
    ids=["widget message", "widget confirm", "staff upload"],
)
def test_the_session_routes_are_traced_with_their_business_and_only_a_customers_session(
    route: tuple[str, str],
    business: str,
    session: object,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The positive control for the loop above: these success paths reach the sink.
    sink = use_memory_sink(monkeypatch)
    exchange = ROUTES[route]("success", settings, monkeypatch)

    logged = run(exchange)

    [trace] = sink.traces
    assert (trace.business_id, trace.session_id) == (business, session)
    assert trace.root.status is SpanStatus.OK
    assert trace.trace_id == logged.response.headers["x-trace-id"]


def test_the_detector_finds_the_canary_and_a_token_in_a_planted_trace() -> None:
    root = Span(
        span_id="00f067aa0ba902b7",
        parent_span_id=None,
        name=SpanName.HTTP_REQUEST,
        started_at=datetime(2026, 12, 1, tzinfo=UTC),
        start_offset_ms=0.0,
        duration_ms=1.0,
        status=SpanStatus.OK,
        attrs={},
    )
    planted = FinishedTrace("paws-and-co", "4bf92f3577b34da6a3ce929d0e0e4736", None, (root,), ())
    text = as_text(planted).replace('"attrs": {}', f'"attrs": {{"note": "{CANARY} {TOKEN}"}}')

    assert MARK in leaks(text, ("POST", "/v1/widget/messages"))
    assert TOKEN in leaks(text, ("POST", "/v1/widget/messages"))
    ref = as_text(planted).replace(
        '"attrs": {}', f'"attrs": {{"kind": "{customer_ref_for(SESSION_ID)}"}}'
    )
    assert leaks(ref, ("POST", "/v1/widget/messages")) == [customer_ref_for(SESSION_ID)]
    staff = as_text(planted).replace("null", f'"{SESSION_ID}"', 1)
    assert leaks(staff, ("GET", "/v1/staff/me")) == [str(SESSION_ID)]
