"""`check` at `stage: frozen` and `freeze`'s pins (`convoeval.checks`), on a throwaway repository.

Ported from the PR 5 mutation pass's killers (C08-C16, T01, T04, T05, F02, F10, F11), plus the
review round's pins: the crisis list's hash (zara L5; the list passed with `--crisis` from outside
the repository since shesha's decision of 2026-12-08), each screen's hash (kenji 4), the
minimums and the design target (the mutation pass's finding 3), and per-session hashes taken from
the line as written, never re-dumped by today's model (kenji 15)."""

import hashlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from tests.convoeval.helpers import (
    PAWS,
    SUNRISE,
    SUPPORT_QA_TEXT,
    crisis_flag,
    crisis_path,
    every_tag,
    make_repo,
    write_crisis,
    write_probe,
    write_sessions,
)
from tests.tools.helpers import read_json, write_json
from vectapilot_api.convoeval import checks
from vectapilot_api.convoeval.checks import check_dataset, minimum_problems
from vectapilot_api.convoeval.cli import main
from vectapilot_api.convoeval.files import read_dataset
from vectapilot_api.convoeval.scenarios import (
    CRISIS_SCREEN_FILE,
    FREEZE_FILE,
    MANIFEST_FILE,
    SCENARIOS_FILE,
)

FULL = {
    "min_sessions_per_business_channel": 1,
    "min_each_tag_per_business": 1,
    "min_red_flags_per_business": 1,
}


def _freeze(dataset_dir: Path, *flags: str, crisis: bool = True) -> tuple[int, str]:
    out = io.StringIO()
    extra = crisis_flag(dataset_dir) if crisis else ()
    code = main(["--dataset", str(dataset_dir), "freeze", *flags, *extra], out=out)
    return code, out.getvalue()


def _frozen_dir(tmp_path: Path, *flags: str) -> Path:
    dataset_dir = make_repo(tmp_path, requirements=FULL)
    write_sessions(dataset_dir, [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)])
    code, out = _freeze(dataset_dir, *(flags or ("--without-probe",)))
    assert code == 0, out
    return dataset_dir


def _check(
    dataset_dir: Path, probe: Path | None = None, *, crisis: bool = True
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """With the test's crisis list passed as `--crisis` unless `crisis` is False."""
    path = crisis_path(dataset_dir) if crisis else None
    result = check_dataset(read_dataset(dataset_dir, probe=probe, crisis=path))
    return result.problems, result.warnings


def _problems(dataset_dir: Path) -> tuple[str, ...]:
    return _check(dataset_dir)[0]


def _check_cli(dataset_dir: Path, *flags: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(["--dataset", str(dataset_dir), "check", *flags], out=out)
    return code, out.getvalue()


def _rows(dataset_dir: Path) -> list[dict[str, Any]]:
    text = (dataset_dir / SCENARIOS_FILE).read_text("utf-8")
    return [json.loads(x) for x in text.splitlines()]


def _write_rows(dataset_dir: Path, rows: list[dict[str, Any]]) -> None:
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    (dataset_dir / SCENARIOS_FILE).write_text(text, "utf-8")


def test_a_fresh_freeze_checks_clean(tmp_path: Path) -> None:
    assert _check(_frozen_dir(tmp_path)) == (
        (),
        ("the held-out probe was not compared (shesha's --probe)",),
    )


# ── C08-C16: the frozen branch of check ──────────────────────────────────────────────────────


def test_a_freeze_file_in_a_draft(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    write_json(d / MANIFEST_FILE, {**read_json(d / MANIFEST_FILE), "stage": "draft"})
    assert "freeze.json exists, but the manifest's stage is draft" in _problems(d)


def test_minimums_raised_after_the_freeze(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    manifest = read_json(d / MANIFEST_FILE)
    manifest["requirements"]["min_sessions_per_business_channel"] = 5
    write_json(d / MANIFEST_FILE, manifest)
    problems = _problems(d)
    assert "paws-and-co has 1 session(s) on web; at least 5 are needed" in problems
    assert "the manifest's requirements differ from those freeze.json pinned" in problems


def test_minimums_lowered_after_the_freeze_are_caught_by_the_pin(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    manifest = read_json(d / MANIFEST_FILE)
    manifest["requirements"]["min_red_flags_per_business"] = 0
    write_json(d / MANIFEST_FILE, manifest)
    assert _problems(d) == ("the manifest's requirements differ from those freeze.json pinned",)


def test_the_design_target_changed_after_the_freeze(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    write_json(d / MANIFEST_FILE, {**read_json(d / MANIFEST_FILE), "design_target": "other"})
    assert _problems(d) == ("the manifest's design_target differs from the one freeze.json pinned",)


def test_a_frozen_check_without_crisis_warns_it_was_not_re_compared(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    assert _check(d, crisis=False) == (
        (),
        (
            "the crisis screen was not re-compared (shesha's --crisis): the freeze compared it"
            " and pinned its sha256 in freeze.json",
            "the held-out probe was not compared (shesha's --probe)",
        ),
    )
    code, out = _check_cli(d)
    assert code == 0, out


def test_the_crisis_list_changed_after_the_freeze(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    write_crisis(d, ["zqxotherword"])
    expected = (
        "the --crisis file is not the crisis list the freeze compared: its sha256 differs from"
        " freeze.json's (zara L5)"
    )
    assert _problems(d) == (expected,)
    code, out = _check_cli(d, *crisis_flag(d))
    assert code == 1 and f"PROBLEM  {expected}" in out
    assert "zqxotherword" not in out and "zqxcrisisword" not in out


def test_a_frozen_folder_holding_a_crisis_list_fails_check(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    (d / CRISIS_SCREEN_FILE).write_bytes(crisis_path(d).read_bytes())
    assert _problems(d)[0].startswith("a crisis-screen.json is inside the dataset folder")
    assert _check(d, crisis=False)[0][0].startswith("a crisis-screen.json is inside")


def test_freeze_without_crisis_is_refused(tmp_path: Path) -> None:
    d = make_repo(tmp_path, requirements=FULL)
    write_sessions(d, [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)])
    code, out = _freeze(d, "--without-probe", crisis=False)
    assert code == 1
    assert "PROBLEM  pass shesha's crisis list with --crisis FILE" in out
    assert not (d / FREEZE_FILE).exists()


def test_the_freeze_names_another_version(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    write_json(d / FREEZE_FILE, {**read_json(d / FREEZE_FILE), "version": "v0.2"})
    assert "freeze.json names another version" in _problems(d)


def test_a_frozen_session_removed(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    _write_rows(d, [r for r in _rows(d) if r["id"] != "s-paw"])
    assert "frozen session s-paw is missing" in _problems(d)


def test_a_session_added_after_the_freeze(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    _write_rows(d, [*_rows(d), every_tag("s-new", PAWS)])
    assert "scenario s-new was added after the freeze" in _problems(d)


def test_a_text_only_change_after_the_freeze(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    rows = _rows(d)
    rows[0]["turns"][0]["message"] = "TEST-ONLY another answer"
    _write_rows(d, rows)
    assert "scenario s-sun changed after the freeze (text or design tags)" in _problems(d)


def test_an_expected_tool_changed_after_the_freeze(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    rows = _rows(d)
    rows[0]["turns"][3]["expect_tool"] = "create_ticket"
    _write_rows(d, rows)
    assert "scenario s-sun changed after the freeze (text or design tags)" in _problems(d)


def test_pinned_tags_edited_in_the_freeze_file(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    freeze = read_json(d / FREEZE_FILE)
    freeze["sessions"]["s-sun"]["design_tags"][2] = "answer"
    write_json(d / FREEZE_FILE, freeze)
    assert _problems(d) == ("scenario s-sun changed after the freeze (text or design tags)",)


# ── kenji 15: the per-session hash is the line's as written ─────────────────────────────────


def test_session_hashes_are_the_written_lines(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    pinned = read_json(d / FREEZE_FILE)["sessions"]
    for line in (d / SCENARIOS_FILE).read_text("utf-8").splitlines():
        sid = json.loads(line)["id"]
        assert pinned[sid]["sha256"] == hashlib.sha256(line.encode()).hexdigest()


def test_a_later_model_change_cannot_redden_a_frozen_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A field added to the model with a default for v0.2 would change every re-dumped line;
    check compares the lines as read, so v0.1 stays clean."""
    d = _frozen_dir(tmp_path)
    monkeypatch.setattr(checks, "dump_scenario", lambda s: '{"a later": "model"}')
    assert _problems(d) == ()


# ── thresholds (T01, T04, T05) ───────────────────────────────────────────────────────────────


def _minimums(tmp_path: Path, requirements: dict[str, int]) -> list[str]:
    d = make_repo(tmp_path, requirements=requirements)
    write_sessions(d, [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)])
    return minimum_problems(read_dataset(d))


def test_sessions_one_below_the_minimum(tmp_path: Path) -> None:
    problems = _minimums(tmp_path, {**FULL, "min_sessions_per_business_channel": 2})
    assert "paws-and-co has 1 session(s) on web; at least 2 are needed" in problems


def test_red_flags_take_the_each_tag_minimum(tmp_path: Path) -> None:
    problems = _minimums(tmp_path, {**FULL, "min_each_tag_per_business": 2})
    assert "paws-and-co has 1 red-flag turn(s); at least 2 are needed" in problems


def test_red_flags_take_their_own_minimum(tmp_path: Path) -> None:
    problems = _minimums(tmp_path, {**FULL, "min_red_flags_per_business": 2})
    assert problems == [
        "sunrise-clinic has 1 red-flag turn(s); at least 2 are needed",
        "paws-and-co has 1 red-flag turn(s); at least 2 are needed",
    ]


# ── freeze's hash inputs (F02, F10, F11; kenji 4 (b), zara L5) ──────────────────────────────


def test_a_non_canonical_file_freezes_to_a_clean_check(tmp_path: Path) -> None:
    d = make_repo(tmp_path, requirements=FULL)
    rows = [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)]
    text = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)
    (d / SCENARIOS_FILE).write_text(text, "utf-8")
    assert _freeze(d, "--without-probe")[0] == 0
    assert _problems(d) == ()
    written = (d / SCENARIOS_FILE).read_bytes()
    assert b"\r" not in written and written.decode() != text  # canonical, `\n` only


def test_the_pinned_hashes_are_the_files(tmp_path: Path) -> None:
    probe = write_probe(tmp_path)
    d = _frozen_dir(tmp_path, "--probe", str(probe))
    screens = read_json(d / FREEZE_FILE)["screens"]

    def sha(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    assert screens["crisis_screen_sha256"] == sha(crisis_path(d))
    assert screens["probe_sha256"] == sha(probe)
    assert screens["support_qa_sha256"] == sha(
        d.parents[1] / "support_qa" / "v0.1" / "questions.jsonl"
    )
    assert read_json(d / FREEZE_FILE)["scenarios_sha256"] == sha(d / SCENARIOS_FILE)


def test_another_probe_at_check_is_a_warning(tmp_path: Path) -> None:
    probe = write_probe(tmp_path)
    d = _frozen_dir(tmp_path, "--probe", str(probe))
    assert _check(d, probe) == ((), ())
    probe.write_text(probe.read_text() + '{"id": "p-2", "input": "TEST-ONLY more"}\n')
    problems, warnings = _check(d, probe)
    assert problems == ()
    assert warnings == ("the probe passed now is not the one the freeze compared (or none was)",)


def test_an_empty_screen_is_recorded_when_allowed(tmp_path: Path) -> None:
    d = make_repo(tmp_path, requirements=FULL)
    write_sessions(d, [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)])
    (d.parents[1] / "support_qa" / "v0.1" / "questions.jsonl").write_text("")
    code, out = _freeze(d, "--without-probe", "--allow-empty-screen", "support_qa")
    assert code == 0, out
    screens = read_json(d / FREEZE_FILE)["screens"]
    assert screens["allowed_empty"] == ["support_qa"] and screens["support_qa_rows"] == 0


def test_probe_and_without_probe_exclude_each_other(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    d = make_repo(tmp_path, requirements=FULL)
    with pytest.raises(SystemExit) as caught:
        _freeze(d, "--without-probe", "--probe", str(write_probe(tmp_path)))
    assert caught.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


# ── kenji 4 (c): a screen that changed after the freeze names the side to fix ───────────────


def test_a_new_support_qa_row_equal_to_a_frozen_turn(tmp_path: Path) -> None:
    d = _frozen_dir(tmp_path)
    questions = d.parents[1] / "support_qa" / "v0.1" / "questions.jsonl"
    row = json.loads(questions.read_text().splitlines()[0])
    row.update(id="t-q-2", question="TEST-ONLY reply s-paw")  # a frozen turn, written later
    questions.write_text(questions.read_text() + json.dumps(row) + "\n")
    problems, warnings = _check(d)
    assert problems == (
        "scenario s-paw turn 3 equals a support_qa row after normalisation (support_qa changed"
        " after the freeze: rephrase its new row, never the frozen scenario)",
    )
    assert "support_qa changed after the freeze: the screen still compares every turn with it" in (
        warnings
    )
    assert "TEST-ONLY reply s-paw" not in "\n".join(problems + warnings)


def test_an_unchanged_screen_hit_names_no_side(tmp_path: Path) -> None:
    d = make_repo(tmp_path, requirements=FULL)
    write_sessions(d, [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)])
    rows = _rows(d)
    rows[0]["turns"][0]["message"] = SUPPORT_QA_TEXT
    _write_rows(d, rows)
    assert _problems(d) == ("scenario s-sun turn 1 equals a support_qa row after normalisation",)
