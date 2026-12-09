"""Latency per cell (M9 PR 4; D6, D7, D8, O9). Pure: turns in, cells out.

- **The unit** is one turn, server-side (`traffic.Turn.latency_ms`, the root span). 429s are not
  turns: they are counted beside (O9).
- **Cells** (O9; ananya A6, kenji 4): all turns; answered turns (D7: `outcome = answered`); by
  kind; for answer turns by outcome, abstain reason and `model_called`; by the router's
  `decided_by`; by channel and by UI language at session start. Business and business type are
  the report's own (one business per report). Each cell gives n turns, n sessions and H3's
  `latency_summary` (p95 only at n >= 20).
- **D7 (c): the worse decides.** The judged p95 is the larger of the all-turns and answered-turns
  p95s, given only when both exist: fast hand-offs and fast abstentions must not pull it down.
- **Timeouts** stay at their measured time (`turn_timeout`, from the row or `agent_turn`); when
  more than 5 % of a cell timed out, its p95 is at least the bound, and the cell says so.
- **The interval** (D8 (a)) only when the caller passes one (the CLI passes H2's
  `session_latency_interval`; PR 6's route passes none: sofia 2). The cell's turns go to it grouped
  by session, sessions in id order, only for a cell of at least 20 turns. H2 is written
  (2026-12-08); an interval function that raises `NotImplementedError` (the stub's seam, kept for
  stand-ins in tests) still makes every cell say "pending H2".
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from vectapilot_api.measure.latency import LatencySummary, latency_summary
from vectapilot_api.opsreport.interval import P95_MIN_TURNS, LatencyInterval
from vectapilot_api.opsreport.traffic import (
    NONE,
    TURN_KINDS,
    UNKNOWN,
    ConfirmRequest,
    Traffic,
    Turn,
)

IntervalFn = Callable[[Sequence[Sequence[float]]], LatencyInterval | None]
"""H2's shape with its defaults bound: one cell's turns, grouped by session."""
IntervalStatus = Literal["computed", "degenerate", "below_min_n", "pending_h2", "not_requested"]
TIMEOUT_SHARE_DENOMINATOR: Final = 20
"""More than 1 in 20 (5 %) timed out: the p95 is at least the bound (O9)."""


class _Closed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CellInterval(_Closed):
    """A cell's interval, or why there is none."""

    status: IntervalStatus
    low_ms: float | None = None
    high_ms: float | None = None


class LatencyCell(_Closed):
    dimension: str
    value: str
    turns: int
    sessions: int
    latency: LatencySummary
    timeouts: int
    p95_at_least_bound: bool
    """More than 5 % of the cell timed out: its p95 is at least the bound (O9)."""
    interval: CellInterval


class JudgedP95(_Closed):
    """D7 (c): the worse of the all-turns and answered-turns p95s, only when both exist."""

    all_turns_p95_ms: float | None
    answered_turns_p95_ms: float | None
    judged_p95_ms: float | None
    at_least: bool
    """Either cell had more than 5 % timeouts: the judged p95 is at least its value (O9)."""


class LatencySection(_Closed):
    rate_limited: int
    """Widget message 429s, counted beside the cells (O9)."""
    turns_without_session: int
    cells: tuple[LatencyCell, ...]
    judged: JudgedP95
    fail_closed_by_reason: dict[str, int]
    """The router's fail-closed hand-offs by reason, beside the cells: they censor exactly the slow
    turns (kenji 4)."""
    confirm_cells: tuple[LatencyCell, ...]
    """Widget confirm requests: their own cells, outside the turn p95 (leo 8)."""


def latency_section(traffic: Traffic, interval: IntervalFn | None) -> LatencySection:
    served = traffic.turns
    confirms = traffic.confirms
    state = _IntervalState(interval)
    cells = [_cell(key, members, state) for key, members in _turn_cells(served)]
    by_dimension = {(cell.dimension, cell.value): cell for cell in cells}
    all_turns = by_dimension.get(("all", "all"))
    answered_turns = by_dimension.get(("answered", "answered"))
    all_p95, answered_p95 = _p95(all_turns), _p95(answered_turns)
    judged = None if all_p95 is None or answered_p95 is None else max(all_p95, answered_p95)
    at_least = judged is not None and any(
        cell is not None and cell.p95_at_least_bound for cell in (all_turns, answered_turns)
    )
    fail_closed: dict[str, int] = defaultdict(int)
    for turn in served:
        if turn.decided_by == "fail_closed":
            fail_closed[turn.reason or NONE] += 1
    confirm_cells = [_cell(key, members, state) for key, members in _confirm_cells(confirms)]
    return LatencySection(
        rate_limited=traffic.rate_limited_turns,
        turns_without_session=sum(turn.session_id is None for turn in served),
        cells=tuple(cells),
        judged=JudgedP95(
            all_turns_p95_ms=all_p95,
            answered_turns_p95_ms=answered_p95,
            judged_p95_ms=judged,
            at_least=at_least,
        ),
        fail_closed_by_reason=dict(sorted(fail_closed.items())),
        confirm_cells=tuple(confirm_cells),
    )


_Member = tuple[str, float, bool]
"""(session key, latency in ms, timed out)."""
_Key = tuple[str, str]


def _turn_member(turn: Turn) -> _Member:
    return (_session_key(turn.session_id, turn.trace_id), turn.latency_ms, turn.timed_out)


def _confirm_member(confirm: ConfirmRequest) -> _Member:
    return (_session_key(confirm.session_id, confirm.trace_id), confirm.latency_ms, False)


def _turn_cells(turns: Sequence[Turn]) -> list[tuple[_Key, list[_Member]]]:
    groups: dict[_Key, list[_Member]] = defaultdict(list)
    for turn in turns:
        member = _turn_member(turn)
        for key in _keys(turn):
            groups[key].append(member)
    return sorted(groups.items(), key=lambda item: _order(item[0]))


def grouped_cells(
    dimension: str,
    groups: Sequence[tuple[str, Sequence[Turn], Sequence[ConfirmRequest]]],
    interval: IntervalFn | None,
) -> dict[str, LatencyCell]:
    """Cells over groups the caller chose (the ops report's design-tag join, kenji 5): the same
    members, `_cell` and interval state as `latency_section`, so there is one latency computation.
    Each group is `(value, turns, confirm requests)`, its turns in `Traffic`'s order; a group with
    no request gets no cell. A confirm request is never timed out (as in its own cells)."""
    state = _IntervalState(interval)
    cells: dict[str, LatencyCell] = {}
    for value, turns, confirms in groups:
        members = [_turn_member(t) for t in turns] + [_confirm_member(c) for c in confirms]
        if members:
            cells[value] = _cell((dimension, value), members, state)
    return cells


def _keys(turn: Turn) -> Iterable[_Key]:
    yield ("all", "all")
    if turn.answered:
        yield ("answered", "answered")
    yield ("kind", turn.kind)
    if turn.kind == "answer":
        yield ("answer_outcome", turn.answer_outcome or UNKNOWN)
        if turn.abstain_reason is not None:
            yield ("abstain_reason", turn.abstain_reason)
        yield ("model_called", UNKNOWN if turn.model_called is None else str(turn.model_called))
    yield ("decided_by", turn.decided_by or NONE)
    yield ("channel", turn.channel)
    yield ("ui_language", turn.ui_language)


def _confirm_cells(confirms: Sequence[ConfirmRequest]) -> list[tuple[_Key, list[_Member]]]:
    groups: dict[_Key, list[_Member]] = defaultdict(list)
    for confirm in confirms:
        member = _confirm_member(confirm)
        groups["confirm", "all"].append(member)
        groups["confirm_outcome", confirm.outcome].append(member)
    return sorted(groups.items(), key=lambda item: _order(item[0]))


DIMENSIONS: Final = (
    "all",
    "answered",
    "kind",
    "answer_outcome",
    "abstain_reason",
    "model_called",
    "decided_by",
    "channel",
    "ui_language",
    "confirm",
    "confirm_outcome",
)
"""The cells' order in the report."""


def _order(key: _Key) -> tuple[int, int, str]:
    dimension, value = key
    rank = (
        TURN_KINDS.index(value) if dimension == "kind" and value in TURN_KINDS else len(TURN_KINDS)
    )
    return DIMENSIONS.index(dimension), rank, value


def _session_key(session_id: object, trace_id: str) -> str:
    """A turn without a session stands alone (it cannot share a session with anything)."""
    return str(session_id) if session_id is not None else f"~{trace_id}"


class _IntervalState:
    """Calls the interval for each cell; once it raises `NotImplementedError` (a stub), says
    "pending H2" for every cell without calling it again."""

    def __init__(self, interval: IntervalFn | None) -> None:
        self.interval = interval
        self.pending = False

    def __call__(self, members: Sequence[_Member]) -> CellInterval:
        if self.interval is None:
            return CellInterval(status="not_requested")
        if self.pending:
            return CellInterval(status="pending_h2")
        if len(members) < P95_MIN_TURNS:  # no p95, so no interval (H2 says None too)
            return CellInterval(status="below_min_n")
        by_session: dict[str, list[float]] = defaultdict(list)
        for session, latency, _ in members:
            by_session[session].append(latency)
        try:
            result = self.interval([by_session[key] for key in sorted(by_session)])
        except NotImplementedError:
            self.pending = True
            return CellInterval(status="pending_h2")
        if result is None:
            return CellInterval(status="below_min_n")
        if result.degenerate:
            return CellInterval(status="degenerate")
        return CellInterval(status="computed", low_ms=result.low_ms, high_ms=result.high_ms)


def _cell(key: _Key, members: Sequence[_Member], interval: _IntervalState) -> LatencyCell:
    """One cell; `members` is never empty (a cell exists because a turn is in it)."""
    summary = latency_summary([latency for _, latency, _ in members], min_n=P95_MIN_TURNS)
    timeouts = sum(timed_out for _, _, timed_out in members)
    return LatencyCell(
        dimension=key[0],
        value=key[1],
        turns=len(members),
        sessions=len({session for session, _, _ in members}),
        latency=summary,
        timeouts=timeouts,
        p95_at_least_bound=summary.p95_ms is not None
        and timeouts * TIMEOUT_SHARE_DENOMINATOR > len(members),
        interval=interval(members),
    )


def _p95(cell: LatencyCell | None) -> float | None:
    return None if cell is None else cell.latency.p95_ms
