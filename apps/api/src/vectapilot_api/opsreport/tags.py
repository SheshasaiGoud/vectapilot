"""Latency per scenario design tag (M9 PR 9 gate, kenji 5). Pure: the join and traffic in, a
section out.

The convoeval driver records each sent turn's trace id beside its design tag in a git-ignored
file (`join.read_join` reads it); spans are purged weekly, so the per-tag latency is computed from
the database before a purge, and only its aggregate is committed in the live run folder
(`report.tag_file`).

- **One latency computation:** each tag's cell is `latency.grouped_cells`, the same members,
  `_cell` (H3's `latency_summary`, p95 only at n >= 20) and interval state as every other cell.
  With the CLI's interval (H2, `session_latency_interval`, written 2026-12-08), a tag cell of at
  least 20 requests gets the session bootstrap over that tag's own sessions in id order, rendered
  as every cell's (`report._interval_text`: "<low> ms to <high> ms", "degenerate (zero width)",
  "none (n < 20)", "at least" beside a censored p95).
- **Found as** (`FOUND_AS`): a joined trace is a widget `turn` (one of `Traffic.turns`), a widget
  `confirm` request (`Traffic.confirms`), `other_route` (a stored trace of the window that is
  neither: a 429, the hand-off button's request or a malformed trace), or `not_found` (none of the
  window's stored traces: outside the window, expired, purged or never stored). Counted, never
  guessed: a not-found turn has no latency.
- **The cell** holds the tag's turns and confirm requests (a confirm request is never timed out,
  as in its own cells); `talk_to_person` turns are hand-off button requests, another route, so
  that tag has no cell. **Kinds observed** are the server's: a turn's kind (an answer with its
  outcome, `answer:answered`), a confirm request's `confirm:<outcome>`.
- **No cost per tag:** cost is per session (H1, `conversation_costs`) and a tag is per turn; the
  report never splits a session's cost across turns by itself.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from pydantic import BaseModel, ConfigDict

from vectapilot_api.opsreport.latency import IntervalFn, LatencyCell, grouped_cells
from vectapilot_api.opsreport.traffic import UNKNOWN, ConfirmRequest, Traffic, Turn

FOUND_AS: Final = ("turn", "confirm", "other_route", "not_found")
DIMENSION: Final = "design_tag"


@dataclass(frozen=True, slots=True)
class TaggedTrace:
    tag: str
    trace_id: str


@dataclass(frozen=True, slots=True)
class TagJoin:
    """The join file as the report needs it (`join.tag_join`): each line's design tag and trace
    id, and the closed tag set in report order. Checks itself when built."""

    traces: tuple[TaggedTrace, ...]
    tag_order: tuple[str, ...]

    def __post_init__(self) -> None:
        if len(set(self.tag_order)) != len(self.tag_order):
            raise ValueError("tag_order repeats a tag")
        if any(t.tag not in self.tag_order for t in self.traces):
            raise ValueError("a joined trace's tag is not in tag_order")
        if len({t.trace_id for t in self.traces}) != len(self.traces):
            raise ValueError("a trace id is joined twice")


class _Closed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TagLatency(_Closed):
    tag: str
    joined: int
    """Lines of the join file with this tag."""
    found: dict[str, int]
    """Each `FOUND_AS` key, in that order: k of `joined`."""
    kinds: dict[str, int]
    """The server's kind of each turn and confirm request found (module docstring)."""
    cell: LatencyCell | None
    """None when no turn or confirm request of the tag was found."""


class TagSection(_Closed):
    joined: int
    found: dict[str, int]
    tags: tuple[TagLatency, ...]


def tag_section(
    join: TagJoin, traffic: Traffic, traced: frozenset[str], interval: IntervalFn | None
) -> TagSection:
    """Per-tag latency (module docstring). `traced` is every trace id of the window's spans."""
    tag_of = {t.trace_id: t.tag for t in join.traces}
    turns: dict[str, list[Turn]] = {tag: [] for tag in join.tag_order}
    confirms: dict[str, list[ConfirmRequest]] = {tag: [] for tag in join.tag_order}
    for turn in traffic.turns:  # `Traffic`'s order: by session, then trace id
        if turn.trace_id in tag_of:
            turns[tag_of[turn.trace_id]].append(turn)
    for confirm in traffic.confirms:
        if confirm.trace_id in tag_of:
            confirms[tag_of[confirm.trace_id]].append(confirm)
    found_as: dict[str, str] = {}
    for trace in join.traces:
        found_as[trace.trace_id] = "other_route" if trace.trace_id in traced else "not_found"
    for tag in join.tag_order:
        found_as.update({t.trace_id: "turn" for t in turns[tag]})
        found_as.update({c.trace_id: "confirm" for c in confirms[tag]})
    cells = grouped_cells(
        DIMENSION, [(tag, turns[tag], confirms[tag]) for tag in join.tag_order], interval
    )
    rows = []
    for tag in join.tag_order:
        mine = [t.trace_id for t in join.traces if t.tag == tag]
        kinds = Counter(_turn_kind(t) for t in turns[tag])
        kinds.update(f"confirm:{c.outcome}" for c in confirms[tag])
        rows.append(
            TagLatency(
                tag=tag,
                joined=len(mine),
                found=_found(found_as[trace] for trace in mine),
                kinds=dict(sorted(kinds.items())),
                cell=cells.get(tag),
            )
        )
    return TagSection(joined=len(join.traces), found=_found(found_as.values()), tags=tuple(rows))


def _found(values: Iterable[str]) -> dict[str, int]:
    counted = Counter(values)
    return {key: counted[key] for key in FOUND_AS}


def _turn_kind(turn: Turn) -> str:
    if turn.kind == "answer":
        return f"answer:{turn.answer_outcome or UNKNOWN}"
    return turn.kind
