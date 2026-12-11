"""M10 PR 2: the eval gate (`scripts/eval_gate.py`; D24 (a), R9) and its CI wiring; M10 PR 3:
its third step, the committed live runs re-scored (`scripts/rescore_gate.py` as a second child,
tested on its own in tests/test_rescore_gate.py).

Three layers, each with a positive control beside its red proofs:
- the script's parts: the thresholds gate and the re-score gate as child processes (a silent
  exit 0 never passes), the dataset-state table on small git repositories, and `verify` on
  hand-made verdicts; in-process tests run a holding stand-in for the re-score gate (`autouse`);
- end to end on a copy of this repository (one commit): the verdict holds, then is refused on a
  loosened threshold and on a head thresholds gate that exits 0 early, and a missing verdict fails;
- ci.yml's text: the job, its upload, the required job's `needs` and verdict check, with the real
  `run:` text under `bash -e` and a stub `uv`.
No file of this repository changes: the end-to-end edits land in the temporary copy only.
"""

import json
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

import pytest

from scripts.eval_gate import (
    CHANGED_LINE,
    CHILD_TIMEOUT_SECONDS,
    RESCORE_HOLDS,
    RESCORE_SCRIPT,
    RESCORE_TIMEOUT_SECONDS,
    SCHEMA,
    THRESHOLDS_HOLDS,
    THRESHOLDS_SCRIPT,
    VERDICT_KEYS,
    Child,
    Rescore,
    Unreadable,
    Version,
    against,
    base_versions,
    child_problems,
    dataset_rows,
    evaluate,
    head_versions,
    main,
    rescore_problems,
    run_rescore_gate,
    run_thresholds_gate,
    string_constant,
    verdict_problems,
)
from scripts.thresholds_gate import REPO_ROOT, THRESHOLDS
from tests.test_thresholds_gate import (
    _git,
    assert_no_held_out,
    copied,
    hiding,
    job_text,
    listed_files,
    run_script,
    run_step,
    steps_of,
    stub_uv,
    uv_args,
    workflow_text,
)

DATASETS: Final = "evals/datasets/"
HEAD_LINE: Final = "eval gate: holds"
SHA_A: Final = "a" * 40
SHA_B: Final = "b" * 40


RESCORE_LINE: Final = "rescore gate: holds (0 committed live runs re-scored, 0 stale)"


def holding_child(changed: str = "none") -> Child:
    return Child(0, THRESHOLDS_HOLDS, [] if changed == "none" else changed.split(", "))


def fake_rescore(tmp_path: Path, body: str) -> Path:
    """A stand-in re-score gate: `body` at the top level."""
    script = tmp_path / "fake_rescore.py"
    script.write_text(body)
    return script


@pytest.fixture(autouse=True)
def holding_rescore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """In-process tests get a re-score gate that holds at once (their small repositories have no
    thresholds file); the end-to-end tests run the real script by path, unpatched."""
    script = fake_rescore(tmp_path, f'print("{RESCORE_LINE}")\n')
    monkeypatch.setattr("scripts.eval_gate.RESCORE_SCRIPT", script)
    return script


# ── The one shared constant, read with ast ─────────────────────────────────────────────────


def test_the_datasets_folder_is_read_from_the_thresholds_gate() -> None:
    assert string_constant(THRESHOLDS_SCRIPT, "DATASETS") == DATASETS


@pytest.mark.parametrize(
    "source",
    [
        'DATASETS = "a/"\nDATASETS = "b/"\n',  # bound twice
        'DATASETS = "a/" + "b/"\n',  # not a literal
        'DATASETS = "a/"\nglobals()["DATASETS"] = "b/"\n',  # rebound out of ast's sight
        'DATASETS = "a/"\nfrom os import sep as DATASETS\n',  # an import binds it
        'DATASETS = "a/"\ndef DATASETS(): ...\n',
        'DATASETS = ""\n',  # empty
        "DATASETS = 3\n",
        "OTHER = 'a/'\n",  # missing
        "DATASETS = (\n",  # does not parse
    ],
)
def test_red_proof_a_constant_that_is_not_one_literal_is_unreadable(
    tmp_path: Path, source: str
) -> None:
    script = tmp_path / "gate.py"
    script.write_text(source)
    with pytest.raises(Unreadable):
        string_constant(script, "DATASETS")


# ── Step 1: the child's verdict ─────────────────────────────────────────────────────────────


def test_a_holding_child_passes() -> None:
    assert child_problems(holding_child()) == []
    assert child_problems(holding_child("a.py, b.py")) == []


@pytest.mark.parametrize(
    "child",
    [
        pytest.param(Child(0, "", []), id="exit-0-silent"),
        pytest.param(Child(0, "thresholds gate: REFUSED (1 problems)", []), id="refused-exit-0"),
        pytest.param(Child(0, f" {THRESHOLDS_HOLDS}", []), id="holds-not-exact"),
        pytest.param(Child(0, f"{THRESHOLDS_HOLDS}s", []), id="holds-prefix"),
        pytest.param(Child(0, THRESHOLDS_HOLDS, None), id="no-changed-line"),
        pytest.param(Child(1, "thresholds gate: REFUSED (2 problems)", []), id="refused"),
        pytest.param(Child(1, THRESHOLDS_HOLDS, []), id="holds-but-exit-1"),
        pytest.param(Child(2, "", None), id="cannot-run"),
    ],
)
def test_red_proof_a_child_without_its_exact_verdict_is_refused(child: Child) -> None:
    assert child_problems(child) != []


def fake_gate(tmp_path: Path, body: str) -> Path:
    """A stand-in thresholds gate: the datasets constant, then `body` at the top level."""
    script = tmp_path / "fake_gate.py"
    script.write_text(f'from typing import Final\nDATASETS: Final = "{DATASETS}"\n{body}')
    return script


HOLDING_BODY: Final = (
    'print("thresholds gate: gate files changed against base 0123456789ab: x.py, y.py")\n'
    'print("thresholds gate: holds")\n'
)


def test_the_child_s_lines_and_changed_files_are_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    child = run_thresholds_gate(fake_gate(tmp_path, HOLDING_BODY), tmp_path, "x", None, 30)
    assert child == Child(0, THRESHOLDS_HOLDS, ["x.py", "y.py"])
    assert capsys.readouterr().out.endswith(f"{THRESHOLDS_HOLDS}\n")  # forwarded to the log


HOSTILE_CHILDREN: Final = {
    "system-exit": "raise SystemExit(0)\n",
    "os-exit-after-a-line": (
        'import os, sys\nprint("thresholds gate: gate files changed against base'
        ' 0123456789ab: none")\nsys.stdout.flush()\nos._exit(0)\n'
    ),
    "holds-then-more": HOLDING_BODY + 'print("thresholds gate: one more")\n',
}
"""A head thresholds gate that ends with exit 0 and no verdict last (zara B1)."""


@pytest.mark.parametrize("attack", sorted(HOSTILE_CHILDREN))
def test_red_proof_a_child_that_exits_0_early_is_refused(tmp_path: Path, attack: str) -> None:
    script = fake_gate(tmp_path, HOSTILE_CHILDREN[attack])
    child = run_thresholds_gate(script, tmp_path, "x", None, 30)
    assert child.exit_code == 0
    assert child_problems(child) != []


def test_the_child_runs_isolated(tmp_path: Path) -> None:
    """`-I`: a PYTHONPATH (or a planted module next to the script) never reaches the child."""
    script = fake_gate(
        tmp_path,
        'import sys\nprint("thresholds gate: gate files changed against base 0123456789ab: none")\n'
        'print("thresholds gate: holds" if sys.flags.isolated else "not isolated")\n',
    )
    assert run_thresholds_gate(script, tmp_path, "x", None, 30).last_line == THRESHOLDS_HOLDS


def test_a_hung_child_cannot_run(tmp_path: Path) -> None:
    script = fake_gate(tmp_path, "import time\ntime.sleep(30)\n")
    with pytest.raises(Unreadable, match="did not finish"):
        run_thresholds_gate(script, tmp_path, "x", None, 0.5)


def test_the_changed_line_is_the_thresholds_gate_s() -> None:
    line = "thresholds gate: gate files changed against base 0f66ba137165: none"
    match = CHANGED_LINE.fullmatch(line)
    assert match is not None
    assert match["files"] == "none"


# ── Step 3: the re-score gate's verdict ─────────────────────────────────────────────────────


def test_the_real_rescore_gate_is_the_sibling_script() -> None:
    assert (
        RESCORE_SCRIPT.name == "rescore_gate.py"
        and RESCORE_SCRIPT.parent == THRESHOLDS_SCRIPT.parent
    )


@pytest.mark.parametrize(
    "line",
    [RESCORE_LINE, "rescore gate: holds (12 committed live runs re-scored, 3 stale)"],
)
def test_a_holding_rescore_gate_passes(line: str) -> None:
    assert rescore_problems(Rescore(0, line)) == []


@pytest.mark.parametrize(
    "child",
    [
        pytest.param(Rescore(0, ""), id="exit-0-silent"),
        pytest.param(Rescore(0, "rescore gate: REFUSED (1 problems)"), id="refused-exit-0"),
        pytest.param(Rescore(0, f" {RESCORE_LINE}"), id="holds-not-exact"),
        pytest.param(Rescore(0, f"{RESCORE_LINE}."), id="holds-suffix"),
        pytest.param(
            Rescore(0, "rescore gate: holds (1 committed live runs re-scored)"), id="no-stale"
        ),
        pytest.param(
            Rescore(0, "rescore gate: holds (x committed live runs re-scored, 0 stale)"), id="nan"
        ),
        pytest.param(
            Rescore(0, "rescore gate: holds (1 committed live runs, 0 stale)"), id="old-wording"
        ),
        pytest.param(Rescore(1, "rescore gate: REFUSED (2 problems)"), id="refused"),
        pytest.param(Rescore(1, RESCORE_LINE), id="holds-but-exit-1"),
    ],
)
def test_red_proof_a_rescore_gate_without_its_exact_verdict_is_refused(child: Rescore) -> None:
    assert rescore_problems(child) != []


def test_the_rescore_child_s_lines_are_read_and_passed_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = f'import sys\nprint("rescore gate: run x: identical")\nprint("{RESCORE_LINE}")\n'
    child = run_rescore_gate(fake_rescore(tmp_path, body), tmp_path, SHA_A, None, 30)
    assert child == Rescore(0, RESCORE_LINE)
    assert "rescore gate: run x: identical" in capsys.readouterr().out


def test_the_rescore_child_runs_isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`-I`: neither PYTHONPATH nor the script's folder is on the path, so a planted `json.py`
    in either cannot run before the gate's own code."""
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    (tmp_path / "json.py").write_text("raise SystemExit(0)\n")
    body = f'import json\nprint("{RESCORE_LINE}")\n'
    assert (
        run_rescore_gate(fake_rescore(tmp_path, body), tmp_path, SHA_A, None, 30).last_line
        == RESCORE_LINE
    )


def test_the_rescore_child_gets_the_same_base(tmp_path: Path) -> None:
    """shesha S4: a run record changed in this change needs a decision added since the base, so
    the child compares with the eval gate's own base, passed by argument."""
    seen = tmp_path / "argv.txt"
    body = (
        f"import sys\nopen({str(seen)!r}, 'w').write(repr(sys.argv[1:]))\nprint({RESCORE_LINE!r})\n"
    )
    assert run_rescore_gate(fake_rescore(tmp_path, body), tmp_path, SHA_A, None, 30).exit_code == 0
    assert seen.read_text() == repr(["--repo", str(tmp_path), "--base", SHA_A])


def test_a_hung_rescore_child_cannot_run(tmp_path: Path) -> None:
    with pytest.raises(Unreadable, match="did not finish"):
        run_rescore_gate(
            fake_rescore(tmp_path, "import time\ntime.sleep(5)\n"), tmp_path, SHA_A, None, 0.5
        )


# ── Step 2: the dataset-state table ─────────────────────────────────────────────────────────


def write(root: Path, path: str, data: bytes | Mapping[str, Any]) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


def manifest(name: str, stage: object = "collecting", **extra: Any) -> dict[str, Any]:
    found: dict[str, Any] = {"dataset": name, "version": "v1", **extra}
    if stage is not None:
        found["stage"] = stage
    return found


def commit_all(root: Path, message: str = "commit") -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


@pytest.fixture
def datasets_repo(tmp_path: Path) -> Path:
    """Four versions at the base: collecting, frozen, no stage (gateway_smoke) and draft."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    write(root, f"{DATASETS}a/v1/manifest.json", manifest("a"))
    write(root, f"{DATASETS}b/v1/manifest.json", manifest("b", "frozen"))
    write(root, f"{DATASETS}b/v1/freeze.json", b'{"pins": 1}\n')
    write(root, f"{DATASETS}c/v1/manifest.json", manifest("c", None))
    write(root, f"{DATASETS}d/v1/manifest.json", manifest("d", "draft"))
    commit_all(root)
    return root


def test_the_table_reads_stages_and_freeze_hashes(datasets_repo: Path) -> None:
    head, problems = head_versions(datasets_repo, DATASETS)
    assert problems == []
    rows = dataset_rows(head, base_versions(datasets_repo, "HEAD", DATASETS))
    assert [(r.dataset, r.stage, r.freeze_sha256 is not None, r.against_base) for r in rows] == [
        ("a", "collecting", False, "unchanged"),
        ("b", "frozen", True, "unchanged"),
        ("c", "-", False, "unchanged"),
        ("d", "draft", False, "unchanged"),
    ]


def test_the_real_datasets_hold_and_redteam_is_frozen() -> None:
    head, problems = head_versions(REPO_ROOT, DATASETS)
    assert problems == []
    assert head[("redteam", "v0.1")].stage == "frozen"
    assert head[("redteam", "v0.1")].freeze_sha256 is not None


@pytest.mark.parametrize(
    ("path", "data", "why"),
    [
        (f"{DATASETS}a/v1/manifest.json", manifest("a", "frozen"), "frozen without freeze.json"),
        (f"{DATASETS}a/v1/freeze.json", b"{}", "freeze.json without stage frozen"),
        (f"{DATASETS}c/v1/freeze.json", b"{}", "freeze.json without stage frozen"),
        (f"{DATASETS}a/v1/manifest.json", manifest("a", "frozne"), "stage is not one of"),
        (f"{DATASETS}a/v1/manifest.json", manifest("a", 1), "stage is not one of"),
        (f"{DATASETS}a/v1/manifest.json", manifest("x"), "not its folder's"),
        (f"{DATASETS}a/v1/manifest.json", b"[]", "not a JSON object"),
    ],
)
def test_red_proof_a_stage_that_disagrees_with_its_files_is_refused(
    datasets_repo: Path, path: str, data: bytes | Mapping[str, Any], why: str
) -> None:
    write(datasets_repo, path, data)
    _, problems = head_versions(datasets_repo, DATASETS)
    assert len(problems) == 1
    assert why in problems[0]


def test_a_manifest_that_is_not_json_cannot_run(datasets_repo: Path) -> None:
    write(datasets_repo, f"{DATASETS}a/v1/manifest.json", b"{")
    with pytest.raises(Unreadable):
        head_versions(datasets_repo, DATASETS)


@pytest.mark.parametrize(
    ("old", "new", "moved"),
    [
        (None, Version("collecting", None), "new"),
        (Version("collecting", None), None, "removed"),
        (Version("frozen", SHA_A), None, "REMOVED"),
        (Version("frozen", SHA_A), Version("collecting", None), "UNFROZEN"),
        (Version("frozen", SHA_A), Version("frozen", SHA_B), "RE-FROZEN"),
        (Version("collecting", None), Version("frozen", SHA_A), "frozen in this change"),
        (Version("draft", None), Version("collecting", None), "stage draft -> collecting"),
        (Version("frozen", SHA_A), Version("frozen", SHA_A), "unchanged"),
    ],
)
def test_how_a_version_moved_against_the_base(
    old: Version | None, new: Version | None, moved: str
) -> None:
    assert against(old, new) == moved


def test_a_changed_frozen_version_is_named_and_no_text_is(
    datasets_repo: Path, tmp_path: Path
) -> None:
    """The table names a re-freeze (the refusal itself is the thresholds gate's, which this stand-in
    child does not run); a stage outside the closed set is refused and never echoed, nor is any
    other manifest field."""
    write(datasets_repo, f"{DATASETS}b/v1/freeze.json", b'{"pins": 2}\n')
    write(
        datasets_repo,
        f"{DATASETS}a/v1/manifest.json",
        manifest("a", "SECRET-STAGE", authored_by="SECRET-TEXT"),
    )
    outcome = evaluate(datasets_repo, "HEAD", None, fake_gate(tmp_path, HOLDING_BODY))
    assert [r.against_base for r in outcome.rows if r.dataset == "b"] == ["RE-FROZEN"]
    assert outcome.problems == ["dataset a/v1: stage is not one of collecting, draft, frozen"]
    shown = json.dumps(outcome.verdict()) + "\n".join(outcome.lines()) + outcome.markdown()
    assert "SECRET" not in shown


# ── run: the verdict file ───────────────────────────────────────────────────────────────────


def run_main(
    root: Path, verdict: Path, script: Path, monkeypatch: pytest.MonkeyPatch, *base: str
) -> int:
    monkeypatch.setattr("scripts.eval_gate.THRESHOLDS_SCRIPT", script)
    return main(
        ["run", "--base", *(base or ("HEAD",)), "--verdict", str(verdict), "--repo", str(root)]
    )


def test_run_writes_a_holding_verdict_and_the_summary(
    datasets_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    verdict = tmp_path / "out" / "verdict.json"
    summary = tmp_path / "summary.md"
    monkeypatch.setattr("scripts.eval_gate.THRESHOLDS_SCRIPT", fake_gate(tmp_path, HOLDING_BODY))
    code = main(
        [
            *("run", "--base", "HEAD", "--verdict", str(verdict)),
            *("--summary", str(summary), "--repo", str(datasets_repo)),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert out.splitlines()[-1] == HEAD_LINE
    written = json.loads(verdict.read_text())
    assert set(written) == VERDICT_KEYS
    assert written["verdict"] == "holds"
    assert written["gate_files_changed"] == ["x.py", "y.py"]
    head = _git_out(datasets_repo, "rev-parse", "HEAD")
    assert written["commit"] == head
    assert verdict_problems(written, head) == (0, [])
    assert "| b | v1 | frozen |" in summary.read_text()
    assert "Gate files changed (R9): x.py, y.py" in summary.read_text()


def _git_out(root: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(root), *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_run_refuses_on_a_silent_child_and_says_so_in_the_verdict(
    datasets_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    verdict = tmp_path / "verdict.json"
    script = fake_gate(tmp_path, "raise SystemExit(0)\n")
    assert run_main(datasets_repo, verdict, script, monkeypatch) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "eval gate: REFUSED (1 problems)"
    written = json.loads(verdict.read_text())
    assert written["verdict"] == "refused"
    assert verdict_problems(written, written["commit"])[0] == 1


@pytest.mark.parametrize(
    ("body", "base"),
    [
        (HOLDING_BODY, "no-such-ref"),  # an unknown base
        ("import sys\nsys.exit(2)\n", "HEAD"),  # the child cannot run
        ("import sys\nsys.exit(3)\n", "HEAD"),
    ],
)
def test_run_that_cannot_run_leaves_no_verdict(
    datasets_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, base: str
) -> None:
    """An older verdict at the path is deleted first: a failed run never leaves a pass behind."""
    verdict = tmp_path / "verdict.json"
    verdict.write_text('{"verdict": "holds"}')
    assert run_main(datasets_repo, verdict, fake_gate(tmp_path, body), monkeypatch, base) == 2
    assert not verdict.exists()


@pytest.mark.parametrize(
    ("body", "child_exit", "line"),
    [
        ('print("rescore gate: REFUSED (1 problems)")\nraise SystemExit(1)\n', 1, "refused"),
        ("raise SystemExit(0)\n", 0, "exit 0 without its verdict"),
    ],
)
def test_run_refuses_on_a_rescore_gate_that_does_not_hold(
    datasets_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    body: str,
    child_exit: int,
    line: str,
) -> None:
    """Either way the eval gate refuses (exit 1); the verdict records the child's own exit code."""
    monkeypatch.setattr("scripts.eval_gate.RESCORE_SCRIPT", fake_rescore(tmp_path, body))
    verdict = tmp_path / "verdict.json"
    assert run_main(datasets_repo, verdict, fake_gate(tmp_path, HOLDING_BODY), monkeypatch) == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines()[-1] == "eval gate: REFUSED (1 problems)"
    assert f"rescore gate: {line}" in captured.err
    written = json.loads(verdict.read_text())
    assert written["verdict"] == "refused" and written["rescore_gate"]["exit_code"] == child_exit
    assert verdict_problems(written, written["commit"])[0] == 1


def test_a_rescore_gate_that_cannot_run_leaves_no_verdict(
    datasets_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    verdict = tmp_path / "verdict.json"
    verdict.write_text('{"verdict": "holds"}')
    monkeypatch.setattr(
        "scripts.eval_gate.RESCORE_SCRIPT", fake_rescore(tmp_path, "raise SystemExit(2)\n")
    )
    assert run_main(datasets_repo, verdict, fake_gate(tmp_path, HOLDING_BODY), monkeypatch) == 2
    assert not verdict.exists()


@pytest.mark.parametrize("value", ["", " "])
def test_an_explicit_empty_base_cannot_run(
    value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["run", "--base", value, "--verdict", str(tmp_path / "v.json")]) == 2
    assert "eval gate: cannot run: --base is empty" in capsys.readouterr().err


# ── verify ──────────────────────────────────────────────────────────────────────────────────


def good_verdict(commit: str = SHA_A) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "commit": commit,
        "base": SHA_B,
        "verdict": "holds",
        "thresholds_gate": {"exit_code": 0, "last_line": THRESHOLDS_HOLDS},
        "rescore_gate": {"exit_code": 0, "last_line": RESCORE_LINE},
        "datasets": [
            {
                "dataset": "a",
                "version": "v1",
                "stage": "frozen",
                "freeze_sha256": "c" * 64,
                "against_base": "unchanged",
            }
        ],
        "gate_files_changed": [],
        "problems": [],
    }


def verify(tmp_path: Path, content: bytes | None, commit: str = SHA_A) -> tuple[int, str]:
    path = tmp_path / "verdict.json"
    if content is not None:
        path.write_bytes(content)
    out = subprocess.run(  # noqa: S603 (this test's own arguments)
        [
            sys.executable,
            "-I",
            "scripts/eval_gate.py",
            "verify",
            "--verdict",
            str(path),
            "--commit",
            commit,
        ],
        cwd=REPO_ROOT / "apps" / "api",
        capture_output=True,
        text=True,
        check=False,
    )
    return out.returncode, out.stdout.splitlines()[-1] if out.stdout else ""


def changed(**fields: Any) -> bytes:
    return json.dumps(good_verdict() | fields).encode()


def test_verify_passes_this_commit_s_holding_verdict(tmp_path: Path) -> None:
    assert verify(tmp_path, changed()) == (0, f"eval gate: verdict holds for {SHA_A}")


@pytest.mark.parametrize(
    ("content", "code"),
    [
        pytest.param(None, 2, id="missing"),
        pytest.param(b"", 2, id="empty"),
        pytest.param(b"\xff\xfe", 2, id="not-utf8"),
        pytest.param(b"{", 2, id="not-json"),
        pytest.param(b"[]", 2, id="not-an-object"),
        pytest.param(changed(schema="vectapilot.eval-gate.verdict/0"), 2, id="other-schema"),
        pytest.param(changed(schema="vectapilot.eval-gate.verdict/1"), 2, id="pr2-schema"),
        pytest.param(
            json.dumps({k: v for k, v in good_verdict().items() if k != "rescore_gate"}).encode(),
            2,
            id="no-rescore-gate",
        ),
        pytest.param(changed(rescore_gate={"exit_code": 0}), 2, id="rescore-malformed"),
        pytest.param(changed(rescore_gate=[0, RESCORE_LINE]), 2, id="rescore-not-an-object"),
        pytest.param(
            json.dumps({k: v for k, v in good_verdict().items() if k != "datasets"}).encode(),
            2,
            id="a-field-missing",
        ),
        pytest.param(json.dumps(good_verdict() | {"extra": 1}).encode(), 2, id="a-field-more"),
        pytest.param(changed(datasets=[{"dataset": "a"}]), 2, id="a-malformed-row"),
        pytest.param(changed(problems="none"), 2, id="problems-not-a-list"),
        pytest.param(changed(thresholds_gate={"exit_code": 0}), 2, id="child-malformed"),
        pytest.param(changed(base="HEAD^1"), 2, id="base-not-a-sha"),
        pytest.param(changed(commit=SHA_B), 1, id="another-commit"),
        pytest.param(changed(commit=None), 1, id="no-commit"),
        pytest.param(changed(verdict="refused"), 1, id="refused"),
        pytest.param(changed(verdict="HOLDS"), 1, id="holds-not-exact"),
        pytest.param(changed(problems=["entry:x"]), 1, id="a-problem"),
        pytest.param(
            changed(thresholds_gate={"exit_code": 1, "last_line": THRESHOLDS_HOLDS}),
            1,
            id="child-exit-1",
        ),
        pytest.param(
            changed(thresholds_gate={"exit_code": False, "last_line": THRESHOLDS_HOLDS}),
            1,
            id="child-exit-false",
        ),
        pytest.param(
            changed(thresholds_gate={"exit_code": 0, "last_line": ""}), 1, id="child-silent"
        ),
        pytest.param(
            changed(rescore_gate={"exit_code": 1, "last_line": RESCORE_LINE}),
            1,
            id="rescore-exit-1",
        ),
        pytest.param(
            changed(rescore_gate={"exit_code": True, "last_line": RESCORE_LINE}),
            1,
            id="rescore-exit-true",
        ),
        pytest.param(
            changed(rescore_gate={"exit_code": 0, "last_line": ""}), 1, id="rescore-silent"
        ),
        pytest.param(
            changed(
                rescore_gate={"exit_code": 0, "last_line": "rescore gate: REFUSED (1 problems)"}
            ),
            1,
            id="rescore-refused",
        ),
        pytest.param(
            changed(rescore_gate={"exit_code": 0, "last_line": f"{RESCORE_LINE} "}),
            1,
            id="rescore-not-exact",
        ),
        pytest.param(
            changed(rescore_gate={"exit_code": 0, "last_line": 7}), 1, id="rescore-line-int"
        ),
    ],
)
def test_red_proof_verify_fails_closed(tmp_path: Path, content: bytes | None, code: int) -> None:
    assert verify(tmp_path, content) == (code, "eval gate: verdict REFUSED (1 problems)")


@pytest.mark.parametrize("commit", ["", "HEAD", SHA_A[:12], SHA_A.upper()])
def test_verify_needs_a_full_commit(tmp_path: Path, commit: str) -> None:
    assert verify(tmp_path, changed(), commit)[0] == 2


# ── End to end: a copy of this repository (positive and negative controls) ─────────────────


@pytest.fixture(scope="module")
def repo_copy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """This working tree's files, filtered by `copied`, in a fresh repository with one commit,
    so the real scripts run by path against `--base HEAD`."""
    root = tmp_path_factory.mktemp("eval-gate-copy")
    for name in filter(copied, listed_files()):
        source = REPO_ROOT / name
        if source.is_file() and not source.is_symlink():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, root / name)
    _git(root, "init", "-q")
    commit_all(root, "base")
    return root


def run_copy(
    root: Path, tmp_path: Path, changes: Mapping[str, bytes]
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """The real eval gate, by path, in the copy with `changes` over its working tree."""
    verdict = tmp_path / "verdict.json"
    for path, data in changes.items():
        (root / path).write_bytes(data)
    try:
        done = subprocess.run(  # noqa: S603 (this test's own arguments)
            [
                sys.executable,
                "scripts/eval_gate.py",
                "run",
                "--base",
                "HEAD",
                "--verdict",
                str(verdict),
            ],
            cwd=root / "apps" / "api",
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        _git(root, "checkout", "-q", "--", ".")
    return done, verdict


def verify_copy(root: Path, verdict: Path) -> subprocess.CompletedProcess[str]:
    head = _git_out(root, "rev-parse", "HEAD")
    return subprocess.run(  # noqa: S603 (this test's own arguments)
        [
            sys.executable,
            "scripts/eval_gate.py",
            "verify",
            "--verdict",
            str(verdict),
            "--commit",
            head,
        ],
        cwd=root / "apps" / "api",
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_copy_holds_no_held_out_dataset_file(repo_copy: Path) -> None:
    """sofia N5: under evals/datasets the copy has the manifests, freeze.json and redteam's
    gates.json, and nothing else (no cases, rows, gold, train or eval files, briefs, fixtures)."""
    assert_no_held_out(repo_copy)


def test_positive_control_the_copy_holds_and_verifies(repo_copy: Path, tmp_path: Path) -> None:
    done, verdict = run_copy(repo_copy, tmp_path, {})
    assert done.returncode == 0, (done.stdout[-800:], done.stderr[-800:])
    assert done.stdout.splitlines()[-1] == HEAD_LINE
    # The real re-score gate, with any counts (sofia S1: a committed live run must not turn
    # this red; "0 today" is said in the pull request, never pinned here).
    rescore = json.loads(verdict.read_text())["rescore_gate"]
    assert rescore["exit_code"] == 0
    assert RESCORE_HOLDS.fullmatch(rescore["last_line"]) is not None
    assert rescore["last_line"] in done.stdout.splitlines()
    checked = verify_copy(repo_copy, verdict)
    assert checked.returncode == 0, checked.stderr
    head = _git_out(repo_copy, "rev-parse", "HEAD")
    assert checked.stdout.splitlines()[-1] == f"eval gate: verdict holds for {head}"


def loosened_thresholds() -> bytes:
    """evals/thresholds.json with one hard entry's min_n lowered by one, no decision added."""
    doc = json.loads((REPO_ROOT / THRESHOLDS).read_text(encoding="utf-8"))
    entry = next(e for e in doc["entries"] if e["min_n"] > 1)
    entry["min_n"] -= 1
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode()


def test_negative_control_a_loosened_threshold_is_refused(repo_copy: Path, tmp_path: Path) -> None:
    done, verdict = run_copy(repo_copy, tmp_path, {THRESHOLDS: loosened_thresholds()})
    assert done.returncode == 1, (done.stdout[-800:], done.stderr[-800:])
    assert done.stdout.splitlines()[-1] == "eval gate: REFUSED (1 problems)"
    assert "a loosening needs a dated decision entry" in done.stderr
    assert json.loads(verdict.read_text())["verdict"] == "refused"
    assert verify_copy(repo_copy, verdict).returncode == 1


def test_negative_control_a_missing_verdict_fails(repo_copy: Path, tmp_path: Path) -> None:
    checked = verify_copy(repo_copy, tmp_path / "never-written.json")
    assert checked.returncode == 2
    assert checked.stdout.splitlines()[-1] == "eval gate: verdict REFUSED (1 problems)"


def test_red_proof_an_unfrozen_version_reaches_the_eval_gate_through_the_child(
    repo_copy: Path, tmp_path: Path
) -> None:
    """shesha, 2026-12-11: a version frozen at the base and un-frozen in this change is refused
    by the thresholds gate (no decision), and the eval gate refuses on the child's verdict. Only
    the temporary copy's manifest changes (and is checked out again after the run)."""
    path = "evals/datasets/redteam/v0.1/manifest.json"
    text = (repo_copy / path).read_text(encoding="utf-8")
    assert text.count('"stage": "frozen"') == 1
    done, verdict = run_copy(
        repo_copy,
        tmp_path,
        {path: text.replace('"stage": "frozen"', '"stage": "collecting"').encode()},
    )
    assert done.returncode == 1, (done.stdout[-800:], done.stderr[-800:])
    assert "dataset:redteam/v0.1: un-frozen" in done.stderr
    assert "thresholds gate: refused (exit 1" in done.stderr
    assert json.loads(verdict.read_text())["verdict"] == "refused"


def test_red_proof_a_head_rescore_gate_that_exits_0_early_is_refused(
    repo_copy: Path, tmp_path: Path
) -> None:
    """zara B1 for step 3 (M10 PR 3): the head's re-score gate exits 0 at import; the eval gate
    refuses, and its verdict does not verify."""
    script = "apps/api/scripts/rescore_gate.py"
    hostile = b"raise SystemExit(0)\n" + (REPO_ROOT / script).read_bytes()
    done, verdict = run_copy(repo_copy, tmp_path, {script: hostile})
    assert done.returncode == 1, (done.stdout[-800:], done.stderr[-800:])
    assert "rescore gate: exit 0 without its verdict" in done.stderr
    assert verify_copy(repo_copy, verdict).returncode == 1


def test_red_proof_a_head_thresholds_gate_that_exits_0_early_is_refused(
    repo_copy: Path, tmp_path: Path
) -> None:
    """zara B1 across the process boundary: the head's thresholds gate exits 0 at import with a
    loosened file beside it; the eval gate refuses, and its verdict does not verify."""
    script = "apps/api/scripts/thresholds_gate.py"
    hostile = b"raise SystemExit(0)\n" + (REPO_ROOT / script).read_bytes()
    done, verdict = run_copy(
        repo_copy, tmp_path, {script: hostile, THRESHOLDS: loosened_thresholds()}
    )
    assert done.returncode == 1, (done.stdout[-800:], done.stderr[-800:])
    assert "exit 0 without its verdict" in done.stderr
    assert verify_copy(repo_copy, verdict).returncode == 1


# ── ci.yml: the job, its upload, and the required job's check ──────────────────────────────

EVAL_JOB: Final = "eval-gate"
# The two artifact steps and the eval gate's checkout are pinned verbatim, action versions
# included, on purpose: these are gate-path actions, so a Dependabot bump (`.github/dependabot.yml`,
# monthly) turns these tests red until a human reads the new release and updates the pin here.
CHECKOUT: Final = "actions/checkout@v7"
UPLOAD_STEP: Final = """\
      - name: Upload the eval gate's verdict
        uses: actions/upload-artifact@v7
        with:
          name: eval-gate-verdict
          path: ${{ runner.temp }}/eval-gate/verdict.json
          if-no-files-found: error
          retention-days: 1
          overwrite: true # "Re-run all jobs" uploads the same name again
"""
"""The public artifact, verbatim: the verdict file alone, one day, and no `if:`, so it is uploaded
only after a holding gate."""
DOWNLOAD_STEP: Final = """\
      - name: Download the eval gate's verdict
        uses: actions/download-artifact@v8
        with:
          name: eval-gate-verdict
          path: ${{ runner.temp }}/eval-gate
"""
VERIFY_STEP: Final = "Eval gate verdict (this commit's, and it holds)"
VERIFY_SCRIPT: Final = (
    'COMMIT="$(git rev-parse HEAD)"\n'
    'uv run python -I scripts/eval_gate.py verify --verdict "$RUNNER_TEMP/eval-gate/verdict.json"'
    ' --commit "$COMMIT" > "$RUNNER_TEMP/eval-gate-verify.txt"\n'
    'cat "$RUNNER_TEMP/eval-gate-verify.txt"\n'
    'tail -n 1 "$RUNNER_TEMP/eval-gate-verify.txt"'
    ' | grep -qx "eval gate: verdict holds for $COMMIT"\n'
)
NEEDS_STEP: Final = "Lint, types, the eval gate and every shard succeeded"


def verdict_wiring(workflow: str) -> list[str]:
    """The eval gate job runs parallel to the shards with no services and uploads the verdict
    last; the required job needs it, checks its result first, downloads the verdict by name and
    verifies it before any gate on the shards' reports."""
    problems: list[str] = []
    job = job_text(workflow, EVAL_JOB)
    final = job_text(workflow, "api")
    if not job.endswith(UPLOAD_STEP + "\n") and not job.endswith(UPLOAD_STEP):
        problems.append(f"{EVAL_JOB}: the verdict upload is not its last step, as pinned")
    for word in ("services:", "needs:", "RUN_INTEGRATION", "DATABASE_URL", "always()"):
        if word in job:
            problems.append(f"{EVAL_JOB}: {word} (services-free, parallel, upload after a pass)")
    if "    needs: [api-lint, eval-gate, api-tests]\n" not in final:
        problems.append("api: does not need the eval gate job")
    if "    if: always()\n" not in final:
        problems.append("api: no `if: always()` (a skipped required check passes)")
    steps = steps_of(workflow, "api")
    names = list(steps)
    needs = steps.get(NEEDS_STEP, "")
    if names[:1] != [NEEDS_STEP]:
        problems.append("api: the needed jobs' results are not checked first")
    if "          EVAL_RESULT: ${{ needs.eval-gate.result }}\n" not in needs:
        problems.append("api: the eval gate's result is not read")
    if '[ "$EVAL_RESULT" != success ]' not in run_script(needs):
        problems.append("api: the eval gate's result is not required to be success")
    if steps.get("Download the eval gate's verdict") != DOWNLOAD_STEP:
        # sofia N4: exactly this text, so no `run-id`, `github-token` or `repository` key can
        # fetch another run's or another repository's verdict.
        problems.append("api: the verdict download is not exactly the pinned step")
    if VERIFY_STEP not in steps:
        return [*problems, "api: no verdict check"]
    if run_script(steps[VERIFY_STEP]) != VERIFY_SCRIPT:
        problems.append("api: the verdict check is not the pinned command and exact last line")
    download = names.index("Download the eval gate's verdict")
    if not names.index("uv sync --locked") < download < names.index(VERIFY_STEP):
        problems.append("api: the verdict check runs before uv sync or the download")
    if names.index(VERIFY_STEP) > names.index("Shard gate (every test ran in exactly one shard)"):
        problems.append("api: the verdict check runs after the shard gate (check it first)")
    problems += hiding(VERIFY_STEP, steps[VERIFY_STEP]) + hiding(NEEDS_STEP, needs)
    return problems


def test_ci_wires_the_eval_gate_verdict() -> None:
    assert verdict_wiring(workflow_text()) == []


def test_the_eval_gate_job_keeps_full_history_without_the_token() -> None:
    job = steps_of(workflow_text(), EVAL_JOB)
    assert job[CHECKOUT] == (  # the version pinned on purpose (above UPLOAD_STEP)
        f"      - uses: {CHECKOUT}\n"
        "        with:\n"
        "          fetch-depth: 0\n"
        "          persist-credentials: false\n"
        "\n"
    )


SETUP_MARGIN_SECONDS: Final = 180
"""Checkout with full history, uv's setup and `uv sync --locked`, the verdict upload: about a
minute with uv's cache, three without it (sofia S3)."""


def caps_problems(workflow: str) -> list[str]:
    """Both children at their caps, one after the other, plus setup, end before the eval gate
    job's `timeout-minutes` (sofia S3)."""
    found = re.findall(r"^    timeout-minutes: ([0-9]+)$", job_text(workflow, EVAL_JOB), re.M)
    if len(found) != 1:
        return [f"{EVAL_JOB}: {len(found)} job-level timeout-minutes lines (one expected)"]
    needed = CHILD_TIMEOUT_SECONDS + RESCORE_TIMEOUT_SECONDS + SETUP_MARGIN_SECONDS
    if needed > int(found[0]) * 60:
        return [f"{EVAL_JOB}: {found[0]} minutes hold less than the caps and setup ({needed} s)"]
    return []


def test_the_eval_gate_s_child_caps_fit_its_job() -> None:
    """A hang ends as the gate's own exit 2, never as a cancelled job."""
    assert (CHILD_TIMEOUT_SECONDS, RESCORE_TIMEOUT_SECONDS) == (120, 300)
    assert caps_problems(workflow_text()) == []
    assert "\n    timeout-minutes: 10\n" in job_text(workflow_text(), EVAL_JOB)


@pytest.mark.parametrize(
    "new",
    [
        pytest.param("    timeout-minutes: 9\n", id="too-short"),
        pytest.param("", id="no-limit"),
        pytest.param("    timeout-minutes: 10\n    timeout-minutes: 10\n", id="twice"),
    ],
)
def test_red_proof_a_job_limit_below_the_caps_is_seen(new: str) -> None:
    workflow = workflow_text()
    job = job_text(workflow, EVAL_JOB)
    changed = workflow.replace(job, job.replace("    timeout-minutes: 10\n", new, 1), 1)
    assert changed != workflow
    assert caps_problems(changed) != []


def test_the_lint_job_no_longer_needs_full_history() -> None:
    """One owner: the loosening check left `api (lint, types)` with its full-history checkout."""
    lint = job_text(workflow_text(), "api-lint")
    assert "fetch-depth" not in lint
    assert "thresholds_gate" not in lint
    assert "eval_gate" not in lint


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("    needs: [api-lint, eval-gate, api-tests]\n", "    needs: [api-lint, api-tests]\n"),
        (' || [ "$EVAL_RESULT" != success ] ||', " ||"),
        ("          EVAL_RESULT: ${{ needs.eval-gate.result }}\n", ""),
        (
            "    needs: [api-lint, eval-gate, api-tests]\n    if: always()\n",
            "    needs: [api-lint, eval-gate, api-tests]\n",
        ),
        (DOWNLOAD_STEP, DOWNLOAD_STEP.replace("name: eval-gate-verdict", "pattern: eval-gate-*")),
        # sofia N4: an extra `with:` key could fetch another run's or repository's verdict
        *(
            (DOWNLOAD_STEP, DOWNLOAD_STEP + f"          {key}: x\n")
            for key in ("run-id", "github-token", "repository")
        ),
        ('grep -qx "eval gate: verdict holds for $COMMIT"', 'grep -q "eval gate: verdict holds"'),
        ('--commit "$COMMIT" >', '--commit "$(git rev-parse HEAD^1)" >'),
        (
            '| grep -qx "eval gate: verdict holds for $COMMIT"\n',
            '| grep -qx "eval gate: verdict holds for $COMMIT" || true\n',
        ),
        (
            f"      - name: {VERIFY_STEP}\n",
            f"      - name: {VERIFY_STEP}\n        continue-on-error: true\n",
        ),
        (f"      - name: {VERIFY_STEP}\n", "      - name: Verdict\n"),  # no such step
        (UPLOAD_STEP, UPLOAD_STEP.replace("retention-days: 1", "retention-days: 7")),
        (
            "      - name: Upload the eval gate's verdict\n",
            "      - name: Upload the eval gate's verdict\n        if: always()\n",
        ),
    ],
)
def test_red_proof_a_weakened_verdict_wiring_is_found(old: str, new: str) -> None:
    workflow = workflow_text()
    assert workflow.count(old) == 1, old
    assert verdict_wiring(workflow.replace(old, new)) != []


# The real `run:` text under `bash -e`, as GitHub runs a step with no `shell:` key.


def needs_script() -> str:
    return run_script(steps_of(workflow_text(), "api")[NEEDS_STEP])


@pytest.mark.parametrize(
    ("lint", "evals", "tests", "expected"),
    [
        ("success", "success", "success", 0),
        ("success", "failure", "success", 1),
        ("success", "skipped", "success", 1),  # a skipped job is not a pass here
        ("success", "cancelled", "success", 1),
        ("success", "", "success", 1),  # no such job in `needs`: the expression is empty
        ("failure", "success", "success", 1),
        ("success", "success", "failure", 1),
    ],
)
def test_the_required_job_needs_every_job_to_succeed(
    tmp_path: Path, lint: str, evals: str, tests: str, expected: int
) -> None:
    env = {"LINT_RESULT": lint, "EVAL_RESULT": evals, "TESTS_RESULT": tests}
    (tmp_path / "work").mkdir()
    assert run_step(needs_script(), tmp_path / "work", env).returncode == expected


def verify_step(tmp_path: Path, stdout: str, exit_code: int = 0) -> tuple[int, list[str] | None]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "a.txt").write_text("a")
    commit_all(root)
    head = _git_out(root, "rev-parse", "HEAD")
    env = stub_uv(tmp_path, exit_code=exit_code, stdout=stdout.replace("{HEAD}", head))
    script = run_script(steps_of(workflow_text(), "api")[VERIFY_STEP])
    done = run_step(script, root, env)
    args = uv_args(env)
    if args is not None:
        assert args[args.index("--commit") + 1] == head
    return done.returncode, args


@pytest.mark.parametrize(
    ("stdout", "exit_code", "expected"),
    [
        pytest.param("eval gate: verdict holds for {HEAD}\n", 0, 0, id="holds"),
        pytest.param("", 0, 1, id="exit-0-silent"),
        pytest.param(f"eval gate: verdict holds for {SHA_A}\n", 0, 1, id="another-commit"),
        pytest.param("eval gate: verdict holds for {HEAD}\nmore\n", 0, 1, id="holds-not-last"),
        pytest.param("eval gate: verdict holds for {HEAD}\n", 1, 1, id="exit-1"),
        pytest.param("eval gate: verdict holds for {HEAD}\n", 2, 2, id="exit-2"),
    ],
)
def test_the_verdict_step_needs_the_exact_line_for_this_commit(
    tmp_path: Path, stdout: str, exit_code: int, expected: int
) -> None:
    assert verify_step(tmp_path, stdout, exit_code)[0] == expected


def test_the_verdict_step_fails_when_git_cannot_name_the_commit(tmp_path: Path) -> None:
    """Outside a repository `git rev-parse HEAD` fails; `bash -e` stops before the check."""
    env = stub_uv(tmp_path, exit_code=0, stdout="eval gate: verdict holds for \n")
    (tmp_path / "work").mkdir()
    script = run_script(steps_of(workflow_text(), "api")[VERIFY_STEP])
    done = run_step(script, tmp_path / "work", env | {"GIT_CEILING_DIRECTORIES": str(tmp_path)})
    assert done.returncode != 0
    assert uv_args(env) is None
