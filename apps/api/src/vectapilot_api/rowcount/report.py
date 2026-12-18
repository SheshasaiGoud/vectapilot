"""The row counts' comparison and report, on plain counts (no database; ledger N7).

**Cells.** A cell is one business's count of one table (or of `counts.EXPIRED_TEXT`) on one node.
With two nodes, a cell **differs** when both were counted and the numbers differ, or when the table
exists on one node only (`ABSENT`): a missing table is a difference, never a zero. A cell that
could not be counted on either node is **not counted**, so it can be neither equal nor different.

**The verdict** (the last line; it, not the exit code alone, decides):
- `row counts: equal (<n> businesses, <m> tables)`, exit 0: two nodes, every cell counted and equal;
- `row counts: counted (<n> businesses, <m> tables; one node, nothing compared)`, exit 0: one
  node, every cell counted (§10.5's reading at time T before a restore);
- `row counts: DIFFER (<k> cells)`, exit 1: two nodes, every cell counted, some differ;
- `row counts: INCOMPLETE (<k> cells not counted[, <d> differ])`, exit 1: some cell not counted;
- `row counts: UNREGISTERED (<k> businesses not registered on a node)`, exit 1: every cell counted
  (and equal, with two nodes), but with `strict` (a deployed environment, zara S4 [proposal for
  shesha]) a configured business has no `businesses` row on some node.

**A configured business that is not registered** on a node counts zeros everywhere, so two empty
databases would read `equal`. Its `businesses` cell is 0 there: the report says
`<business>: not registered on the <node> node` on its own line, in every environment, and with
`strict` the verdict is `UNREGISTERED` instead of green.

Every line names businesses (configured ids), tables, counts and SQLSTATEs: never a URL, a host or
a row's value.
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from vectapilot_api.rowcount.counts import EXPIRED_TEXT, Count, NodeCounts, NotCounted

REGISTRY: Final = "businesses"
"""The registry table: its cell is 1 for a registered business and 0 for one that is not."""
NODE_NAMES: Final = ("source", "restored")
"""The nodes' names, in order: one node is the source."""
ABSENT: Final = "absent"
"""What a cell shows for a table its node does not have."""
NAME_WIDTH: Final = 32
NUMBER_WIDTH: Final = 13


class Verdict(StrEnum):
    EQUAL = "equal"
    COUNTED = "counted"
    DIFFER = "DIFFER"
    INCOMPLETE = "INCOMPLETE"
    UNREGISTERED = "UNREGISTERED"


@dataclass(frozen=True)
class Row:
    """One business's one table across the nodes: `None` where the node has no such table."""

    name: str
    cells: tuple[Count | None, ...]

    @property
    def not_counted(self) -> bool:
        return any(isinstance(cell, NotCounted) for cell in self.cells)

    @property
    def differs(self) -> bool:
        """Two nodes only: both counted and unequal, or present on one node only."""
        if len(self.cells) != 2 or self.not_counted:
            return False
        source, restored = self.cells
        return source != restored


@dataclass(frozen=True)
class Outcome:
    verdict: Verdict
    businesses: int
    tables: int
    differing: int
    not_counted: int
    unregistered: int = 0

    @property
    def exit_code(self) -> int:
        return 0 if self.verdict in (Verdict.EQUAL, Verdict.COUNTED) else 1

    def line(self) -> str:
        if self.verdict is Verdict.INCOMPLETE:
            differ = f", {self.differing} differ" if self.differing else ""
            return f"row counts: INCOMPLETE ({self.not_counted} cells not counted{differ})"
        if self.verdict is Verdict.DIFFER:
            return f"row counts: DIFFER ({self.differing} cells)"
        if self.verdict is Verdict.UNREGISTERED:
            missing = f"{self.unregistered} businesses not registered on a node"
            return f"row counts: UNREGISTERED ({missing})"
        scope = f"{self.businesses} businesses, {self.tables} tables"
        if self.verdict is Verdict.COUNTED:
            return f"row counts: counted ({scope}; one node, nothing compared)"
        return f"row counts: equal ({scope})"


def row_names(nodes: Sequence[NodeCounts], business_id: str) -> list[str]:
    """Every table either node has for `business_id`, sorted, then `EXPIRED_TEXT` last."""
    names = {name for node in nodes for name in node[business_id]}
    names.discard(EXPIRED_TEXT)
    return [*sorted(names), EXPIRED_TEXT]


def rows(nodes: Sequence[NodeCounts], business_id: str) -> list[Row]:
    return [
        Row(name, tuple(node[business_id].get(name) for node in nodes))
        for name in row_names(nodes, business_id)
    ]


def unregistered(nodes: Sequence[NodeCounts], businesses: Sequence[str]) -> list[tuple[str, str]]:
    """(business, node name) wherever a configured business's `businesses` cell is 0."""
    return [
        (business_id, name)
        for business_id in businesses
        for name, node in zip(NODE_NAMES, nodes, strict=False)
        if node[business_id].get(REGISTRY) == 0
    ]


def outcome(
    nodes: Sequence[NodeCounts], businesses: Sequence[str], *, strict: bool = False
) -> Outcome:
    """The verdict over every business's rows (module docstring). `ValueError` unless there are
    one or two nodes, each with every business. `strict`: an unregistered business is not green."""
    if len(nodes) not in (1, 2) or any(set(node) != set(businesses) for node in nodes):
        raise ValueError("one or two nodes, each counted for every business")
    every = [row for business_id in businesses for row in rows(nodes, business_id)]
    tables = {row.name for row in every if row.name != EXPIRED_TEXT}
    differing = sum(row.differs for row in every)
    not_counted = sum(row.not_counted for row in every)
    missing = len({business_id for business_id, _ in unregistered(nodes, businesses)})
    if not_counted:
        verdict = Verdict.INCOMPLETE
    elif differing:
        verdict = Verdict.DIFFER
    elif strict and missing:
        verdict = Verdict.UNREGISTERED
    elif len(nodes) == 1:
        verdict = Verdict.COUNTED
    else:
        verdict = Verdict.EQUAL
    return Outcome(verdict, len(businesses), len(tables), differing, not_counted, missing)


def cell_text(cell: Count | None) -> str:
    if cell is None:
        return ABSENT
    if isinstance(cell, NotCounted):
        return f"not counted ({cell.reason})"
    return str(cell)


def difference_text(row: Row) -> str:
    """`restored - source`, signed; `?` when a side was not counted, `table missing` when a side
    has no such table."""
    source, restored = row.cells
    if isinstance(source, NotCounted) or isinstance(restored, NotCounted):
        return "?"
    if source is None or restored is None:
        return "table missing"
    return f"{restored - source:+d}" if restored != source else "0"


def cells_text(cells: Sequence[str]) -> str:
    """Right-aligned columns, each after two spaces, so a long cell never runs into the next."""
    return "".join(f"  {cell:>{NUMBER_WIDTH}}" for cell in cells)


def business_lines(nodes: Sequence[NodeCounts], business_id: str) -> Iterator[str]:
    yield business_id
    if len(nodes) == 1:
        yield f"  {'table':<{NAME_WIDTH}}" + cells_text(["count"])
        for row in rows(nodes, business_id):
            yield f"  {row.name:<{NAME_WIDTH}}" + cells_text([cell_text(row.cells[0])])
        return
    yield f"  {'table':<{NAME_WIDTH}}" + cells_text(["source", "restored", "difference"])
    for row in rows(nodes, business_id):
        cells = (cell_text(row.cells[0]), cell_text(row.cells[1]), difference_text(row))
        mark = "  <- differs" if row.differs else ""
        yield f"  {row.name:<{NAME_WIDTH}}" + cells_text(cells) + mark


def report(
    nodes: Sequence[NodeCounts],
    businesses: Sequence[str],
    *,
    environment: str,
    as_of: datetime,
    labels: Mapping[str, str] | None = None,
    strict: bool = False,
) -> tuple[str, Outcome]:
    """The whole report (a header, a block per business, the unregistered businesses, the verdict
    last) and its outcome."""
    result = outcome(nodes, businesses, strict=strict)
    which = "one node" if len(nodes) == 1 else "two nodes"
    lines = [
        f"row counts as the owner, read-only: environment {environment}, {which},"
        f" {len(businesses)} configured businesses, expired as of {as_of.isoformat()}"
    ]
    lines += [f"{name}: {variable}" for name, variable in (labels or {}).items()]
    for business_id in businesses:
        lines += ["", *business_lines(nodes, business_id)]
    missing = unregistered(nodes, businesses)
    if missing:
        lines.append("")
    lines += [f"{business_id}: not registered on the {name} node" for business_id, name in missing]
    lines += ["", result.line()]
    return "\n".join(lines), result
