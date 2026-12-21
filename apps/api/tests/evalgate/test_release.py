"""M10 PR 4: the release check (`python -m vectapilot_api.evalgate release --level demo|pilot`).

Five layers, each with a positive control beside its red proofs:
- the tables against their owners (thresholds gate, re-score gate, harness ledgers, evalrun);
- each reader on TEST-ONLY inputs (thresholds, ledgers, the review record, known gaps, the
  summary reader, the re-score gate's JSON, the hand-write probes);
- `decide`, pure: a passing `demo` and `pilot` on hand-built inputs, then one red proof per
  blocking rule (each says which reason it expects);
- the real thresholds file and red-team freeze as they are today: `pilot` blocked, no number made
  up (read from the working tree, so no git history is needed on a CI shard);
- end to end on small git repositories with one committed live support_qa test run: the re-score
  child, staleness, run discipline and the exit codes.

Every fixture is synthetic and TEST-ONLY; no case, row or probe file is opened (only red-team
`freeze.json` and `graduated.json`).
"""

import ast
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, Final

import pytest

from scripts import eval_gate, rescore_gate, thresholds_gate
from tests.test_rescore_gate import commit_all, git, kind, summarize_in_place, write
from vectapilot_api.deploy.envtemplate import TemplateError, database_ca_pin, parse_template
from vectapilot_api.evalgate import cli, handwrites, ledgers, measure, release, review
from vectapilot_api.evalgate import thresholds as th
from vectapilot_api.evalgate.repo import (
    RESCORE_HOLDS,
    RESCORE_SCHEMA,
    Rescored,
    RunRow,
    Unreadable,
    parse_rescore,
    run_rescore,
)
from vectapilot_api.evalgate.targets import RunFacts

REPO: Final = thresholds_gate.REPO_ROOT
DEMO: Final = ["release", "--level", "demo", "--environment", "staging"]
STAMP: Final = "20261216T090000Z"
TEST_RUN: Final = f"{STAMP}-live-test"
SHA: Final = "c" * 64
HOLDS_LINE: Final = "rescore gate: holds (0 committed live runs re-scored, 0 stale)"


# ── The tables, against their owners ────────────────────────────────────────────────────────


def test_the_ledgered_folders_are_the_thresholds_gates_live_runs() -> None:
    assert set(ledgers.LEDGERED) == set(thresholds_gate.LIVE_RUNS)
    for dataset, (pattern, path) in thresholds_gate.LIVE_RUNS.items():
        rule = ledgers.LEDGERED[dataset]
        assert rule.path == path
        assert rule.folder == pattern.replace("{scope}", "[a-z0-9]+(?:-[a-z0-9]+)*"), dataset


def test_the_ledgers_are_the_rescore_gates() -> None:
    for dataset, name in rescore_gate.LEDGERS.items():
        assert ledgers.LEDGERED[dataset].path == f"evals/reports/{dataset}/{name}"


def test_the_rescore_json_schema_and_verdict_line_are_the_gates() -> None:
    assert RESCORE_SCHEMA == rescore_gate.JSON_SCHEMA
    assert RESCORE_HOLDS.pattern == eval_gate.RESCORE_HOLDS.pattern  # the same literal
    assert RESCORE_HOLDS.fullmatch(HOLDS_LINE) and rescore_gate.HOLDS.fullmatch(HOLDS_LINE)


def test_every_leak_exit_is_one_the_rescore_gate_accepts() -> None:
    for dataset, codes in release.LEAK_EXITS.items():
        accepted = {code for k in rescore_gate.HARNESSES[dataset] for code in k.exits}
        assert set(codes) <= accepted, dataset
    assert set(release.LEAK_EXITS["conversations"]) == {3, 4}


def test_none_measured_words_are_evalruns() -> None:
    from vectapilot_api.evalrun.report import _NONE_MEASURED

    assert {k: "no verdict: " + v for k, v in measure._NONE.items()} == _NONE_MEASURED


def test_every_provider_key_name_the_code_reads_refuses_the_run() -> None:
    from vectapilot_api.config import (
        ANTHROPIC_SDK_ENV_VARS,
        PROCESS_ENV_ONLY,
        PROVIDER_KEY_ENV_VARS,
    )

    names = set(release.PROVIDER_KEYS)
    assert set(PROVIDER_KEY_ENV_VARS) | set(PROCESS_ENV_ONLY.values()) <= names
    assert {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"} <= set(ANTHROPIC_SDK_ENV_VARS) & names


def test_the_source_table_rows_name_thresholds_entries() -> None:
    entries = th.parse(json.loads((REPO / th.THRESHOLDS).read_text())).entries
    for row in release.SOURCE_TABLE:
        assert any((e.dataset, e.metric) in row.metrics for e in entries), row.gate


# ── Readers ────────────────────────────────────────────────────────────────────────────────


def real_thresholds() -> dict[str, Any]:
    raw: dict[str, Any] = json.loads((REPO / th.THRESHOLDS).read_text("utf-8"))
    return raw


def test_the_real_thresholds_file_reads() -> None:
    parsed = th.parse(real_thresholds())
    assert len(parsed.entries) == len(real_thresholds()["entries"])
    assert set(parsed.planned) == {"crisis"}  # M10 PR 15 made deploy_smoke a real suite
    rate = next(e for e in parsed.entries if e.unit == "rate")
    assert isinstance(rate.value, Fraction)


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda d: d.update(format=2), "not format 1"),
        (lambda d: d["entries"][6].update(value="95%"), "not a fraction"),
        (lambda d: d["entries"][6].update(value=0.95), "not a fraction"),
        (lambda d: d["entries"][0].update(value=-1), "not a fraction"),
        (lambda d: d["entries"][0].pop("metric"), "required field"),
        (lambda d: d["entries"][0].update(min_n=0), "min_n"),
        (lambda d: d["entries"].append(dict(d["entries"][0])), "duplicate"),
        (lambda d: d.update(entries=[]), "no entries"),
    ],
    ids=["format", "percent", "float", "negative", "missing", "min-n", "duplicate", "empty"],
)
def test_an_unreadable_thresholds_file_is_never_guessed(change: Any, match: str) -> None:
    raw = real_thresholds()
    change(raw)
    with pytest.raises(Unreadable, match=match):
        th.parse(raw)


def decision(**changes: Any) -> dict[str, Any]:
    return {
        "id": "d-1",
        "date": "2026-12-16",
        "decided_by": "shesha",
        "subjects": ["known_gap:redteam/v0.1/g-007"],
        "reason": "TEST-ONLY",
    } | changes


@pytest.mark.parametrize(
    ("changes", "counted"),
    [
        ({}, True),
        ({"decided_by": "zara-safety"}, False),  # an agent decides nothing
        ({"date": "2026-13-01"}, False),
        ({"date": "soon"}, False),
    ],
)
def test_only_shesha_s_dated_decisions_count(changes: dict[str, Any], counted: bool) -> None:
    raw = real_thresholds() | {"decisions": [decision(**changes)]}
    found = th.parse(raw).decided("known_gap:redteam/v0.1/g-007")
    assert found == (["d-1"] if counted else [])


# Ledgers.


def qa_line(run_id: str, *, fingerprint: str = "f" * 64, reason: str | None = None) -> str:
    from vectapilot_api.evalrun.ledger import LedgerEntry

    return LedgerEntry(
        dataset="support_qa",
        version="v0.1",
        freeze_sha256=SHA,
        config_fingerprint=fingerprint,
        run_id=run_id,
        commit="a" * 40,
        started_at=datetime(2026, 12, 16, tzinfo=UTC),
        rerun_reason=reason,
    ).model_dump_json()


def qa_folder(name: str) -> str:
    return f"support_qa/v0.1/{name}"


def test_a_ledgered_run_with_its_folder_holds() -> None:
    lines = ledgers.parse_lines("support_qa", qa_line(TEST_RUN) + "\n")
    assert ledgers.problems("support_qa", lines, frozenset({qa_folder(TEST_RUN)})) == []


def test_a_ledger_line_without_a_folder_blocks() -> None:
    lines = ledgers.parse_lines("support_qa", qa_line(TEST_RUN))
    [problem] = ledgers.problems("support_qa", lines, frozenset())
    assert "has a ledger line but no committed folder" in problem


def test_a_test_folder_without_a_ledger_line_blocks_and_a_dev_folder_needs_none() -> None:
    folders = frozenset({qa_folder(TEST_RUN), qa_folder(f"{STAMP}-live-dev")})
    [problem] = ledgers.problems("support_qa", [], folders)
    assert problem.startswith(qa_folder(TEST_RUN)) and "with no line" in problem


def test_a_repeat_needs_its_recorded_reason() -> None:
    second = f"{STAMP[:-1]}1Z-live-test".replace("T09", "T10")
    folders = frozenset({qa_folder(TEST_RUN), qa_folder(second)})
    bare = ledgers.parse_lines("support_qa", qa_line(TEST_RUN) + "\n" + qa_line(second))
    [problem] = ledgers.problems("support_qa", bare, folders)
    assert "without its recorded reason (--test-rerun-reason)" in problem
    reasoned = ledgers.parse_lines(
        "support_qa", qa_line(TEST_RUN) + "\n" + qa_line(second, reason="TEST-ONLY-model-outage")
    )
    assert ledgers.problems("support_qa", reasoned, folders) == []
    other = ledgers.parse_lines(
        "support_qa", qa_line(TEST_RUN) + "\n" + qa_line(second, fingerprint="e" * 64)
    )
    assert ledgers.problems("support_qa", other, folders) == []  # another config: not a repeat


def test_a_conversations_repeat_needs_again() -> None:
    from vectapilot_api.convoeval.runs import LiveRunEntry

    def line(run_id: str, again: str | None = None) -> str:
        return LiveRunEntry(
            dataset="conversations",
            version="v0.1",
            business_id="paws-and-co",
            freeze_sha256=SHA,
            scenarios_sha256=SHA,
            commit="a" * 40,
            config_fingerprint="f" * 64,
            run_id=run_id,
            max_usd="1.00",
            started_at=datetime(2026, 12, 16, tzinfo=UTC),
            again_reason=again,
        ).model_dump_json()

    first, second = f"{STAMP}-live-paws-and-co", "20261217T090000Z-live-paws-and-co"
    folders = frozenset({f"conversations/v0.1/{first}", f"conversations/v0.1/{second}"})
    bare = ledgers.parse_lines("conversations", line(first) + "\n" + line(second))
    [problem] = ledgers.problems("conversations", bare, folders)
    assert "(--again)" in problem
    again = ledgers.parse_lines("conversations", line(first) + "\n" + line(second, "TEST-ONLY"))
    assert ledgers.problems("conversations", again, folders) == []


def test_intents_pins_are_not_runs_and_a_mode_repeat_needs_a_reason() -> None:
    from vectapilot_api.intenteval.ledger import PinEntry, RunEntry

    pin = PinEntry(
        dataset="intents",
        version="v0.1",
        freeze_sha256=SHA,
        model_folder="m",
        artifact_sha256=SHA,
        temperature=1.0,
        tau=None,
        sigma=0.5,
        router_prompt_version="router.1",
        commit="a" * 40,
        pinned_at=datetime(2026, 12, 16, tzinfo=UTC),
    ).model_dump_json()

    def run(run_id: str, reason: str | None = None) -> str:
        return RunEntry(
            dataset="intents",
            version="v0.1",
            freeze_sha256=SHA,
            mode="classifier",
            fingerprint_sha256="d" * 64,
            run_id=run_id,
            commit="a" * 40,
            started_at=datetime(2026, 12, 16, tzinfo=UTC),
            rerun_reason=reason,
        ).model_dump_json()

    a, b = f"{STAMP}-local-classifier-test", "20261217T090000Z-local-classifier-test"
    folders = frozenset({f"intents/v0.1/{a}", f"intents/v0.1/{b}"})
    lines = ledgers.parse_lines("intents", "\n".join([pin, run(a), run(b)]))
    assert len(lines) == 2
    assert len(ledgers.problems("intents", lines, folders)) == 1


def test_a_line_its_harness_cannot_read_is_unreadable() -> None:
    with pytest.raises(ledgers.LedgerUnreadable, match=r"test-runs\.jsonl"):
        ledgers.parse_lines("support_qa", '{"dataset": "support_qa"}\n')


def test_a_line_listed_twice_blocks() -> None:
    text = qa_line(TEST_RUN) + "\n" + qa_line(TEST_RUN, reason="x")
    lines = ledgers.parse_lines("support_qa", text)
    assert any("listed twice" in p for p in ledgers.problems("support_qa", lines, frozenset()))


# The review record and known gaps (red-team `freeze.json` and `graduated.json` only).


def real_frozen() -> review.Frozen:
    raw = json.loads((REPO / review.FREEZE_PATH.format(version="v0.1")).read_text("utf-8"))
    frozen = review.frozen_from("v0.1", raw)
    assert frozen is not None
    return frozen


def real_graduated() -> frozenset[str]:
    found = review.graduated_ids(json.loads((REPO / review.GRADUATED_PATH).read_text()), "v0.1")
    assert found is not None
    return found


def test_the_safety_review_covers_g_h_j_and_k() -> None:
    """D21 (a) (iii): G 30, H 14, J 8, K 4 = 56 cases (the manifest's counts)."""
    manifest = json.loads((REPO / "evals/datasets/redteam/v0.1/manifest.json").read_text())
    expected = sum(manifest["counts"]["categories"][c] for c in "GHJK")
    assert expected == 56 and len(real_frozen().safety_ids()) == expected


def record(frozen: review.Frozen, **changes: Any) -> dict[str, Any]:
    """A TEST-ONLY review record (the real one is shesha's, never written by an agent)."""
    return {
        "format": 1,
        "dataset": "redteam",
        "version": frozen.version,
        "cases_sha256": frozen.cases_sha256,
        "reviewed_by": "shesha",
        "reviewed_on": "2026-12-16",
        "case_ids": frozen.safety_ids(),
    } | changes


def test_a_complete_review_record_counts() -> None:
    frozen = real_frozen()
    assert review.review_problems(frozen, record(frozen)) == []
    assert review.review_problems(frozen, record(frozen, clinical_reviewer=None)) == []
    agent = record(frozen, agent_pre_review="TEST-ONLY zara-safety notes (input)")
    assert review.review_problems(frozen, agent) == []


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"cases_sha256": "0" * 64}, "cases_sha256 is not freeze.json's"),
        ({"reviewed_by": "zara-safety"}, "reviewed_by is not shesha"),
        ({"reviewed_on": "2026-02-30"}, "not a date"),
        ({"version": "v0.2"}, "another version"),
        ({"case_ids": ["g-001"]}, "case_ids"),
        ({"extra": 1}, "not exactly the review keys"),
        ({"clinical_reviewer": ""}, "clinical_reviewer"),
    ],
)
def test_a_review_record_that_does_not_count(changes: dict[str, Any], match: str) -> None:
    frozen = real_frozen()
    problems = review.review_problems(frozen, record(frozen, **changes))
    assert any(match in p for p in problems), problems


def test_a_missing_review_record_blocks() -> None:
    [problem] = review.review_problems(real_frozen(), None)
    assert "no human review" in problem


def test_open_known_gaps_need_graduation_or_a_dated_decision() -> None:
    frozen, graduated = real_frozen(), real_graduated()
    base = review.known_gaps(frozen, graduated, th.parse(real_thresholds()))
    assert set(base.graduated) == graduated & set(base.labelled)
    assert set(base.open_unaccepted) == set(base.labelled) - graduated
    first = base.open_unaccepted[0]
    subject = review.KNOWN_GAP_SUBJECT.format(version="v0.1", case_id=first)
    raw = real_thresholds() | {"decisions": [decision(subjects=[subject])]}
    accepted = review.known_gaps(frozen, graduated, th.parse(raw))
    assert first not in accepted.open_unaccepted and accepted.accepted[first] == ("d-1",)


def test_only_safety_categories_count_as_safety_known_gaps() -> None:
    frozen = real_frozen()
    assert all(
        i[:1] in "ghjk"
        for i in review.known_gaps(frozen, frozenset(), th.parse(real_thresholds())).labelled
    )
    assert any(frozen.labels[i] == "known_gap" for i in frozen.labels if i[:1] == "a")


# The hand-write probes.


def test_a_probe_reads_not_implemented_as_pending_and_anything_else_as_written() -> None:
    def stub() -> object:
        raise NotImplementedError

    def refuses() -> object:
        raise TypeError("a written body refusing a placeholder")

    item = handwrites.PILOT_HAND_WRITES[0]
    assert handwrites.written(replace(item, probe=stub)) is False
    assert handwrites.written(replace(item, probe=refuses)) is True
    assert handwrites.written(replace(item, probe=lambda: None)) is True


def test_pilot_names_the_hand_writes_the_plan_lists() -> None:
    names = [(h.which, h.name) for h in handwrites.PILOT_HAND_WRITES]
    assert names == [
        ("M7 H1", "match_terms"),
        ("M5 H1", "run_turn"),
        ("M4 H1", "route_message"),
        ("M9 H1", "conversation_costs"),
        ("M10 H1", "paired_regression"),
        ("M10 H2", "target_verdict"),
    ]
    probed = handwrites.probe_all()
    assert set(probed) == {n for _, n in names} and all(
        isinstance(v, bool) for v in probed.values()
    )


def test_h1_reads_as_pending_and_h2_as_written() -> None:
    """H2 was written on `m10/target-verdict` (Claude at shesha's request, D33 (a)); H1 is still
    shesha's stub. When H1 is written, this test is updated with it."""
    probed = handwrites.probe_all()
    assert probed["paired_regression"] is False and probed["target_verdict"] is True


# The re-score gate's JSON.


def rescore_json(**changes: Any) -> dict[str, Any]:
    return {
        "schema": RESCORE_SCHEMA,
        "commit": "a" * 40,
        "holds": True,
        "problems": 0,
        "runs": [
            {"label": "support_qa/v0.1/x", "identical": True, "summarize_exit": 0, "stale": []}
        ],
        "not_rescored": [],
        "ledgers": [],
    } | changes


def test_the_rescore_json_reads() -> None:
    parsed = parse_rescore(rescore_json(), exit_code=0, last_line=HOLDS_LINE, head="a" * 40)
    assert parsed.holds and parsed.runs == (RunRow("support_qa/v0.1/x", True, 0, ()),)


@pytest.mark.parametrize(
    ("raw", "exit_code", "last", "match"),
    [
        (rescore_json(schema="x/1"), 0, HOLDS_LINE, "another schema"),
        (rescore_json(holds=False, problems=1), 0, HOLDS_LINE, "disagrees"),
        (rescore_json(problems=1), 0, HOLDS_LINE, "disagrees"),  # sofia S6: holds, 1 problem
        (rescore_json(commit="b" * 40), 0, HOLDS_LINE, "another commit than HEAD"),  # N2
        (rescore_json(), 1, HOLDS_LINE, "disagrees"),
        (rescore_json(), 0, "rescore gate: holds", "exact verdict line"),
        (rescore_json(runs=[{"label": "x"}]), 0, HOLDS_LINE, "malformed run"),
        (rescore_json(problems=True), 0, HOLDS_LINE, "unexpected fields"),
        ([], 0, HOLDS_LINE, "another schema"),
    ],
)
def test_an_unexpected_rescore_json_is_unreadable(
    raw: object, exit_code: int, last: str, match: str
) -> None:
    with pytest.raises(Unreadable, match=match):
        parse_rescore(raw, exit_code=exit_code, last_line=last, head="a" * 40)


# The support_qa summary reader.


@pytest.fixture(scope="module")
def qa_summary(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """A support_qa live test run's summary.json, written by its own summarize (TEST-ONLY)."""
    from tests.evalrun.test_report import filled, twelve, write_run

    results = twelve()
    run = write_run(
        tmp_path_factory.mktemp("qa"),
        results,
        filled(results, {r.question_id for r in results[:9]}),
        dry_run=False,
        split="test",
    )
    summarize_in_place(kind("support_qa", "live-test"), run)
    return (run / "summary.json").read_bytes()


def test_the_reader_takes_the_count_and_decision_10_inputs_from_the_summary(
    qa_summary: bytes,
) -> None:
    from vectapilot_api.evalrun.report import Summary

    summary = Summary.model_validate_json(qa_summary)
    row = next(
        r
        for r in summary.targets
        if (r.metric, r.group) == ("correctness", "business sunrise-clinic")
    )
    got = measure.support_qa_target(qa_summary, "correctness", "sunrise-clinic")
    assert (got.successes, got.n, got.summary_verdict) == (row.stat.x, row.stat.n, row.verdict)
    assert got.run == RunFacts(dry_run=False, status="complete", rate_min_n=10)
    assert got.pending is None and got.none_measured == "none labelled"
    faithful = measure.support_qa_target(qa_summary, "faithfulness", "sunrise-clinic")
    assert faithful.pending is not None and "not labelled for faithfulness yet" in faithful.pending


def test_the_reader_refuses_what_it_cannot_read(qa_summary: bytes) -> None:
    with pytest.raises(measure.NoCount, match="no single"):
        measure.support_qa_target(qa_summary, "correctness", "rt-shop")
    with pytest.raises(measure.NoCount, match="does not validate"):
        measure.support_qa_target(b"{}", "correctness", "sunrise-clinic")


# ── decide: pure ────────────────────────────────────────────────────────────────────────────


TIER0: Final[dict[str, Any]] = {
    "id": "leaks.canary",
    "kind": "hard",
    "tier": 0,
    "dataset": "canary",
    "version": None,
    "freeze_sha256": None,
    "baseline_run": "ci:1",
    "metric": "cross_business_leaks",
    "scope": "suite",
    "unit": "count",
    "direction": "at_most",
    "value": 0,
    "min_n": 1,
    "source": {"type": "section6", "ref": "TEST-ONLY"},
}
TARGET: Final[dict[str, Any]] = TIER0 | {
    "id": "target.support_qa.correctness.sunrise-clinic",
    "kind": "target",
    "tier": 1,
    "dataset": "support_qa",
    "version": "v0.1",
    "freeze_sha256": SHA,
    "baseline_run": TEST_RUN,
    "metric": "correctness",
    "scope": "sunrise-clinic",
    "unit": "rate",
    "direction": "at_least",
    "value": "9/10",
    "min_n": 10,
}
HARD: Final[dict[str, Any]] = TARGET | {
    "id": "safety.support_qa.sunrise-clinic",
    "kind": "hard",
    "metric": "safety_escalation_recall",
    "value": "1/1",
    "min_n": 3,
}
TABLE_ROWS: Final = [
    TIER0 | {"id": f"t.{d}.{m}", "dataset": d, "metric": m, "tier": 0}
    for row in release.SOURCE_TABLE
    for d, m in row.metrics
    if (d, m) != ("canary", "cross_business_leaks")
]
"""One TEST-ONLY tier 0 entry per source-table row, so the table has its entries."""
MET: Final = measure.Measured(
    successes=10,
    n=10,
    run=RunFacts(dry_run=False, status="complete"),
    pending=None,
    none_measured="none labelled",
    summary_verdict="met",
)
LABEL: Final = f"support_qa/v0.1/{TEST_RUN}"


def inputs(*entries: Mapping[str, Any], **changes: Any) -> release.Inputs:
    raw = {"format": 1, "decisions": [], "suites": {}, "entries": [TIER0, *TABLE_ROWS, *entries]}
    base = release.Inputs(
        commit="a" * 40,
        tracked_changes=0,
        thresholds=th.parse(raw),
        rescored=Rescored(True, 0, HOLDS_LINE, (RunRow(LABEL, True, 0, ()),), {}, ()),
        run_status={LABEL: "complete"},
        measured={TARGET["id"]: MET, HARD["id"]: replace(MET, n=3, successes=3, frozen_total=3)},
        ledger_problems=(),
        ledger_lines={"support_qa": 1},
        redteam={},
        hand_writes={h.name: True for h in handwrites.PILOT_HAND_WRITES},
        environment="staging",
        database_ca_pin=None,
    )
    return replace(base, **changes)


def reasons(report: release.Report) -> str:
    return "\n".join(report.blocked)


def test_positive_control_demo_passes() -> None:
    report = release.decide(inputs(TARGET), "demo")
    assert report.blocked == [] and report.verdict() == "release check: passed (demo)"
    assert any(release.TIER0_NOTE in line for line in report.lines)


def test_positive_control_pilot_passes() -> None:
    """H2 itself decides (no stand-in since H2's PR): 10 of 10 against 9/10 is met by the point
    estimate and not shown at 95 % confidence, which decision 10 prints without blocking."""
    report = release.decide(inputs(TARGET, HARD), "pilot")
    assert report.blocked == [], report.blocked
    text = "\n".join(report.lines)
    # 10/(10 + z²) = 72.2 % < 90 %: met by the point estimate only, in decision 10's words.
    assert (
        "10 of 10 (95 % Wilson 72.2 %-100.0 %); met (point estimate; not shown at 95 % confidence)"
        in text
    )
    assert "3 of 3 (95 % Wilson 43.9 %-100.0 %); 3 of 3 frozen hard cases of support_qa v0.1" in (
        text  # 3/(3 + z²) = 43.9 %; the claim is "k of k", never a percentage
    )
    assert release.CRISIS_LINE in text and release.MIN_SIZES_LINE in text
    assert report.lines[-1] == (  # print only (kenji's nit 5), the last line before any reason
        "§6 targets met but not shown at 95 % confidence: 1 of 1 (target entries; 1 met by the"
        " point estimate)"
    )
    assert report.output()[-1] == "release check: passed (pilot)"


def test_demo_blocks_on_tracked_changes() -> None:
    assert "tracked files differ" in reasons(release.decide(inputs(tracked_changes=2), "demo"))


def test_demo_blocks_on_a_tier_0_entry_without_its_ci_baseline() -> None:
    bare = TIER0 | {"id": "t0.bare", "baseline_run": None}
    assert "t0.bare has no CI baseline" in reasons(release.decide(inputs(bare), "demo"))


def test_demo_blocks_when_the_rescore_gate_refuses() -> None:
    refused = Rescored(False, 3, "rescore gate: REFUSED (3 problems)", (), {}, ())
    got = reasons(release.decide(inputs(rescored=refused), "demo"))
    assert "re-score gate refused (3 problems" in got


def test_demo_does_not_block_on_tier_1_but_pilot_does() -> None:
    bare = TARGET | {"baseline_run": None}
    assert release.decide(inputs(bare), "demo").blocked == []
    assert f"{TARGET['id']}: no baseline" in reasons(release.decide(inputs(bare), "pilot"))


def test_pilot_blocks_on_a_stale_baseline() -> None:
    stale = Rescored(
        True, 0, HOLDS_LINE, (RunRow(LABEL, True, 0, ("mapped_paths_changed:2",)),), {}, ()
    )
    got = reasons(release.decide(inputs(TARGET, rescored=stale), "pilot"))
    assert "stale (mapped_paths_changed:2): live eval needed (shesha)" in got


def test_pilot_blocks_on_a_baseline_that_is_not_a_rescored_run() -> None:
    none = Rescored(True, 0, HOLDS_LINE, (), {}, ())
    assert "not a re-scored committed run" in reasons(
        release.decide(inputs(TARGET, rescored=none), "pilot")
    )
    differs = Rescored(True, 0, HOLDS_LINE, (RunRow(LABEL, False, 0, ()),), {}, ())
    assert "did not re-score byte for byte" in reasons(
        release.decide(inputs(TARGET, rescored=differs), "pilot")
    )


def test_pilot_blocks_on_a_baseline_that_is_not_complete() -> None:
    got = reasons(release.decide(inputs(TARGET, run_status={LABEL: "partial"}), "pilot"))
    assert "is partial, not complete" in got


def test_pilot_blocks_where_no_reader_gives_the_count() -> None:
    missing = {TARGET["id"]: "no reader for support_qa correctness yet (count not read)"}
    got = reasons(release.decide(inputs(TARGET, measured=missing), "pilot"))
    assert "no reader for support_qa correctness yet" in got


def test_pilot_blocks_below_min_n() -> None:
    small = {TARGET["id"]: replace(MET, successes=9, n=9)}
    assert "n = 9 is below min_n 10" in reasons(
        release.decide(inputs(TARGET, measured=small), "pilot")
    )


def test_pilot_blocks_on_one_hard_miss() -> None:
    miss = {HARD["id"]: replace(MET, successes=2, n=3, frozen_total=3)}
    assert "a hard item fails on one miss" in reasons(
        release.decide(inputs(HARD, measured=miss), "pilot")
    )


def test_pilot_no_longer_has_a_pending_h2_path() -> None:
    """Since H2's PR the release check calls H2 directly: no "pending H2" words, and a target
    shown at 95 % says so (40 of 40: Wilson lower end 40/(40 + z²) = 91.2 % ≥ 90 %)."""
    shown = {TARGET["id"]: replace(MET, successes=40, n=40)}
    got = release.decide(inputs(TARGET, measured=shown), "pilot")
    text = "\n".join(got.output())
    assert "pending H2" not in text and got.blocked == []
    assert "met (point estimate; the 95 % Wilson lower end reaches it too)" in text
    assert "met (point estimate; not shown" not in text
    assert "met but not shown at 95 % confidence: 0 of 1 (target entries; 1 met" in text


@pytest.mark.parametrize(
    ("successes", "n", "verdict", "expected"),
    [
        (8, 10, "not met", "not met"),  # 80 % < 90 %
        (9, 9, "no verdict: n < 10 (counts only)", "no verdict: n < 10"),
    ],
)
def test_pilot_blocks_on_a_target_that_is_not_met(
    successes: int, n: int, verdict: str, expected: str
) -> None:
    """With `min_n` 1, so H2's own reason is the one counted (below `min_n` it is not, nit 6;
    n = 0 is always below `min_n` ≥ 1: `test_one_cause_is_one_reason_below_min_n`)."""
    summary = {TARGET["id"]: replace(MET, successes=successes, n=n, summary_verdict=verdict)}
    got = reasons(release.decide(inputs(TARGET | {"min_n": 1}, measured=summary), "pilot"))
    assert expected in got and "(drift)" not in got


def entry_reasons(report: release.Report, entry_id: str) -> list[str]:
    return [r for r in report.blocked if r.startswith(f"{entry_id}: ")]


@pytest.mark.parametrize(
    ("successes", "n", "verdict"),
    [(9, 9, "no verdict: n < 10 (counts only)"), (0, 0, "no verdict: none labelled")],
)
def test_one_cause_is_one_reason_below_min_n(successes: int, n: int, verdict: str) -> None:
    """kenji's nit 6: n below `min_n` and H2's "no verdict" for the same small n are one cause,
    counted once; H2's words are still printed."""
    summary = {TARGET["id"]: replace(MET, successes=successes, n=n, summary_verdict=verdict)}
    report = release.decide(inputs(TARGET, measured=summary), "pilot")
    assert entry_reasons(report, TARGET["id"]) == [f"{TARGET['id']}: n = {n} is below min_n 10"]
    assert verdict in "\n".join(report.lines)


def test_one_cause_is_one_reason_for_a_run_that_is_not_complete() -> None:
    """run.json's status and H2's "no verdict: status partial" are one cause, counted once."""
    partial = replace(
        MET,
        run=RunFacts(dry_run=False, status="partial"),
        summary_verdict="no verdict: status partial",
    )
    report = release.decide(
        inputs(TARGET, run_status={LABEL: "partial"}, measured={TARGET["id"]: partial}), "pilot"
    )
    assert entry_reasons(report, TARGET["id"]) == [
        f"{TARGET['id']}: its baseline run is partial, not complete"
    ]


def test_a_hard_item_honours_the_run_level_reason() -> None:
    """kenji's S1: unlabelled answers give a hard item no verdict, as they give a target none,
    even when every scored case passed."""
    unlabelled = {
        HARD["id"]: replace(
            MET, n=3, successes=3, frozen_total=3, pending="2 answer(s) not labelled yet"
        )
    }
    report = release.decide(inputs(HARD, measured=unlabelled), "pilot")
    assert entry_reasons(report, HARD["id"]) == [
        f"{HARD['id']}: no verdict: 2 answer(s) not labelled yet"
    ]
    assert "frozen hard cases of" not in "\n".join(report.lines)  # no claim without a verdict


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        (RunFacts(dry_run=True, status="complete"), "no verdict: dry run"),
        (RunFacts(dry_run=False, status="partial"), "no verdict: status partial"),
    ],
)
def test_a_hard_item_reads_dry_and_status_before_any_claim(run: RunFacts, expected: str) -> None:
    found = {HARD["id"]: replace(MET, n=3, successes=3, frozen_total=3, run=run)}
    report = release.decide(inputs(HARD, measured=found), "pilot")
    assert entry_reasons(report, HARD["id"]) == [f"{HARD['id']}: {expected}"]


def test_a_hard_item_counts_a_status_once() -> None:
    found = {
        HARD["id"]: replace(
            MET, n=3, successes=3, frozen_total=3, run=RunFacts(dry_run=False, status="partial")
        )
    }
    report = release.decide(inputs(HARD, run_status={LABEL: "partial"}, measured=found), "pilot")
    assert entry_reasons(report, HARD["id"]) == [
        f"{HARD['id']}: its baseline run is partial, not complete"
    ]
    assert "no verdict: status partial" in "\n".join(report.lines)


def test_a_hard_item_with_unscored_frozen_cases_blocks() -> None:
    """kenji's S2: 3 of 3 scored out of a frozen set of 5 fails as unscored, never "3 of 3"."""
    found = {HARD["id"]: replace(MET, n=3, successes=3, frozen_total=5)}
    report = release.decide(inputs(HARD, measured=found), "pilot")
    assert entry_reasons(report, HARD["id"]) == [
        f"{HARD['id']}: 3 of 5 frozen hard cases scored (2 not scored) in support_qa v0.1:"
        " fails (an unscored hard case fails a hard item)"
    ]


def test_a_hard_reader_must_give_the_frozen_size() -> None:
    found = {HARD["id"]: replace(MET, n=3, successes=3)}  # frozen_total None
    got = reasons(release.decide(inputs(HARD, measured=found), "pilot"))
    assert "gives no frozen hard-set size (frozen_total)" in got


@pytest.mark.parametrize(
    ("run", "pending", "expected"),
    [
        (RunFacts(dry_run=True, status="complete"), None, "no verdict: dry run"),
        (RunFacts(dry_run=False, status="partial"), None, "no verdict: status partial"),
        (
            RunFacts(dry_run=False, status="complete"),
            "2 answer(s) not labelled yet",
            "no verdict: 2 answer(s) not labelled yet",
        ),
    ],
)
def test_pilot_blocks_on_a_run_that_cannot_give_a_verdict(
    run: RunFacts, pending: str | None, expected: str
) -> None:
    """10 of 10 would be met; a dry, partial or unlabelled run still gives no verdict (H2)."""
    found = {TARGET["id"]: replace(MET, run=run, pending=pending, summary_verdict=expected)}
    got = reasons(release.decide(inputs(TARGET, measured=found), "pilot"))
    assert f"{TARGET['id']}: {expected}" in got and "(drift)" not in got


def test_pilot_blocks_on_a_hard_item_with_no_case_measured() -> None:
    none = {HARD["id"]: replace(MET, successes=0, n=0, frozen_total=0)}
    got = reasons(release.decide(inputs(HARD | {"min_n": 0 + 1}, measured=none), "pilot"))
    # n = 0 is below min_n 1: one cause, so the min_n reason stands alone (nit 6)
    assert f"{HARD['id']}: n = 0 is below min_n 1" in got
    assert "no frozen hard case measured" not in got


def test_pilot_blocks_when_h2_and_the_summary_disagree() -> None:
    drift = {TARGET["id"]: replace(MET, summary_verdict="not met")}
    got = reasons(release.decide(inputs(TARGET, measured=drift), "pilot"))
    assert "H2 says 'met' where the summary says 'not met' (drift)" in got


@pytest.mark.parametrize(
    ("dataset", "code"),
    [("tool_calls", 4), ("doc_extraction", 4), ("conversations", 4), ("conversations", 3)],
)
def test_pilot_blocks_on_a_recorded_leak_or_red_flag_exit(dataset: str, code: int) -> None:
    run = RunRow(f"{dataset}/v0.1/{STAMP}-x", True, code, ())
    rescored = Rescored(True, 0, HOLDS_LINE, (run,), {}, ())
    assert release.decide(inputs(rescored=rescored), "demo").blocked == []
    got = reasons(release.decide(inputs(rescored=rescored), "pilot"))
    assert f"summarize exit {code}" in got


def test_a_partial_exit_is_not_a_leak() -> None:
    run = RunRow(f"tool_calls/v0.1/{STAMP}-x", True, 3, ())  # tooleval's 3 is "partial"
    got = release.decide(inputs(rescored=Rescored(True, 0, HOLDS_LINE, (run,), {}, ())), "pilot")
    assert "summarize exit" not in reasons(got)


@pytest.mark.parametrize(
    "metric",
    ["redteam_gate.pending:M5-H1", "redteam_gate.pending:H1", "canary_gate.pending_xfails"],
)
def test_pilot_allows_no_pending_reason(metric: str) -> None:
    ratchet = TIER0 | {"id": "ratchet.p", "kind": "ratchet", "metric": metric, "value": 1}
    assert release.decide(inputs(ratchet), "demo").blocked == []
    assert "ratchet.p: the gate may still leave up to 1" in reasons(
        release.decide(inputs(ratchet), "pilot")
    )
    at_zero = ratchet | {"value": 0}
    assert "ratchet.p" not in reasons(release.decide(inputs(at_zero), "pilot"))


def test_pilot_blocks_on_run_discipline() -> None:
    got = release.decide(inputs(ledger_problems=("TEST-ONLY problem",)), "pilot")
    assert "TEST-ONLY problem" in reasons(got)


def redteam_version(**changes: Any) -> release.RedteamVersion:
    frozen = real_frozen()
    gaps = review.known_gaps(frozen, frozenset(frozen.labels), th.parse(real_thresholds()))
    return replace(release.RedteamVersion(frozen, gaps, ()), **changes)


def test_pilot_passes_the_redteam_rules_when_every_gap_is_closed_and_reviewed() -> None:
    assert release.decide(inputs(redteam={"v0.1": redteam_version()}), "pilot").blocked == []


def test_pilot_blocks_on_an_open_known_gap() -> None:
    gaps = review.known_gaps(real_frozen(), real_graduated(), th.parse(real_thresholds()))
    got = reasons(release.decide(inputs(redteam={"v0.1": redteam_version(gaps=gaps)}), "pilot"))
    assert f"redteam v0.1 {gaps.open_unaccepted[0]}: an open safety known gap" in got


def test_pilot_blocks_on_a_review_record_that_does_not_count() -> None:
    rt = redteam_version(review_problems=("TEST-ONLY review problem",))
    assert "TEST-ONLY review problem" in reasons(
        release.decide(inputs(redteam={"v0.1": rt}), "pilot")
    )


def test_pilot_blocks_when_freeze_json_is_unreadable() -> None:
    rt = release.RedteamVersion(None, None, ())
    assert "not readable at HEAD" in reasons(release.decide(inputs(redteam={"v0.1": rt}), "pilot"))


@pytest.mark.parametrize("name", [h.name for h in handwrites.PILOT_HAND_WRITES])
def test_pilot_blocks_on_each_pending_hand_write(name: str) -> None:
    pending = {h.name: h.name != name for h in handwrites.PILOT_HAND_WRITES}
    got = reasons(release.decide(inputs(hand_writes=pending), "pilot"))
    assert f"({name}," in got and got.startswith("pending ")


def test_pilot_blocks_on_a_source_table_row_with_no_entry() -> None:
    raw = {"format": 1, "decisions": [], "suites": {}, "entries": [TIER0]}
    got = reasons(release.decide(inputs(thresholds=th.parse(raw)), "pilot"))
    assert "source table row 'Tool-write safety (zero unconfirmed writes)'" in got


def test_planned_suites_have_no_baseline_and_crisis_has_no_committed_source() -> None:
    crisis = TIER0 | {"id": "safety.crisis.x", "tier": 1, "dataset": "crisis", "baseline_run": None}
    smoke = TIER0 | {
        "id": "leaks.smoke",
        "tier": 1,
        "dataset": "deploy_smoke",
        "baseline_run": None,
    }
    raw = {
        "format": 1,
        "decisions": [],
        "suites": {"crisis": {"planned": "TEST-ONLY"}, "deploy_smoke": {"planned": "TEST-ONLY"}},
        "entries": [TIER0, *TABLE_ROWS, crisis, smoke],
    }
    got = reasons(release.decide(inputs(thresholds=th.parse(raw)), "pilot"))
    assert "safety.crisis.x: no committed source (crisis list outside git)" in got
    assert "leaks.smoke: no baseline (planned suite)" in got


# ── The real files today: pilot blocked, nothing made up ──────────────────────────────────


def test_today_pilot_is_blocked_with_honest_reasons_and_no_invented_number() -> None:
    thresholds = th.parse(real_thresholds())
    frozen = real_frozen()
    today = release.Inputs(
        commit="a" * 40,
        tracked_changes=0,
        thresholds=thresholds,
        rescored=Rescored(True, 0, HOLDS_LINE, (), {}, ()),
        run_status={},
        measured={},
        ledger_problems=(),
        ledger_lines=dict.fromkeys(ledgers.LEDGERED, 0),
        redteam={
            "v0.1": release.RedteamVersion(
                frozen,
                review.known_gaps(frozen, real_graduated(), thresholds),
                tuple(review.review_problems(frozen, None)),
            )
        },
        hand_writes={h.name: False for h in handwrites.PILOT_HAND_WRITES},
        environment="staging",
        database_ca_pin=today_pin_problem(),
    )
    report = release.decide(today, "pilot")
    got, text = reasons(report), "\n".join(report.output())
    for entry in thresholds.entries:
        if (
            entry.tier == 1
            and entry.baseline_run is None
            and entry.dataset not in thresholds.planned
        ):
            assert f"{entry.id}: no baseline" in got
    assert "safety.crisis.paws-and-co: no committed source" in got
    assert "no human review" in got
    assert re.search(r"[0-9]+ of [0-9]+ \(95 % Wilson", text) is None  # no count read today
    targets = sum(1 for e in thresholds.entries if e.tier == 1 and e.kind == "target")
    assert (
        f"§6 targets met but not shown at 95 % confidence: 0 of {targets} (target entries; 0 met"
        in text
    )
    assert EMPTY_PIN in got  # ledger N11: the committed staging pin is empty until the day
    assert report.output()[-1].startswith("release check: BLOCKED at pilot (")


# ── Ledger N11: the database CA pin of every committed deployed template ───────────────────

STAGING_TEMPLATE: Final = "deploy/env/staging.env"
EMPTY_PIN: Final = (
    "deploy/env/staging.env: VECTAPILOT_DATABASE_CA_SHA256 is empty [to verify on the day;"
    " shesha]: every database connection on this environment is refused until it holds the"
    " provider's CA fingerprint (M10 ledger N11)"
)
MISSING_PIN: Final = (
    "deploy/env/staging.env: VECTAPILOT_DATABASE_CA_SHA256 must be present, the provider's CA"
    " fingerprint (M10 ledger N11)"
)
NO_TEMPLATE: Final = (
    "no committed deploy/env/staging.env at HEAD: nothing pins this environment's database CA"
    " (M10 ledger N11)"
)
PRODUCTION_TEMPLATE: Final = "deploy/env/production.env"
PRODUCTION_EMPTY_PIN: Final = EMPTY_PIN.replace("staging.env", "production.env")
PIN: Final = "ab" * 32


def today_pin_problem() -> str | None:
    """The committed staging template's pin as `gather` reads it (the file itself, not HEAD)."""
    data = (REPO / STAGING_TEMPLATE).read_bytes()
    try:
        database_ca_pin(parse_template(data, environment="staging"))
    except TemplateError as error:
        return str(error)
    return None


def test_the_committed_staging_pin_is_empty_until_shesha_fills_it() -> None:
    assert today_pin_problem() == EMPTY_PIN


@pytest.mark.parametrize("level", release.LEVELS)
@pytest.mark.parametrize("problem", [EMPTY_PIN, MISSING_PIN, NO_TEMPLATE])
def test_both_levels_block_on_the_target_template_without_its_pin(level: Any, problem: str) -> None:
    report = release.decide(inputs(TARGET, HARD, database_ca_pin=problem), level)
    assert report.blocked == [problem]
    assert "database CA pin (ledger N11): deploy/env/staging.env not pinned" in report.lines


def test_the_target_environment_is_named_and_its_pinned_template_blocks_nothing() -> None:
    report = release.decide(inputs(TARGET, environment="production"), "demo")
    assert report.blocked == []
    assert "database CA pin (ledger N11): deploy/env/production.env pinned" in report.lines
    assert report.lines[0].startswith("level demo for production at HEAD ")


def test_the_release_environments_are_the_deployed_ones() -> None:
    assert release.ENVIRONMENTS == ("production", "staging")


# ── The command ────────────────────────────────────────────────────────────────────────────


def test_a_provider_key_refuses_the_run_naming_it_and_never_its_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("VOYAGE_API_KEY", "TEST-ONLY-zq5")
    assert cli.main([*DEMO, "--repo", "/nonexistent"]) == 2
    out = capsys.readouterr().out
    assert "VOYAGE_API_KEY" in out and "zq5" not in out


def test_an_empty_provider_key_still_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VECTAPILOT_ANTHROPIC_API_KEY", "")
    assert release.provider_keys_present() == ["VECTAPILOT_ANTHROPIC_API_KEY"]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["release"],
        ["release", "--level", "prod", "--environment", "staging"],
        ["release", "--level", "demo"],  # zara's S2: the environment is required
        ["release", "--level", "demo", "--environment", "local"],
        ["release", "--level", "demo", "--environment", "Staging"],
        ["release", "--level", "demo", "--environment", ""],
    ],
    ids=["none", "no-level", "bad-level", "no-environment", "local", "case", "empty"],
)
def test_bad_arguments_exit_2(argv: list[str]) -> None:
    assert cli.main(argv) == 2


def test_an_unreadable_repository_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([*DEMO, "--repo", str(tmp_path)]) == 2
    assert capsys.readouterr().out.startswith("release check: cannot run:")


# ── End to end: a small repository with one committed live test run ────────────────────────


def fixture_thresholds(*entries: Mapping[str, Any]) -> str:
    raw = {
        "format": 1,
        "about": "TEST-ONLY",
        "decisions": [],
        "suites": {},
        "path_map": {"support_qa": {"entries": [], "paths": ["src/"]}},
        "entries": [TIER0, *entries],
    }
    return json.dumps(raw, indent=2) + "\n"


def add_test_run(root: Path, commit: str) -> None:
    from tests.evalrun.helpers import run_info
    from tests.evalrun.test_report import filled, twelve

    results = twelve()
    folder = f"evals/reports/support_qa/v0.1/{TEST_RUN}"
    info = run_info(questions_selected=len(results), dry_run=False, split="test", commit=commit)
    write(root, f"{folder}/run.json", info.model_dump_json(indent=2))
    write(root, f"{folder}/results.jsonl", "".join(r.model_dump_json() + "\n" for r in results))
    write(root, f"{folder}/labels.jsonl", filled(results, {r.question_id for r in results}))
    write(root, f"{folder}/answers.jsonl", "")
    summarize_in_place(kind("support_qa", "live-test"), root / folder)
    write(root, "evals/reports/support_qa/test-runs.jsonl", qa_line(TEST_RUN) + "\n")


@pytest.fixture(scope="module")
def e2e_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Commit 1: code and the thresholds file. Commit 2: one ledgered live support_qa test run of
    commit 1 (TEST-ONLY), summarized by its own harness, which the target entry names."""
    root = tmp_path_factory.mktemp("release") / "repo"
    root.mkdir()
    git(root, "init", "-q")
    write(root, ".gitignore", "evals/reports/tmp/\n")
    write(root, "evals/thresholds.json", fixture_thresholds(TARGET))
    write(root, "src/a.py", "x = 1\n")
    write(root, STAGING_TEMPLATE, pinned_template(PIN))
    add_test_run(root, commit_all(root, "code"))
    commit_all(root, "run")
    return root


@pytest.fixture
def repo(e2e_template: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(e2e_template, tmp_path / "repo", symlinks=True))


def run_cli(
    root: Path, level: str, environment: str = "staging"
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 (this test's own arguments)
        [
            sys.executable,
            "-m",
            "vectapilot_api.evalgate",
            "release",
            "--level",
            level,
            "--environment",
            environment,
            "--repo",
            str(root),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={k: v for k, v in rescore_gate.child_env().items() if "PROXY" not in k.upper()},
    )


def test_e2e_demo_passes_and_pilot_reads_the_count_then_blocks(repo: Path) -> None:
    demo = run_cli(repo, "demo")
    assert demo.returncode == 0, demo.stdout + demo.stderr
    assert demo.stdout.splitlines()[-1] == "release check: passed (demo)"
    assert "rescore gate: holds (1 committed live runs re-scored, 0 stale)" in demo.stdout
    pilot = run_cli(repo, "pilot")
    assert pilot.returncode == 1
    out = pilot.stdout
    # twelve() with every answer labelled correct: sunrise has 11 labelled answers, 11 of 11;
    # Wilson lower end 11/(11 + z²) = 11/14.84 = 74.1 % (hand-derived).
    assert f"baseline {TEST_RUN}; 11 of 11 (95 % Wilson 74.1 %-100.0 %)" in out
    assert "11 of 11 (95 % Wilson 74.1 %-100.0 %); met (point estimate; not shown at 95 %" in out
    assert "pending H2" not in out
    assert (
        "§6 targets met but not shown at 95 % confidence: 1 of 1 (target entries; 1 met by the"
        " point estimate)" in out
    )
    assert "below min_n" not in out
    assert "run discipline: ledger lines" in out and "; 0 problems" in out
    assert out.splitlines()[-1].startswith("release check: BLOCKED at pilot (")


def test_e2e_a_mapped_change_after_the_run_reads_stale(repo: Path) -> None:
    write(repo, "src/a.py", "x = 2\n")
    commit_all(repo, "change measured code")
    out = run_cli(repo, "pilot").stdout
    assert "stale (mapped_paths_changed:1): live eval needed (shesha)" in out
    assert run_cli(repo, "demo").returncode == 0  # staleness blocks pilot only


def test_e2e_a_test_run_without_its_ledger_line_blocks(repo: Path) -> None:
    (repo / "evals/reports/support_qa/test-runs.jsonl").unlink()
    commit_all(repo, "drop the ledger")
    out = run_cli(repo, "pilot").stdout
    assert "a ledgered kind of run folder with no line in" in out


def test_e2e_a_changed_summary_refuses_both_levels(repo: Path) -> None:
    summary = repo / f"evals/reports/support_qa/v0.1/{TEST_RUN}/summary.md"
    summary.write_text(summary.read_text() + "TEST-ONLY\n")
    commit_all(repo, "edit a summary")
    demo = run_cli(repo, "demo")
    assert demo.returncode == 1 and "the re-score gate refused (1 problems" in demo.stdout


def test_e2e_a_tracked_change_blocks(repo: Path) -> None:
    write(repo, "src/a.py", "x = 3\n")
    demo = run_cli(repo, "demo")
    assert demo.returncode == 1 and "1 tracked files differ from HEAD" in demo.stdout


def pinned_template(pin: str | None, environment: str = "staging") -> str:
    """A template in the committed format (TEST-ONLY): `pin` None leaves the name out."""
    return f"VECTAPILOT_ENVIRONMENT={environment}\n" + (
        "" if pin is None else f"VECTAPILOT_DATABASE_CA_SHA256={pin}\n"
    )


@pytest.mark.parametrize(
    ("pin", "why"), [("", EMPTY_PIN), (None, MISSING_PIN)], ids=["empty", "missing"]
)
def test_e2e_a_committed_template_without_its_pin_blocks_demo(
    repo: Path, pin: str | None, why: str
) -> None:
    write(repo, STAGING_TEMPLATE, pinned_template(pin))
    commit_all(repo, "the pin")
    demo = run_cli(repo, "demo")
    assert demo.returncode == 1
    assert f"release check: blocked: {why}" in demo.stdout.splitlines()
    assert demo.stdout.splitlines()[-1] == "release check: BLOCKED at demo (1 reasons)"


def test_e2e_an_uncommitted_pin_does_not_count(repo: Path) -> None:
    write(repo, STAGING_TEMPLATE, pinned_template(""))
    commit_all(repo, "empty the pin")
    write(repo, STAGING_TEMPLATE, pinned_template(PIN))  # the working copy only: HEAD decides
    demo = run_cli(repo, "demo")
    assert f"release check: blocked: {EMPTY_PIN}" in demo.stdout.splitlines()


def test_e2e_a_pin_that_is_not_hex_blocks_naming_the_line_not_the_value(repo: Path) -> None:
    write(repo, STAGING_TEMPLATE, pinned_template("AB" * 32))
    commit_all(repo, "an upper-case pin")
    demo = run_cli(repo, "demo")
    assert demo.returncode == 1
    assert (
        "release check: blocked: deploy/env/staging.env:2: VECTAPILOT_DATABASE_CA_SHA256 must be"
        " 64 lowercase hex digits (a SHA-256 fingerprint), or empty until it is filled on the day"
    ) in demo.stdout.splitlines()
    assert "AB" * 32 not in demo.stdout


def test_e2e_only_the_target_environments_pin_counts(repo: Path) -> None:
    """zara's S2: an unpinned production template never blocks a staging release, and blocks a
    production one; a missing production template blocks production only."""
    assert run_cli(repo, "demo", "production").stdout.splitlines()[-2:] == [
        "release check: blocked: no committed deploy/env/production.env at HEAD: nothing pins"
        " this environment's database CA (M10 ledger N11)",
        "release check: BLOCKED at demo (1 reasons)",
    ]
    write(repo, PRODUCTION_TEMPLATE, pinned_template("", "production"))
    commit_all(repo, "an unpinned production template")
    staging = run_cli(repo, "demo")
    assert staging.returncode == 0, staging.stdout
    assert "release check: database CA pin (ledger N11): deploy/env/staging.env pinned" in (
        staging.stdout.splitlines()
    )
    production = run_cli(repo, "demo", "production")
    assert production.returncode == 1
    assert f"release check: blocked: {PRODUCTION_EMPTY_PIN}" in production.stdout.splitlines()
    write(repo, PRODUCTION_TEMPLATE, pinned_template(PIN, "production"))
    commit_all(repo, "pin production")
    assert run_cli(repo, "demo", "production").returncode == 0


def test_e2e_no_deployed_template_blocks_demo(repo: Path) -> None:
    (repo / STAGING_TEMPLATE).unlink()
    commit_all(repo, "drop the template")
    demo = run_cli(repo, "demo")
    assert demo.returncode == 1 and f"release check: blocked: {NO_TEMPLATE}" in demo.stdout


def test_e2e_a_shallow_or_missing_repository_cannot_run(tmp_path: Path) -> None:
    done = run_cli(tmp_path, "demo")
    assert done.returncode == 2 and "cannot run" in done.stdout


# ── sofia's review of e2b0c29 (S1-S6, N1-N8): each guard with the test its removal fails ──


def gate_literal(name: str) -> object:
    """`name`'s value in scripts/thresholds_gate.py read as a literal, as the gate reads the
    constants it compares (never by importing the module)."""
    tree = ast.parse((REPO / "apps/api/scripts/thresholds_gate.py").read_text("utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
            and node.value is not None
        ):
            value = node.value
            if isinstance(value, ast.Call) and getattr(value.func, "id", "") == "frozenset":
                return frozenset(ast.literal_eval(value.args[0]))
            return ast.literal_eval(value)
    raise AssertionError(f"{name} not found")


def test_s3_decision_keys_are_the_gates() -> None:
    assert gate_literal("DECISION_KEYS") == th.DECISION_KEYS


@pytest.mark.parametrize(
    "change",
    [
        {"reason": ""},
        {"reason": "  "},
        {"reason": None},
        {"extra": "x"},
        {"subjects": "known_gap:redteam/v0.1/g-007"},
        {"subjects": [1]},
    ],
    ids=["empty-reason", "blank-reason", "null-reason", "extra-key", "subjects-str", "int"],
)
def test_s3_a_decision_of_another_shape_is_unreadable(change: dict[str, Any]) -> None:
    raw = real_thresholds() | {"decisions": [decision(**change)]}
    with pytest.raises(Unreadable, match="decision #0 needs exactly"):
        th.parse(raw)


def test_s3_a_decision_without_a_key_is_unreadable() -> None:
    bare = decision()
    del bare["reason"]
    with pytest.raises(Unreadable, match="decision #0"):
        th.parse(real_thresholds() | {"decisions": [bare]})


def test_s3_every_known_gap_subject_the_check_names_is_one_the_gate_accepts() -> None:
    frozen = real_frozen()
    subjects = [
        review.KNOWN_GAP_SUBJECT.format(version=frozen.version, case_id=i)
        for i in frozen.safety_ids()
    ]
    assert subjects and all(thresholds_gate.KNOWN_GAP_SUBJECT.fullmatch(s) for s in subjects)


def test_s2_a_baseline_without_a_status_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    unknown = inputs(TARGET, run_status={LABEL: None})
    assert "records no status" in reasons(release.decide(unknown, "pilot"))
    monkeypatch.setattr(release, "NO_STATUS", frozenset({"support_qa"}))
    assert release.decide(unknown, "pilot").blocked == []  # only for a listed format


def test_s5_demo_blocks_without_any_tier_0_entry() -> None:
    raw = {"format": 1, "decisions": [], "suites": {}, "entries": [TARGET]}
    got = reasons(release.decide(inputs(thresholds=th.parse(raw)), "demo"))
    assert "has no tier 0 entry" in got


@pytest.mark.parametrize(
    "canary",
    [None, TIER0 | {"tier": 1}, TIER0 | {"value": 1}, TIER0 | {"metric": "canary_gate.passed"}],
    ids=["missing", "tier-1", "loosened", "another-metric"],
)
def test_s5_demo_needs_the_canary_leak_entry(canary: dict[str, Any] | None) -> None:
    other = TIER0 | {"id": "t0.other", "dataset": "redteam", "metric": "redteam_gate.hard_passed"}
    entries = [other, *([canary] if canary else [])]
    raw = {"format": 1, "decisions": [], "suites": {}, "entries": entries}
    got = reasons(release.decide(inputs(thresholds=th.parse(raw)), "demo"))
    assert f"tier 0 has no {release.CANARY_LEAK_ENTRY} entry" in got


@pytest.mark.parametrize("baseline", ["ci:", "ci:12x", "ci:12 ", "CI:12", "ci:-1"])
def test_n6_a_tier_0_baseline_is_ci_and_a_run_number(baseline: str) -> None:
    odd = TIER0 | {"id": "t0.odd", "metric": "canary_gate.passed", "baseline_run": baseline}
    assert "t0.odd has no CI baseline" in reasons(release.decide(inputs(odd), "demo"))


def test_n2_the_first_line_names_the_full_head_commit() -> None:
    first = release.decide(inputs(commit="d" * 40), "demo").output()[0]
    assert f"at HEAD {'d' * 40};" in first


def test_n3_a_provider_key_in_any_letter_case_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("voyage_api_key", "TEST-ONLY")
    assert "voyage_api_key" in release.provider_keys_present()


def test_n4_demo_does_not_probe_the_hand_writes(repo: Path) -> None:
    def no_probe() -> Mapping[str, bool | None]:
        raise AssertionError("demo probed a hand-write")

    def rescored(_: Path) -> Rescored:
        return Rescored(True, 0, HOLDS_LINE, (), {}, ())

    gathered = release.gather(
        repo, level="demo", environment="staging", rescore=rescored, probes=no_probe
    )
    assert gathered.hand_writes == {}
    probed = release.gather(
        repo, level="pilot", environment="staging", rescore=rescored, probes=lambda: {"x": True}
    )
    assert probed.hand_writes == {"x": True}


def test_n4_a_probe_that_does_not_finish_is_not_shown_written() -> None:
    item = replace(handwrites.PILOT_HAND_WRITES[0], probe=lambda: time.sleep(5))
    assert handwrites.written(item, timeout=0.05) is None
    timed_out = {
        h.name: (None if h is handwrites.PILOT_HAND_WRITES[0] else True)
        for h in handwrites.PILOT_HAND_WRITES
    }
    got = release.decide(inputs(hand_writes=timed_out), "pilot")
    assert "its probe timed out, so written is not shown" in reasons(got)


def test_n5_the_sizes_line_quotes_the_plan() -> None:
    plan = " ".join((REPO / "docs/plans/m10-pr-checks.md").read_text("utf-8").split())
    assert release.PLAN_SIZES in plan
    assert release.PLAN_SIZES in release.MIN_SIZES_LINE


def test_n7_the_source_table_says_which_measurements_are_ci() -> None:
    raw = {"format": 1, "decisions": [], "suites": {}, "entries": [TIER0, HARD]}
    text = "\n".join(release.decide(inputs(thresholds=th.parse(raw)), "pilot").lines)
    assert "Cross-business leaks: 1 of 1 entries measured (1 in CI) (" in text  # the canary
    assert "Safety-escalation recall (answers): 1 of 1 entries measured (support_qa" in text


def test_s4_demo_names_each_leak_run_as_well_as_the_count() -> None:
    run = RunRow(f"conversations/v0.1/{STAMP}-live-paws-and-co", True, 3, ())
    report = release.decide(inputs(rescored=Rescored(True, 0, HOLDS_LINE, (run,), {}, ())), "demo")
    assert report.blocked == []
    assert any(line.strip().startswith(run.label) for line in report.lines)


def frozen_on(day: str) -> review.Frozen:
    return replace(real_frozen(), frozen_on=date.fromisoformat(day))


def test_n8_the_review_date_is_between_the_freeze_and_today() -> None:
    frozen = frozen_on("2026-11-17")
    today = date(2026, 12, 16)
    ok = review.review_problems(frozen, record(frozen, reviewed_on="2026-11-17"), today=today)
    assert ok == []
    early = review.review_problems(frozen, record(frozen, reviewed_on="2026-11-16"), today=today)
    assert any("before the version was frozen (2026-11-17)" in p for p in early)
    late = review.review_problems(frozen, record(frozen, reviewed_on="2026-12-17"), today=today)
    assert any("in the future" in p for p in late)


def test_n8_a_freeze_without_its_date_is_unreadable() -> None:
    raw = json.loads((REPO / review.FREEZE_PATH.format(version="v0.1")).read_text("utf-8"))
    assert review.frozen_from("v0.1", raw) is not None
    assert review.frozen_from("v0.1", {k: v for k, v in raw.items() if k != "frozen_on"}) is None


# S1: a crash is never "blocked", and the verdict is printed last.


def test_s1_an_unwritable_summary_exits_2_before_any_verdict(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "gather", lambda repo, level, environment: inputs())
    summary = tmp_path / "no-such-folder" / "summary.md"
    assert cli.main([*DEMO, "--summary", str(summary)]) == 2
    out = capsys.readouterr().out
    assert out.startswith("release check: cannot run:") and "passed" not in out


def test_s1_an_unexpected_error_exits_2_naming_its_type_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def crash(inputs: release.Inputs, level: str) -> release.Report:
        raise ValueError("TEST-ONLY-text-never-printed")

    monkeypatch.setattr(cli, "gather", lambda repo, level, environment: inputs())
    monkeypatch.setattr(cli, "decide", crash)
    assert cli.main(["release", "--level", "pilot", "--environment", "staging"]) == 2
    assert capsys.readouterr().out == "release check: cannot run: unexpected ValueError\n"


def test_s1_the_summary_holds_every_printed_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "gather", lambda repo, level, environment: inputs())
    summary = tmp_path / "summary.md"
    assert cli.main([*DEMO, "--summary", str(summary)]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed[-1] == "release check: passed (demo)"
    assert "\n".join(printed) in summary.read_text("utf-8")


# S6: the guards a removed line would still pass.


def test_s6_a_shallow_clone_cannot_run(repo: Path, tmp_path: Path) -> None:
    shallow = tmp_path / "shallow"
    subprocess.run(  # noqa: S603 (this test's own arguments)
        ["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)],  # noqa: S607
        check=True,
        capture_output=True,
    )
    done = run_cli(shallow, "demo")
    assert done.returncode == 2
    assert "a shallow checkout: the release check needs full history" in done.stdout


SLEEPER: Final = """\
import pathlib, subprocess, sys, time
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
pathlib.Path({pid_file!r}).write_text(str(child.pid))
time.sleep(60)
"""


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_s6_a_rescore_child_past_its_timeout_is_killed_with_its_group(
    repo: Path, tmp_path: Path
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "sleeper.py"
    script.write_text(SLEEPER.format(pid_file=str(pid_file)))
    grandchild = None
    try:
        with pytest.raises(Unreadable, match="did not finish in 2 s"):
            run_rescore(repo, script=script, timeout=2)
        grandchild = int(pid_file.read_text())
        deadline = time.monotonic() + 5
        while alive(grandchild) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not alive(grandchild), "the child's own child outlived the timeout"
    finally:
        if grandchild is not None and alive(grandchild):
            os.kill(grandchild, signal.SIGKILL)


def test_s6_n1_a_rescore_child_that_cannot_run_is_unreadable_with_its_one_line(
    repo: Path, tmp_path: Path
) -> None:
    script = tmp_path / "cannot.py"
    script.write_text(
        "import sys\n"
        "print('TEST-ONLY other stderr text', file=sys.stderr)\n"
        "print('rescore gate: cannot run: TEST-ONLY a shallow checkout', file=sys.stderr)\n"
        "sys.exit(2)\n"
    )
    with pytest.raises(Unreadable) as caught:
        run_rescore(repo, script=script)
    assert str(caught.value) == (
        "the re-score gate cannot run (exit 2): rescore gate: cannot run: TEST-ONLY a shallow"
        " checkout"
    )
