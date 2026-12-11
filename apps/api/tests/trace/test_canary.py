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
  or as one count (no trace id, no business, a drop). The probes leave nothing. M10 PR 12: a
  request that crashed before its response with a verified business also hands on an
  `UntracedError` (its business and class name, nothing else), beside its `app_error` count,
  never instead of it nor as a second end; it is searched for the canary like a trace.

Since PR 2 the record sink reaches the buffer, so a header-seam route (`X-Business-Id`) whose
records name its business is traced too, and a KB ingest or reindex (no trace id, KB embedding
calls only) ends as its business-level records (`BusinessRecords`, decided 2026-12-01 (b)); the
widget's message and confirm routes and the staff upload name a session's business. The rows the
writer would store from all of it are checked too (`test_no_row_holds_the_canary`).
"""

import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import httpx2
import pytest

from tests.auth.fakes import (
    BUSINESS,
    OTHER_TOKEN,
    SECRET,
    SESSION_ID,
    STAFF_ID,
    TOKEN,
    ScriptedConnection,
)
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
from tests.trace.stores import rows_text, use_memory_store
from tests.trace.test_edge_app import ACTION, ARTIFACT, routed_world
from tests.ui.helpers import write_ui
from tests.widget.guarded import RecordingHandoffStore, serve_guarded
from tests.widget.helpers import ORIGIN, WIDGET_DIR
from tests.widget.test_confirm import Registered
from vectapilot_api import main
from vectapilot_api.agent.types import ConfirmationRequired, TurnOutcome
from vectapilot_api.auth.store import customer_ref_for
from vectapilot_api.auth.tokens import token_sha256
from vectapilot_api.business import BUSINESS_HEADER
from vectapilot_api.config import Settings
from vectapilot_api.intents.decide import RouteDecision
from vectapilot_api.intents.policy import RoutePolicy
from vectapilot_api.intents.taxonomy import Intent
from vectapilot_api.tools.config import ToolName
from vectapilot_api.tools.types import WriteProposal
from vectapilot_api.trace import edges
from vectapilot_api.trace.context import SpanHandle
from vectapilot_api.trace.edges import Collaborators, traced
from vectapilot_api.trace.rows import Price, default_retention, trace_rows
from vectapilot_api.trace.types import (
    KB_OPERATIONS,
    FinishedTrace,
    RecordKind,
    Span,
    SpanName,
    SpanStatus,
    Traced,
    Untraced,
)
from vectapilot_api.trace.writer import TraceWriter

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
UNDER_ANY_KEY: Final = (
    token_sha256(TOKEN),
    token_sha256(OTHER_TOKEN),
    str(STAFF_ID),
    STAFF_ID.hex,
)
"""PR 3 (zara 2, review of PR 1): values the allow-list's shapes would take (`router_artifact` is
any SHA-256, `action_id` any UUID), so only the wrappers' source rule keeps them out. Checked
under every attribute key of every span, as well as in the whole text. A staff route adds its
staff session's id (the fakes' `SESSION_ID`)."""
EDGE_SPANS: Final[dict[str, frozenset[SpanName]]] = {
    "/v1/widget/messages": frozenset(
        {
            SpanName.SESSION_LOOKUP,
            SpanName.TURN,
            SpanName.TURN_STORE,
            SpanName.ROUTER,
            SpanName.ANSWER,
            SpanName.LOOP,
            SpanName.PROPOSAL_STORE,
        }
    ),
    "/v1/widget/actions/{action_id}/confirm": frozenset(
        {SpanName.SESSION_LOOKUP, SpanName.CONFIRM}
    ),
    "/v1/agent": frozenset(
        {SpanName.ROUTER, SpanName.ANSWER, SpanName.LOOP, SpanName.PROPOSAL_STORE}
    ),
}
"""PR 3: the edge spans each route's trace may hold beside its root (O4). Any other session
route: the session lookup only; any other route: none (its root and its records)."""


def edge_spans(route: str) -> frozenset[SpanName]:
    if route in EDGE_SPANS:
        return EDGE_SPANS[route]
    if route.startswith(("/v1/widget/", "/v1/staff/")):
        return frozenset({SpanName.SESSION_LOOKUP})
    return frozenset()


def under_any_key(trace: FinishedTrace, route: str) -> list[tuple[str, str]]:
    """`(key, value)` of every attribute of every span whose value is one of `UNDER_ANY_KEY` (or,
    on a staff route, the staff session's id), whatever its key."""
    banned = set(UNDER_ANY_KEY)
    if route.startswith("/v1/staff/"):
        banned |= {str(SESSION_ID), SESSION_ID.hex}
    return [
        (key, str(value))
        for span in trace.spans
        for key, value in span.attrs.items()
        if str(value) in banned
    ]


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
    handed: list[Traced] = [*sink.traces, *sink.business_level, *sink.errors]
    assert [leaks(as_text(trace), route) for trace in handed] == [[]] * len(handed)
    stderr = capfd.readouterr().err
    assert leaks(stderr, route) == []
    counts = exchange.app.state.trace_counts
    ended = len(sink.traces) + len(sink.business_level) + sum(counts.untraced_counts().values())
    ended += sum(counts.dropped().values())
    if route in PROBES:
        assert ended == 0
        return
    assert ended == 1, (sink.traces, counts.untraced_counts(), counts.dropped())
    for trace in sink.traces:
        # PR 3: one root, first, and only the route's own edge spans beside it (O4).
        assert [s.parent_span_id is None for s in trace.spans].count(True) == 1
        assert trace.root.name is SpanName.HTTP_REQUEST
        assert {s.name for s in trace.spans[1:]} <= edge_spans(route[1])
        assert under_any_key(trace, route[1]) == []
        assert trace.trace_id == logged.response.headers["x-trace-id"]
        assert trace.root.attrs["route"] == route[1]
        assert trace.root.attrs["http_status"] == exchange.status
        if route[1].startswith("/v1/staff/"):
            assert trace.session_id is None
    for reason, label in counts.untraced_counts():
        assert label == route[1] or (label, kind) == ("unmatched", "refusal"), label
        if reason == Untraced.NO_TRACE_ID:
            assert "x-trace-id" not in logged.response.headers
    # M10 PR 12: each untraced error is the one `app_error` count's, its business and class name
    # alone (O1), and only a forced exception makes one.
    untraced = counts.untraced_counts().items()
    app_errors = sum(n for (reason, _), n in untraced if reason is Untraced.APP_ERROR)
    assert len(sink.errors) <= app_errors
    for error in sink.errors:
        assert kind == "forced", kind
        assert [field.name for field in dataclasses.fields(error)] == ["business_id", "error_type"]
        assert error.error_type is not None
    for business_level in sink.business_level:  # PR 2 (b): KB embedding calls, nothing else
        assert route[1] in ("/v1/kb/documents", "/v1/kb/reindex")
        assert "x-trace-id" not in logged.response.headers
        assert {r.kind for r in business_level.records} == {RecordKind.EMBEDDING_CALL}
        assert {r.fields["operation"] for r in business_level.records} <= KB_OPERATIONS


@pytest.mark.parametrize(("route", "kind"), cases())
def test_no_row_holds_the_canary(
    route: tuple[str, str],
    kind: Kind,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    # PR 2: the same exchanges through the real writer (`main.trace_sink`) into a store in
    # memory: no row it would write (`trace_spans`, `llm_calls`, `embedding_calls`,
    # `trace_drops`) holds any part of the canary, a token, its hash, a staff id or name, or
    # `customer_ref`; nor does stderr. zara 7 (review of PR 2): the store got rows exactly when
    # the writer was handed a trace or business-level records, so the check cannot pass by
    # writing nothing (12 of the 111 cases write today).
    store = use_memory_store(monkeypatch)
    handed: list[Traced] = []
    real = TraceWriter.__call__

    def seen(self: TraceWriter, trace: Traced) -> None:
        handed.append(trace)
        real(self, trace)

    monkeypatch.setattr(TraceWriter, "__call__", seen)
    exchange = ROUTES[route](kind, settings, monkeypatch)

    logged = run(exchange)

    assert logged.response.status_code == exchange.status, logged.response.text
    assert leaks(rows_text(store), route) == []
    assert leaks(capfd.readouterr().err, route) == []
    assert bool(store.written) is bool(handed), (handed, store.written)
    assert store.closed or route in PROBES


@pytest.mark.parametrize(
    ("route", "names"),
    [
        (("POST", "/v1/widget/messages"), {"http.request", "guard"}),
        (("POST", "/v1/kb/documents"), set()),
    ],
    ids=["widget message", "kb ingest"],
)
def test_the_writer_stores_a_widget_turn_and_a_kb_ingests_business_level_cost(
    route: tuple[str, str],
    names: set[str],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The positive control for the rows canary: the success paths reach the store.
    store = use_memory_store(monkeypatch)
    exchange = ROUTES[route]("success", settings, monkeypatch)

    logged = run(exchange)

    assert logged.response.status_code == exchange.status
    spans = store.spans()
    assert {span["name"] for span in spans} >= names
    if names:
        [root] = [span for span in spans if span["parent_span_id"] is None]
        assert root["session_id"] == SESSION_ID
        assert root["trace_id"] == logged.response.headers["x-trace-id"]
        assert all(span["session_id"] is None for span in spans if span is not root)
    else:  # decided 2026-12-01 (b): business-level rows, no span, no trace id
        assert spans == []
        rows = store.embedding_calls()
        assert rows and {(r["operation"], r["trace_id"]) for r in rows} == {("kb-ingest", None)}


# ── Through the four wrappers (zara 1, review of PR 3) ───────────────────────────────────────
#
# G10's builders hand off at the red-flag screen (H1's stub fails closed) before `AgentService`,
# so the cases above never reach a wrapper. These do: `agent_router = on` with stand-ins in M4's
# and M5's places (tests/trace/test_edge_app.py's `routed_world`; neither is a hand-write), the
# canary as the message, and the values only a source rule keeps out planted where a wrapper
# could read them by mistake: the proposal's arguments and summary.

PLANTED_SUMMARY: Final = f"Book {MARK} for {STAFF_ID.hex}, {token_sha256(TOKEN)}."
WRAPPER_ROUTES: Final = ("/v1/widget/messages", "/v1/agent")


class CanaryRouter:
    """NOT M4's H1: a message ending in `?` is a question, anything else an action request."""

    async def route(
        self,
        message: str,
        *,
        policy: RoutePolicy,
        business_id: str,
        trace_id: str,
        progress: object,
    ) -> RouteDecision:
        intent = Intent.QUESTION if message.endswith("?") else Intent.ACTION_REQUEST
        return RouteDecision(intent=intent, route=policy.route(intent), decided_by="classifier")


async def planting_loop(message: str, **kwargs: Any) -> TurnOutcome:
    """NOT M5's H1: always proposes, with the planted values in the arguments and summary."""
    return ConfirmationRequired(
        WriteProposal(
            tool=ToolName.BOOK,
            arguments={"slot_id": str(STAFF_ID)},
            summary=PLANTED_SUMMARY,
        )
    )


def no_prices(model: str) -> Price | None:
    return None  # these turns make no embedding call: nothing is priced


def through_the_wrappers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, route: str, *, question: bool
) -> tuple[httpx2.Response, FinishedTrace, str, str]:
    """One message on `route` with tracing on, through the wrappers: the response, its trace,
    the whole trace as text, and the rows the writer would store from it as text."""
    sink = use_memory_sink(monkeypatch)
    world = routed_world(monkeypatch, tmp_path)
    monkeypatch.setattr(main, "ClassifierRouter", lambda runner, model, fallback: CanaryRouter())
    monkeypatch.setattr(main, "run_turn", planting_loop)
    message = f"{CANARY}?" if question else CANARY
    with serve_guarded(**world, trace_store="on") as served_app:
        served_app.use_store(RecordingHandoffStore())
        if route == "/v1/widget/messages":
            served_app.script()
            response = served_app.send(message)
        else:
            served_app.app.state.database = Registered(ScriptedConnection([]))
            response = served_app.client.post(
                route,
                json={"message": message, "customer_ref": "cust-001"},
                headers={BUSINESS_HEADER: BUSINESS},
            )
    [trace] = sink.traces
    rows = trace_rows(trace, retention=default_retention(trace.business_id), prices=no_prices)
    return response, trace, as_text(trace), json.dumps(dataclasses.asdict(rows), default=str)


@pytest.mark.parametrize("question", [False, True], ids=["proposal", "answer"])
@pytest.mark.parametrize("route", WRAPPER_ROUTES)
def test_through_the_wrappers_no_span_holds_the_canary_or_a_planted_id(
    route: str,
    question: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    response, trace, text, rows = through_the_wrappers(
        monkeypatch, tmp_path, route, question=question
    )

    assert response.status_code == 200, response.text
    body = response.json()
    sent = body.get("turn", body)
    assert sent["kind"] == ("answer" if question else "confirmation_required")
    for found in (text, rows, capfd.readouterr().err):
        assert leaks(found, ("POST", route)) == []
        assert STAFF_ID.hex not in found
    assert under_any_key(trace, route) == []
    # The positive control: the wrappers ran, and the two source-ruled keys were set from their
    # sources (the loaded artifact's sha256; the stored `PendingAction`'s id).
    spans = {span.name: span for span in trace.spans}
    assert {SpanName.ROUTER, SpanName.ANSWER if question else SpanName.LOOP} <= set(spans)
    assert spans[SpanName.ROUTER].attrs["router_artifact"] == ARTIFACT
    if not question:
        assert spans[SpanName.PROPOSAL_STORE].attrs["action_id"] == str(ACTION)
        assert sent["confirm_token"] not in text


def sabotaged_action_attrs(handle: SpanHandle, action: object) -> None:
    handle.set(action_id=STAFF_ID)  # a wrapper reading an id from anywhere but `PendingAction`


def sabotaged_traced(plain: Collaborators, **kwargs: Any) -> Collaborators:
    # A miswiring of `traced(...)` that hands both sides some other SHA-256 (zara 1).
    kwargs.update(artifact=token_sha256(TOKEN), loaded=token_sha256(TOKEN))
    return traced(plain, **kwargs)


@pytest.mark.parametrize("route", WRAPPER_ROUTES)
@pytest.mark.parametrize(
    ("sabotage", "found"),
    [
        pytest.param("action", ("action_id", str(STAFF_ID)), id="action_id from elsewhere"),
        pytest.param("artifact", ("router_artifact", token_sha256(TOKEN)), id="miswired artifact"),
    ],
)
def test_the_wrapper_canary_finds_a_source_rule_broken_on_purpose(
    route: str,
    sabotage: str,
    found: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # The canary above cannot pass by never looking: with a source rule broken on purpose, a
    # planted value reaches a span and both checks name it (zara 1's mutation check, kept).
    if sabotage == "action":
        monkeypatch.setattr(edges, "_action_attrs", sabotaged_action_attrs)
    else:
        monkeypatch.setattr(main, "traced", sabotaged_traced)

    _, trace, text, rows = through_the_wrappers(monkeypatch, tmp_path, route, question=False)

    assert under_any_key(trace, route) == [found]
    assert found[1] in leaks(text, ("POST", route))
    assert found[1] in leaks(rows, ("POST", route))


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
    # PR 3: the edge spans each session route adds, each under the root (O4).
    edges = {span.name: span for span in trace.spans[1:]}
    expected = {SpanName.SESSION_LOOKUP} | {
        "/v1/widget/messages": {SpanName.TURN, SpanName.TURN_STORE},
        "/v1/widget/actions/{action_id}/confirm": {SpanName.CONFIRM},
    }.get(route[1], set())
    assert set(edges) == expected
    assert {span.parent_span_id for span in edges.values()} == {trace.root.span_id}
    assert edges[SpanName.SESSION_LOOKUP].attrs == {}  # its status only, never the member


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
