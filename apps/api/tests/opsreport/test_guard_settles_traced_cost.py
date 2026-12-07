"""noah F6 (PR 2's review, handed to PR 4): per request, the budget's settled amount (the `guard`
record's `settled_micro_usd`) is at least the LLM cost the trace store holds for it (`llm_calls`
rows by trace id), so the per-business cost the report shows never exceeds what M7's budget
counted, and a row the budget never saw would show up here.

**Vacuous today, and said so.** With the fake provider every call costs $0, and until M7's H1
(`match_terms`) lands every `/v1/agent` turn hands off before the model is called: a captured
`guard` line has `settled_micro_usd` None and no `llm_calls` row shares its trace. The check is
therefore exercised on fixture lines (real `GuardRecord.as_extra()` output and `llm_calls`-shaped
rows), where each failure mode is planted; it becomes a live check when PR 5's scenario runs
capture paid turns (the guard lines from the API log, the rows from Postgres).

The budget settles each call at its cost in micro-USD rounded up (`guards.limits.micro_usd`), or
keeps its whole reservation when the cost is incomplete; so the bound is the sum of each row's
`micro_usd(cost_usd)`, per trace.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal

import pytest

from tests.opsreport.fixtures import llm, trace_id
from vectapilot_api.guards.limits import micro_usd
from vectapilot_api.guards.types import UNCHANGED, Check, GuardRecord, RouteSlug
from vectapilot_api.opsreport.rows import LlmCallRow


def guard_line(n: int, settled: int | None, reserved: int | None = None) -> dict[str, object]:
    """What one `guard` log line carries for trace `n` (the record's own `as_extra`)."""
    spent = settled is not None or reserved is not None
    return GuardRecord(
        business_id="sunrise-clinic",
        trace_id=trace_id(n),
        route=RouteSlug.AGENT,
        rules_version=None,
        decision=UNCHANGED,
        checks=(Check.CLEAN,),
        reserved_micro_usd=reserved if spent else None,
        settled_micro_usd=settled,
    ).as_extra()


def uncovered(guard_lines: Iterable[Mapping[str, object]], rows: Sequence[LlmCallRow]) -> int:
    """How many traces hold `llm_calls` rows whose settled budget is below their cost (a trace
    without a `guard` line counts as settled $0). A count only: never an id."""
    settled: dict[str, int] = {}
    for line in guard_lines:
        value = line["settled_micro_usd"]
        trace = line["trace_id"]
        assert isinstance(trace, str)
        settled[trace] = value if isinstance(value, int) else 0
    cost: dict[str, int] = defaultdict(int)
    for row in rows:
        if row.trace_id is not None:
            cost[row.trace_id] += micro_usd(row.cost_usd)
    return sum(settled.get(trace, 0) < micro for trace, micro in cost.items())


def test_the_guard_line_carries_the_fields_the_check_reads() -> None:
    line = guard_line(1, 12)

    assert (line["trace_id"], line["settled_micro_usd"]) == (trace_id(1), 12)


def test_today_s_capture_has_nothing_to_compare() -> None:
    # Every turn handed off before the model (M7 H1 pending), fake provider: no row, no spend.
    lines = [guard_line(n, None) for n in range(1, 4)]

    assert uncovered(lines, []) == 0


@pytest.mark.parametrize(
    ("lines", "rows", "expected"),
    [
        # Settled exactly the rounded-up cost: $0.0000101 is 11 micro-USD.
        ([guard_line(1, 11)], [llm(trace_id(1), "0.0000101")], 0),
        # Two calls in one turn, each rounded up: 2 + 2 micro-USD.
        ([guard_line(1, 4)], [llm(trace_id(1), "0.0000011"), llm(trace_id(1), "0.0000011")], 0),
        # An incomplete call kept its whole reservation: more than the stored cost.
        ([guard_line(1, 500, reserved=500)], [llm(trace_id(1), "0.0001", complete=False)], 0),
        # A cache hit is $0 and settles nothing.
        ([guard_line(1, None)], [llm(trace_id(1), "0", cache_hit=True)], 0),
        # A row without a trace (outside any request) is not the guard's.
        ([], [llm(None, "0.01", operation="kb-ingest")], 0),
        # Settled below the cost: the budget under-counted.
        ([guard_line(1, 10)], [llm(trace_id(1), "0.0000101")], 1),
        # A row the budget never saw: no guard line for its trace.
        ([guard_line(1, 11)], [llm(trace_id(1), "0.0000101"), llm(trace_id(2), "0.001")], 1),
        # A guard that settled nothing for a call that cost money.
        ([guard_line(3, None)], [llm(trace_id(3), "0.002")], 1),
    ],
    ids=[
        "exact",
        "two-calls",
        "reservation-kept",
        "cache-hit",
        "no-trace",
        "under-settled",
        "no-guard-line",
        "settled-none",
    ],
)
def test_settled_budget_covers_the_traced_llm_cost(
    lines: list[dict[str, object]], rows: list[LlmCallRow], expected: int
) -> None:
    assert uncovered(lines, rows) == expected


def test_the_bound_is_micro_usd_rounded_up_per_call() -> None:
    assert micro_usd(Decimal("0.0000101")) == 11
    assert micro_usd(Decimal("0.0000011")) * 2 == 4
