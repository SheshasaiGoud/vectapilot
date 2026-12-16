"""The admin metrics route without a database (M9 PR 6; D9 (a), D20 (a), O15, S18, zara Z15):
`GET /v1/staff/metrics` on the real app with `ScriptedDatabase` (the staff lookup is the first
statement) and, for most tests, a stand-in reader that returns planted `ReportRows`; one test runs
PR 4's real reader on the scripted connection to pin what it is asked for. Every row here is
synthetic fixture data built to exercise a rule (`tests/opsreport/fixtures.py`): no number is a
measurement. Against Postgres (two businesses, RLS, the real reader):
`tests/canary/test_staff_metrics_routes.py` and the canary read path `GET /v1/staff/metrics`."""

import asyncio
import inspect
import json
import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from tests.auth.fakes import BUSINESS, OTHER, TOKEN, staff_row
from tests.opsreport.fixtures import (
    Built,
    Planted,
    child,
    drop,
    llm,
    pending_costs,
    root,
    rows_of,
    trace_id,
    turn,
)
from tests.opsreport.test_cli import Run
from tests.widget.served import NO_STORE, SAME_ORIGIN, Served, serve
from vectapilot_api.auth.cookies import STAFF_COOKIE
from vectapilot_api.auth.store import StaffRole
from vectapilot_api.db import UnsafeDatabaseRole
from vectapilot_api.opsreport import reader as ops_reader
from vectapilot_api.opsreport.reader import RowCapExceeded
from vectapilot_api.opsreport.report import ReportContext, build_report, render_json
from vectapilot_api.opsreport.rows import ReportRows, ReportWindow, RowShapeError
from vectapilot_api.opsreport.traffic import collect_traffic
from vectapilot_api.staff import metrics as metrics_module
from vectapilot_api.staff.metrics import (
    METRICS_CONCURRENCY,
    METRICS_PATH,
    METRICS_ROLES,
    METRICS_ROW_CAP,
    METRICS_STATEMENT_TIMEOUT_MS,
    CodeCount,
    DropCount,
    KindLatency,
    KOfN,
    MetricsGate,
    MetricsWindow,
    StaffMetricsResponse,
    get_clock,
    get_metrics_reader,
    get_retention,
    summarize,
)
from vectapilot_api.staff.queue import STORE_FAILED
from vectapilot_api.staff.router import ROUTE_ROLES
from vectapilot_api.trace.rows import Retention, default_retention
from vectapilot_api.trace.writer import TraceWriter

COOKIE: Final = {"cookie": f"{STAFF_COOKIE}={TOKEN}"}
NOW: Final = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
MARKER: Final = "zqxmarker"
WINDOW: Final = ReportWindow(since=NOW - timedelta(hours=24), until=NOW)

RESPONSE_FIELDS: Final = (
    "business_id",
    "window",
    "since",
    "until",
    "synthetic",
    "server_side",
    "sessions",
    "turns",
    "rate_limited_turns",
    "lower_bound",
    "complete_traces",
    "malformed_traces",
    "turns_without_row",
    "rows_without_trace",
    "stored_drops",
    "drops",
    "turns_by_kind",
    "kind_source",
    "handoffs_by_reason",
    "answer_turns",
    "answer_outcomes",
    "abstain_reasons",
    "timeouts",
    "latency_min_n",
    "latency",
)
"""The response's fields, in order: the page (`apps/web`) is built on exactly these."""
FORBIDDEN_KEY_PARTS: Final = ("cost", "usd", "catalog", "model", "price", "alias")
"""No key anywhere in the JSON may hold one of these (D20 (a), question 11)."""
FORBIDDEN_TEXT: Final = ("usd", "catalog", "$")
"""Nor may the JSON's text (a value or a key) hold these."""


# ── Synthetic rows ───────────────────────────────────────────────────────────────────────────


def planted_rows(business: str = BUSINESS) -> ReportRows:
    """25 answer turns (20 answered, 3 `dont_know` below threshold, 2 hand-off outcome with no
    hits) over 5 sessions, 4 hand-off turns (one a `turn_timeout`), one reply turn without its
    `widget_turns` row, and a stored drop: every count and flag the response maps. Synthetic."""
    built = []
    n = 1
    for i in range(25):
        if i < 20:
            outcome, abstain = "answered", None
        elif i < 23:
            outcome, abstain = "dont_know", "below_threshold"
        else:
            outcome, abstain = "handoff", "no_hits"
        built.append(
            turn(
                n,
                session_n=1 + i % 5,
                ms=100.0 + i,
                kind="answer",
                reason=None,
                outcome=outcome,
                abstain=abstain,
                model_called=outcome == "answered",
                business=business,
            )
        )
        n += 1
    for reason in ("safety", "guard_error", "guard_error", "turn_timeout"):
        built.append(
            turn(n, session_n=6, ms=50.0 + n, kind="handoff", reason=reason, business=business)
        )
        n += 1
    built.append(
        turn(n, session_n=7, ms=80.0, kind="reply", reason=None, with_row=False, business=business)
    )
    return rows_of(built, Planted(drops=(drop(business=business),)))


HANG_S: Final = 1.0
"""How long a "hung" stand-in read waits before it answers after all (mutation A18): far past a
test's shortened backstop, yet bounded, so a route without its backstop turns its test red in
about a second instead of hanging the job."""


@dataclass
class FakeReader:
    """A stand-in `MetricsReader`: records each call and the thread it ran on, then returns
    `rows` or raises `error`. `hang` waits `HANG_S` first; `release` (when set) holds the read
    until it is set, or `HANG_S` passes."""

    rows: ReportRows = field(default_factory=ReportRows)
    error: BaseException | None = None
    hang: bool = False
    release: threading.Event | None = None
    calls: list[tuple[str, ReportWindow]] = field(default_factory=list)
    threads: list[int] = field(default_factory=list)

    async def __call__(self, business_id: str, window: ReportWindow) -> ReportRows:
        self.calls.append((business_id, window))
        self.threads.append(threading.get_ident())
        if self.hang:
            await asyncio.sleep(HANG_S)
        if self.release is not None:
            await asyncio.to_thread(self.release.wait, HANG_S)
        if self.error is not None:
            raise self.error
        return self.rows


@pytest.fixture
def served() -> Iterator[Served]:
    with serve() as served:
        served.app.dependency_overrides[get_clock] = lambda: lambda: NOW
        yield served


def use_reader(served: Served, reader: FakeReader) -> FakeReader:
    served.app.dependency_overrides[get_metrics_reader] = lambda: reader
    return reader


def as_admin(served: Served, reader: FakeReader, **params: str) -> Any:
    use_reader(served, reader)
    served.script([staff_row(role="admin")])
    return served.client.get(METRICS_PATH, params=params, headers=COOKIE)


def keys_of(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from keys_of(value)
    elif isinstance(node, list):
        for item in node:
            yield from keys_of(item)


def cost_free_problems(body: object) -> list[str]:
    """What in a JSON body names cost, price, a model or a catalog (D20 (a), question 11)."""
    problems = [
        f"key {key!r}"
        for key in keys_of(body)
        if any(part in key.lower() for part in FORBIDDEN_KEY_PARTS)
    ]
    text = json.dumps(body).lower()
    problems += [f"text {part!r}" for part in FORBIDDEN_TEXT if part in text]
    return problems


# ── Roles, the session and the URL ───────────────────────────────────────────────────────────


def test_the_route_is_an_admins_and_listed_in_route_roles() -> None:
    assert METRICS_ROLES == {("GET", "/v1/staff/metrics"): StaffRole.ADMIN}
    assert ROUTE_ROLES[("GET", METRICS_PATH)] is StaffRole.ADMIN


def test_an_admin_gets_the_sessions_business_metrics(served: Served) -> None:
    reader = FakeReader(rows=planted_rows())

    response = as_admin(served, reader)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    body = response.json()
    assert tuple(body) == RESPONSE_FIELDS
    assert body["business_id"] == BUSINESS and body["synthetic"] is True
    assert reader.calls == [(BUSINESS, WINDOW)]  # the session's business, the default window
    StaffMetricsResponse.model_validate_json(response.content, strict=True)


def test_a_reviewer_is_a_403_and_nothing_is_read(served: Served) -> None:
    reader = use_reader(served, FakeReader(rows=planted_rows()))
    database = served.script([staff_row(role="reviewer")])

    response = served.client.get(METRICS_PATH, headers=COOKIE)

    assert (response.status_code, response.json()["error"]) == (403, "role_refused")
    assert len(database.connection.executed) == 1  # the session lookup only
    assert reader.calls == []


def test_without_a_session_it_is_the_one_401_and_nothing_is_read(served: Served) -> None:
    reader = use_reader(served, FakeReader(rows=planted_rows()))

    response = served.client.get(METRICS_PATH)

    assert (response.status_code, response.json()["error"]) == (401, "unauthorized")
    assert response.headers["cache-control"] == NO_STORE
    assert reader.calls == []


def test_the_business_header_is_refused_first(served: Served) -> None:
    reader = use_reader(served, FakeReader(rows=planted_rows()))

    response = served.client.get(METRICS_PATH, headers={**COOKIE, "X-Business-Id": OTHER})

    assert (response.status_code, response.json()["error"]) == (400, "business_header_refused")
    assert reader.calls == []


@pytest.mark.parametrize("window", ["1d", "24H", "", "30d", "since", MARKER])
def test_a_window_outside_the_choice_is_the_closed_422(served: Served, window: str) -> None:
    reader = FakeReader(rows=planted_rows())

    response = as_admin(served, reader, window=window)

    assert response.status_code == 422
    assert response.json()["error"] == "invalid_request"
    assert MARKER not in response.text  # the closed 422 echoes nothing
    assert reader.calls == []


@pytest.mark.parametrize(
    ("window", "length"),
    [
        ("24h", timedelta(hours=24)),
        ("7d", timedelta(days=7)),
        ("retention", timedelta(days=14)),  # D4 (a)'s default span retention
    ],
)
def test_each_window_ends_now_and_reaches_back_its_length(
    served: Served, window: str, length: timedelta
) -> None:
    reader = FakeReader(rows=planted_rows())

    response = as_admin(served, reader, window=window)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["window"] == window
    assert reader.calls == [(BUSINESS, ReportWindow(since=NOW - length, until=NOW))]
    assert datetime.fromisoformat(body["until"]) == NOW
    assert datetime.fromisoformat(body["since"]) == NOW - length


def test_retention_is_the_trace_writers_own_function(served: Served) -> None:
    """noah's review (diego Q1), M10 PR 11: the route's retention and the writer's are one
    function, the app's per-business `RetentionFor` (`app.state.retention`); a drift between them
    would move the window. Without a retention folder (local, test and ci) it is the writer's
    default itself."""
    default = inspect.signature(TraceWriter.__init__).parameters["retention"].default
    request = SimpleNamespace(app=served.app)

    assert get_retention(request) is served.app.state.retention  # type: ignore[arg-type]
    assert served.app.state.retention is default is default_retention


def test_retention_is_the_businesss_own_span_retention(served: Served) -> None:
    asked: list[str] = []

    def retention(business_id: str) -> Retention:
        asked.append(business_id)
        return Retention(spans=3, calls=90)

    served.app.dependency_overrides[get_retention] = lambda: retention
    reader = FakeReader(rows=planted_rows())

    response = as_admin(served, reader, window="retention")

    assert response.status_code == 200, response.text
    assert asked == [BUSINESS]
    assert reader.calls == [(BUSINESS, ReportWindow(since=NOW - timedelta(days=3), until=NOW))]


def test_only_the_window_moves_the_bounds_never_a_free_since(served: Served) -> None:
    reader = FakeReader(rows=planted_rows())

    response = as_admin(served, reader, since="2020-01-01T00:00:00Z", until="2030-01-01T00:00:00Z")

    assert response.status_code == 200, response.text
    assert reader.calls == [(BUSINESS, WINDOW)]


# ── No cost, no model, no catalog (D20 (a), question 11) ─────────────────────────────────────


def test_the_json_names_no_cost_usd_catalog_or_model(served: Served) -> None:
    rows = planted_rows()
    reader = FakeReader(rows=rows)

    response = as_admin(served, reader)

    assert response.status_code == 200, response.text
    body = response.json()
    assert "cost" not in body
    assert cost_free_problems(body) == []
    assert "model_called" not in response.text  # PR 4's cell, not on this page


def test_red_proof_the_check_finds_cost_and_models_in_the_owners_report() -> None:
    """The same check on PR 4's report built with cost (the owner CLI's) finds them: the check
    above is not vacuous."""
    rows = planted_rows(BUSINESS)
    with_cost = ReportRows(
        spans=rows.spans,
        turns=rows.turns,
        drops=rows.drops,
        llm_calls=(llm(trace_id(1), "0.0012", business=BUSINESS),),
    )
    report = build_report(
        with_cost,
        business_id=BUSINESS,
        window=ReportWindow(since=NOW - timedelta(days=30), until=NOW + timedelta(days=30)),
        context=ReportContext(),
        costs=pending_costs,
    )
    problems = cost_free_problems(json.loads(render_json(report)))
    assert any("'cost'" in problem for problem in problems)
    assert any("catalog" in problem for problem in problems)
    assert any("model" in problem for problem in problems)


def test_the_response_model_has_no_cost_or_model_field() -> None:
    models = (StaffMetricsResponse, KOfN, CodeCount, KindLatency, DropCount)
    for model in models:
        for name in model.model_fields:
            assert not any(part in name for part in FORBIDDEN_KEY_PARTS), (model, name)
        assert model.model_config.get("extra") == "forbid" and model.model_config.get("frozen")
    assert tuple(StaffMetricsResponse.model_fields) == RESPONSE_FIELDS


# ── PR 4's reader and build_report, off the event loop ──────────────────────────────────────


def test_the_real_reader_reads_without_cost_with_the_routes_cap_and_timeout(
    served: Served,
) -> None:
    """PR 4's reader on the scripted connection: its timeout first, then spans, turns, confirm
    audits, confirmed actions and drops; never `llm_calls` or `embedding_calls` (D20 (a))."""
    database = served.script([staff_row(role="admin")], [], [], [], [], [], [])

    response = served.client.get(METRICS_PATH, headers=COOKIE)

    assert response.status_code == 200, response.text
    assert database.opened == [BUSINESS, BUSINESS]  # the lookup's, then the route's own
    assert database.snapshots == [False, True]  # the read is one read-only snapshot
    statements = [statement for statement, _ in database.connection.executed][1:]
    assert statements == [
        ops_reader.STATEMENT_TIMEOUT.text,
        ops_reader.SPANS.text,
        ops_reader.TURNS.text,
        ops_reader.CONFIRM_AUDITS.text,
        ops_reader.CONFIRMED_TRACES.text,
        ops_reader.DROPS.text,
    ]
    assert ops_reader.LLM_CALLS.text not in statements
    assert ops_reader.EMBEDDING_CALLS.text not in statements
    timeout, *reads = [params for _, params in database.connection.executed][1:]
    assert timeout == {"statement_timeout": str(METRICS_STATEMENT_TIMEOUT_MS)}
    assert all(params["row_limit"] == METRICS_ROW_CAP + 1 for params in reads)
    assert all(params["business_id"] == BUSINESS for params in reads)
    assert all(params["until"] - params["since"] == timedelta(hours=24) for params in reads)
    body = response.json()
    assert (body["turns"], body["sessions"], body["latency"]) == (0, 0, [])


def test_the_routes_cap_and_timeout_are_below_the_clis() -> None:
    assert METRICS_ROW_CAP < ops_reader.DEFAULT_ROW_CAP
    assert METRICS_STATEMENT_TIMEOUT_MS < ops_reader.DEFAULT_STATEMENT_TIMEOUT_MS


def test_build_report_runs_in_a_thread_not_on_the_event_loop(
    served: Served, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[int] = []
    sent: list[object] = []
    real_build = build_report
    real_to_thread = asyncio.to_thread

    def spy_build(*args: Any, **kwargs: Any) -> Any:
        built.append(threading.get_ident())
        assert kwargs.get("costs") is None and kwargs.get("interval") is None
        return real_build(*args, **kwargs)

    async def spy_to_thread(function: Any, /, *args: Any, **kwargs: Any) -> Any:
        sent.append(function)
        return await real_to_thread(function, *args, **kwargs)

    monkeypatch.setattr(metrics_module, "build_report", spy_build)
    monkeypatch.setattr(asyncio, "to_thread", spy_to_thread)  # the module calls asyncio.to_thread
    reader = FakeReader(rows=planted_rows())

    response = as_admin(served, reader)

    assert response.status_code == 200, response.text
    assert summarize in sent
    assert len(built) == 1 and len(reader.threads) == 1
    assert built[0] != reader.threads[0]  # the loop's thread read; another built


# ── Typed refusals ───────────────────────────────────────────────────────────────────────────


def timed_out() -> OperationalError:
    cause = OSError(MARKER)
    cause.sqlstate = "57014"  # type: ignore[attr-defined]
    return OperationalError("SELECT", {}, cause)


@pytest.mark.parametrize(
    ("error", "status_code", "code"),
    [
        (RowCapExceeded(f"trace_spans: more than {METRICS_ROW_CAP} rows"), 422, "window_too_large"),
        (timed_out(), 503, "metrics_timeout"),
        (TimeoutError(), 503, "metrics_timeout"),
        (OperationalError("SELECT", {}, OSError(MARKER)), 503, "metrics_store_unavailable"),
        (OSError(MARKER), 503, "metrics_store_unavailable"),
        (UnsafeDatabaseRole(MARKER), 503, "metrics_store_unavailable"),
        (RowShapeError(f"trace_spans.attrs: {MARKER}"), 503, "metrics_unavailable"),
    ],
    ids=["cap", "statement timeout", "backstop", "database", "network", "role", "row shape"],
)
def test_a_failed_read_is_a_typed_answer_never_a_cut_or_a_traceback(
    served: Served,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    status_code: int,
    code: str,
) -> None:
    reader = FakeReader(error=error)

    with caplog.at_level(logging.WARNING, logger="vectapilot_api.staff"):
        response = as_admin(served, reader)

    assert response.status_code == status_code
    assert response.headers["cache-control"] == NO_STORE
    body = response.json()
    assert set(body) == {"detail", "error"} and body["error"] == code
    for text in (response.text, caplog.text):
        assert MARKER not in text and "trace_spans" not in text and str(METRICS_ROW_CAP) not in text
    [record] = [r for r in caplog.records if r.getMessage() == STORE_FAILED]
    assert record.reason == type(error).__name__  # type: ignore[attr-defined]


def test_the_cap_refuses_through_the_real_reader(served: Served) -> None:
    """One row past the cap in the first table: the real reader refuses before parsing, and the
    route answers the 422, never a shorter report."""
    too_many = [{"business_id": BUSINESS}] * (METRICS_ROW_CAP + 1)
    database = served.script([staff_row(role="admin")], [], too_many)

    response = served.client.get(METRICS_PATH, headers=COOKIE)

    assert (response.status_code, response.json()["error"]) == (422, "window_too_large")
    assert len(database.connection.executed) == 3  # lookup, timeout, spans: nothing more read


def test_red_proof_one_row_below_the_cap_is_read_and_parsed(served: Served) -> None:
    """The positive control of the cap test: at the cap itself the reader goes on (and here
    stops on the planted rows' shape instead), so the 422 above is the cap's."""
    at_cap = [{"business_id": BUSINESS}] * METRICS_ROW_CAP
    served.script([staff_row(role="admin")], [], at_cap, [], [], [], [])

    response = served.client.get(METRICS_PATH, headers=COOKIE)

    assert (response.status_code, response.json()["error"]) == (503, "metrics_unavailable")


def test_a_hung_read_ends_at_the_backstop(served: Served, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metrics_module, "METRICS_READ_TIMEOUT_S", 0.05)
    reader = FakeReader(rows=planted_rows(), hang=True)
    started = time.monotonic()

    response = as_admin(served, reader)

    assert (response.status_code, response.json()["error"]) == (503, "metrics_timeout")
    assert time.monotonic() - started < HANG_S  # ended by the backstop, not by the read


def test_rows_of_another_business_are_refused_not_counted(served: Served) -> None:
    """`build_report` stops on a row of another business (PR 4's own check after the reader's
    clause and RLS); the route answers 503 and shows none of it."""
    mixed = planted_rows(BUSINESS)
    other = planted_rows(OTHER)
    reader = FakeReader(rows=ReportRows(spans=mixed.spans + other.spans[:1], turns=mixed.turns))

    response = as_admin(served, reader)

    assert (response.status_code, response.json()["error"]) == (503, "metrics_unavailable")
    assert OTHER not in response.text


def test_a_report_the_response_refuses_is_a_503_not_a_500(
    served: Served, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any, **kwargs: Any) -> StaffMetricsResponse:
        KOfN(k=2, n=1)  # raises ValidationError
        raise AssertionError("unreachable")

    monkeypatch.setattr(metrics_module, "summarize", broken)
    reader = FakeReader(rows=planted_rows())

    response = as_admin(served, reader)

    assert (response.status_code, response.json()["error"]) == (503, "metrics_unavailable")


def test_the_get_needs_no_origin_and_a_post_is_not_a_route(served: Served) -> None:
    reader = FakeReader(rows=planted_rows())
    assert as_admin(served, reader).status_code == 200  # no Origin header sent
    served.script([staff_row(role="admin")])
    response = served.client.post(METRICS_PATH, headers={**COOKIE, **SAME_ORIGIN})
    assert response.status_code == 405


# ── The mapping: PR 4's numbers, nothing recomputed ──────────────────────────────────────────


@pytest.fixture
def mapped() -> StaffMetricsResponse:
    return summarize(planted_rows(), BUSINESS, WIDE, MetricsWindow.DAY)


WIDE: Final = ReportWindow(since=NOW - timedelta(days=30), until=NOW + timedelta(days=30))
"""A window holding every planted turn (the fixtures start on 2026-12-01)."""


def counts(values: tuple[CodeCount, ...]) -> dict[str, tuple[int, int]]:
    return {value.code: (value.k, value.n) for value in values}


def test_the_counts_are_the_reports_with_their_n(mapped: StaffMetricsResponse) -> None:
    report = build_report(
        planted_rows(), business_id=BUSINESS, window=WIDE, context=ReportContext()
    )
    traffic = report.traffic
    assert (mapped.turns, mapped.sessions) == (traffic.turns, traffic.sessions) == (30, 7)
    assert counts(mapped.turns_by_kind) == {
        kind: (k, 30) for kind, k in traffic.turns_by_kind.items()
    }
    assert counts(mapped.turns_by_kind) == {
        "answer": (25, 30),
        "handoff": (4, 30),
        "reply": (1, 30),
    }
    assert counts(mapped.kind_source) == {"row": (29, 30), "agent_turn": (1, 30)}
    assert counts(mapped.handoffs_by_reason) == {
        "guard_error": (2, 30),
        "safety": (1, 30),
        "turn_timeout": (1, 30),
    }
    assert mapped.timeouts == KOfN(k=1, n=30)
    assert mapped.answer_turns == 25
    assert counts(mapped.answer_outcomes) == {
        "answered": (20, 25),
        "dont_know": (3, 25),
        "handoff": (2, 25),
    }
    assert counts(mapped.abstain_reasons) == {"below_threshold": (3, 25), "no_hits": (2, 25)}


def test_latency_per_kind_only_at_n_20_and_always_with_n(mapped: StaffMetricsResponse) -> None:
    cells = {cell.kind: cell for cell in mapped.latency}
    assert list(cells) == ["all", "answered", "answer", "reply", "handoff"]  # TURN_KINDS' order
    assert mapped.latency_min_n == 20
    for name in ("all", "answered", "answer"):
        assert cells[name].n >= 20
        assert cells[name].median_ms is not None and cells[name].p95_ms is not None
    assert cells["answered"].n == 20
    for name, n in (("handoff", 4), ("reply", 1)):
        assert (cells[name].n, cells[name].median_ms, cells[name].p95_ms) == (n, None, None)
    assert cells["handoff"].timeouts == 1
    assert not any(cell.p95_lower_bound for cell in mapped.latency)  # 1 of 30 is not > 5 %


def test_the_lower_bound_flags_follow_the_report(mapped: StaffMetricsResponse) -> None:
    assert mapped.stored_drops is True  # a stored drop overlaps the window
    assert mapped.drops == (DropCount(reason="queue_full", count=1, unit="requests"),)
    assert mapped.turns_without_row == KOfN(k=1, n=30)
    assert mapped.complete_traces == KOfN(k=30, n=30)
    assert mapped.lower_bound is True
    clean = planted_rows()
    without = ReportRows(spans=clean.spans, turns=clean.turns)  # the row-less turn kept, no drop
    unbounded = summarize(without, BUSINESS, WIDE, MetricsWindow.DAY)
    assert (unbounded.lower_bound, unbounded.turns_without_row.k) == (False, 1)


def _one_turn(**changes: Any) -> Any:
    return turn(1, session_n=1, ms=10.0, kind="reply", reason=None, **changes)


def _with_a_rootless_trace(business: str = "sunrise-clinic") -> ReportRows:
    """One clean turn and a trace with no root (a lost root span, or two businesses' rows on one
    trace id): malformed, left out of every count, so the counts are a lower bound."""
    clean = rows_of([_one_turn(business=business)])
    orphan = child(2, 1, "agent_turn", {"kind": "reply"}, business=business)
    return ReportRows(spans=(*clean.spans, orphan), turns=clean.turns)


@pytest.mark.parametrize(
    ("rows", "flags"),
    [
        (rows_of([_one_turn()]), (False, False, False, False)),
        (rows_of([_one_turn(with_row=False)]), (True, False, False, False)),
        (rows_of([_one_turn(lost_records=1)]), (False, True, False, False)),
        (_with_a_rootless_trace(), (False, True, True, False)),
        (rows_of([_one_turn()], Planted(drops=(drop(),))), (False, False, False, True)),
    ],
    ids=[
        "nothing lost",
        "a turn without its row",
        "an incomplete trace",
        "a malformed trace",
        "a stored drop",
    ],
)
def test_the_lower_bound_is_the_owner_reports_rule(
    rows: ReportRows, flags: tuple[bool, bool, bool, bool]
) -> None:
    """noah's review: an incomplete or malformed trace, or a stored drop, as the owner CLI's
    `BOUNDS_LABEL` (without cost); a turn without its row is counted from its trace, so it is
    shown beside the counts and never makes them a lower bound."""
    mapped = summarize(rows, "sunrise-clinic", WIDE, MetricsWindow.DAY)
    without_row, incomplete, malformed, dropped = flags
    assert mapped.turns_without_row.k == int(without_row)
    assert (mapped.complete_traces.k < mapped.complete_traces.n) is incomplete
    assert mapped.malformed_traces == int(malformed)
    assert mapped.stored_drops is dropped
    assert mapped.lower_bound is (incomplete or dropped)


def beside_rows(business: str = BUSINESS) -> ReportRows:
    """One turn served, one 429 (never a turn), a turn row naming no trace of the window, and
    drops of three reasons (one the report has no unit for). Synthetic."""
    built = [
        turn(1, session_n=1, ms=10.0, kind="reply", reason=None, business=business),
        turn(2, session_n=2, ms=5.0, kind="reply", reason=None, http_status=429, business=business),
    ]
    stray = turn(3, session_n=3, ms=1.0, kind="reply", reason=None, business=business).row
    assert stray is not None
    drops = (
        drop("queue_full", 3, business=business),
        drop("records_dropped", 5, business=business),
        drop("brand_new_reason", 2, business=business),
    )
    return rows_of(built, Planted(turns=(stray,), drops=drops))


def test_beside_the_turns_429s_rows_without_trace_and_drops_by_reason() -> None:
    """noah's review: what the CLI reports beside the turns, each with its n or unit."""
    mapped = summarize(beside_rows(), BUSINESS, WIDE, MetricsWindow.DAY)
    assert (mapped.turns, mapped.rate_limited_turns) == (1, 1)
    assert mapped.rows_without_trace == KOfN(k=1, n=2)
    assert mapped.turns_without_row == KOfN(k=0, n=1)
    assert mapped.drops == (
        DropCount(reason="brand_new_reason", count=2, unit="unknown"),
        DropCount(reason="queue_full", count=3, unit="requests"),
        DropCount(reason="records_dropped", count=5, unit="records"),
    )
    assert mapped.stored_drops is True and mapped.lower_bound is True


def test_a_p95_with_more_than_5_percent_timeouts_is_a_lower_bound() -> None:
    built = [
        turn(
            n,
            session_n=n,
            ms=float(n),
            kind="handoff",
            reason="turn_timeout" if n <= 2 else "safety",
        )
        for n in range(1, 22)
    ]
    mapped = summarize(rows_of(built), "sunrise-clinic", WIDE, MetricsWindow.DAY)
    cells = {cell.kind: cell for cell in mapped.latency}
    assert cells["handoff"].p95_lower_bound is True and cells["handoff"].timeouts == 2
    assert mapped.timeouts == KOfN(k=2, n=21)


def test_an_empty_window_is_zeros_not_an_error() -> None:
    mapped = summarize(ReportRows(), BUSINESS, WINDOW, MetricsWindow.WEEK)
    assert (mapped.turns, mapped.sessions, mapped.answer_turns, mapped.latency) == (0, 0, 0, ())
    assert mapped.timeouts == KOfN(k=0, n=0) and mapped.lower_bound is False
    assert mapped.window is MetricsWindow.WEEK


def test_the_response_refuses_flags_that_disagree_with_their_counts() -> None:
    body = summarize(beside_rows(), BUSINESS, WIDE, MetricsWindow.DAY).model_dump()
    StaffMetricsResponse.model_validate(body)  # the real one passes
    with pytest.raises(ValidationError, match="stored_drops"):
        StaffMetricsResponse.model_validate({**body, "drops": ()})
    with pytest.raises(ValidationError, match="stored_drops"):
        StaffMetricsResponse.model_validate({**body, "stored_drops": False})
    with pytest.raises(ValidationError, match="malformed"):
        StaffMetricsResponse.model_validate({**body, "malformed_traces": 1})
    with pytest.raises(ValidationError):
        DropCount(reason="queue_full", count=0, unit="requests")
    with pytest.raises(ValidationError):
        DropCount(reason="queue_full", count=1, unit="bytes")


def test_the_response_models_refuse_what_o15_forbids() -> None:
    with pytest.raises(ValidationError):
        KOfN(k=3, n=2)
    with pytest.raises(ValidationError):
        CodeCount(code="answer", k=3, n=2)
    with pytest.raises(ValidationError):
        CodeCount(code="Answer Turns", k=1, n=2)  # a code, never text
    with pytest.raises(ValidationError):  # a median below n = 20
        KindLatency(
            kind="reply",
            n=19,
            sessions=1,
            median_ms=1.0,
            p95_ms=None,
            p95_lower_bound=False,
            timeouts=0,
        )
    with pytest.raises(ValidationError):  # n = 20 without its numbers
        KindLatency(
            kind="reply",
            n=20,
            sessions=1,
            median_ms=None,
            p95_ms=None,
            p95_lower_bound=False,
            timeouts=0,
        )
    with pytest.raises(ValidationError):
        KindLatency(
            kind="reply",
            n=5,
            sessions=1,
            median_ms=None,
            p95_ms=None,
            p95_lower_bound=True,
            timeouts=0,
        )
    with pytest.raises(ValidationError):  # cost is not a field
        StaffMetricsResponse.model_validate(
            {
                **summarize(ReportRows(), BUSINESS, WINDOW, MetricsWindow.DAY).model_dump(),
                "cost": "0",
            }
        )


# ── At most METRICS_CONCURRENCY reads in flight (zara's review) ──────────────────────────────


def gate_of(served: Served) -> MetricsGate:
    gate = served.app.state.metrics_gate
    assert isinstance(gate, MetricsGate)
    return gate


def test_a_read_past_the_gate_is_a_typed_503_and_reads_nothing(served: Served) -> None:
    gate = gate_of(served)
    assert (gate.limit, gate.in_flight, METRICS_CONCURRENCY) == (2, 0, 2)  # [proposal]
    for _ in range(METRICS_CONCURRENCY):
        assert gate.try_enter()
    reader = FakeReader(rows=planted_rows())

    response = as_admin(served, reader)

    assert (response.status_code, response.json()["error"]) == (503, "metrics_busy")
    assert response.headers["cache-control"] == NO_STORE
    assert set(response.json()) == {"detail", "error"}
    assert reader.calls == []
    gate.leave()
    assert as_admin(served, reader).status_code == 200  # one place free: read
    assert gate.in_flight == METRICS_CONCURRENCY - 1  # and its read left the gate


def test_the_session_and_role_are_checked_before_the_gate(served: Served) -> None:
    gate = gate_of(served)
    for _ in range(METRICS_CONCURRENCY):
        gate.try_enter()
    use_reader(served, FakeReader(rows=planted_rows()))
    assert served.client.get(METRICS_PATH).status_code == 401
    served.script([staff_row(role="reviewer")])
    response = served.client.get(METRICS_PATH, headers=COOKIE)
    assert (response.status_code, response.json()["error"]) == (403, "role_refused")
    assert gate.in_flight == METRICS_CONCURRENCY


def test_concurrent_reads_past_the_gate_are_refused_never_queued(served: Served) -> None:
    """`METRICS_CONCURRENCY` reads held open at once, then one more: it is refused at once while
    they are still reading, and they finish. Without the gate it would wait in the read (and
    answer 200 after `HANG_S`), so the test fails in about a second, never hangs."""
    release = threading.Event()
    reader = use_reader(served, FakeReader(rows=planted_rows(), release=release))
    served.script(*([staff_row(role="admin")] for _ in range(METRICS_CONCURRENCY + 1)))
    answers: dict[int, Any] = {}

    def read(index: int) -> None:
        answers[index] = served.client.get(METRICS_PATH, headers=COOKIE)

    threads = [threading.Thread(target=read, args=(i,)) for i in range(METRICS_CONCURRENCY)]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + HANG_S
    while len(reader.calls) < METRICS_CONCURRENCY and time.monotonic() < deadline:
        time.sleep(0.005)
    try:
        assert len(reader.calls) == METRICS_CONCURRENCY
        extra = served.client.get(METRICS_PATH, headers=COOKIE)
    finally:
        release.set()
        for thread in threads:
            thread.join()

    assert (extra.status_code, extra.json()["error"]) == (503, "metrics_busy")
    assert len(reader.calls) == METRICS_CONCURRENCY
    assert [answers[i].status_code for i in range(METRICS_CONCURRENCY)] == [200, 200]
    assert gate_of(served).in_flight == 0


@pytest.mark.parametrize(
    "error",
    [RowCapExceeded("trace_spans"), OSError(MARKER), RuntimeError(MARKER)],
    ids=["a typed refusal", "a store error", "an exception that escapes (500)"],
)
def test_the_gate_is_left_whatever_the_read_does(served: Served, error: Exception) -> None:
    reader = FakeReader(error=error)
    if isinstance(error, RuntimeError):
        with pytest.raises(RuntimeError):
            as_admin(served, reader)
    else:
        assert as_admin(served, reader).status_code in (422, 503)
    assert gate_of(served).in_flight == 0


def test_the_gate_after_a_backstop_and_a_refused_build(
    served: Served, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(metrics_module, "METRICS_READ_TIMEOUT_S", 0.05)
    assert as_admin(served, FakeReader(hang=True)).status_code == 503
    assert gate_of(served).in_flight == 0
    mixed = planted_rows(BUSINESS)
    other = planted_rows(OTHER)
    leaking = FakeReader(rows=ReportRows(spans=mixed.spans + other.spans[:1], turns=mixed.turns))
    assert as_admin(served, leaking).status_code == 503
    assert gate_of(served).in_flight == 0


def test_the_gate_itself() -> None:
    with pytest.raises(ValueError, match="at least one"):
        MetricsGate(0)
    gate = MetricsGate(1)
    with pytest.raises(RuntimeError, match="not entered"):
        gate.leave()
    assert gate.try_enter() and not gate.try_enter()
    gate.leave()
    assert gate.in_flight == 0 and gate.try_enter()


def test_each_app_has_its_own_gate() -> None:
    with serve() as first, serve() as second:
        assert gate_of(first) is not gate_of(second)


# ── The route and the owner CLI agree on the same rows (noah's review) ───────────────────────


def _timed_out_handoffs(business: str = BUSINESS) -> ReportRows:
    """21 hand-offs, 2 of them `turn_timeout` (more than 5 %: the p95 is a lower bound)."""
    return rows_of(
        turn(
            n,
            session_n=n,
            ms=float(n),
            kind="handoff",
            reason="turn_timeout" if n <= 2 else "safety",
            business=business,
        )
        for n in range(1, 22)
    )


def _odd_kinds(business: str = BUSINESS) -> ReportRows:
    """An answer whose `rag_answer` has no reason (a `dont_know` without its abstain reason), an
    `agent_turn` that ended in an exception (kind `error`), a turn with neither row nor
    `agent_turn` (kind `unknown`), and an incomplete trace. Synthetic."""
    built = [
        turn(
            1,
            session_n=1,
            ms=20.0,
            kind="answer",
            reason=None,
            outcome="dont_know",
            abstain=None,
            business=business,
        ),
        turn(
            2,
            session_n=2,
            ms=30.0,
            kind="reply",
            reason=None,
            with_row=False,
            with_agent=False,
            business=business,
        ),
        turn(4, session_n=4, ms=50.0, kind="reply", reason=None, lost_records=2, business=business),
    ]
    rows = rows_of(built)
    error_root = root(3, ms=40.0, session_n=3, business=business)
    error_agent = child(3, 1, "agent_turn", {}, status="error", business=business)
    return ReportRows(spans=(*rows.spans, error_root, error_agent), turns=rows.turns)


def _turn_spans(business: str = BUSINESS) -> ReportRows:
    """PR 3's `turn` span (#104) as the report reads it, on synthetic rows shaped like
    tests/opsreport/test_edge_traffic.py's real trees:

    1. a guard's red-flag hand-off whose `widget_turns` row is missing and which has no
       `agent_turn`: kind and reason from the `turn` span (`kind_source` `turn`);
    2. the outer bound's expiry with no row: an `agent_turn` that says only `error`, a `turn` span
       `timeout` without `error_type` saying `handoff` / `turn_timeout` (kind from `turn`, timed
       out);
    3. a stray `TimeoutError`'s shape: a `turn` span `timeout` *with* `error_type` beside the
       turn's row (`reply`): never the bound, so not a timeout (today the app stores no trace
       for it; diego 1, review of PR 3 round 2);
    4. a bound-expired `turn` span whose attributes were lost: the kind falls to the
       `agent_turn`'s `error`, and only the span's status times the turn out."""
    red_flag = (
        root(1, ms=12.0, session_n=1, business=business),
        child(
            1,
            1,
            "turn",
            {"kind": "handoff", "reason": "safety", "priority": "urgent"},
            status="handoff",
            business=business,
        ),
    )
    bound = (
        root(2, ms=200.0, session_n=1, business=business),
        child(2, 1, "agent_turn", {}, status="error", business=business),
        child(
            2,
            2,
            "turn",
            {"kind": "handoff", "reason": "turn_timeout", "priority": "normal"},
            status="timeout",
            business=business,
        ),
    )
    reply = turn(
        3, session_n=2, ms=40.0, kind="reply", reason=None, with_agent=False, business=business
    )
    stray = child(3, 1, "turn", {"error_type": "TimeoutError"}, status="timeout", business=business)
    lost = (
        root(4, ms=210.0, session_n=3, business=business),
        child(4, 1, "agent_turn", {}, status="error", business=business),
        child(4, 2, "turn", {}, status="timeout", business=business),
    )
    return rows_of(
        [
            Built(trace_id(1), red_flag),
            Built(trace_id(2), bound),
            Built(reply.trace, (*reply.spans, stray), reply.row),
            Built(trace_id(4), lost),
        ]
    )


def metrics_row_sets(business: str = BUSINESS) -> dict[str, ReportRows]:
    """Row sets that reach every field of the response (synthetic; noah's review)."""
    return {
        "planted": planted_rows(business),
        "empty": ReportRows(),
        "timeouts over 5 %": _timed_out_handoffs(business),
        "beside the turns": beside_rows(business),
        "odd kinds": _odd_kinds(business),
        "a malformed trace": _with_a_rootless_trace(business),
        "turn spans (PR 3)": _turn_spans(business),
    }


LATENCY_FROM_CLI: Final = ("all", "answered", "kind")


def _cli_view(data: dict[str, Any]) -> dict[str, Any]:
    traffic = data["traffic"]
    cells = data["latency"]["cells"]

    def cell_n(dimension: str) -> dict[str, int]:
        return {c["value"]: c["turns"] for c in cells if c["dimension"] == dimension}

    def shown(cell: dict[str, Any], key: str) -> float | None:
        return cell["latency"][key] if cell["turns"] >= 20 else None

    complete = traffic["complete_traces"]
    return {
        "turns": traffic["turns"],
        "sessions": traffic["sessions"],
        "rate_limited_turns": traffic["rate_limited_turns"],
        "turns_by_kind": traffic["turns_by_kind"],
        "kind_source": traffic["kind_source"],
        "handoffs_by_reason": traffic["handoffs_by_reason"],
        "timeouts": traffic["timeouts"],
        "complete_traces": (complete["k"], complete["n"]),
        "malformed_traces": traffic["malformed_traces"],
        "turns_without_row": (traffic["turns_without_row"]["k"], traffic["turns_without_row"]["n"]),
        "rows_without_trace": (traffic["rows_without_trace"], traffic["turn_rows"]),
        "drops": traffic["drops"],
        "lower_bound": complete["k"] < complete["n"] or bool(traffic["drops"]),
        "answer_turns": cell_n("kind").get("answer", 0),
        "answer_outcomes": cell_n("answer_outcome"),
        "abstain_reasons": cell_n("abstain_reason"),
        "latency": [
            (
                c["value"] if c["dimension"] == "kind" else c["dimension"],
                c["turns"],
                c["sessions"],
                c["timeouts"],
                c["p95_at_least_bound"],
                shown(c, "median_ms"),
                shown(c, "p95_ms"),
            )
            for c in cells
            if c["dimension"] in LATENCY_FROM_CLI
        ],
    }


def _route_view(body: dict[str, Any]) -> dict[str, Any]:
    def by_code(values: list[dict[str, Any]]) -> dict[str, int]:
        return {v["code"]: v["k"] for v in values}

    return {
        "turns": body["turns"],
        "sessions": body["sessions"],
        "rate_limited_turns": body["rate_limited_turns"],
        "turns_by_kind": by_code(body["turns_by_kind"]),
        "kind_source": by_code(body["kind_source"]),
        "handoffs_by_reason": by_code(body["handoffs_by_reason"]),
        "timeouts": body["timeouts"]["k"],
        "complete_traces": (body["complete_traces"]["k"], body["complete_traces"]["n"]),
        "malformed_traces": body["malformed_traces"],
        "turns_without_row": (body["turns_without_row"]["k"], body["turns_without_row"]["n"]),
        "rows_without_trace": (body["rows_without_trace"]["k"], body["rows_without_trace"]["n"]),
        "drops": {d["reason"]: d["count"] for d in body["drops"]},
        "lower_bound": body["lower_bound"],
        "answer_turns": body["answer_turns"],
        "answer_outcomes": by_code(body["answer_outcomes"]),
        "abstain_reasons": by_code(body["abstain_reasons"]),
        "latency": [
            (
                c["kind"],
                c["n"],
                c["sessions"],
                c["timeouts"],
                c["p95_lower_bound"],
                c["median_ms"],
                c["p95_ms"],
            )
            for c in body["latency"]
        ],
    }


@pytest.mark.parametrize("name", list(metrics_row_sets()))
def test_the_route_agrees_with_the_owner_cli_on_the_same_rows(
    served: Served, tmp_path: Path, name: str
) -> None:
    """The owner CLI's `summary.json` (`opsreport.cli.main`, its reader replaced) and the route's
    JSON over the same rows, field by field; the one intended difference is the median below
    n = 20 (the plan's PR 6 line: the page shows median and p95 only at n >= 20)."""
    rows = metrics_row_sets()[name]
    run = Run(tmp_path, rows)
    argv = ["report", "--business", BUSINESS, "--since", (NOW - timedelta(hours=24)).isoformat()]
    assert run([*argv, "--until", NOW.isoformat()], clock=lambda: NOW) == 0, run.err.getvalue()
    [written] = (tmp_path / "evals" / "reports" / "tmp" / "opsreport" / BUSINESS).iterdir()
    cli = json.loads((written / "summary.json").read_text("utf-8"))

    response = as_admin(served, FakeReader(rows=rows))

    assert response.status_code == 200, response.text
    assert _route_view(response.json()) == _cli_view(cli)


def test_the_route_reads_pr_3s_turn_span_as_the_cli_does(served: Served) -> None:
    """PR 3 (#104): a turn without its row takes its kind from the `turn` span (`kind_source`
    `turn`), and a `turn` span the bound ended (`timeout`, no `error_type`) is a timeout even
    when no source says `turn_timeout`; a `timeout` with `error_type` (a stray `TimeoutError`)
    is not. The agreement with the CLI is the parametrised test above; these are the values."""
    body = as_admin(served, FakeReader(rows=_turn_spans())).json()

    assert counts_of(body["kind_source"]) == {"agent_turn": 1, "row": 1, "turn": 2}
    assert counts_of(body["turns_by_kind"]) == {"error": 1, "handoff": 2, "reply": 1}
    assert counts_of(body["handoffs_by_reason"]) == {"safety": 1, "turn_timeout": 1}
    assert body["timeouts"] == {"k": 2, "n": 4}
    assert body["turns_without_row"] == {"k": 3, "n": 4}
    cells = {c["kind"]: c["timeouts"] for c in body["latency"]}
    assert cells == {"all": 2, "error": 1, "handoff": 1, "reply": 0}


def test_red_proof_a_stray_timeout_error_would_count_if_its_error_type_were_ignored() -> None:
    """The stray `TimeoutError`'s span without its `error_type` would read as the bound's: the
    timeouts move from 2 to 3, so the row set tells the two apart."""
    rows = _turn_spans()
    stripped = tuple(
        replace(span, attrs={}) if span.attrs.get("error_type") == "TimeoutError" else span
        for span in rows.spans
    )
    mapped = summarize(replace(rows, spans=stripped), BUSINESS, WIDE, MetricsWindow.DAY)
    assert mapped.timeouts == KOfN(k=3, n=4)


def test_the_turn_span_row_set_is_shaped_as_its_docstring_says() -> None:
    """Each of `_turn_spans`' four turns is what its docstring says, read by the report itself
    (mutation M13: trace 2 also says `turn_timeout`, so the route's timeouts alone cannot show
    that its `turn` span is the bound's expiry). Per turn: source, reason, bound, timed out."""
    turns = collect_traffic(_turn_spans(), BUSINESS).turns
    assert sorted((t.kind_from, t.reason, t.bound_expired, t.timed_out) for t in turns) == [
        ("agent_turn", None, True, True),
        ("row", None, False, False),
        ("turn", "safety", False, False),
        ("turn", "turn_timeout", True, True),
    ]


def counts_of(values: list[dict[str, Any]]) -> dict[str, int]:
    return {v["code"]: v["k"] for v in values}


def test_red_proof_the_cli_shows_a_median_below_20_the_route_does_not(
    served: Served, tmp_path: Path
) -> None:
    """The one intended difference, pinned: the CLI prints the reply cell's median at n = 1."""
    run = Run(tmp_path, planted_rows())
    assert run(["report", "--business", BUSINESS, "--since", "2026-12-01T00:00Z"]) == 0
    [written] = (tmp_path / "evals" / "reports" / "tmp" / "opsreport" / BUSINESS).iterdir()
    cells = json.loads((written / "summary.json").read_text("utf-8"))["latency"]["cells"]
    [reply] = [c for c in cells if (c["dimension"], c["value"]) == ("kind", "reply")]
    assert (reply["turns"], reply["latency"]["median_ms"]) == (1, 80.0)

    body = as_admin(served, FakeReader(rows=planted_rows())).json()
    [cell] = [c for c in body["latency"] if c["kind"] == "reply"]
    assert (cell["n"], cell["median_ms"]) == (1, None)
