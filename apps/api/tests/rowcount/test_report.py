"""The row counts' comparison and report on plain counts (ledger N7): which cells differ, which
were not counted, the verdict line and the exit code, and the report's lines."""

from datetime import UTC, datetime
from typing import Final

import pytest

from vectapilot_api.rowcount.counts import EXPIRED_TEXT, Count, NotCounted
from vectapilot_api.rowcount.report import (
    ABSENT,
    Row,
    Verdict,
    difference_text,
    outcome,
    report,
    row_names,
)

A: Final = "paws-and-co"
B: Final = "sunrise-clinic"
AS_OF: Final = datetime(2026, 12, 18, 9, 30, tzinfo=UTC)


def node(a: dict[str, Count] | None = None, b: dict[str, Count] | None = None) -> dict:  # type: ignore[type-arg]
    base: dict[str, Count] = {"businesses": 1, "chunks": 12, "handoffs": 3, EXPIRED_TEXT: 0}
    return {A: base | (a or {}), B: base | (b or {})}


def test_one_node_fully_counted_is_counted_and_exits_0() -> None:
    result = outcome([node()], [A, B])

    assert result.verdict is Verdict.COUNTED
    assert result.exit_code == 0
    assert (
        result.line() == "row counts: counted (2 businesses, 3 tables; one node, nothing compared)"
    )


def test_two_equal_nodes_are_equal_and_exit_0() -> None:
    result = outcome([node(), node()], [A, B])

    assert (result.verdict, result.exit_code, result.differing) == (Verdict.EQUAL, 0, 0)
    assert result.line() == "row counts: equal (2 businesses, 3 tables)"


@pytest.mark.parametrize("restored", [11, 13, 0])
def test_any_count_that_moved_differs(restored: int) -> None:
    result = outcome([node(), node(b={"chunks": restored})], [A, B])

    assert (result.verdict, result.exit_code, result.differing) == (Verdict.DIFFER, 1, 1)
    assert result.line() == "row counts: DIFFER (1 cells)"


def test_the_expired_text_row_is_a_cell_too() -> None:
    # A restore brings purged text back (runbook 10.2): the re-blank check reads this cell.
    result = outcome([node(), node(a={EXPIRED_TEXT: 4})], [A, B])

    assert (result.verdict, result.differing) == (Verdict.DIFFER, 1)


def test_a_table_on_one_node_only_differs_even_when_empty() -> None:
    restored = node()
    restored[A] = restored[A] | {"owner_audit": 0}

    result = outcome([node(), restored], [A, B])

    assert (result.verdict, result.differing, result.tables) == (Verdict.DIFFER, 1, 4)


def test_a_cell_not_counted_is_incomplete_never_equal() -> None:
    result = outcome([node(), node(a={"chunks": NotCounted("SQLSTATE 57014")})], [A, B])

    assert (result.verdict, result.exit_code, result.not_counted) == (Verdict.INCOMPLETE, 1, 1)
    assert result.differing == 0
    assert result.line() == "row counts: INCOMPLETE (1 cells not counted)"


def test_incomplete_also_says_how_many_differ() -> None:
    restored = node(a={"chunks": NotCounted("SQLSTATE 42501")}, b={"handoffs": 2})

    result = outcome([node(), restored], [A, B])

    assert result.line() == "row counts: INCOMPLETE (1 cells not counted, 1 differ)"


def test_one_node_with_a_cell_not_counted_is_incomplete() -> None:
    result = outcome([node(b={"handoffs": NotCounted("SQLSTATE 57014")})], [A, B])

    assert (result.verdict, result.exit_code) == (Verdict.INCOMPLETE, 1)


@pytest.mark.parametrize(
    "nodes",
    [[], [node(), node(), node()], [{A: node()[A]}], [node(), {A: node()[A]}]],
)
def test_one_or_two_nodes_each_with_every_business(nodes: list[dict]) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValueError, match="one or two nodes"):
        outcome(nodes, [A, B])


def test_rows_are_every_table_of_either_node_sorted_then_the_expired_row() -> None:
    restored = node()
    restored[A] = restored[A] | {"audit": 0}

    assert row_names([node(), restored], A) == [
        "audit",
        "businesses",
        "chunks",
        "handoffs",
        EXPIRED_TEXT,
    ]


@pytest.mark.parametrize(
    ("cells", "text", "differs"),
    [
        ((3, 3), "0", False),
        ((3, 5), "+2", True),
        ((5, 3), "-2", True),
        ((None, 0), "table missing", True),
        ((0, None), "table missing", True),
        ((NotCounted("x"), 3), "?", False),
        ((3, NotCounted("x")), "?", False),
        ((None, NotCounted("x")), "?", False),
    ],
)
def test_the_difference_is_restored_minus_source(
    cells: tuple[Count | None, Count | None], text: str, differs: bool
) -> None:
    row = Row("chunks", cells)

    assert (difference_text(row), row.differs) == (text, differs)


def test_one_cell_never_differs() -> None:
    assert not Row("chunks", (3,)).differs


def test_the_two_node_report_names_variables_and_counts_never_urls() -> None:
    restored = node(a={"chunks": 13}, b={"handoffs": NotCounted("SQLSTATE 57014")})
    restored[B] = {k: v for k, v in restored[B].items() if k != "businesses"}

    text, result = report(
        [node(), restored],
        [A, B],
        environment="staging",
        as_of=AS_OF,
        labels={"source": "SOURCE_VAR", "restored": "RESTORED_VAR"},
    )
    lines = text.splitlines()

    assert lines[0] == (
        "row counts as the owner, read-only: environment staging, two nodes, 2 configured"
        " businesses, expired as of 2026-12-18T09:30:00+00:00"
    )
    assert lines[1:3] == ["source: SOURCE_VAR", "restored: RESTORED_VAR"]
    assert lines[-1] == result.line() == "row counts: INCOMPLETE (1 cells not counted, 2 differ)"
    block_a = [line for line in lines[lines.index(A) + 1 : lines.index(B)] if line]
    assert block_a[0].split() == ["table", "source", "restored", "difference"]
    chunks = next(line for line in block_a if line.split()[0] == "chunks")
    assert chunks.split() == ["chunks", "12", "13", "+1", "<-", "differs"]
    block_b = lines[lines.index(B) + 1 : -2]
    businesses = next(line for line in block_b if line.split()[0] == "businesses")
    assert businesses.split() == ["businesses", "1", ABSENT, "table", "missing", "<-", "differs"]
    handoffs = next(line for line in block_b if line.split()[0] == "handoffs")
    assert handoffs.split() == ["handoffs", "3", "not", "counted", "(SQLSTATE", "57014)", "?"]


def test_the_one_node_report_has_one_count_column() -> None:
    text, result = report(
        [node()], [A, B], environment="ci", as_of=AS_OF, labels={"counted": "SOURCE_VAR"}
    )
    lines = text.splitlines()

    assert "one node" in lines[0]
    assert lines[1] == "counted: SOURCE_VAR"
    block_a = [line for line in lines[lines.index(A) + 1 : lines.index(B)] if line]
    assert block_a[0].split() == ["table", "count"]
    assert [line.split()[-1] for line in block_a[1:]] == ["1", "12", "3", "0"]
    assert block_a[-1].split()[:4] == ["handoffs:", "expired,", "text", "held"]
    assert lines[-1] == result.line()


# ── zara S4: a configured business with no registry row ──────────────────────────────────────


def test_two_empty_nodes_are_not_green_on_a_deployed_environment() -> None:
    empty = {"businesses": 0, "chunks": 0, "handoffs": 0, EXPIRED_TEXT: 0}
    nodes = [{A: dict(empty), B: dict(empty)}, {A: dict(empty), B: dict(empty)}]

    strict = outcome(nodes, [A, B], strict=True)
    local = outcome(nodes, [A, B])

    assert (strict.verdict, strict.exit_code, strict.unregistered) == (Verdict.UNREGISTERED, 1, 2)
    assert strict.line() == "row counts: UNREGISTERED (2 businesses not registered on a node)"
    assert (local.verdict, local.exit_code) == (Verdict.EQUAL, 0)  # a warning line only


def test_each_unregistered_business_is_named_per_node_in_every_environment() -> None:
    restored = node(b={"businesses": 0})

    for strict in (False, True):
        text, _ = report(
            [node(b={"businesses": 0}), restored],
            [A, B],
            environment="ci",
            as_of=AS_OF,
            strict=strict,
        )
        lines = text.splitlines()
        assert lines[-4:-2] == [
            f"{B}: not registered on the source node",
            f"{B}: not registered on the restored node",
        ]


def test_one_node_unregistered_is_named_as_the_source() -> None:
    text, result = report(
        [node(a={"businesses": 0})], [A, B], environment="staging", as_of=AS_OF, strict=True
    )

    assert f"{A}: not registered on the source node" in text.splitlines()
    assert (result.verdict, result.unregistered) == (Verdict.UNREGISTERED, 1)


def test_a_registered_business_on_both_nodes_is_green_when_strict() -> None:
    result = outcome([node(), node()], [A, B], strict=True)

    assert (result.verdict, result.unregistered) == (Verdict.EQUAL, 0)
    assert (
        "not registered"
        not in report([node(), node()], [A, B], environment="staging", as_of=AS_OF, strict=True)[0]
    )


def test_a_difference_or_a_cell_not_counted_still_decides_first() -> None:
    unregistered_differs = [node(), node(a={"businesses": 0})]
    unregistered_incomplete = [node(a={"businesses": 0}), node(a={"chunks": NotCounted("x")})]

    assert outcome(unregistered_differs, [A, B], strict=True).verdict is Verdict.DIFFER
    assert outcome(unregistered_incomplete, [A, B], strict=True).verdict is Verdict.INCOMPLETE


def test_a_registry_cell_not_counted_is_not_read_as_unregistered() -> None:
    result = outcome([node(a={"businesses": NotCounted("SQLSTATE 57014")})], [A, B], strict=True)

    assert (result.verdict, result.unregistered) == (Verdict.INCOMPLETE, 0)
