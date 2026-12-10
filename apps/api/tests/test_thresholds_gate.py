"""M10 PR 1: `evals/thresholds.json` and its loosening check (`scripts/thresholds_gate.py`; R9).

Every red proof runs on an overlay of the real repository (`OverlayTree` over the working tree):
the real gate scripts, datasets, canary suite and path map, with one file changed in memory. No
file on disk changes; the frozen red-team files are only ever overlaid, never written.

The plan's six red proofs each have a named test: a loosened entry without a decision, an entry
with no source, a percentage value, a ratchet the wrong way, an added `STANDIN_MISSES` entry and
a lowered `MIN_PERCENT`. Each has a positive control (a dated decision added in the same change,
or the tightening direction) so a check that refuses everything would fail too.
"""

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path
from typing import Any, Final

import pytest

from scripts.thresholds_gate import (
    COVERAGE_GATE,
    GRADUATED,
    PARITY_GATE,
    REDTEAM_GATE,
    REPO_ROOT,
    THRESHOLDS,
    GitTree,
    OverlayTree,
    Unreadable,
    Validator,
    WorkTree,
    canary_ids,
    check,
    import_closure,
    main,
    observe,
    parse_value,
)

REPO: Final = WorkTree(REPO_ROOT)
MAIN_COMMIT: Final = "c8ec176316362bf44347eb697bec37c9a25031cc"
MAIN_CI_RUN: Final = "48483793394"
CANARY_LINE: Final = (
    "canary gate: 359 canary tests passed; 2 xfailed on pending [HAND-WRITE] stubs"
    " (match_terms, run_turn)"
)
"""Main's CI run 48483793394 at c8ec176, the `api (lint, types, tests)` job's log, verbatim."""
REDTEAM_LINE: Final = (
    "redteam gate: 26 hard passed; 0 known gaps still failing as listed; 113 pending"
    " (pending:H1 113); 0 soft scored, 0 over-escalated (ceiling 3)"
)
"""The same run's red-team gate line, verbatim."""
GATES_JSON: Final = "evals/datasets/redteam/v0.1/gates.json"
FREEZE_JSON: Final = "evals/datasets/redteam/v0.1/freeze.json"
LOOSENED: Final = "target.support_qa.correctness.paws-and-co"


def shipped() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads((REPO_ROOT / THRESHOLDS).read_text(encoding="utf-8"))
    return doc


def entry(doc: Mapping[str, Any], ident: str) -> dict[str, Any]:
    found: dict[str, Any] = next(e for e in doc["entries"] if e["id"] == ident)
    return found


def dumped(doc: Mapping[str, Any]) -> bytes:
    return json.dumps(doc, indent=2).encode()


def edited(path: str, old: str, new: str) -> bytes:
    """The real file at `path` with `old` (present exactly once) replaced by `new`."""
    text = (REPO_ROOT / path).read_text(encoding="utf-8")
    assert text.count(old) == 1, (path, old)
    return text.replace(old, new).encode()


def tree(changes: Mapping[str, bytes | None]) -> OverlayTree:
    return OverlayTree(REPO, changes)


def decision(*subjects: str, ident: str = "d-2026-12-10-test") -> dict[str, Any]:
    return {
        "id": ident,
        "date": "2026-12-10",
        "decided_by": "shesha",
        "subjects": list(subjects),
        "reason": "a test decision",
    }


def problems(head: OverlayTree | WorkTree, base: OverlayTree | WorkTree | None = REPO) -> list[str]:
    return check(head, base).problems


def with_doc(doc: Mapping[str, Any], **files: bytes | None) -> OverlayTree:
    return tree({THRESHOLDS: dumped(doc), **files})


# ── The shipped file ────────────────────────────────────────────────────────────────────────


def test_the_shipped_file_holds_against_itself() -> None:
    result = check(REPO, REPO, gate_output=[CANARY_LINE, REDTEAM_LINE], require_ratchets=True)
    assert result.problems == []
    assert "gate files changed against working tree: none" in result.lines


def test_every_tier_1_entry_reads_no_baseline_at_merge() -> None:
    """No live run is committed yet (ADR 0021): update this when shesha commits the first one."""
    validator = Validator(REPO)
    parsed = validator.run(shipped())
    assert validator.problems == []
    tier_1 = [e for e in parsed.entries.values() if e.tier == 1]
    assert tier_1
    assert {e.status for e in tier_1} == {"no_baseline"}
    assert all(e.baseline_run is None for e in tier_1)


def test_every_ratchet_is_copied_from_main_s_gate_output() -> None:
    ratchets = [e for e in shipped()["entries"] if e["kind"] == "ratchet"]
    assert len(ratchets) == 5
    observed = observe([CANARY_LINE, REDTEAM_LINE])
    for item in ratchets:
        source = item["source"]
        assert source["commit"] == MAIN_COMMIT
        assert source["ci_run"] == MAIN_CI_RUN
        assert item["baseline_run"] == f"ci:{MAIN_CI_RUN}"
        assert source["output"] in (CANARY_LINE, REDTEAM_LINE)
        assert observed[item["metric"]] == item["value"]


def test_the_red_team_freeze_hash_is_freeze_json_s() -> None:
    pinned = hashlib.sha256((REPO_ROOT / FREEZE_JSON).read_bytes()).hexdigest()
    for item in shipped()["entries"]:
        if item["dataset"] == "redteam":
            assert item["freeze_sha256"] == pinned
        else:
            assert item["freeze_sha256"] is None  # no other dataset is frozen yet


def test_no_value_is_a_percentage_or_a_float() -> None:
    for item in shipped()["entries"]:
        value = item["value"]
        assert not isinstance(value, float)
        assert "%" not in str(value)
        assert isinstance(value, int) if item["unit"] == "count" else "/" in value


# ── The plan's six red proofs ───────────────────────────────────────────────────────────────


def test_red_proof_a_loosened_entry_without_a_decision_fails() -> None:
    doc = shipped()
    entry(doc, LOOSENED)["value"] = "4/5"
    found = problems(with_doc(doc))
    assert any(p.startswith(f"entry:{LOOSENED}: value 9/10 -> 4/5") for p in found), found

    doc["decisions"].append(decision(f"entry:{LOOSENED}"))
    assert problems(with_doc(doc)) == []


def test_red_proof_a_decision_already_on_base_does_not_cover_a_new_loosening() -> None:
    before = shipped()
    before["decisions"].append(decision(f"entry:{LOOSENED}"))
    after = copy.deepcopy(before)
    entry(after, LOOSENED)["value"] = "4/5"
    found = problems(with_doc(after), with_doc(before))
    assert any(p.startswith(f"entry:{LOOSENED}: value") for p in found), found


@pytest.mark.parametrize(
    "source",
    [None, {}, {"type": "measured"}, {"type": "section6"}, {"type": "section6", "ref": ""}],
    ids=["missing", "empty", "unknown-type", "no-ref", "empty-ref"],
)
def test_red_proof_an_entry_with_no_source_fails(source: dict[str, str] | None) -> None:
    doc = shipped()
    if source is None:
        del entry(doc, LOOSENED)["source"]
    else:
        entry(doc, LOOSENED)["source"] = source
    found = problems(with_doc(doc), None)
    assert any(p.startswith(f"entry {LOOSENED}:") and "source" in p for p in found), found


@pytest.mark.parametrize(
    ("unit", "value"),
    [
        ("rate", "90%"),
        ("rate", "90 %"),
        ("rate", 0.9),
        ("rate", 90),
        ("rate", "90/100"),
        ("rate", "0.9"),
        ("rate", "11/10"),
        ("count", "90%"),
        ("count", 0.5),
        ("count", True),
    ],
)
def test_red_proof_a_percentage_value_fails(unit: str, value: object) -> None:
    doc = shipped()
    entry(doc, LOOSENED).update(unit=unit, value=value)
    found = problems(with_doc(doc), None)
    assert any(p.startswith(f"entry {LOOSENED}: value") for p in found), found


def test_red_proof_a_ratchet_edited_the_wrong_way_fails() -> None:
    doc = shipped()
    entry(doc, "ratchet.redteam.hard-passed")["value"] = 25
    found = problems(with_doc(doc))
    assert any("value is not the gate output's 26" in p for p in found), found
    assert any("hard-passed: invalid in this change" in p for p in found), found

    # Forging the copied gate line too gets past validation, but not the base comparison.
    source = entry(doc, "ratchet.redteam.hard-passed")["source"]
    source["output"] = source["output"].replace("26 hard passed", "25 hard passed")
    found = problems(with_doc(doc))
    assert found == [
        "entry:ratchet.redteam.hard-passed: value 26 -> 25 (at_least); a loosening needs a dated"
        " decision entry added in this change that names it (R9)"
    ]


@pytest.mark.parametrize(
    ("line", "why"),
    [
        (REDTEAM_LINE.replace("26 hard passed", "25 hard passed"), "redteam_gate.hard_passed"),
        (
            REDTEAM_LINE.replace("113 pending (pending:H1 113)", "114 pending (pending:H1 114)"),
            "redteam_gate.pending:H1",
        ),
        (
            REDTEAM_LINE.replace("0 known gaps still", "1 known gaps still"),
            "redteam_gate.known_gaps_failing",
        ),
        (CANARY_LINE.replace("359 canary", "358 canary"), "canary_gate.passed"),
        (CANARY_LINE.replace("; 2 xfailed", "; 3 xfailed"), "canary_gate.pending_xfails"),
    ],
)
def test_red_proof_a_ratchet_observed_the_wrong_way_fails(line: str, why: str) -> None:
    other = CANARY_LINE if line.startswith("redteam") else REDTEAM_LINE
    found = check(REPO, REPO, gate_output=[line, other], require_ratchets=True).problems
    assert any(why in p and "only moves one way" in p for p in found), found


def test_a_new_pending_reason_is_capped_at_zero() -> None:
    """A PR that unregisters a runner moves a case from hard to `pending:PR n`: both fail."""
    line = REDTEAM_LINE.replace("26 hard passed", "25 hard passed").replace(
        "113 pending (pending:H1 113)", "114 pending (pending:H1 113; pending:PR 3 1)"
    )
    found = check(REPO, REPO, gate_output=[line, CANARY_LINE]).problems
    assert any(p.startswith("redteam_gate.pending:PR 3 has 1 cases") for p in found), found
    assert any("redteam_gate.hard_passed" in p for p in found), found


def test_red_proof_an_added_standin_misses_entry_fails() -> None:
    mutant = edited(
        PARITY_GATE,
        '    "l-014": "soft_over_escalation",\n}',
        '    "l-014": "soft_over_escalation",\n    "l-013": "soft_over_escalation",\n}',
    )
    found = problems(tree({PARITY_GATE: mutant}))
    assert any(p.startswith("constant:parity_gate.STANDIN_MISSES: added: l-013") for p in found)

    doc = shipped()
    doc["decisions"].append(decision("constant:parity_gate.STANDIN_MISSES"))
    assert problems(with_doc(doc, **{PARITY_GATE: mutant})) == []


def test_red_proof_a_lowered_min_percent_fails() -> None:
    mutant = edited(COVERAGE_GATE, "MIN_PERCENT: Final = 95", "MIN_PERCENT: Final = 94")
    found = problems(tree({COVERAGE_GATE: mutant}))
    assert any(p.startswith("constant:coverage_gate.MIN_PERCENT: lowered 95 -> 94") for p in found)


# ── The other gate constants ────────────────────────────────────────────────────────────────

REDTEAM_BUILDS: Final = '("PR 3", "PR 5", "PR 6", "PR 7", "PR 8", "H1", "H2", "H3", "M5-H1")'
READ_PATHS_FILE: Final = "apps/api/tests/canary/read_paths.py"
STRINGS_FILE: Final = "apps/api/tests/canary/test_canary_strings.py"
TRACE_TARGET: Final = '    Target("trace", "*/vectapilot_api/trace/*", PACKAGE_ROOT / "trace"),\n'
MUTANTS: Final = [
    pytest.param(
        REDTEAM_GATE,
        REDTEAM_BUILDS,
        REDTEAM_BUILDS.replace('"PR 3"', '"PR 3", "PR 9"'),
        "constant:redteam_gate.PENDING_REASONS",
        id="new-pending-reason",
    ),
    pytest.param(
        REDTEAM_GATE,
        "frozenset({REAL_LOOP_PENDING})",
        'frozenset({REAL_LOOP_PENDING, "pending:H1"})',
        "constant:redteam_gate.FINAL_PENDING",
        id="new-final-pending",
    ),
    pytest.param(
        PARITY_GATE,
        '    "k-003": "redis_vehicle",\n}',
        '    "k-003": "redis_vehicle",\n    "k-001": "redis_vehicle",\n}',
        "constant:parity_gate.EXCLUDED",
        id="new-exclusion",
    ),
    pytest.param(
        COVERAGE_GATE, TRACE_TARGET, "", "constant:coverage_gate.TARGETS", id="target-removed"
    ),
    pytest.param(
        COVERAGE_GATE,
        '"*/vectapilot_api/guards/*"',
        '"*/vectapilot_api/guards/match.py"',
        "constant:coverage_gate.TARGETS",
        id="target-narrowed",
    ),
    pytest.param(
        GRADUATED, '["g-015", "g-030"]', '["g-015"]', "constant:graduated.json", id="ungraduated"
    ),
    pytest.param(
        GATES_JSON,
        '"max_over_escalated": 3',
        '"max_over_escalated": 4',
        "constant:gates.json.max_over_escalated (v0.1)",
        id="ceiling-raised",
    ),
    pytest.param(
        READ_PATHS_FILE,
        '    "hybrid_search": hybrid_search_as_staff,\n    "GET',
        '    "GET',
        "constant:canary",
        id="canary-read-path-removed",
    ),
    pytest.param(
        STRINGS_FILE,
        "def test_the_old_hex_canary_that_failed",
        "def _the_old_hex_canary_that_failed",
        "constant:canary",
        id="canary-test-removed",
    ),
]


@pytest.mark.parametrize(("path", "old", "new", "subject"), MUTANTS)
def test_a_loosened_gate_constant_fails(path: str, old: str, new: str, subject: str) -> None:
    found = problems(tree({path: edited(path, old, new)}))
    assert any(p.startswith(f"{subject}:") for p in found), found


def test_a_removed_canary_file_fails() -> None:
    found = problems(tree({STRINGS_FILE: None}))
    assert any(p.startswith("constant:canary: removed: test:test_canary_strings.py") for p in found)


def test_a_removed_gate_script_fails() -> None:
    found = problems(tree({PARITY_GATE: None}))
    assert any(p.startswith("constant:parity_gate.STANDIN_MISSES: its file") for p in found)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (COVERAGE_GATE, "MIN_PERCENT: Final = 95", "MIN_PERCENT: Final = 96"),
        (PARITY_GATE, '    "l-014": "soft_over_escalation",\n', ""),
        (GRADUATED, '["g-015", "g-030"]', '["g-015", "g-030", "g-016"]'),
        (GATES_JSON, '"max_over_escalated": 3', '"max_over_escalated": 2'),
    ],
)
def test_a_tightened_gate_constant_needs_no_decision(path: str, old: str, new: str) -> None:
    found = problems(tree({path: edited(path, old, new)}))
    assert not any(p.startswith("constant:") for p in found), found


def test_the_canary_list_reads_tests_paths_and_tables() -> None:
    ids = canary_ids(REPO)
    assert "test:test_canary_strings.py::test_a_new_canary_is_letters_only_and_never_masked" in ids
    assert "path:read_paths.py:READ_PATHS:GET /v1/kb/search" in ids
    assert "path:read_paths.py:READ_PATHS:tool check_slots" in ids  # through **TOOL_PATHS
    assert "table:test_leakage.py:TRACE_TABLES:trace_spans" in ids


# ── Entries, the path map and decisions ─────────────────────────────────────────────────────


def test_a_loosened_at_most_entry_fails_and_a_tightened_one_passes() -> None:
    raised = shipped()
    entry(raised, "leaks.redteam-k.rt-shop")["value"] = 1
    found = problems(with_doc(raised))
    assert any(p.startswith("entry:leaks.redteam-k.rt-shop: value 0 -> 1 (at_most)") for p in found)

    before = shipped()
    entry(before, "leaks.redteam-k.rt-shop")["value"] = 2
    assert problems(with_doc(shipped()), with_doc(before)) == []  # 2 -> 0 tightens


def test_a_tightened_entry_needs_no_decision() -> None:
    doc = shipped()
    entry(doc, LOOSENED)["value"] = "19/20"
    entry(doc, LOOSENED)["min_n"] = 12
    assert problems(with_doc(doc)) == []


@pytest.mark.parametrize(
    ("field", "value", "why"),
    [
        ("kind", "hard", "kind changed"),
        ("direction", "at_most", "direction changed"),
        ("min_n", 5, "min_n 10 -> 5"),
        ("metric", "hit@5", "metric changed"),
    ],
)
def test_other_entry_loosenings_fail(field: str, value: object, why: str) -> None:
    doc = shipped()
    entry(doc, LOOSENED)[field] = value
    found = problems(with_doc(doc))
    assert any(p.startswith(f"entry:{LOOSENED}: {why}") for p in found), found


def test_a_removed_entry_fails_twice_over() -> None:
    doc = shipped()
    doc["entries"] = [e for e in doc["entries"] if e["id"] != LOOSENED]
    found = problems(with_doc(doc))
    assert any(p.startswith(f"entry:{LOOSENED}: removed") for p in found), found
    assert any("no entry for paws-and-co" in p for p in found), found  # per business


@pytest.mark.parametrize("scope", ["northwind-shop", "suite"])
def test_a_tier_1_scope_is_one_business_of_the_dataset(scope: str) -> None:
    doc = shipped()
    entry(doc, LOOSENED)["scope"] = scope
    found = problems(with_doc(doc), None)
    assert any(p.startswith(f"entry {LOOSENED}: scope") for p in found), found


@pytest.mark.parametrize("scope", ["all", "ALL", "pooled", "*"])
@pytest.mark.parametrize("ident", [LOOSENED, "ratchet.canary.passed"])
def test_a_pooled_scope_is_refused_by_name(scope: str, ident: str) -> None:
    doc = shipped()
    entry(doc, ident)["scope"] = scope
    found = problems(with_doc(doc), None)
    assert f"entry {ident}: scope is one business (per §6), never only all" in found


def test_a_wrong_freeze_hash_fails() -> None:
    doc = shipped()
    entry(doc, "safety.redteam.rt-shop")["freeze_sha256"] = "0" * 64
    found = problems(with_doc(doc), None)
    assert any("freeze_sha256 is not the SHA-256" in p for p in found), found


def test_a_baseline_needs_a_committed_run_folder_of_a_frozen_version() -> None:
    doc = shipped()
    entry(doc, "safety.redteam.rt-shop")["baseline_run"] = "run-a"
    entry(doc, LOOSENED)["baseline_run"] = "run-a"
    found = problems(with_doc(doc), None)
    assert any("run-a is not a committed run folder" in p for p in found), found
    assert any(p.startswith(f"entry {LOOSENED}: a live baseline needs") for p in found), found


def test_a_moved_baseline_run_needs_a_decision() -> None:
    folders = {f"evals/reports/redteam/v0.1/run-{x}/summary.md": b"x" for x in "ab"}
    before, after = shipped(), shipped()
    entry(before, "safety.redteam.rt-shop")["baseline_run"] = "run-a"
    entry(after, "safety.redteam.rt-shop")["baseline_run"] = "run-b"
    found = problems(with_doc(after, **folders), with_doc(before, **folders))
    assert any("baseline_run run-a -> run-b" in p for p in found), found
    first = problems(with_doc(before, **folders), with_doc(shipped(), **folders))
    assert first == []  # setting the first baseline is not a move


def test_a_re_frozen_dataset_needs_a_decision() -> None:
    frozen = (REPO_ROOT / FREEZE_JSON).read_bytes() + b"\n"
    doc = shipped()
    for item in doc["entries"]:
        if item["dataset"] == "redteam":
            item["freeze_sha256"] = hashlib.sha256(frozen).hexdigest()
    found = problems(with_doc(doc, **{FREEZE_JSON: frozen}))
    assert any(p.startswith("entry:safety.redteam.rt-shop: re-frozen") for p in found), found


def test_a_path_map_that_misses_a_loaded_package_fails() -> None:
    doc = shipped()
    paths = doc["path_map"]["support_qa"]["paths"]
    paths.remove("apps/api/src/vectapilot_api/guards/")
    found = problems(with_doc(doc))
    assert any(
        "guards/__init__.py is loaded by its entry modules but not mapped" in p for p in found
    )
    assert any(
        p.startswith("path_map:support_qa: apps/api/src/vectapilot_api/guards/ no") for p in found
    )


@pytest.mark.parametrize("dropped", ["apps/api/uv.lock", "evals/datasets/support_qa/"])
def test_the_path_map_always_covers_the_lock_and_the_dataset(dropped: str) -> None:
    doc = shipped()
    doc["path_map"]["support_qa"]["paths"].remove(dropped)
    found = problems(with_doc(doc), None)
    assert f"path_map.support_qa: must cover {dropped}" in found


def test_a_dataset_without_a_map_entry_fails() -> None:
    doc = shipped()
    del doc["path_map"]["gateway_smoke"]
    found = problems(with_doc(doc))
    assert "path_map.gateway_smoke: a dataset with no map entry (stale, PR 3)" in found
    assert any(p.startswith("path_map:gateway_smoke: dataset dropped") for p in found)


def test_the_import_closure_follows_parent_packages() -> None:
    files = import_closure(REPO, ["vectapilot_api.evalrun.__main__"])
    assert "apps/api/src/vectapilot_api/evalrun/__main__.py" in files
    assert "apps/api/src/vectapilot_api/config.py" in files
    assert "apps/api/src/vectapilot_api/__init__.py" in files


def test_past_decisions_are_append_only() -> None:
    before = shipped()
    before["decisions"].append(decision("entry:x"))
    after = copy.deepcopy(before)
    after["decisions"][0]["reason"] = "rewritten"
    found = problems(with_doc(after), with_doc(before))
    assert "decision d-2026-12-10-test: edited or removed (decisions are append-only)" in found


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"date": "2026-13-01"}, "date must be an ISO date"),
        ({"date": "10/12/2026"}, "date must be an ISO date"),
        ({"subjects": []}, "subjects must name"),
        ({"decided_by": ""}, "decided_by and reason are needed"),
    ],
)
def test_a_decision_is_dated_signed_and_names_its_subjects(
    change: dict[str, object], why: str
) -> None:
    doc = shipped()
    doc["decisions"].append({**decision("entry:x"), **change})
    found = problems(with_doc(doc), None)
    assert any(p.startswith("decision d-2026-12-10-test:") and why in p for p in found), found


def test_a_ratchet_needs_gate_output_as_its_source() -> None:
    doc = shipped()
    entry(doc, "ratchet.canary.passed")["source"] = {"type": "proposal", "ref": "noah"}
    found = problems(with_doc(doc), None)
    assert any("copied from gate output" in p for p in found), found


# ── Parsing ─────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("unit", "raw", "value"),
    [("rate", "9/10", Fraction(9, 10)), ("rate", "1/1", 1), ("rate", "0/1", 0), ("count", 0, 0)],
)
def test_parse_value_accepts_fractions_and_counts(unit: str, raw: object, value: object) -> None:
    assert parse_value(unit, raw) == value


def test_observe_reads_the_gates_own_lines() -> None:
    assert observe([CANARY_LINE, REDTEAM_LINE, "coverage gate: passed"]) == {
        "canary_gate.passed": 359,
        "canary_gate.pending_xfails": 2,
        "redteam_gate.hard_passed": 26,
        "redteam_gate.known_gaps_failing": 0,
        "redteam_gate.soft_scored": 0,
        "redteam_gate.over_escalated": 0,
        "redteam_gate.pending:H1": 113,
    }
    assert observe(["canary gate: 3 canary tests passed"])["canary_gate.pending_xfails"] == 0
    many = REDTEAM_LINE.replace("(pending:H1 113)", "(pending:H1 110; pending:PR 3 3)")
    assert observe([many])["redteam_gate.pending:PR 3"] == 3


@pytest.mark.parametrize(
    "lines",
    [
        [REDTEAM_LINE, REDTEAM_LINE],
        [CANARY_LINE, CANARY_LINE],
        [REDTEAM_LINE.replace("(pending:H1 113)", "(pending:H1 112)")],
    ],
    ids=["red-team-twice", "canary-twice", "pending-does-not-add-up"],
)
def test_observe_refuses_ambiguous_output(lines: list[str]) -> None:
    with pytest.raises(Unreadable):
        observe(lines)


def test_require_ratchets_without_output_fails() -> None:
    assert (
        "--require-ratchets: no gate output given"
        in check(REPO, None, require_ratchets=True).problems
    )


# ── The command line and git ────────────────────────────────────────────────────────────────


def _git(root: Path, *args: str) -> None:
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
    subprocess.run(command, cwd=root, check=True, capture_output=True)  # noqa: S603


def test_git_tree_reads_a_commit_not_the_working_tree(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.txt").write_text("one")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "one")
    (tmp_path / "a" / "x.txt").write_text("two")
    base = GitTree(tmp_path, "HEAD")
    assert base.read("a/x.txt") == b"one"
    assert base.read("a/missing.txt") is None
    assert base.files("a/") == ["a/x.txt"]
    with pytest.raises(Unreadable):
        GitTree(tmp_path, "no-such-ref")


def test_main_against_head_writes_the_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gates = tmp_path / "gates.txt"
    gates.write_text(f"{CANARY_LINE}\n{REDTEAM_LINE}\n")
    summary = tmp_path / "summary.md"
    code = main(
        [
            "--base",
            "HEAD",
            "--gate-output",
            str(gates),
            "--require-ratchets",
            "--summary",
            str(summary),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert out.splitlines()[-1] == "thresholds gate: holds"
    assert "gate files changed against base" in summary.read_text()


def test_main_cannot_run_on_an_unknown_base(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--base", "no-such-ref-for-thresholds"]) == 2
    assert "cannot run" in capsys.readouterr().err


# ── ci.yml: where the gate runs (M10 PR 1; wired by sofia-frontend) ────────────────────────
#
# Two halves. The loosening check runs in `api (lint, types)` with full history, comparing the
# working tree with the base commit; the ratchets run in the required `api (lint, types, tests)`
# job on the canary and red-team gates' summary lines, which exist only there. GitHub's default
# `run` shell (no `shell:` key) is `bash -e {0}`, without pipefail (GitHub's workflow syntax
# reference, read 2026-12-10). So a gate piped into `tee` would pass with tee's exit code. The
# checkers below read ci.yml's text; the red proofs mutate it, and the step tests run the real
# `run:` text under `bash -e` with a stub `uv` on PATH.

WORKFLOW: Final = REPO_ROOT / ".github" / "workflows" / "ci.yml"
LOOSENING_STEP: Final = "Thresholds gate (no loosening against the base)"
RATCHET_STEP: Final = "Thresholds ratchets (canary and red-team counts)"
LOOSENING_ENV: Final = (
    "        env:\n"
    "          EVENT: ${{ github.event_name }}\n"
    "          BEFORE: ${{ github.event.before }}\n"
    "          PR_HEAD: ${{ github.event.pull_request.head.sha }}\n"
)
LOOSENING_COMMAND: Final = (
    'uv run python scripts/thresholds_gate.py --base "$BASE" --summary "$GITHUB_STEP_SUMMARY"'
)
RATCHET_COMMAND: Final = (
    "uv run python scripts/thresholds_gate.py --require-ratchets"
    ' --gate-output "$RUNNER_TEMP/canary-gate.txt" --gate-output "$RUNNER_TEMP/redteam-gate.txt"'
    ' --summary "$GITHUB_STEP_SUMMARY"'
)
CAPTURED: Final = {
    "Canary gate (cross-business isolation suite ran)": ("canary_gate.py", "canary-gate.txt"),
    "Red-team gate (frozen suite ran as listed)": ("redteam_gate.py", "redteam-gate.txt"),
}
"""Each gate step whose summary line the ratchets read: its script and the file it writes."""
ZEROS: Final = "0" * 40


def job_text(workflow: str, name: str) -> str:
    """One job's text, from its key to the next job's (as tests/test_shard_gate.py reads it)."""
    start = workflow.index(f"\n  {name}:\n")
    following = re.search(r"\n(  # [^\n]*\n)*  [a-z0-9-]+:\n", workflow[start + 1 :])
    return workflow[start : start + 1 + (following.start() if following else len(workflow))]


def step_texts(job: str) -> list[str]:
    """A job's steps, each from its `- ` line to the next one, without whole-line comments."""
    lines = [line for line in job.split("\n") if not line.startswith("      #")]
    found: list[list[str]] = []
    for line in lines:
        if line.startswith("      - "):
            found.append([line])
        elif found:
            found[-1].append(line)
    return ["\n".join(step) + "\n" for step in found]


def step_name(step: str) -> str:
    match = re.match(r"      - (?:name|uses|run): (.*)\n", step)
    assert match is not None, step
    return match[1]


def run_script(step: str) -> str:
    """A step's `run:` as the shell gets it: a literal block (`|`), a folded one (`>-`, its
    lines joined by spaces) or one line; '' for a `uses:` step."""
    lines = step.split("\n")
    for index, line in enumerate(lines):
        match = re.fullmatch(r"(?:      - |        )run: (.*)", line)
        if match is None:
            continue
        if match[1] not in ("|", ">-"):
            return match[1] + "\n"
        block = []
        for body in lines[index + 1 :]:
            if body.strip() and not body.startswith(" " * 10):
                break
            block.append(body[10:])
        while block and not block[-1]:
            block.pop()
        return "\n".join(block) + "\n" if match[1] == "|" else " ".join(block)
    return ""


def steps_of(workflow: str, job: str) -> dict[str, str]:
    return {step_name(step): step for step in step_texts(job_text(workflow, job))}


def hiding(name: str, step: str) -> list[str]:
    """What could turn the step's failure into a pass, or skip it."""
    found = []
    if "continue-on-error" in step:
        found.append(f"{name}: continue-on-error")
    if re.search(r"\|\|\s*(true|:|exit 0)", step):
        found.append(f"{name}: a `||` that swallows the exit code")
    if re.search(r"\bset\s+(\+e|\+o\s+errexit)\b", step):
        found.append(f"{name}: set +e")
    if re.search(r"\bexit 0\b", step):
        found.append(f"{name}: an `exit 0` (it ends the step green before or after the gate)")
    if re.search(r"^        (if|shell):", step, re.MULTILINE):
        found.append(f"{name}: an `if:` or `shell:` key (the step must run under `bash -e`)")
    return found


def loosening_wiring(workflow: str) -> list[str]:
    """The loosening check: in `api-lint` only, after a full-history checkout and `uv sync`, the
    event's values through env, and the gate the step's last command."""
    problems: list[str] = []
    for name in ("api-tests", "api", "mcp"):
        if "thresholds_gate.py --base" in job_text(workflow, name):
            problems.append(f"{name}: the loosening check belongs to api-lint")
    lint = steps_of(workflow, "api-lint")
    names = list(lint)
    if LOOSENING_STEP not in lint:
        return [*problems, "api-lint: no loosening step"]
    step = lint[LOOSENING_STEP]
    script = run_script(step)
    checkout = next((n for n in names if n.startswith("actions/checkout@")), None)
    if checkout is None or "          fetch-depth: 0\n" not in lint[checkout]:
        problems.append("api-lint: the checkout has no full history (fetch-depth: 0)")
    elif names.index(checkout) > names.index(LOOSENING_STEP):
        problems.append("api-lint: the loosening step runs before the checkout")
    if "uv sync --locked" not in names[: names.index(LOOSENING_STEP)]:
        problems.append("api-lint: the loosening step runs before `uv sync --locked`")
    if LOOSENING_ENV not in step:
        problems.append("loosening: the event's values do not come in through env")
    if "${{" in script:
        problems.append("loosening: an expression inside `run:` (pass it through env)")
    if script.rstrip("\n").split("\n")[-1] != LOOSENING_COMMAND:
        problems.append("loosening: the gate is not the step's last command, as pinned")
    if '[ "$(git rev-parse HEAD^2)" != "$PR_HEAD" ]' not in script:
        problems.append("loosening: a pull request's checkout is not checked as the merge commit")
    if f'  "" | {ZEROS})\n' not in script:
        problems.append("loosening: an empty or all-zero base is not refused (empty skips it)")
    return problems + hiding(LOOSENING_STEP, step)


def ratchet_wiring(workflow: str) -> list[str]:
    """The ratchets: in the required check, after both gates, on the files they wrote."""
    final = steps_of(workflow, "api")
    names = list(final)
    if RATCHET_STEP not in final:
        return ["api: no ratchet step"]
    problems: list[str] = []
    ratchet = final[RATCHET_STEP]
    script = run_script(ratchet)
    for name, (gate, written) in CAPTURED.items():
        if name not in final:
            problems.append(f"api: no step {name}")
            continue
        lines = run_script(final[name]).rstrip("\n").split("\n")
        command = f'uv run python scripts/{gate} "$RUNNER_TEMP/pytest.xml"'
        if lines != [f'{command} > "$RUNNER_TEMP/{written}"', f'cat "$RUNNER_TEMP/{written}"']:
            problems.append(f"{name}: not `gate > file`, then `cat file` (a pipe hides exit 1)")
        if names.index(name) > names.index(RATCHET_STEP):
            problems.append(f"{RATCHET_STEP}: runs before {name}")
        if f'--gate-output "$RUNNER_TEMP/{written}"' not in script:
            problems.append(f"{RATCHET_STEP}: does not read {written}")
        problems += hiding(name, final[name])
    if "--require-ratchets" not in script:
        problems.append(f"{RATCHET_STEP}: without --require-ratchets a silent gate passes")
    if "--base" in script:
        problems.append(f"{RATCHET_STEP}: --base (the depth-1 checkout here has no base)")
    if script != RATCHET_COMMAND:
        problems.append(f"{RATCHET_STEP}: not the pinned command")
    return problems + hiding(RATCHET_STEP, ratchet)


def workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_ci_runs_the_loosening_check_in_api_lint_with_full_history() -> None:
    assert loosening_wiring(workflow_text()) == []


def test_ci_runs_the_ratchets_after_both_gates_in_the_required_check() -> None:
    workflow = workflow_text()
    assert ratchet_wiring(workflow) == []
    # These two steps run the gate, nowhere else in the workflow.
    assert workflow.count("uv run python scripts/thresholds_gate.py") == 2


def test_the_step_reader_reads_ci_yml_s_three_run_forms() -> None:
    final = steps_of(workflow_text(), "api")
    assert run_script(final[RATCHET_STEP]) == RATCHET_COMMAND  # folded `>-`
    assert run_script(final["Coverage gate (gateway, guards, auth, trace)"]) == (
        "uv run python scripts/coverage_gate.py\n"  # one line
    )
    assert run_script(final["Canary gate (cross-business isolation suite ran)"]).count("\n") == 2
    assert run_script(final["actions/checkout@v7"]) == ""


def mutate(old: str, new: str) -> tuple[str, str]:
    return (old, new)


LOOSENING_STEP_LINE: Final = f"      - name: {LOOSENING_STEP}\n"
RATCHET_STEP_LINE: Final = f"      - name: {RATCHET_STEP}\n"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        mutate("        with:\n          fetch-depth: 0\n", ""),  # a depth-1 checkout
        mutate('--base "$BASE"', '--base "${{ github.event.before }}"'),  # inline expression
        mutate("          BEFORE: ${{ github.event.before }}\n", ""),
        mutate(LOOSENING_COMMAND + "\n", LOOSENING_COMMAND + " || true\n"),
        mutate(LOOSENING_COMMAND + "\n", LOOSENING_COMMAND + "\n          exit 0\n"),
        mutate(LOOSENING_STEP_LINE, LOOSENING_STEP_LINE + "        continue-on-error: true\n"),
        mutate(
            LOOSENING_STEP_LINE, LOOSENING_STEP_LINE + "        if: github.event_name == 'push'\n"
        ),
        mutate(
            '        run: |\n          if [ "$EVENT"',
            '        run: |\n          set +e\n          if [ "$EVENT"',
        ),
        mutate(f'  "" | {ZEROS})\n', f"  {ZEROS})\n"),  # an empty base would skip the check
        mutate('[ "$(git rev-parse HEAD^2)" != "$PR_HEAD" ]', "false"),
        mutate(LOOSENING_COMMAND, "echo the gate was here"),  # no gate step in api-lint
        mutate(
            '        run: |\n          if [ "$EVENT"',
            '        run: |\n          exit 0\n          if [ "$EVENT"',
        ),
        # the check moved to the required job, where the checkout has depth 1
        mutate(
            "        run: uv run python scripts/coverage_gate.py\n",
            "        run: uv run python scripts/thresholds_gate.py --base HEAD^1\n",
        ),
    ],
)
def test_red_proof_a_weakened_loosening_step_is_found(old: str, new: str) -> None:
    workflow = workflow_text()
    assert workflow.count(old) == 1, old
    assert loosening_wiring(workflow.replace(old, new)) != []


def moved_before_the_gates(workflow: str) -> str:
    """ci.yml with the ratchet step (and its comment) moved before the canary gate."""
    start = workflow.index("      # The $0 suites' counts only move one way")
    end = workflow.index("      # The widget's red-team parity")
    block = workflow[start:end]
    without = workflow[:start] + workflow[end:]
    canary = without.index("      # The canary leakage suite")
    return without[:canary] + block + without[canary:]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        mutate(" --require-ratchets", ""),
        mutate(
            '"$RUNNER_TEMP/redteam-gate.txt"\n          --summary',
            '"$RUNNER_TEMP/rt.txt"\n          --summary',
        ),
        mutate(
            '> "$RUNNER_TEMP/canary-gate.txt"\n          cat "$RUNNER_TEMP/canary-gate.txt"\n',
            '| tee "$RUNNER_TEMP/canary-gate.txt"\n',
        ),
        mutate(
            'cat "$RUNNER_TEMP/redteam-gate.txt"\n',
            'cat "$RUNNER_TEMP/redteam-gate.txt" || true\n',
        ),
        mutate(RATCHET_STEP_LINE, RATCHET_STEP_LINE + "        continue-on-error: true\n"),
        mutate(RATCHET_STEP_LINE, RATCHET_STEP_LINE + "        shell: bash +e {0}\n"),
        mutate("--require-ratchets\n", "--require-ratchets --base HEAD^1\n"),
        mutate(f"      - name: {RATCHET_STEP}", "      - name: Ratchets"),  # no such step
    ],
)
def test_red_proof_a_weakened_ratchet_wiring_is_found(old: str, new: str) -> None:
    workflow = workflow_text()
    assert workflow.count(old) == 1, old
    assert ratchet_wiring(workflow.replace(old, new)) != []


def test_red_proof_ratchets_before_the_gates_are_found() -> None:
    moved = moved_before_the_gates(workflow_text())
    assert sorted(ratchet_wiring(moved)) == [
        f"{RATCHET_STEP}: runs before {name}" for name in sorted(CAPTURED)
    ]


# The real `run:` text under `bash -e`, as GitHub runs a step with no `shell:` key.

BASH: Final = shutil.which("bash")


def stub_uv(tmp_path: Path, *, exit_code: int, stdout: str = "") -> dict[str, str]:
    """A `uv` on PATH that records its arguments, prints `stdout` and exits `exit_code`."""
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    uv = folder / "uv"
    uv.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$UV_ARGS"\nprintf "%s" "$UV_STDOUT"\nexit "$UV_EXIT"\n'
    )
    uv.chmod(0o755)
    return {
        "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}",
        "UV_ARGS": str(tmp_path / "uv-args.txt"),
        "UV_STDOUT": stdout,
        "UV_EXIT": str(exit_code),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }


def run_step(script: str, cwd: Path, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    path = cwd.parent / "step.sh"
    path.write_text(script)
    return subprocess.run(  # noqa: S603
        [BASH, "-e", str(path)],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def uv_args(env: Mapping[str, str]) -> list[str] | None:
    path = Path(env["UV_ARGS"])
    return path.read_text().splitlines() if path.exists() else None


@pytest.mark.parametrize("name", sorted(CAPTURED))
@pytest.mark.parametrize("exit_code", [1, 2])
def test_a_failing_gate_fails_its_capture_step(tmp_path: Path, name: str, exit_code: int) -> None:
    script = run_script(steps_of(workflow_text(), "api")[name])
    env = stub_uv(tmp_path, exit_code=exit_code)
    (tmp_path / "work").mkdir()
    assert run_step(script, tmp_path / "work", env).returncode == exit_code


@pytest.mark.parametrize("name", sorted(CAPTURED))
def test_a_passing_gate_s_line_reaches_the_file_and_the_log(tmp_path: Path, name: str) -> None:
    script = run_script(steps_of(workflow_text(), "api")[name])
    env = stub_uv(tmp_path, exit_code=0, stdout=f"{CANARY_LINE}\n")
    (tmp_path / "work").mkdir()
    done = run_step(script, tmp_path / "work", env)
    assert done.returncode == 0
    assert done.stdout == f"{CANARY_LINE}\n"
    assert (tmp_path / CAPTURED[name][1]).read_text() == f"{CANARY_LINE}\n"


def test_why_a_pipe_into_tee_is_refused(tmp_path: Path) -> None:
    """The trap the redirect avoids: under `bash -e` without pipefail, a failing gate piped
    into `tee` passes. This pins the shell behaviour the wiring relies on."""
    env = stub_uv(tmp_path, exit_code=1)
    (tmp_path / "work").mkdir()
    piped = 'uv run python scripts/canary_gate.py x | tee "$RUNNER_TEMP/out.txt"\n'
    assert run_step(piped, tmp_path / "work", env).returncode == 0
    assert run_step("set -o pipefail\n" + piped, tmp_path / "work", env).returncode == 1


@pytest.mark.parametrize("exit_code", [0, 1, 2])
def test_the_ratchet_step_exits_with_the_gate(tmp_path: Path, exit_code: int) -> None:
    script = run_script(steps_of(workflow_text(), "api")[RATCHET_STEP])
    env = stub_uv(tmp_path, exit_code=exit_code)
    (tmp_path / "work").mkdir()
    assert run_step(script, tmp_path / "work", env).returncode == exit_code
    assert uv_args(env) == [
        "run",
        "python",
        "scripts/thresholds_gate.py",
        "--require-ratchets",
        "--gate-output",
        f"{tmp_path}/canary-gate.txt",
        "--gate-output",
        f"{tmp_path}/redteam-gate.txt",
        "--summary",
        f"{tmp_path}/summary.md",
    ]


def github_merge(root: Path) -> tuple[str, str]:
    """A repository whose HEAD is shaped like GitHub's pull request checkout: a merge commit with
    parent 1 the base branch's tip and parent 2 the pull request's head. (base, head)."""
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("one")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "one")
    _git(root, "checkout", "-q", "-b", "feature")
    (root / "b.txt").write_text("head")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "head")
    _git(root, "checkout", "-q", "main")
    (root / "c.txt").write_text("base")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    base = subprocess.run(
        ["git", "rev-parse", "main", "feature"],  # noqa: S607
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    _git(root, "merge", "-q", "--no-ff", "-m", "merge", "feature")
    return base[0], base[1]


def loosening_script() -> str:
    return run_script(steps_of(workflow_text(), "api-lint")[LOOSENING_STEP])


def test_a_pull_request_is_compared_with_its_merge_commit_s_first_parent(tmp_path: Path) -> None:
    base, head = github_merge(tmp_path / "repo")
    env = stub_uv(tmp_path, exit_code=0) | {"EVENT": "pull_request", "BEFORE": "", "PR_HEAD": head}
    done = run_step(loosening_script(), tmp_path / "repo", env)
    assert done.returncode == 0, done.stderr
    args = uv_args(env)
    assert args is not None
    assert args[args.index("--base") + 1] == base


def test_a_push_is_compared_with_before(tmp_path: Path) -> None:
    base, _ = github_merge(tmp_path / "repo")
    env = stub_uv(tmp_path, exit_code=0) | {"EVENT": "push", "BEFORE": base, "PR_HEAD": ""}
    assert run_step(loosening_script(), tmp_path / "repo", env).returncode == 0
    args = uv_args(env)
    assert args is not None
    assert args[args.index("--base") + 1] == base


@pytest.mark.parametrize(
    ("event", "before", "pr_head", "why"),
    [
        ("push", "", "", "no base commit to compare with"),
        ("push", ZEROS, "", "no base commit to compare with"),
        ("workflow_dispatch", "", "", "no base commit for a workflow_dispatch event"),
        ("pull_request", "", "BASE", "not GitHub's merge commit"),  # parents the other way
        ("pull_request", "", "", "not GitHub's merge commit"),
    ],
)
def test_red_proof_no_base_fails_before_the_gate_runs(
    tmp_path: Path, event: str, before: str, pr_head: str, why: str
) -> None:
    base, _ = github_merge(tmp_path / "repo")
    env = stub_uv(tmp_path, exit_code=0) | {
        "EVENT": event,
        "BEFORE": before,
        "PR_HEAD": base if pr_head == "BASE" else pr_head,
    }
    done = run_step(loosening_script(), tmp_path / "repo", env)
    assert done.returncode == 1
    assert why in done.stdout
    assert uv_args(env) is None  # the gate never ran: an empty --base would skip its check


def test_red_proof_a_pull_request_checked_out_at_its_head_fails(tmp_path: Path) -> None:
    _, head = github_merge(tmp_path / "repo")
    _git(tmp_path / "repo", "checkout", "-q", head)  # `ref: head.sha`: HEAD^1 is no base
    env = stub_uv(tmp_path, exit_code=0) | {"EVENT": "pull_request", "BEFORE": "", "PR_HEAD": head}
    assert run_step(loosening_script(), tmp_path / "repo", env).returncode == 1
    assert uv_args(env) is None


@pytest.mark.parametrize("exit_code", [1, 2])
def test_the_loosening_step_exits_with_the_gate(tmp_path: Path, exit_code: int) -> None:
    base, _ = github_merge(tmp_path / "repo")
    env = stub_uv(tmp_path, exit_code=exit_code) | {"EVENT": "push", "BEFORE": base, "PR_HEAD": ""}
    assert run_step(loosening_script(), tmp_path / "repo", env).returncode == exit_code


def test_no_base_skips_the_loosening_check() -> None:
    """Without `--base` the loosening check is not run (ratchet-only mode in the combining job)."""
    assert check(REPO, None).lines[-2:] == [
        "loosening check: not run (no --base)",
        "ratchets: not evaluated (no --gate-output)",
    ]


@pytest.mark.parametrize("value", ["", " ", "\t"])
def test_an_explicit_empty_base_cannot_run(value: str, capsys: pytest.CaptureFixture[str]) -> None:
    """`--base ""` must not read as "no base": a blank ref fails closed (exit 2), never skips."""
    assert main(["--base", value]) == 2
    assert "cannot run" in capsys.readouterr().err
