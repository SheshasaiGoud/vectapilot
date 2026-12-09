"""Latency per scenario design tag (kenji 5, a PR 9 gate): reading the driver's join file as
untrusted input (`opsreport.join`), the per-tag section (`opsreport.tags`) and the aggregate a
live run folder keeps (`report.tag_file`). Synthetic rows and a synthetic join file only; no
number here is a measurement.

The interval: with H2 itself (`session_latency_interval`, written 2026-12-08) a tag cell of at
least 20 turns carries the interval of its own sessions, and "at least" beside a censored p95; the
stand-in that raises as H2's stub did (`pending_interval`) keeps the "pending H2" seam tested until
it is removed with H1's (guide §5, shesha 2026-12-09).
"""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.opsreport.fixtures import (
    BUSINESS,
    OTHER_BUSINESS,
    WINDOW,
    Built,
    Planted,
    audit,
    child,
    confirm,
    confirmed,
    drop,
    emb,
    llm,
    pending_interval,
    root,
    rows_of,
    session,
    span_id,
    trace_id,
    turn,
)
from vectapilot_api.convoeval.driver import JoinLine, Step
from vectapilot_api.convoeval.scenarios import DesignTag
from vectapilot_api.opsreport.interval import session_latency_interval
from vectapilot_api.opsreport.join import (
    MAX_JOIN_BYTES,
    TAG_ORDER,
    JoinEntry,
    JoinFileError,
    parse_join,
    read_join,
    tag_join,
)
from vectapilot_api.opsreport.latency import LatencyCell, latency_section
from vectapilot_api.opsreport.report import (
    AT_LEAST_TEXT,
    BOUNDS_LABEL,
    COMPLETENESS_NOTE,
    INTERVAL_LABEL,
    LABELS,
    TAG_FILE_LABELS,
    TAGS_LABEL,
    WINDOW_LABEL,
    ReportContext,
    _interval_text,
    _share,
    build_report,
    identifiers,
    render_json,
    render_markdown,
    render_tag_json,
    render_tag_markdown,
    tag_file,
)
from vectapilot_api.opsreport.rows import ReportRows, TurnRow
from vectapilot_api.opsreport.tags import FOUND_AS, TaggedTrace, TagJoin, tag_section
from vectapilot_api.opsreport.traffic import collect_traffic

CONTEXT = ReportContext(report_commit="abc1234", uncommitted_changes=False, configuration={})


def line(n: int, tag: str = "answer", **changes: Any) -> dict[str, Any]:
    """One join line as the driver writes it (`JoinLine.model_dump_json`)."""
    fields: dict[str, Any] = {
        "scenario_id": f"s-{n}",
        "step": "turn",
        "turn_index": 1,
        "tag": tag,
        "business_id": BUSINESS,
        "trace_id": trace_id(n),
    }
    return fields | changes


def data(*lines: dict[str, Any] | str) -> bytes:
    text = "".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines)
    return text.encode()


def joined(*pairs: tuple[int, str]) -> TagJoin:
    return tag_join(parse_join(data(*(line(n, tag) for n, tag in pairs)), BUSINESS))


# ── The join file: untrusted input ────────────────────────────────────────────────────────────


def test_the_drivers_join_line_parses_and_the_two_models_hold_the_same_fields() -> None:
    written = JoinLine(
        business_id=BUSINESS,
        scenario_id="s-1",
        step=Step.TURN,
        turn_index=2,
        tag=DesignTag.CONFIRM,
        trace_id=trace_id(7),
    ).model_dump_json()

    (entry,) = parse_join(written.encode() + b"\n", BUSINESS)

    assert set(JoinEntry.model_fields) == set(JoinLine.model_fields)
    assert (entry.tag, entry.trace_id, entry.turn_index) == (DesignTag.CONFIRM, trace_id(7), 2)
    assert tuple(tag.value for tag in DesignTag) == TAG_ORDER


def test_a_valid_file_keeps_its_order_and_skips_blank_lines() -> None:
    entries = parse_join(data(line(2, "reply"), "", "  ", line(1, "answer")), BUSINESS)

    assert [(e.trace_id, e.tag.value) for e in entries] == [
        (trace_id(2), "reply"),
        (trace_id(1), "answer"),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        "{not json",
        "[]",
        json.dumps(line(9, extra="planted text")),
        json.dumps(line(9, turn_index="1")),  # strict: no coercion
        json.dumps(line(9, turn_index=0)),
        json.dumps(line(9, turn_index=13)),
        json.dumps(line(9, tag="answered")),
        json.dumps(line(9, step="session")),
        json.dumps(line(9, trace_id="0" * 32)),
        json.dumps(line(9, trace_id="ABCD" * 8)),
        json.dumps(line(9, scenario_id="S 9")),
        json.dumps({k: v for k, v in line(9).items() if k != "business_id"}),
        json.dumps(line(9, business_id=None)),
    ],
)
def test_red_proof_a_malformed_line_refuses_the_file_by_its_number_only(bad: str) -> None:
    good = data(line(1), line(9))
    assert len(parse_join(good, BUSINESS)) == 2  # the positive control: unmutated, it parses

    with pytest.raises(JoinFileError) as refused:
        parse_join(data(line(1), bad), BUSINESS)

    assert str(refused.value) == "--join line 2 is not a join line"


def test_red_proof_a_line_for_another_business_refuses_the_file() -> None:
    assert parse_join(data(line(1), line(2)), BUSINESS)  # the positive control

    with pytest.raises(JoinFileError) as refused:
        parse_join(data(line(1), line(2, business_id=OTHER_BUSINESS)), BUSINESS)

    assert str(refused.value) == "--join line 2 is for another business than --business"
    assert OTHER_BUSINESS not in str(refused.value)


def test_a_repeated_trace_id_refuses_the_file() -> None:
    with pytest.raises(JoinFileError, match="line 3 repeats an earlier line's trace id"):
        parse_join(data(line(1), line(2), line(1, "reply")), BUSINESS)


def test_an_empty_or_non_utf8_or_oversized_file_is_refused() -> None:
    with pytest.raises(JoinFileError, match="has no line"):
        parse_join(b"\n\n", BUSINESS)
    with pytest.raises(JoinFileError, match="not UTF-8"):
        parse_join(b"\xff\xfe\n", BUSINESS)
    with pytest.raises(JoinFileError, match=f"larger than {MAX_JOIN_BYTES} bytes"):
        parse_join(b" " * (MAX_JOIN_BYTES + 1), BUSINESS)
    assert parse_join(data(line(1)).ljust(MAX_JOIN_BYTES, b"\n"), BUSINESS)  # exactly the cap


def test_read_join_reads_a_file_and_stops_past_the_cap(tmp_path: Path) -> None:
    path = tmp_path / "trace-join.jsonl"
    path.write_bytes(data(line(1)))
    assert [e.trace_id for e in read_join(path, BUSINESS)] == [trace_id(1)]

    path.write_bytes(data(line(1)) + b" " * MAX_JOIN_BYTES)
    with pytest.raises(JoinFileError, match="larger than"):
        read_join(path, BUSINESS)
    with pytest.raises(JoinFileError, match="missing or not a file"):
        read_join(tmp_path / "nothing.jsonl", BUSINESS)
    with pytest.raises(JoinFileError, match="missing or not a file"):
        read_join(tmp_path, BUSINESS)


def test_a_tag_join_checks_itself() -> None:
    with pytest.raises(ValueError, match="not in tag_order"):
        TagJoin(traces=(TaggedTrace("x", trace_id(1)),), tag_order=("answer",))
    with pytest.raises(ValueError, match="joined twice"):
        TagJoin(
            traces=(TaggedTrace("answer", trace_id(1)), TaggedTrace("reply", trace_id(1))),
            tag_order=TAG_ORDER,
        )
    with pytest.raises(ValueError, match="repeats a tag"):
        TagJoin(traces=(), tag_order=("answer", "answer"))


# ── The per-tag section ───────────────────────────────────────────────────────────────────────


def section_of(requests: list[Built], join: TagJoin, *, interval: Any = None) -> Any:
    rows = rows_of(requests)
    traffic = collect_traffic(rows, BUSINESS)
    return tag_section(join, traffic, frozenset(s.trace_id for s in rows.spans), interval)


def by_tag(section: Any) -> dict[str, Any]:
    return {line.tag: line for line in section.tags}


def test_each_joined_trace_is_found_as_a_turn_a_confirm_another_route_or_not_found() -> None:
    requests = [
        turn(1, session_n=1, ms=40.0, kind="answer", outcome="answered"),
        turn(2, session_n=1, ms=60.0, kind="answer", outcome="dont_know"),
        confirm(3, session_n=1, ms=20.0),
        turn(4, session_n=2, ms=5.0, http_status=429),  # a 429: never a turn served
        Built(trace=trace_id(5), spans=(root(5, ms=9.0, route="/v1/widget/handoffs"),)),
    ]
    join = joined(
        (1, "answer"), (2, "abstain"), (3, "confirm"), (4, "reply"), (5, "talk_to_person")
    )
    join = TagJoin(traces=(*join.traces, TaggedTrace("answer", trace_id(99))), tag_order=TAG_ORDER)

    section = section_of(requests, join)

    tags = by_tag(section)
    assert [t.tag for t in section.tags] == list(TAG_ORDER)
    assert section.joined == 6
    assert section.found == {"turn": 2, "confirm": 1, "other_route": 2, "not_found": 1}
    assert list(section.found) == list(FOUND_AS)
    assert tags["answer"].found == {"turn": 1, "confirm": 0, "other_route": 0, "not_found": 1}
    assert tags["answer"].kinds == {"answer:answered": 1}
    assert tags["abstain"].kinds == {"answer:dont_know": 1}
    assert tags["confirm"].kinds == {"confirm:executed": 1}
    assert tags["confirm"].cell.latency.median_ms == 20.0
    assert tags["reply"].found["other_route"] == 1 and tags["reply"].cell is None
    assert tags["talk_to_person"].found["other_route"] == 1
    assert tags["talk_to_person"].cell is None
    assert tags["handoff_asked"].joined == 0 and tags["handoff_asked"].cell is None
    assert tags["answer"].cell.turns == 1  # the not-found turn has no latency: never guessed


def test_red_proof_no_p95_below_20_turns_per_tag_and_one_at_20() -> None:
    def tag_p95(count: int) -> float | None:
        requests = [turn(i, session_n=i, ms=float(i)) for i in range(1, count + 1)]
        join = joined(*((i, "handoff_asked") for i in range(1, count + 1)))
        cell = by_tag(section_of(requests, join))["handoff_asked"].cell
        assert cell is not None and cell.turns == count
        p95: float | None = cell.latency.p95_ms
        return p95

    assert tag_p95(19) is None
    assert tag_p95(20) == 19.05  # inclusive p95 of 1..20 (H3's)


def test_a_tag_cell_is_the_same_computation_as_the_reports_own_cells() -> None:
    requests = [
        turn(
            i, session_n=i % 7, ms=float(10 * i), reason="turn_timeout" if i == 3 else "guard_error"
        )
        for i in range(1, 25)
    ]
    join = joined(*((i, "handoff_red_flag") for i in range(1, 25)))
    rows = rows_of(requests)

    tag_cell = by_tag(section_of(requests, join))["handoff_red_flag"].cell
    all_cell = latency_section(collect_traffic(rows, BUSINESS), None).cells[0]

    assert (all_cell.dimension, all_cell.value) == ("all", "all")
    assert (tag_cell.dimension, tag_cell.value) == ("design_tag", "handoff_red_flag")
    assert tag_cell.model_dump(exclude={"dimension", "value"}) == all_cell.model_dump(
        exclude={"dimension", "value"}
    )
    assert (tag_cell.turns, tag_cell.sessions, tag_cell.timeouts) == (24, 7, 1)


def test_a_stand_in_that_raises_as_h2s_stub_did_makes_a_tag_cell_say_pending() -> None:
    # The seam, kept until it is removed with H1's (guide §5); H2 itself: the tests below.
    requests = [turn(i, session_n=i, ms=float(i)) for i in range(1, 21)]
    join = joined(*((i, "answer") for i in range(1, 21)))

    cell = by_tag(section_of(requests, join, interval=pending_interval))["answer"].cell

    assert cell.interval.status == "pending_h2"
    assert by_tag(section_of(requests, join))["answer"].cell.interval.status == "not_requested"


def h2_requests() -> list[Built]:
    """Synthetic test values: 24 `answer` turns over sessions 1-5 and 20 `reply` turns over
    sessions 3-7, each session's latencies rising with its trace id, so a tag's sessions are not
    the window's and the two tags' intervals differ."""
    answer = [turn(i, session_n=1 + i % 5, ms=float(10 * i + (i % 5) ** 3)) for i in range(1, 25)]
    reply = [turn(i, session_n=3 + i % 5, ms=float(7 * i)) for i in range(31, 51)]
    return [*answer, *reply]


def h2_join() -> TagJoin:
    return joined(*((i, "answer") for i in range(1, 25)), *((i, "reply") for i in range(31, 51)))


def sessions_in_id_order(requests: list[Built], traces: set[int]) -> list[list[float]]:
    """The expected input to H2, built here and not by the report: the tag's turns grouped by
    session, sessions in id order, each session's turns in trace-id order."""
    grouped: dict[int, list[tuple[int, float]]] = {}
    for n in sorted(traces):
        (built,) = [b for b in requests if b.trace == trace_id(n)]
        root_span = built.spans[0]
        assert root_span.session_id is not None
        grouped.setdefault(root_span.session_id.int, []).append((n, root_span.duration_ms))
    return [[ms for _, ms in sorted(grouped[key])] for key in sorted(grouped)]


def test_with_h2_itself_a_tag_cell_of_20_turns_has_its_own_sessions_interval() -> None:
    requests = h2_requests()

    section = section_of(requests, h2_join(), interval=session_latency_interval)

    for tag, traces in (("answer", set(range(1, 25))), ("reply", set(range(31, 51)))):
        cell = by_tag(section)[tag].cell
        expected = session_latency_interval(sessions_in_id_order(requests, traces))
        assert expected is not None and not expected.degenerate
        assert (cell.turns, cell.sessions) == (expected.turns, expected.sessions)
        assert cell.latency.p95_ms == expected.p95_ms
        assert cell.interval.status == "computed"
        assert (cell.interval.low_ms, cell.interval.high_ms) == (expected.low_ms, expected.high_ms)
    answer, reply = by_tag(section)["answer"].cell, by_tag(section)["reply"].cell
    assert (answer.interval.low_ms, answer.interval.high_ms) != (
        reply.interval.low_ms,
        reply.interval.high_ms,
    )
    # The order matters to the seeded draw: sessions in another order give another interval, so
    # the equality above pins the id order (positive control for the test itself).
    groups = sessions_in_id_order(requests, set(range(1, 25)))
    shuffled = session_latency_interval([groups[2], groups[0], groups[4], groups[1], groups[3]])
    assert shuffled is not None
    assert (shuffled.low_ms, shuffled.high_ms) != (answer.interval.low_ms, answer.interval.high_ms)


def test_with_h2_itself_one_session_is_degenerate_and_below_20_turns_is_none() -> None:
    one_session = [turn(i, session_n=9, ms=float(i)) for i in range(1, 21)]
    nineteen = [turn(i, session_n=i, ms=float(i)) for i in range(31, 50)]
    join = joined(*((i, "answer") for i in range(1, 21)), *((i, "reply") for i in range(31, 50)))

    tags = by_tag(section_of([*one_session, *nineteen], join, interval=session_latency_interval))

    alone, few = tags["answer"].cell, tags["reply"].cell
    assert (alone.turns, alone.sessions, alone.interval.status) == (20, 1, "degenerate")
    assert (alone.interval.low_ms, alone.interval.high_ms) == (None, None)
    assert (few.turns, few.latency.p95_ms, few.interval.status) == (19, None, "below_min_n")
    assert _interval_text(alone) == "degenerate (zero width)"
    assert _interval_text(few) == "none (n < 20)"


def censored(timed_out: int, sessions: int) -> list[Built]:
    """Synthetic test values: 20 turns of one tag, the first `timed_out` of them timed out (no
    `widget_turns` row; the `agent_turn` record says `turn_timeout`)."""
    return [
        turn(
            i,
            session_n=1 + (i % sessions),
            ms=float(5 * i),
            reason="turn_timeout" if i <= timed_out else "guard_error",
            with_row=i > timed_out,
        )
        for i in range(1, 21)
    ]


def tag_row(markdown: str, tag: str) -> str:
    (row,) = [x for x in markdown.splitlines() if x.startswith(f"| {tag} |")]
    return row


def test_a_censored_tag_cells_interval_says_at_least_as_the_main_tables_does() -> None:
    """H2's `report.py` change (kenji 2): one rendering path, `_interval_text`, for the main
    table, the report's tag table and the aggregate's."""
    join = joined(*((i, "handoff_red_flag") for i in range(1, 21)))

    def rendered(built: list[Built]) -> tuple[LatencyCell, str, str, str]:
        report = build_report(
            rows_of(built),
            business_id=BUSINESS,
            window=WINDOW,
            context=CONTEXT,
            interval=session_latency_interval,
            join=join,
        )
        assert report.design_tags is not None
        cell = by_tag(report.design_tags)["handoff_red_flag"].cell
        main, aggregate = render_markdown(report), render_tag_markdown(tag_file(report))
        return cell, tag_row(main, "handoff_red_flag"), tag_row(aggregate, "handoff_red_flag"), main

    cell, in_report, in_aggregate, main = rendered(censored(2, 4))  # 2 of 20 > 5 %
    assert cell.p95_at_least_bound and cell.interval.status == "computed"
    text = f"{cell.interval.low_ms:.1f} ms to {cell.interval.high_ms:.1f} ms{AT_LEAST_TEXT}"
    assert _interval_text(cell) == text
    assert f"| {text} | 2 |" in in_report and f"| {text} | 2 |" in in_aggregate
    assert f"| {text} | 2 |" in tag_row(main, "all: all")  # the main table's own cell, the same

    cell, in_report, in_aggregate, _ = rendered(censored(2, 1))  # one session: degenerate
    assert cell.interval.status == "degenerate"
    assert f"| degenerate (zero width){AT_LEAST_TEXT} | 2 |" in in_report
    assert f"| degenerate (zero width){AT_LEAST_TEXT} | 2 |" in in_aggregate

    cell, in_report, in_aggregate, _ = rendered(censored(1, 4))  # 1 of 20: not more than 5 %
    assert not cell.p95_at_least_bound and cell.interval.status == "computed"
    assert AT_LEAST_TEXT not in in_report and AT_LEAST_TEXT not in in_aggregate


# ── In the report, and the aggregate a live run folder keeps ───────────────────────────────────


def tagged_report(**kwargs: Any) -> tuple[ReportRows, TagJoin, Any]:
    requests = [
        turn(i, session_n=1 + i % 3, ms=float(100 + i), kind="handoff") for i in range(1, 23)
    ]
    requests.append(confirm(30, session_n=1, ms=12.0))
    rows = rows_of(requests)
    join = joined(*((i, "handoff_asked") for i in range(1, 23)), (30, "confirm"), (31, "reply"))
    report = build_report(
        rows, business_id=BUSINESS, window=WINDOW, context=CONTEXT, join=join, **kwargs
    )
    return rows, join, report


def test_the_report_adds_the_tag_table_only_with_a_join() -> None:
    # The stand-in that raises as H2's stub did: the table's shape without the bootstrap.
    _, _, report = tagged_report(interval=pending_interval)
    plain = build_report(rows_of([]), business_id=BUSINESS, window=WINDOW, context=CONTEXT)

    assert plain.design_tags is None and TAGS_LABEL not in plain.header.labels
    assert plain.header.labels == LABELS
    assert report.header.labels[-1] == TAGS_LABEL
    markdown = render_markdown(report)
    assert "## Latency per scenario design tag (the driver's trace join)" in markdown
    assert "Joined turns: 24 (turn 22, confirm 1, other_route 0, not_found 1)" in markdown
    assert "| handoff_asked | 22 | 22 / 0 / 0 / 0 | 22 requests, 3 sessions |" in markdown
    assert "| confirm | 1 | 0 / 1 / 0 / 0 | 1 requests, 1 sessions |" in markdown
    assert "| reply | 1 | 0 / 0 / 0 / 1 | none found |" in markdown
    assert "pending H2" in markdown
    as_json = json.loads(render_json(report))
    assert as_json["design_tags"]["found"]["not_found"] == 1


def test_the_aggregate_holds_the_header_and_the_table_and_no_id() -> None:
    # The stand-in (no bootstrap); with H2 itself: test_tags_cli.py's H2 test.
    rows, join, report = tagged_report(interval=pending_interval)

    aggregate = tag_file(report)
    files = render_tag_markdown(aggregate) + render_tag_json(aggregate)

    assert aggregate.synthetic is True and aggregate.report_commit == "abc1234"
    assert aggregate.design_tags == report.design_tags
    assert "# Latency per design tag: sunrise-clinic (synthetic)" in files
    ids = identifiers(rows, join)
    assert trace_id(31) in ids and "00000000-0000-0000-0000-000000000001" in ids
    assert "00000000000000000000000000000001" in ids  # a session id without dashes
    assert [i for i in ids if i in files] == []


def test_the_aggregate_needs_a_join() -> None:
    report = build_report(rows_of([]), business_id=BUSINESS, window=WINDOW, context=CONTEXT)

    with pytest.raises(ValueError, match="without a join"):
        tag_file(report)


def test_identifiers_cover_every_table_that_holds_one() -> None:
    rows = rows_of(
        [turn(1, session_n=1, ms=1.0)],
        Planted(
            llm_calls=(llm(trace_id(40), "0.01"), llm(None, "0.01")),
            embedding_calls=(emb(trace_id(41), "0.01"),),
            audits=(audit(trace_id(42)),),
            confirmed=(confirmed(trace_id(43)),),
        ),
    )
    ids = identifiers(rows, TagJoin((TaggedTrace("answer", trace_id(44)),), TAG_ORDER))

    assert {trace_id(n) for n in (1, 40, 41, 42, 43, 44)} <= ids
    assert {s.span_id for s in rows.spans} <= ids
    assert {s.parent_span_id for s in rows.spans if s.parent_span_id} <= ids


def test_identifiers_take_a_session_id_from_the_spans_alone() -> None:
    """A widget turn whose `widget_turns` row was never stored (a failed store writes none): its
    session id is only on the spans, in both forms (mutation M18)."""
    rows = rows_of([turn(1, session_n=7, ms=1.0, with_row=False)])
    assert rows.turns == ()

    ids = identifiers(rows)

    assert {str(session(7)), session(7).hex} <= ids


def test_identifiers_take_a_turn_rows_ids_without_its_spans() -> None:
    """A `widget_turns` row whose trace has no span in the snapshot (created in the window, its
    spans outside it): its trace and session ids, in both forms (mutation M20)."""
    row = TurnRow(
        business_id=BUSINESS,
        session_id=session(8),
        trace_id=trace_id(50),
        kind="answer",
        reason=None,
        answer_outcome="answered",
        channel="web",
        ui_language="en",
    )
    rows = rows_of([], Planted(turns=(row,)))
    assert rows.spans == ()

    ids = identifiers(rows)

    assert {trace_id(50), str(session(8)), session(8).hex} <= ids


def test_a_root_on_the_confirm_route_without_a_join_line_is_not_counted() -> None:
    requests = [confirm(1, session_n=1, ms=5.0), turn(2, session_n=1, ms=7.0)]
    section = section_of(requests, joined((2, "answer")))

    assert section.joined == 1
    assert section.found == {"turn": 1, "confirm": 0, "other_route": 0, "not_found": 0}
    assert by_tag(section)["confirm"].joined == 0 and by_tag(section)["confirm"].cell is None


def test_an_unreadable_join_file_is_refused_without_its_path(tmp_path: Path) -> None:
    path = tmp_path / "trace-join.jsonl"
    path.write_bytes(data(line(1)))
    path.chmod(0)
    try:
        with pytest.raises(JoinFileError) as refused:
            read_join(path, BUSINESS)
    finally:
        path.chmod(0o600)

    assert str(refused.value) == "the --join file cannot be read"


def test_identifiers_take_a_parent_span_id_missing_from_the_snapshot() -> None:
    """A child span whose parent is not in the snapshot (its root outside the window, or dropped
    by the fail-open queue): the parent's id is only on the child (mutation N01)."""
    (_, agent_span) = turn(1, session_n=1, ms=1.0).spans
    orphan = replace(agent_span, parent_span_id=span_id(999))
    rows = rows_of([Built(trace=trace_id(1), spans=(orphan,))])
    assert all(s.span_id != span_id(999) for s in rows.spans)

    assert span_id(999) in identifiers(rows)


def test_the_aggregate_keeps_its_own_labels_and_the_windows_trace_completeness() -> None:
    """The committed file states the drops that may have thinned a tag (diego 1), and only the
    labels that hold for it: none about cost or totals, the interval's only when asked."""
    requests = [turn(i, session_n=1, ms=float(i), lost_records=1 if i == 2 else 0) for i in (1, 2)]
    orphan = Built(trace=trace_id(9), spans=(child(9, 1, "agent_turn", {}),))  # no root
    rows = rows_of([*requests, orphan], Planted(drops=(drop("queue_full", 3),)))
    join = joined((1, "answer"), (2, "answer"))

    def aggregate_of(**kwargs: Any) -> Any:
        report = build_report(
            rows, business_id=BUSINESS, window=WINDOW, context=CONTEXT, join=join, **kwargs
        )
        return report, tag_file(report)

    report, aggregate = aggregate_of(interval=pending_interval)  # asked for, by the stand-in
    complete = aggregate.completeness
    assert complete.traces == report.traffic.traces
    assert complete.complete_traces == report.traffic.complete_traces
    assert (complete.records_dropped, complete.spans_dropped) == (1, 0)
    assert complete.drops == report.traffic.drops == {"queue_full": 3}
    assert complete.malformed_traces == report.traffic.malformed_traces == 1
    assert aggregate.labels == TAG_FILE_LABELS
    for label in (BOUNDS_LABEL, WINDOW_LABEL):
        assert label in report.header.labels and label not in aggregate.labels
    assert INTERVAL_LABEL not in aggregate_of()[1].labels
    markdown = render_tag_markdown(aggregate)
    assert COMPLETENESS_NOTE in markdown
    assert f"| Traces complete | {_share(complete.complete_traces)} |" in markdown
    assert "| Spans / records dropped inside traces | 0 / 1 |" in markdown
    assert "| Stored drops overlapping the window | queue_full 3 requests |" in markdown
    assert json.loads(render_tag_json(aggregate))["completeness"]["drops"] == {"queue_full": 3}
