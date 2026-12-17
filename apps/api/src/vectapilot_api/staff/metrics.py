"""The admin metrics route (M9 PR 6; ADR 0020 decision 6, D9 (a), D20 (a), O15, S18, zara Z15).

**`GET /v1/staff/metrics?window=24h|7d|retention`** (admin only, P2): one business's turn counts,
hand-offs, abstentions and server-side latency per kind for a fixed window ending now, read from
the stored traces. The business comes from the staff session alone (S1); the URL holds only the
window (S18), a closed choice, never a free `since` (sofia 2). `retention` is the business's span
retention (`trace.rows.RetentionFor`: since M10 PR 11 the app's one function, from the business's
retention file, D4 (a)'s 14 days without one): the report counts traces by their root span, so a
longer window would count only what is left.

**One implementation** (sofia 2, diego 3 and 4, zara 4): the rows come from PR 4's reader
(`opsreport.reader.read_report_rows`: the app role, under RLS, one read-only snapshot, every
statement with its own business clause) with `include_cost=False`, so no `llm_calls` or
`embedding_calls` row is ever selected, and this route's own row cap and `statement_timeout`
(set for its transaction only, D19 (b) untouched). The numbers come from PR 4's `build_report`,
called without `costs` (D20 (a): no cost for a business's admin, so its header names no model and
no catalog version, question 11) and without `interval` (D8: the bootstrap stays in the owner
CLI). This module only maps the report to `StaffMetricsResponse` and computes nothing new.

**Off the event loop** (sofia 2, diego 4): `build_report` and the mapping are synchronous CPU
work and run in `asyncio.to_thread`. The reader parses its rows on the loop as it reads them (its
code, shared with the CLI); that work is bounded by this route's small cap (`METRICS_ROW_CAP`).

**What the response holds** (O15, D20 (a)): counts with their n ("k of n"), latency median and
p95 per kind only at n >= 20 (both null below, the n always given), timeouts, a synthetic flag,
and a lower-bound flag exactly where the owner CLI's report calls its counts one (`BOUNDS_LABEL`
without cost: an incomplete or malformed trace, or a stored drop; a p95 with more than 5 %
timeouts is its own cell's flag). Beside the turns, never in that flag (noah's review): the
rate-limited turns (429s are never turns), the turns without their `widget_turns` row (M8's gap:
their kind is read from the trace where it was recorded) and the turn rows naming none of the
window's traces, each with its n, and the stored drops by reason with their unit. No cost, no
price, no model name, no catalog version, no id but the session's own business, no text.

**At most `METRICS_CONCURRENCY` reads in flight per app** (zara's review): each read holds a
pooled connection for up to `METRICS_READ_TIMEOUT_S`, so one admin tab in a loop could otherwise
starve the customer routes of the pool. One more is refused at once (503 `metrics_busy`), never
queued; the gate is taken after the session check (an unauthenticated request never holds it)
and released whatever the read does (`MetricsGate`).

**Typed refusals, never a cut or a traceback:**
- a table past `METRICS_ROW_CAP` in the window → 422 `window_too_large` (nothing is reported; a
  truncated read would bias every number);
- a statement past `METRICS_STATEMENT_TIMEOUT_MS` (SQLSTATE 57014) or the read past
  `METRICS_READ_TIMEOUT_S` → 503 `metrics_timeout`;
- the database unreachable, or a role that could skip RLS → 503 `metrics_store_unavailable`;
- rows the report refuses (a row of an unexpected shape, a row of another business), or a report
  the response model refuses → 503 `metrics_unavailable`;
- `METRICS_CONCURRENCY` reads already in flight → 503 `metrics_busy` (nothing read, not logged).
Each logs `staff_store_failed` with the error's class name only (and the SQLSTATE), never a value.
"""

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Final, Literal, Protocol, Self, cast

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.exc import SQLAlchemyError

from vectapilot_api.auth.dependencies import NO_STORE, require_staff
from vectapilot_api.auth.http import SessionRoute
from vectapilot_api.auth.store import StaffRole, StaffSession
from vectapilot_api.db import Database, UnsafeDatabaseRole
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.kb.types import KbError
from vectapilot_api.opsreport.interval import P95_MIN_TURNS
from vectapilot_api.opsreport.latency import LatencyCell
from vectapilot_api.opsreport.reader import RowCapExceeded, read_report_rows
from vectapilot_api.opsreport.report import OpsReport, ReportContext, build_report
from vectapilot_api.opsreport.rows import DROP_UNITS, ReportRows, ReportWindow, RowShapeError
from vectapilot_api.opsreport.traffic import ReportInputError
from vectapilot_api.staff.queue import STORE_FAILED
from vectapilot_api.trace.rows import RetentionFor

logger = logging.getLogger("vectapilot_api.staff")

router = APIRouter(prefix="/v1/staff", tags=["staff"], route_class=SessionRoute)

METRICS_PATH: Final = "/v1/staff/metrics"

METRICS_ROW_CAP: Final = 10_000
"""Rows per table this route reads [proposal; configuration, not a measurement]: a fifth of the
CLI's `DEFAULT_ROW_CAP`, since the reader parses on the event loop (module docstring). Past it the
route refuses (`window_too_large`)."""
METRICS_STATEMENT_TIMEOUT_MS: Final = 5_000
"""Each statement's server-side limit, for this route's transaction only [proposal; configuration,
not a measurement]: a sixth of the CLI's."""
METRICS_READ_TIMEOUT_S: Final = 10.0
"""The whole read's backstop (`asyncio.timeout`) [proposal; configuration, not a measurement]:
five statements, each normally far below its own limit."""

METRICS_CONCURRENCY: Final = 2
"""Metrics reads in flight per app [proposal; configuration, not a measurement; zara's review]: of
the API pool's 15 connections (SQLAlchemy's default 5 + 10 overflow), at most this many wait on
the metrics page."""

WINDOW_TOO_LARGE: Final = (
    "this window holds more rows than the metrics page reads; choose a shorter window, or ask"
    " the owner for the ops report, which reads larger ones"
)
METRICS_TIMEOUT: Final = "the metrics took too long to read; try again or choose a shorter window"
METRICS_STORE_UNAVAILABLE: Final = "metrics cannot be read now; try again later"
METRICS_UNAVAILABLE: Final = "metrics cannot be built from the stored rows now"
METRICS_BUSY: Final = "other metrics reads are running; try again in a few seconds"
TIMEOUT_SQLSTATES: Final = frozenset({"57014"})
"""query_canceled: what `statement_timeout` raises."""

_TYPED: Final = "a typed error: `{detail, error}`, `Cache-Control: no-store`"
METRICS_RESPONSES: Final[dict[int | str, dict[str, object]]] = {
    code: {"description": _TYPED} for code in (400, 401, 403, 422, 503)
}


class MetricsWindow(StrEnum):
    """The windows the page offers (P10): a fixed choice, ending now."""

    DAY = "24h"
    WEEK = "7d"
    RETENTION = "retention"


DEFAULT_WINDOW: Final = MetricsWindow.DAY
"""The window without a query [proposal]."""
FIXED_WINDOWS: Final[Mapping[MetricsWindow, timedelta]] = {
    MetricsWindow.DAY: timedelta(hours=24),
    MetricsWindow.WEEK: timedelta(days=7),
}


def window_length(window: MetricsWindow, business_id: str, retention: RetentionFor) -> timedelta:
    """How far back `window` reaches for `business_id`: `retention` is its span retention."""
    if window is MetricsWindow.RETENTION:
        return timedelta(days=retention(business_id).spans)
    return FIXED_WINDOWS[window]


# ── The response ─────────────────────────────────────────────────────────────────────────────


class _Closed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class KOfN(_Closed):
    """k of n, both counts (O15: never a bare rate)."""

    k: int = Field(ge=0)
    n: int = Field(ge=0)

    @model_validator(mode="after")
    def _k_within_n(self) -> Self:
        if self.k > self.n:
            raise ValueError("k must not exceed n")
        return self


class CodeCount(_Closed):
    """One closed code (a turn kind, a reason, an outcome, a source) with k of n."""

    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    k: int = Field(ge=0)
    n: int = Field(ge=0)

    @model_validator(mode="after")
    def _k_within_n(self) -> Self:
        if self.k > self.n:
            raise ValueError("k must not exceed n")
        return self


class DropCount(_Closed):
    """Stored trace drops overlapping the window for one reason (`trace_drops`), in its unit."""

    reason: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    count: int = Field(ge=1)
    unit: Literal["requests", "records", "unknown"] = Field(
        description="what `count` counts (`rows.DROP_UNITS`; `unknown` for a reason it lacks)"
    )


class KindLatency(_Closed):
    """Server-side latency of one cell (`all`, `answered`, or one turn kind), in milliseconds.
    `median_ms` and `p95_ms` only at `n >= latency_min_n`, else both null; `n` always."""

    kind: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    n: int = Field(ge=1, description="turns in the cell")
    sessions: int = Field(ge=1)
    median_ms: float | None
    p95_ms: float | None
    p95_lower_bound: bool = Field(
        description="more than 5 % of the cell timed out: its p95 is at least this value (O9)"
    )
    timeouts: int = Field(ge=0)

    @model_validator(mode="after")
    def _shown_at_min_n(self) -> Self:
        shown = self.n >= P95_MIN_TURNS
        if (self.median_ms is not None) != shown or (self.p95_ms is not None) != shown:
            raise ValueError("median_ms and p95_ms exactly at n >= 20")
        if self.p95_lower_bound and self.p95_ms is None:
            raise ValueError("a lower-bound p95 needs a p95")
        if self.timeouts > self.n or self.sessions > self.n:
            raise ValueError("timeouts and sessions are at most n")
        return self


class StaffMetricsResponse(_Closed):
    """200 of `GET /v1/staff/metrics` (module docstring). Every count is synthetic while the pilot
    businesses are fictional (O15); `synthetic` says so."""

    business_id: BusinessId = Field(description="the staff session's own business")
    window: MetricsWindow
    since: AwareDatetime
    until: AwareDatetime = Field(description="the window's end, excluded (now)")
    synthetic: Literal[True]
    server_side: Literal[True] = Field(description="latency from the server's root span (D6 (a))")
    sessions: int = Field(ge=0)
    turns: int = Field(ge=0, description="widget turns served (429s are never turns)")
    rate_limited_turns: int = Field(
        ge=0, description="widget messages refused 429, never served: beside `turns`, not in it"
    )
    lower_bound: bool = Field(
        description="every count is a lower bound: an incomplete or malformed trace, or a stored"
        " drop overlapping the window (the owner report's rule, without cost)"
    )
    complete_traces: KOfN = Field(
        description="traced API requests on every route (not only turns) in the window, k complete"
    )
    malformed_traces: int = Field(
        ge=0, description="traces without exactly one root: left out of every count"
    )
    turns_without_row: KOfN = Field(
        description="turns served without their widget_turns row (their kind read from the"
        " trace where it was recorded: `kind_source`), k of `turns`: beside the counts, not a"
        " lower-bound cause"
    )
    rows_without_trace: KOfN = Field(
        description="widget_turns rows naming none of the window's traces (in flight at its"
        " start, expired or dropped), k of the rows read (created in the window or of its traces)"
    )
    stored_drops: bool = Field(description="the trace writer lost rows overlapping the window")
    drops: tuple[DropCount, ...] = Field(description="those stored drops by reason, with units")
    turns_by_kind: tuple[CodeCount, ...] = Field(description="each kind, k of `turns`")
    kind_source: tuple[CodeCount, ...] = Field(
        description="where each turn's kind came from (row, turn, agent_turn or none, in that"
        " order: `opsreport.traffic.KindSource`), k of `turns`"
    )
    handoffs_by_reason: tuple[CodeCount, ...] = Field(
        description="hand-off turns by reason, k of `turns`"
    )
    answer_turns: int = Field(ge=0)
    answer_outcomes: tuple[CodeCount, ...] = Field(
        description="answer turns by outcome (answered, dont_know, handoff), k of `answer_turns`"
    )
    abstain_reasons: tuple[CodeCount, ...] = Field(
        description="answer turns by abstain reason, k of `answer_turns`"
    )
    timeouts: KOfN = Field(
        description="turns that hit their bound (a turn_timeout reason, or the bound ended the"
        " turn span: status timeout without error_type), of `turns`"
    )
    latency_min_n: int = Field(ge=2, description="median and p95 only at n >= this")
    latency: tuple[KindLatency, ...]

    @model_validator(mode="after")
    def _flags_agree(self) -> Self:
        if self.stored_drops != bool(self.drops):
            raise ValueError("stored_drops exactly when a drop is listed")
        if self.malformed_traces > self.complete_traces.n - self.complete_traces.k:
            raise ValueError("a malformed trace is never complete")
        return self

    @classmethod
    def of(cls, report: OpsReport, window: MetricsWindow) -> Self:
        """The response from PR 4's report (module docstring): a mapping, nothing recomputed."""
        traffic = report.traffic
        cells = report.latency.cells
        turns = traffic.turns
        answer_turns = _cell_turns(cells, "kind", "answer")
        incomplete = traffic.complete_traces.k < traffic.complete_traces.n  # malformed too
        return cls(
            business_id=report.header.business_id,
            window=window,
            since=report.header.since,
            until=report.header.until,
            synthetic=True,
            server_side=True,
            sessions=traffic.sessions,
            turns=turns,
            rate_limited_turns=traffic.rate_limited_turns,
            lower_bound=incomplete or bool(traffic.drops),
            complete_traces=KOfN(k=traffic.complete_traces.k, n=traffic.complete_traces.n),
            malformed_traces=traffic.malformed_traces,
            turns_without_row=KOfN(k=traffic.turns_without_row.k, n=traffic.turns_without_row.n),
            rows_without_trace=KOfN(k=traffic.rows_without_trace, n=traffic.turn_rows),
            stored_drops=bool(traffic.drops),
            drops=tuple(
                DropCount(reason=reason, count=count, unit=_unit(reason))
                for reason, count in traffic.drops.items()
            ),
            turns_by_kind=_counts(traffic.turns_by_kind, turns),
            kind_source=_counts(traffic.kind_source, turns),
            handoffs_by_reason=_counts(traffic.handoffs_by_reason, turns),
            answer_turns=answer_turns,
            answer_outcomes=_cell_counts(cells, "answer_outcome", answer_turns),
            abstain_reasons=_cell_counts(cells, "abstain_reason", answer_turns),
            timeouts=KOfN(k=traffic.timeouts, n=turns),
            latency_min_n=P95_MIN_TURNS,
            latency=tuple(_latency(cell) for cell in cells if cell.dimension in LATENCY_DIMENSIONS),
        )


LATENCY_DIMENSIONS: Final = frozenset({"all", "answered", "kind"})
"""The report's cells the page shows: per kind, plus all turns and answered turns (D7). Never
`model_called`, `decided_by`, channel or language (the plan's list)."""


DropUnit = Literal["requests", "records", "unknown"]


def _unit(reason: str) -> DropUnit:
    return cast(DropUnit, DROP_UNITS.get(reason, "unknown"))


def _counts(values: Mapping[str, int], n: int) -> tuple[CodeCount, ...]:
    return tuple(CodeCount(code=code, k=k, n=n) for code, k in values.items())


def _cell_turns(cells: Iterable[LatencyCell], dimension: str, value: str) -> int:
    return next((c.turns for c in cells if (c.dimension, c.value) == (dimension, value)), 0)


def _cell_counts(cells: Iterable[LatencyCell], dimension: str, n: int) -> tuple[CodeCount, ...]:
    return tuple(
        CodeCount(code=cell.value, k=cell.turns, n=n)
        for cell in cells
        if cell.dimension == dimension
    )


def _latency(cell: LatencyCell) -> KindLatency:
    shown = cell.turns >= P95_MIN_TURNS and cell.latency.p95_ms is not None
    return KindLatency(
        kind=cell.dimension if cell.dimension != "kind" else cell.value,
        n=cell.turns,
        sessions=cell.sessions,
        median_ms=cell.latency.median_ms if shown else None,
        p95_ms=cell.latency.p95_ms if shown else None,
        p95_lower_bound=shown and cell.p95_at_least_bound,
        timeouts=cell.timeouts,
    )


def summarize(
    rows: ReportRows, business_id: str, report_window: ReportWindow, window: MetricsWindow
) -> StaffMetricsResponse:
    """PR 4's `build_report` without cost and without interval, then the mapping (run in a
    thread by the route)."""
    report = build_report(
        rows, business_id=business_id, window=report_window, context=ReportContext()
    )
    return StaffMetricsResponse.of(report, window)


# ── The read and its seams ───────────────────────────────────────────────────────────────────


class MetricsReader(Protocol):
    """What the route reads: one business's report rows for one window, without cost rows."""

    async def __call__(self, business_id: str, window: ReportWindow) -> ReportRows: ...


class PostgresMetricsReader:
    """PR 4's reader with this route's cap and statement timeout, `include_cost=False`."""

    def __init__(self, database: Database) -> None:
        self._database = database

    async def __call__(self, business_id: str, window: ReportWindow) -> ReportRows:
        return await read_report_rows(
            self._database,
            business_id,
            window,
            include_cost=False,  # D20 (a): never a cost row on this path
            row_cap=METRICS_ROW_CAP,
            statement_timeout_ms=METRICS_STATEMENT_TIMEOUT_MS,
        )


def get_metrics_reader(request: Request) -> MetricsReader:
    """The reader over the app's database (a dependency, so a test can replace it)."""
    return PostgresMetricsReader(request.app.state.database)


def get_retention(request: Request) -> RetentionFor:
    """Each business's retention: the app's one `RetentionFor` (`app.state.retention`, M10 PR 11),
    the very function the trace writer stamps rows with, from each business's retention file
    (`retention.config`; D4 (a)'s defaults without one)."""
    retention: RetentionFor = request.app.state.retention
    return retention


Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def get_clock(request: Request) -> Clock:
    """Now, as the window's end (a dependency, so a test can fix it)."""
    return utc_now


class MetricsGate:
    """At most `limit` metrics reads in flight (module docstring). Used on the event loop only,
    with no `await` between the check and the count, so it needs no lock; never waits."""

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("a gate lets at least one read in")
        self.limit = limit
        self.in_flight = 0

    def try_enter(self) -> bool:
        if self.in_flight >= self.limit:
            return False
        self.in_flight += 1
        return True

    def leave(self) -> None:
        if self.in_flight <= 0:
            raise RuntimeError("left a gate that was not entered")
        self.in_flight -= 1


def get_metrics_gate(request: Request) -> MetricsGate:
    """The app's gate (`create_app` sets one per app: one pool, one gate)."""
    return cast(MetricsGate, request.app.state.metrics_gate)


# ── Errors ───────────────────────────────────────────────────────────────────────────────────


def _error(status_code: int, code: str, message: str) -> KbError:
    return KbError(status_code, code, message, headers=NO_STORE)


def _sqlstate(error: BaseException) -> str | None:
    state = getattr(getattr(error, "orig", None), "sqlstate", None)
    return state if isinstance(state, str) else None


def refused(error: Exception) -> KbError:
    """The typed answer for a read or a build that failed (module docstring); logged with the
    error's class name and SQLSTATE only. The caller raises it outside its `except`."""
    state = _sqlstate(error)
    extra = {"reason": type(error).__name__}
    if state is not None:
        extra["sqlstate"] = state
    logger.warning(STORE_FAILED, extra=extra)
    if isinstance(error, RowCapExceeded):
        return _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "window_too_large", WINDOW_TOO_LARGE)
    if isinstance(error, TimeoutError) or state in TIMEOUT_SQLSTATES:
        return _error(status.HTTP_503_SERVICE_UNAVAILABLE, "metrics_timeout", METRICS_TIMEOUT)
    if isinstance(error, RowShapeError | ReportInputError | ValidationError):
        return _error(
            status.HTTP_503_SERVICE_UNAVAILABLE, "metrics_unavailable", METRICS_UNAVAILABLE
        )
    return _error(
        status.HTTP_503_SERVICE_UNAVAILABLE, "metrics_store_unavailable", METRICS_STORE_UNAVAILABLE
    )


READ_FAILURES: Final = (OSError, SQLAlchemyError, UnsafeDatabaseRole, RowCapExceeded, RowShapeError)
"""What the read can raise that the route answers (`TimeoutError` is an `OSError`)."""
BUILD_FAILURES: Final = (ReportInputError, ValidationError)
"""What the build and the mapping can raise that the route answers: rows the report refuses, or
a report the response model refuses (a code outside its shape). Never a 500 with a traceback."""


Admin = Annotated[StaffSession, Depends(require_staff(StaffRole.ADMIN))]


@router.get("/metrics", response_model=StaffMetricsResponse, responses=METRICS_RESPONSES)
async def metrics(
    session: Admin,
    reader: Annotated[MetricsReader, Depends(get_metrics_reader)],
    retention: Annotated[RetentionFor, Depends(get_retention)],
    clock: Annotated[Clock, Depends(get_clock)],
    gate: Annotated[MetricsGate, Depends(get_metrics_gate)],
    window: Annotated[MetricsWindow, Query()] = DEFAULT_WINDOW,
) -> StaffMetricsResponse:
    """The session's business's metrics for `window` (module docstring)."""
    business_id = session.business_id
    until = clock()
    report_window = ReportWindow(
        since=until - window_length(window, business_id, retention), until=until
    )
    if not gate.try_enter():
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "metrics_busy", METRICS_BUSY)
    try:
        async with asyncio.timeout(METRICS_READ_TIMEOUT_S):
            rows = await reader(business_id, report_window)
        response = await asyncio.to_thread(summarize, rows, business_id, report_window, window)
    except (*READ_FAILURES, *BUILD_FAILURES) as error:
        failure = refused(error)
    else:
        return response
    finally:
        gate.leave()
    raise failure  # outside the `except`: nothing (and no message) is chained to it


METRICS_ROLES: Final[dict[tuple[str, str], StaffRole | None]] = {
    ("GET", METRICS_PATH): StaffRole.ADMIN,
}
"""This module's part of `staff.router.ROUTE_ROLES` (P2, D9 (a): the metrics are an admin's)."""
