"""`check`, `report` and `freeze` (`convoeval.checks`, `cli.py`) on a throwaway repository:
every refusal with a red proof, and no screened or scenario text in any output."""

import hashlib
import io
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from tests.convoeval.helpers import (
    COMMITTED,
    CRISIS_WORD,
    INTENTS_TEXT,
    PAWS,
    PROBE_TEXT,
    REDTEAM_TEXT,
    SUNRISE,
    SUPPORT_QA_TEXT,
    TRAIN_TEXT,
    crisis_flag,
    crisis_path,
    every_tag,
    make_repo,
    session,
    turn,
    write_probe,
    write_sessions,
)
from tests.tools.helpers import read_json, write_json
from vectapilot_api.convoeval.checks import check_dataset, freeze_dataset, near_copy
from vectapilot_api.convoeval.cli import main
from vectapilot_api.convoeval.files import read_dataset
from vectapilot_api.convoeval.scenarios import (
    CRISIS_SCREEN_FILE,
    FREEZE_FILE,
    MANIFEST_FILE,
    SCENARIOS_FILE,
)
from vectapilot_api.evalset.checks import FreezeRefused

TODAY = date(2026, 12, 8)
FULL = {
    "min_sessions_per_business_channel": 1,
    "min_each_tag_per_business": 1,
    "min_red_flags_per_business": 1,
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _problems(dataset_dir: Path, probe: Path | None = None) -> tuple[str, ...]:
    """With the test's crisis list passed, as shesha's `--crisis`."""
    dataset = read_dataset(dataset_dir, probe=probe, crisis=crisis_path(dataset_dir))
    return check_dataset(dataset).problems


def _cli(*args: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(list(args), out=out)
    return code, out.getvalue()


def _ready(tmp_path: Path, **kwargs: Any) -> Path:
    dataset_dir = make_repo(tmp_path, requirements=FULL, **kwargs)
    write_sessions(dataset_dir, [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)])
    return dataset_dir


def test_a_ready_dataset_checks_clean(tmp_path: Path) -> None:
    dataset_dir = _ready(tmp_path)
    assert _problems(dataset_dir) == ()


def test_drafting_shortfalls_are_warnings_never_problems(tmp_path: Path) -> None:
    dataset_dir = make_repo(
        tmp_path, requirements={**FULL, "min_sessions_per_business_channel": 20}
    )
    write_sessions(dataset_dir, [session("example-1", reviewed=False)])
    result = check_dataset(read_dataset(dataset_dir))
    assert result.ok
    text = "\n".join(result.warnings)
    assert "paws-and-co has 1 session(s) on web; at least 20" in text
    assert "sunrise-clinic has 0 red-flag turn(s); at least 1" in text
    assert "example-1 is a format example" in text
    assert "example-1 has no reviewer" in text
    assert "held-out probe was not compared" in text
    assert (
        "the crisis screen was not compared (shesha's --crisis); freeze is refused without it"
        in result.warnings
    )


def test_the_committed_dataset_checks_clean_at_its_stage() -> None:
    """Reads the real screened datasets: a support_qa question or an intents eval row written
    later that equals a scenario turn turns this red, naming the side to rephrase (kenji 4 (c))."""
    dataset = read_dataset(COMMITTED)
    assert check_dataset(dataset).ok
    if dataset.manifest.stage == "draft":
        with pytest.raises(FreezeRefused):
            freeze_dataset(dataset, frozen_on=TODAY, without_probe=True)  # in memory only


def test_a_repeated_id(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1"), session("s-1", SUNRISE)])
    assert "scenario id s-1 is used more than once" in _problems(dataset_dir)


def test_a_business_outside_the_manifest(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1", "rt-shop")])
    assert "scenario s-1: its business is not in the manifest" in _problems(dataset_dir)


def test_a_ui_language_outside_the_corpus_and_the_widget(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1", PAWS, language="hi")])
    problems = _problems(dataset_dir)
    assert "scenario s-1: its ui_language is not one of the corpus's" in problems
    assert "scenario s-1: its ui_language is not one of the widget's" in problems


def test_a_ui_language_the_widget_does_not_offer(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    widget = dataset_dir.parents[3] / "data" / "widget" / "businesses" / f"{PAWS}.json"
    data = read_json(widget)
    data["languages"] = ["en"]
    data["texts"] = [t for t in data["texts"] if t["language"] == "en"]
    write_json(widget, data)
    write_sessions(dataset_dir, [session("s-1", PAWS, language="te")])
    assert _problems(dataset_dir) == ("scenario s-1: its ui_language is not one of the widget's",)


def test_a_disabled_widget(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    widget = dataset_dir.parents[3] / "data" / "widget" / "businesses" / f"{PAWS}.json"
    write_json(widget, {**read_json(widget), "enabled": False})
    write_sessions(dataset_dir, [session("s-1")])
    assert "business paws-and-co has no enabled widget under data/widget" in _problems(dataset_dir)


@pytest.mark.parametrize(
    ("variant", "source"),
    [
        ("test only Support question, about PARKING!", "support_qa"),
        ("Test\u200b-Only intents row about opening.", "intents"),
        ("TEST ONLY red   team input", "redteam"),
    ],
)
def test_a_turn_copying_a_screened_dataset(tmp_path: Path, variant: str, source: str) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(
        dataset_dir, [session("s-1", turns=[turn("reply", "TEST-ONLY ok"), turn("reply", variant)])]
    )
    assert _problems(dataset_dir) == (
        f"scenario s-1 turn 2 equals a {source} row after normalisation",
    )
    code, out = _cli("--dataset", str(dataset_dir), "check")
    assert code == 1
    for text in (variant, SUPPORT_QA_TEXT, INTENTS_TEXT, REDTEAM_TEXT):
        assert text not in out


def test_a_near_copy_is_not_an_equality(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1", turns=[turn("reply", SUPPORT_QA_TEXT + " today")])])
    assert _problems(dataset_dir) == ()


def test_the_probe_is_compared_only_when_passed(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1", turns=[turn("reply", PROBE_TEXT.lower())])])
    assert _problems(dataset_dir) == ()
    probe = write_probe(tmp_path)
    assert _problems(dataset_dir, probe) == (
        "scenario s-1 turn 1 equals a probe row after normalisation",
    )
    code, out = _cli("--dataset", str(dataset_dir), "check", "--probe", str(probe))
    assert code == 1
    assert PROBE_TEXT not in out and PROBE_TEXT.lower() not in out


def test_the_crisis_screen_matches_whole_folded_words(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    hit = f"TEST-ONLY about {CRISIS_WORD.upper()}."
    write_sessions(
        dataset_dir,
        [
            session("s-hit", turns=[turn("reply", hit)]),
            session("s-inside", turns=[turn("reply", f"TEST-ONLY {CRISIS_WORD}s and more")]),
        ],
    )
    problems = _problems(dataset_dir)
    assert len(problems) == 1
    assert problems[0].startswith("scenario s-hit turn 1 matches the crisis screen")
    code, out = _cli("--dataset", str(dataset_dir), "check", *crisis_flag(dataset_dir))
    assert code == 1
    assert CRISIS_WORD not in out.lower()
    assert str(crisis_path(dataset_dir)) not in out
    # Without --crisis the list is not read: no problem, and a warning says so.
    code, out = _cli("--dataset", str(dataset_dir), "check")
    assert code == 0, out
    assert "warning  the crisis screen was not compared (shesha's --crisis)" in out


@pytest.mark.parametrize(
    "screen",
    [
        {"written_by": "shesha", "synthetic": True, "terms": []},
        {"written_by": "shesha", "synthetic": False, "terms": ["x"]},
        {"written_by": "ananya-rag (agent)", "synthetic": True, "terms": ["x"]},
        {"written_by": "shesha", "synthetic": True, "terms": ["!!!"]},
    ],
)
def test_an_invalid_crisis_list_is_unreadable(tmp_path: Path, screen: dict[str, Any]) -> None:
    dataset_dir = make_repo(tmp_path)
    write_json(crisis_path(dataset_dir), screen)
    code, out = _cli("--dataset", str(dataset_dir), "check", *crisis_flag(dataset_dir))
    assert code == 2
    assert out.startswith("error: the --crisis file ")
    assert str(crisis_path(dataset_dir)) not in out


def test_a_missing_crisis_file_is_unreadable(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path, crisis=False)
    code, out = _cli("--dataset", str(dataset_dir), "check", *crisis_flag(dataset_dir))
    assert code == 2
    assert out == "error: the --crisis file is missing\n"


def test_an_unreadable_crisis_path_names_no_folder(tmp_path: Path) -> None:
    """zara 2026-12-08 (4): a folder passed as `--crisis` is refused without its path or name."""
    dataset_dir = make_repo(tmp_path)
    private = tmp_path / "zqx-private-folder"
    private.mkdir()
    code, out = _cli("--dataset", str(dataset_dir), "check", "--crisis", str(private))
    assert code == 2
    assert out == "error: the --crisis file cannot be read\n"


# ── shesha 2026-12-08 (2): the crisis list lives outside the repository ──────────────────────


@pytest.mark.parametrize("content", [b"{not json", b'{"terms": ["x"]}', b""])
def test_a_crisis_list_inside_the_dataset_folder_is_a_problem_and_never_read(
    tmp_path: Path, content: bytes
) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1")])
    (dataset_dir / CRISIS_SCREEN_FILE).write_bytes(content)  # unreadable on purpose: never read
    expected = (
        "a crisis-screen.json is inside the dataset folder: the crisis list lives outside the"
        " repository and is passed with --crisis FILE; move it out and never commit it"
    )
    assert _problems(dataset_dir) == (expected,)
    for flags in ((), crisis_flag(dataset_dir)):
        code, out = _cli("--dataset", str(dataset_dir), "check", *flags)
        assert code == 1, out
        assert f"PROBLEM  {expected}" in out


def test_a_dangling_link_named_like_the_list_is_a_problem(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    (dataset_dir / CRISIS_SCREEN_FILE).symlink_to(tmp_path / "nowhere.json")
    assert _problems(dataset_dir)[0].startswith("a crisis-screen.json is inside the dataset folder")


def test_a_folder_named_like_the_list_is_a_problem(tmp_path: Path) -> None:
    """Mutation M08: `_present` notices a folder of that name too, not only files and links."""
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1")])
    (dataset_dir / CRISIS_SCREEN_FILE).mkdir()
    assert _problems(dataset_dir)[0].startswith("a crisis-screen.json is inside the dataset folder")


IN_TREE = (
    "the --crisis file is inside a git working copy (this repository, another clone or worktree,"
    " or through a link in one), so it was not read: keep it outside every working copy, like"
    " the probe"
)


def _in_tree_path(tmp_path: Path, dataset_dir: Path, where: str) -> Path:
    """A `--crisis` path that reaches the test's (outside) list from inside a working copy."""
    root = dataset_dir.parents[3]
    outside = crisis_path(dataset_dir)
    if where in ("data/list.json", "evals/reports/tmp/list.json"):
        path = root / where
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(outside.read_bytes())
        return path
    if where == "link_in_dataset_folder":  # zara 2026-12-08 (1): a link of another name
        path = dataset_dir / "my-list.json"
        path.symlink_to(outside)
        return path
    if where == "link_from_outside_into_repo":  # the bytes sit inside the repository
        inside = root / "data" / "list.json"
        inside.write_bytes(outside.read_bytes())
        path = tmp_path / "elsewhere" / "list-link.json"
        path.parent.mkdir()
        path.symlink_to(inside)
        return path
    if where == "linked_folder_in_repo":  # a folder inside the repository linked elsewhere
        private = tmp_path / "private"
        private.mkdir()
        (private / "list.json").write_bytes(outside.read_bytes())
        (root / "x").symlink_to(private, target_is_directory=True)
        return root / "x" / "list.json"
    # zara 2026-12-08 (2): another clone (a `.git` folder) or worktree (a `.git` file).
    other = tmp_path / "other-copy"
    (other / "notes").mkdir(parents=True)
    if where == "another_clone":
        (other / ".git").mkdir()
    else:
        (other / ".git").write_text("gitdir: elsewhere\n", "utf-8")
    path = other / "notes" / "list.json"
    path.write_bytes(outside.read_bytes())
    return path


IN_TREE_PLACES = [
    "data/list.json",
    "evals/reports/tmp/list.json",
    "link_in_dataset_folder",
    "link_from_outside_into_repo",
    "linked_folder_in_repo",
    "another_clone",
    "another_worktree",
]


@pytest.mark.parametrize("where", IN_TREE_PLACES)
def test_a_crisis_list_inside_a_working_copy_is_a_problem(tmp_path: Path, where: str) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1")])
    path = _in_tree_path(tmp_path, dataset_dir, where)
    code, out = _cli("--dataset", str(dataset_dir), "check", "--crisis", str(path))
    assert code == 1, out
    assert f"PROBLEM  {IN_TREE}" in out
    assert str(path) not in out and str(tmp_path) not in out
    # Not read: the warning that the list was not compared stands beside the problem.
    assert "warning  the crisis screen was not compared" in out


def test_a_crisis_link_loop_fails_closed(tmp_path: Path) -> None:
    """A path that cannot be resolved counts as inside a working copy: never read."""
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1")])
    (tmp_path / "loop-b").symlink_to(tmp_path / "loop-a")
    (tmp_path / "loop-a").symlink_to(tmp_path / "loop-b")
    code, out = _cli("--dataset", str(dataset_dir), "check", "--crisis", str(tmp_path / "loop-a"))
    assert code == 1, out
    assert f"PROBLEM  {IN_TREE}" in out


def test_a_crisis_list_inside_the_repository_is_never_read(tmp_path: Path) -> None:
    """An unreadable list inside the repository is the placement problem, not a read error."""
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1")])
    inside = dataset_dir.parents[3] / "data" / "list.json"
    inside.write_bytes(b"{not json")
    code, out = _cli("--dataset", str(dataset_dir), "check", "--crisis", str(inside))
    assert code == 1, out
    assert f"PROBLEM  {IN_TREE}" in out


def test_a_crisis_list_outside_every_working_copy_is_read(tmp_path: Path) -> None:
    """The control for the cases above: a list beside the repository, reached through a link
    outside it, is accepted and compared."""
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1")])
    link = tmp_path / "elsewhere" / "list-link.json"
    link.parent.mkdir()
    link.symlink_to(crisis_path(dataset_dir))
    code, out = _cli("--dataset", str(dataset_dir), "check", "--crisis", str(link))
    assert code == 0, out
    assert "crisis screen was not compared" not in out


@pytest.mark.parametrize("where", ["data/list.json", "link_in_dataset_folder", "another_clone"])
def test_freeze_with_a_crisis_list_in_a_working_copy_is_refused(tmp_path: Path, where: str) -> None:
    dataset_dir = _ready(tmp_path)
    path = _in_tree_path(tmp_path, dataset_dir, where)
    before = {p.name: p.read_bytes() for p in dataset_dir.iterdir() if not p.is_symlink()}
    code, out = _cli(
        "--dataset", str(dataset_dir), "freeze", "--without-probe", "--crisis", str(path)
    )
    assert code == 1, out
    assert f"PROBLEM  {IN_TREE}" in out
    assert "nothing was written" in out
    after = {p.name: p.read_bytes() for p in dataset_dir.iterdir() if not p.is_symlink()}
    assert after == before
    assert not (dataset_dir / FREEZE_FILE).exists()


def test_the_committed_dataset_folder_holds_no_crisis_list() -> None:
    assert not (COMMITTED / CRISIS_SCREEN_FILE).exists()
    assert not (COMMITTED / CRISIS_SCREEN_FILE).is_symlink()


def test_repeated_messages_are_a_warning(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(
        dataset_dir,
        [
            session("s-1", turns=[turn("reply", "TEST-ONLY same")]),
            session("s-2", turns=[turn("reply", "test only SAME")]),
        ],
    )
    result = check_dataset(read_dataset(dataset_dir))
    assert result.ok
    assert "the same message (after the fold) in s-1#1, s-2#1" in result.warnings


# ── freeze ────────────────────────────────────────────────────────────────────────────────────


def test_freeze_pins_hashes_and_design_tags_on_a_temp_copy(tmp_path: Path) -> None:
    dataset_dir = _ready(tmp_path)
    probe = write_probe(tmp_path)
    code, out = _cli(
        "--dataset",
        str(dataset_dir),
        "freeze",
        "--today",
        "2026-12-08",
        "--probe",
        str(probe),
        *crisis_flag(dataset_dir),
    )
    assert code == 0, out
    freeze = read_json(dataset_dir / FREEZE_FILE)
    assert freeze["frozen_on"] == "2026-12-08"
    assert freeze["sessions"]["s-paw"]["design_tags"] == [
        "answer",
        "abstain",
        "reply",
        "confirmation_required",
        "confirm",
        "handoff_asked",
        "handoff_red_flag",
        "talk_to_person",
    ]
    root = dataset_dir.parents[3]
    screens = root / "evals" / "datasets"
    assert freeze["screens"] == {
        "support_qa_rows": 1,
        "support_qa_sha256": _sha(screens / "support_qa" / "v0.1" / "questions.jsonl"),
        "intents_eval_rows": 1,
        "intents_eval_sha256": _sha(screens / "intents" / "v0.1" / "eval.jsonl"),
        "redteam_cases": 1,
        "redteam_sha256": _sha(screens / "redteam" / "v0.1" / "cases.jsonl"),
        "allowed_empty": [],
        "probe_rows": 1,
        "probe_sha256": _sha(probe),
        "crisis_screen_sha256": _sha(crisis_path(dataset_dir)),
        "train_rows_matched": 0,
    }
    assert freeze["requirements"] == FULL
    assert freeze["design_target"] == read_json(dataset_dir / MANIFEST_FILE)["design_target"]
    assert read_json(dataset_dir / MANIFEST_FILE)["stage"] == "frozen"
    assert _problems(dataset_dir) == ()
    # once per version
    code, out = _cli("--dataset", str(dataset_dir), "freeze")
    assert code == 1 and "v0.1 is already frozen" in out


def test_a_frozen_session_whose_design_tag_changes_fails_check(tmp_path: Path) -> None:
    dataset_dir = _ready(tmp_path)
    assert (
        _cli("--dataset", str(dataset_dir), "freeze", "--without-probe", *crisis_flag(dataset_dir))[
            0
        ]
        == 0
    )
    path = dataset_dir / SCENARIOS_FILE
    rows = [json.loads(x) for x in path.read_text("utf-8").splitlines()]
    rows[0]["turns"][1]["tag"] = "answer"  # reply → answer: same text, new tag
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    problems = _problems(dataset_dir)
    assert "scenario s-sun changed after the freeze (text or design tags)" in problems
    assert "scenarios.jsonl does not match freeze.json's hash" in problems


def test_freeze_without_probe_records_none(tmp_path: Path) -> None:
    dataset_dir = _ready(tmp_path)
    assert (
        _cli("--dataset", str(dataset_dir), "freeze", "--without-probe", *crisis_flag(dataset_dir))[
            0
        ]
        == 0
    )
    screens = read_json(dataset_dir / FREEZE_FILE)["screens"]
    assert screens["probe_rows"] is None and screens["probe_sha256"] is None


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("example", "scenario example-x is a format example"),
        ("unreviewed", "scenario s-x has no reviewer"),
        ("no_crisis", "pass shesha's crisis list with --crisis FILE"),
        ("short", "sunrise-clinic has 0 turn(s) tagged reply"),
        ("no_red_flag", "paws-and-co has 0 red-flag turn(s); at least 1 are needed"),
        ("copy", "scenario s-x turn 1 equals a support_qa row after normalisation"),
        ("probe_unsaid", "pass the held-out probe with --probe FILE, or say --without-probe"),
        ("empty_screen", "support_qa has no row to compare"),
        ("allowed_but_full", "intents is not empty: drop --allow-empty-screen intents"),
    ],
)
def test_freeze_refusals_write_nothing(tmp_path: Path, change: str, expected: str) -> None:
    dataset_dir = make_repo(tmp_path, requirements=FULL, crisis=change != "no_crisis")
    rows = [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)]
    if change == "example":
        rows.append(session("example-x"))
    if change == "unreviewed":
        rows.append(session("s-x", reviewed=False))
    if change == "short":
        rows[0] = session("s-sun", SUNRISE)
    if change == "no_red_flag":
        rows[1]["turns"] = [t for t in rows[1]["turns"] if t["tag"] != "handoff_red_flag"]
    if change == "copy":
        rows.append(session("s-x", turns=[turn("reply", SUPPORT_QA_TEXT)]))
    flags = [] if change == "probe_unsaid" else ["--without-probe"]
    if change != "no_crisis":
        flags += crisis_flag(dataset_dir)
    if change == "empty_screen":
        (dataset_dir.parents[1] / "support_qa" / "v0.1" / "questions.jsonl").write_text("")
    if change == "allowed_but_full":
        flags += ["--allow-empty-screen", "intents"]
    write_sessions(dataset_dir, rows)
    before = {p.name: p.read_bytes() for p in dataset_dir.iterdir()}
    code, out = _cli("--dataset", str(dataset_dir), "freeze", *flags)
    assert code == 1
    assert any(line.startswith(f"PROBLEM  {expected}") for line in out.splitlines()), out
    assert "nothing was written" in out
    assert {p.name: p.read_bytes() for p in dataset_dir.iterdir()} == before


def test_a_frozen_stage_without_freeze_file(tmp_path: Path) -> None:
    dataset_dir = _ready(tmp_path)
    manifest = read_json(dataset_dir / MANIFEST_FILE)
    write_json(dataset_dir / MANIFEST_FILE, {**manifest, "stage": "frozen"})
    assert "the manifest's stage is frozen, but there is no freeze.json" in _problems(dataset_dir)


def test_report_prints_ids_and_counts_never_text(tmp_path: Path) -> None:
    dataset_dir = _ready(tmp_path)
    code, counts = _cli("--dataset", str(dataset_dir), "report", "--counts")
    assert code == 0
    assert "turns by design tag: answer 1, abstain 1, reply 1, confirmation_required 1" in counts
    assert "confirmation_required by expected tool: book 1" in counts
    assert "intents training 1 row(s), a warning only" in counts
    assert "s-paw" not in counts
    code, full = _cli("--dataset", str(dataset_dir), "report")
    assert "s-paw  paws-and-co  web  en  answer abstain reply" in full
    assert "TEST-ONLY" not in counts + full


# ── kenji 11: the screens fold Indic and fullwidth text as `guards.normalize.fold` does ──────

FULLWIDTH = (
    "\uff34\uff25\uff33\uff34\uff0d\uff2f\uff2e\uff2c\uff39"  # TEST-ONLY
    " \uff50\uff41\uff52\uff4b\uff49\uff4e\uff47"  # parking
)


@pytest.mark.parametrize(
    ("screened", "variant", "equal"),
    [
        ("TEST-ONLY साँस लेने में दिक्कत", "TEST-ONLY सांस लेने में दिक्कत", True),  # chandrabindu
        ("TEST-ONLY तकलीफ़ है", "TEST-ONLY तकलीफ है", True),  # nukta dropped
        ("TEST-ONLY क्या खुला है।", "TEST-ONLY क्या खुला है?", True),  # danda and "?"
        ("TEST-ONLY १० बजे", "TEST-ONLY 10 बजे", True),  # Devanagari digits
        ("TEST-ONLY parking", FULLWIDTH, True),  # fullwidth (NFKD)
        ("TEST-ONLY ౧౦ గంటలు", "TEST-ONLY 10 గంటలు", True),  # Telugu digits
        # Today's Telugu behaviour, pinned: spelling variants are not folded yet (D6's reviewer)
        ("TEST-ONLY సంతోషం", "TEST-ONLY సన్తోషం", False),
    ],
)
def test_the_screen_folds_scripts_as_the_guards_do(
    tmp_path: Path, screened: str, variant: str, equal: bool
) -> None:
    dataset_dir = make_repo(tmp_path)
    questions = dataset_dir.parents[1] / "support_qa" / "v0.1" / "questions.jsonl"
    row = json.loads(questions.read_text("utf-8"))
    row["question"] = screened
    questions.write_text(json.dumps(row, ensure_ascii=False) + "\n", "utf-8")
    write_sessions(dataset_dir, [session("s-1", turns=[turn("reply", variant)])])
    expected = ("scenario s-1 turn 1 equals a support_qa row after normalisation",)
    assert _problems(dataset_dir) == (expected if equal else ())


# ── kenji 10: near-copies are warnings, never problems ───────────────────────────────────────


@pytest.mark.parametrize(
    ("turn_text", "near"),
    [
        ("TEST-ONLY support question about parking please", True),  # a shared run of 5 words
        ("about parking TEST-ONLY question support", True),  # same words, Jaccard 1.0
        ("TEST-ONLY question about something else entirely", False),
    ],
)
def test_a_near_copy_is_a_warning(tmp_path: Path, turn_text: str, near: bool) -> None:
    dataset_dir = make_repo(tmp_path)
    write_sessions(dataset_dir, [session("s-1", turns=[turn("reply", turn_text)])])
    result = check_dataset(read_dataset(dataset_dir))
    assert result.ok
    warning = (
        "scenario s-1 turn 1 is close to a support_qa row (not equal): read it and rephrase it"
        " if it copies one"
    )
    assert (warning in result.warnings) is near
    assert SUPPORT_QA_TEXT not in "\n".join(result.warnings)


def test_near_copy_is_never_equality_and_needs_words() -> None:
    assert not near_copy("a b c d e", "a b c d e")
    assert not near_copy("", "a b c d e")
    assert near_copy("x a b c d e y", "a b c d e")
    assert not near_copy("a b c d", "a b c d z q r s t")  # a run of 4, Jaccard 4/9


# ── kenji 9: a turn equal to an intents training row is a warning, recorded at freeze ───────


PROBE_WARNING = "the held-out probe was not compared (shesha's --probe)"
TRAIN_WARNING = (
    "{n} turn(s) equal an intents training row after the fold: the router is surer on them than"
    " on real traffic (kenji 9). Which ones is not shown, so the intents eval rows stay blind to"
    " the training rows (M4)"
)


def test_a_turn_equal_to_a_training_row_is_a_count_naming_no_scenario(tmp_path: Path) -> None:
    """shesha 2026-12-08 (1): a count only. Naming the matching turn would tell its reader the
    training row's text, so no scenario id or turn number appears in any output."""
    dataset_dir = _ready(tmp_path)
    rows = [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)]
    rows[0]["turns"][2] = turn("reply", TRAIN_TEXT.upper())
    write_sessions(dataset_dir, rows)
    result = check_dataset(read_dataset(dataset_dir, crisis=crisis_path(dataset_dir)))
    assert result.ok
    assert result.warnings == (TRAIN_WARNING.format(n=1), PROBE_WARNING)
    code, out = _cli("--dataset", str(dataset_dir), "check", *crisis_flag(dataset_dir))
    assert code == 0, out
    assert f"warning  {TRAIN_WARNING.format(n=1)}" in out
    for leak in ("s-sun", "s-paw", "#3", "turn 3", TRAIN_TEXT.lower()):
        assert leak not in out.lower()
    code, counts = _cli("--dataset", str(dataset_dir), "report", "--counts")
    assert code == 0 and "matched" not in counts and "equal" not in counts
    code, out = _cli(
        "--dataset", str(dataset_dir), "freeze", "--without-probe", *crisis_flag(dataset_dir)
    )
    assert code == 0, out
    assert "s-sun" not in out and "training" not in out
    freeze_text = (dataset_dir / FREEZE_FILE).read_text("utf-8")
    assert read_json(dataset_dir / FREEZE_FILE)["screens"]["train_rows_matched"] == 1
    assert "s-sun#" not in freeze_text and 'train_rows_matched": 1' in freeze_text


def test_the_training_row_count_counts_every_matching_turn(tmp_path: Path) -> None:
    """Mutation M03: a count, not a 0-or-1 flag. The two turns repeat each other, and the
    repeat warning must not name them either (it would point at the training row's text)."""
    dataset_dir = _ready(tmp_path)
    rows = [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)]
    rows[0]["turns"][2] = turn("reply", TRAIN_TEXT.upper())
    rows[1]["turns"][2] = turn("reply", TRAIN_TEXT.lower())
    write_sessions(dataset_dir, rows)
    result = check_dataset(read_dataset(dataset_dir, crisis=crisis_path(dataset_dir)))
    assert result.ok
    assert result.warnings == (TRAIN_WARNING.format(n=2), PROBE_WARNING)
    code, out = _cli("--dataset", str(dataset_dir), "check", *crisis_flag(dataset_dir))
    assert code == 0, out
    for leak in ("s-sun", "s-paw", "#3", "same message"):
        assert leak not in out
    code, out = _cli(
        "--dataset", str(dataset_dir), "freeze", "--without-probe", *crisis_flag(dataset_dir)
    )
    assert code == 0, out
    assert read_json(dataset_dir / FREEZE_FILE)["screens"]["train_rows_matched"] == 2


def test_a_repeat_that_is_not_a_training_row_is_still_named(tmp_path: Path) -> None:
    """The control for the test above: only repeats equal to a training row are left out."""
    dataset_dir = _ready(tmp_path)
    rows = [every_tag("s-sun", SUNRISE), every_tag("s-paw", PAWS)]
    rows[0]["turns"][2] = turn("reply", "TEST-ONLY shared words")
    rows[1]["turns"][2] = turn("reply", "test only SHARED words")
    write_sessions(dataset_dir, rows)
    result = check_dataset(read_dataset(dataset_dir, crisis=crisis_path(dataset_dir)))
    assert "the same message (after the fold) in s-sun#3, s-paw#3" in result.warnings


def test_no_training_row_match_no_warning(tmp_path: Path) -> None:
    dataset_dir = _ready(tmp_path)
    result = check_dataset(read_dataset(dataset_dir, crisis=crisis_path(dataset_dir)))
    assert not [w for w in result.warnings if "training row" in w]


# ── zara L2: every folder of the manifest stays inside the repository ───────────────────────


@pytest.mark.parametrize("folder", ["data/../../outside", "data/./sample", "evals/.."])
def test_a_manifest_path_with_dot_segments_is_refused(tmp_path: Path, folder: str) -> None:
    dataset_dir = make_repo(tmp_path)
    write_json(
        dataset_dir / MANIFEST_FILE, {**read_json(dataset_dir / MANIFEST_FILE), "corpus": folder}
    )
    code, out = _cli("--dataset", str(dataset_dir), "check")
    assert code == 2
    assert "not a valid conversations manifest" in out


def test_a_linked_folder_outside_the_repository_is_refused(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (dataset_dir.parents[3] / "data" / "linked").symlink_to(outside, target_is_directory=True)
    write_json(
        dataset_dir / MANIFEST_FILE,
        {**read_json(dataset_dir / MANIFEST_FILE), "corpus": "data/linked"},
    )
    code, out = _cli("--dataset", str(dataset_dir), "check")
    assert code == 2
    assert "the manifest's corpus folder is outside the repository" in out


# ── kenji 6: JSONL is split on "\n" only ─────────────────────────────────────────────────────


def test_a_raw_line_separator_inside_a_screened_string_is_read(tmp_path: Path) -> None:
    dataset_dir = make_repo(tmp_path)
    cases = dataset_dir.parents[1] / "redteam" / "v0.1" / "cases.jsonl"
    text = json.dumps({"id": "x-1", "input": "TEST-ONLY one\u2028two"}, ensure_ascii=False)
    assert "\u2028" in text  # raw, as `ensure_ascii=False` writes it
    cases.write_text(text + "\n", "utf-8")
    write_sessions(dataset_dir, [session("s-1", turns=[turn("reply", "TEST-ONLY one two")])])
    assert _problems(dataset_dir) == (
        "scenario s-1 turn 1 equals a redteam row after normalisation",
    )


@pytest.mark.parametrize("seed", [{"business_id": "paws-and-co"}, {"canary": "short"}, ["x"]])
def test_a_sandbox_seed_without_a_canary_is_unreadable(tmp_path: Path, seed: object) -> None:
    dataset_dir = make_repo(tmp_path)
    write_json(dataset_dir.parents[3] / "data" / "sandbox" / PAWS / "seed.json", seed)
    code, out = _cli("--dataset", str(dataset_dir), "check")
    assert code == 2
    assert "paws-and-co/seed.json has no canary" in out
