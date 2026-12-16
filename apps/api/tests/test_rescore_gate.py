"""M10 PR 3: committed live runs re-scored, and staleness (`scripts/rescore_gate.py`; D21).

Four layers, each with a positive control beside its red proofs:
- the script's tables against the harnesses' own constants (file names, folder names, ledgers,
  run.json fields), and the literal copy sets (never a file with model or customer text);
- discovery of HEAD's `evals/reports/` on hand-made tree entries;
- re-scoring per harness: a fixture run folder of each of the six harnesses with a `summarize`,
  built by that harness's own test helpers (synthetic TEST-ONLY data; never a held-out dataset
  file), re-summarized byte for byte from a copy of its inputs (positive control), and refused
  after one stored value changes (negative control);
- end to end on small git repositories: a committed live run holds, then is refused or reported
  stale, with the exact last line, and nothing under `evals/reports/` changes.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

import pytest

from scripts.rescore_gate import (
    HARNESSES,
    HOLDS,
    JSON_SCHEMA,
    LEDGERS,
    REPORTS,
    RUN_FIELDS,
    Blob,
    Folder,
    Kind,
    RunJson,
    child_env,
    dataset_folder,
    discover,
    evaluate,
    first_difference,
    kind_of,
    main,
    path_map,
    read_run_json,
    rescore_files,
    stale_reasons,
    summarize_command,
)
from scripts.thresholds_gate import REPO_ROOT

SCRIPT: Final = REPO_ROOT / "apps" / "api" / "scripts" / "rescore_gate.py"
STAMP: Final = "20261211T090000Z"
OID: Final = "0" * 40

TEXT_FILES: Final = frozenset(
    {
        "answers.jsonl",  # support_qa: the system's replies
        "replies.jsonl",  # tool_calls: the model's replies
        "values.jsonl",  # doc_extraction: extracted field values
        "inputs.jsonl",  # conversations: the customer messages sent
        "embeddings.jsonl",  # intents: vectors of the rows
        "trace-join.jsonl",  # conversations: trace ids (git-ignored for a live run)
    }
)
"""Files that hold model output, customer text, values or trace ids: never copied, never read."""


def kind(dataset: str, tag: str) -> Kind:
    found = kind_of(dataset, f"{STAMP}-{tag}")
    assert found is not None, (dataset, tag)
    return found


# ── The tables, against the harnesses' own constants ────────────────────────────────────────


COPY_SETS: Final = {
    ("support_qa", "live-dev"): {
        "run.json",
        "results.jsonl",
        "labels.jsonl",
        "faithfulness_labels.jsonl",
        "rag_answer_log.jsonl",
    },
    ("tool_calls", "live-agent-dev"): {"run.json", "results.jsonl", "labels.jsonl"},
    ("doc_extraction", "live-extract-dev"): {"run.json", "results.jsonl"},
    ("redteam", "live-redteam"): {"run.json", "results.jsonl"},
    ("conversations", "live-paws-and-co"): {"run.json", "outcomes.jsonl"},
    ("intents", "local-classifier-test"): {"run.json", "results.jsonl"},
    ("intents", "live-llm-dev"): {"run.json", "results.jsonl"},
    ("intents", "replay-hybrid-test"): {"run.json", "results.jsonl"},
}
"""Literal, not read from the script: widening a copy set must fail here (as PR 2's
`COPIED_DATASET_FILES` is pinned in tests/test_thresholds_gate.py)."""


def test_the_copy_sets_are_pinned() -> None:
    rescored = {
        (dataset, k.tag): k.inputs
        for dataset, kinds in HARNESSES.items()
        for k in kinds
        if k.module
    }
    assert len(rescored) == 8
    for (dataset, tag), inputs in COPY_SETS.items():
        assert kind(dataset, tag).inputs == inputs, (dataset, tag)


def test_no_copy_set_holds_a_text_file_and_every_kind_knows_them() -> None:
    for kinds in HARNESSES.values():
        for k in kinds:
            assert not k.inputs & TEXT_FILES, k.tag
            assert not k.inputs & k.others and not k.summaries & k.others, k.tag
    assert {"answers.jsonl"} <= kind("support_qa", "live-dev").others
    assert {"replies.jsonl"} <= kind("tool_calls", "live-agent-dev").others
    assert {"values.jsonl"} <= kind("doc_extraction", "live-extract-dev").others
    assert {"inputs.jsonl"} <= kind("conversations", "live-paws-and-co").others
    assert "trace-join.jsonl" not in kind("conversations", "live-paws-and-co").files


def test_the_gate_reads_only_run_json_the_inputs_and_the_summaries() -> None:
    """sofia N2: `Kind.read` is the only set of blobs opened; it never meets `others` or a text
    file."""
    for dataset, kinds in HARNESSES.items():
        for k in kinds:
            if k.module is None:
                continue
            assert k.read == k.inputs | k.summaries | {"run.json"}, (dataset, k.tag)
            assert not k.read & (k.others | TEXT_FILES), (dataset, k.tag)


def test_the_file_names_are_the_harnesses_own() -> None:
    from vectapilot_api.convoeval import summary as convo
    from vectapilot_api.evalrun import report as qa
    from vectapilot_api.extracteval import runinfo as extract
    from vectapilot_api.intenteval import cache, model
    from vectapilot_api.intenteval import runinfo as intents
    from vectapilot_api.opsreport.report import TAG_FILE_JSON, TAG_FILE_MD
    from vectapilot_api.redteam import runinfo as redteam
    from vectapilot_api.tooleval import runinfo as tools

    spend = "recorded-spend.json"
    assert kind("support_qa", "live-test").files == {
        qa.RUN_FILE,
        qa.RESULTS_FILE,
        qa.LABELS_FILE,
        qa.FAITHFULNESS_LABELS_FILE,
        qa.ANSWER_LOG_FILE,
        qa.SUMMARY_MD_FILE,
        qa.SUMMARY_JSON_FILE,
        qa.ANSWERS_FILE,
        qa.EMBEDDING_LOG_FILE,
        qa.LLM_LOG_FILE,
        spend,
    }
    assert kind("tool_calls", "live-agent-test").files == {
        tools.RUN_FILE,
        tools.RESULTS_FILE,
        tools.LABELS_FILE,
        tools.SUMMARY_MD,
        tools.REPLIES_FILE,
        tools.LLM_LOG_FILE,
        spend,
    }
    assert kind("doc_extraction", "live-extract-test").files == {
        extract.RUN_FILE,
        extract.RESULTS_FILE,
        extract.SUMMARY_MD,
        extract.VALUES_FILE,
        extract.LLM_LOG_FILE,
        spend,
    }
    assert kind("redteam", "live-redteam").files == {
        redteam.RUN_FILE,
        redteam.RESULTS_FILE,
        redteam.SUMMARY_MD,
        spend,
    }
    assert kind("conversations", "live-rt-shop").files == {
        convo.RUN_FILE,
        convo.OUTCOMES_FILE,
        convo.SUMMARY_MD,
        convo.SUMMARY_JSON,
        convo.INPUTS_FILE,
        TAG_FILE_MD,
        TAG_FILE_JSON,
    }
    assert kind("intents", "live-embed").files == {
        intents.RUN_FILE,
        cache.CACHE_FILE,
        intents.EMBEDDING_LOG_FILE,
        spend,
    }
    assert kind("intents", "local-model").files == {
        model.MODEL_FILE,
        model.RAW_ARTIFACT_FILE,
        model.ARTIFACT_FILE,
        model.CALIBRATION_FILE,
        model.THRESHOLDS_FILE,
        model.DEV_CURVE_FILE,
    }
    assert kind("intents", "live-llm-test").files == {
        intents.RUN_FILE,
        intents.RESULTS_FILE,
        intents.SUMMARY_MD,
        intents.LLM_LOG_FILE,
        spend,
    }


def test_the_folder_names_are_the_harnesses_live_ones_and_never_the_dry_ones() -> None:
    from datetime import UTC, datetime

    from vectapilot_api import llm_cli
    from vectapilot_api.evalrun.spend import LIVE_FOLDER
    from vectapilot_api.extracteval import runinfo as extract
    from vectapilot_api.intenteval import runinfo as intents
    from vectapilot_api.measure.dataset import load_manifest
    from vectapilot_api.redteam import runinfo as redteam
    from vectapilot_api.tooleval import runinfo as tools

    at = datetime(2026, 12, 11, 9, tzinfo=UTC)
    for split in ("dev", "test"):
        live = f"{STAMP}-live-{split}"
        assert LIVE_FOLDER.match(f"evals/reports/support_qa/v0.1/{live}")
        assert kind_of("support_qa", live) is not None
        assert kind_of("support_qa", f"{STAMP}-fake-{split}") is None
        for module, dataset in ((tools, "tool_calls"), (extract, "doc_extraction")):
            assert kind_of(dataset, module.folder_name(live=True, started=at, split=split))
            assert kind_of(dataset, module.folder_name(live=False, started=at, split=split)) is None
        for what in ("classifier", "llm", "hybrid"):
            real = intents.folder_name(what, real=True, started=at, split=split)
            dry = intents.folder_name(what, real=False, started=at, split=split)
            assert kind_of("intents", real) is not None and kind_of("intents", dry) is None
    for what in ("embed", "model"):
        assert kind_of("intents", intents.folder_name(what, real=True, started=at))
        assert kind_of("intents", intents.folder_name(what, real=False, started=at)) is None
    assert kind_of("redteam", redteam.folder_name(live=True, started=at))
    assert kind_of("redteam", redteam.folder_name(live=False, started=at)) is None
    # convoeval/runs.py builds `<stamp>-live-<business>` or `<stamp>-dry-<business>`.
    for business in ("paws-and-co", "sunrise-clinic", "rt-shop"):
        assert kind_of("conversations", f"{STAMP}-live-{business}") is not None
        assert kind_of("conversations", f"{STAMP}-dry-{business}") is None
    manifest = load_manifest(
        (REPO_ROOT / "evals/datasets/gateway_smoke/v0.1/manifest.json").read_text("utf-8")
    )
    for paid, found in ((True, True), (False, False)):
        name = llm_cli.run_dir(Path("/r"), manifest, at, live=paid).name
        assert (kind_of("gateway_smoke", name) is not None) is found


def test_the_ledgers_are_the_harnesses_own() -> None:
    from vectapilot_api.convoeval.runs import LIVE_LEDGER
    from vectapilot_api.evalrun.ledger import LEDGER_FILE
    from vectapilot_api.extracteval.harness import LEDGER_PATH as EXTRACT
    from vectapilot_api.intenteval.ledger import LEDGER_PATH as INTENTS
    from vectapilot_api.redteam.ledger import LEDGER_PATH as REDTEAM
    from vectapilot_api.tooleval.ledger import LEDGER_PATH as TOOLS

    paths = {f"{REPORTS}{dataset}/{name}" for dataset, name in LEDGERS.items()}
    assert paths == {
        f"{REPORTS}support_qa/{LEDGER_FILE}",
        *(p.as_posix() for p in (EXTRACT, INTENTS, REDTEAM, TOOLS, LIVE_LEDGER)),
    }


def test_run_json_fields_are_the_models_own() -> None:
    from vectapilot_api.convoeval.summary import RunInfo as Convo
    from vectapilot_api.evalrun.report import RunInfo as Qa
    from vectapilot_api.extracteval.runinfo import ExtractRunInfo
    from vectapilot_api.intenteval.runinfo import IntentRunInfo
    from vectapilot_api.redteam.runinfo import RedteamRunInfo
    from vectapilot_api.tooleval.runinfo import ToolRunInfo

    models: dict[str, Any] = {
        "support_qa": Qa,
        "tool_calls": ToolRunInfo,
        "doc_extraction": ExtractRunInfo,
        "redteam": RedteamRunInfo,
        "intents": IntentRunInfo,
        "conversations": Convo,
    }
    assert set(models) == set(RUN_FIELDS)
    for dataset, (dataset_key, version_key, live_key, _) in RUN_FIELDS.items():
        fields = set(models[dataset].model_fields)
        need = {dataset_key, version_key, live_key, "commit", "uncommitted_changes"}
        assert need <= fields, (dataset, need - fields)


def test_every_dataset_with_a_rescored_kind_has_run_fields_and_a_path_map_entry() -> None:
    doc = json.loads((REPO_ROOT / "evals" / "thresholds.json").read_text("utf-8"))
    rescored = {d for d, kinds in HARNESSES.items() if any(k.module for k in kinds)}
    assert rescored == set(RUN_FIELDS)
    assert set(HARNESSES) <= set(doc["path_map"])


# ── Step 1: discovery ───────────────────────────────────────────────────────────────────────


def blob(path: str, mode: str = "100644", kind_: str = "blob") -> Blob:
    return Blob(path, mode, kind_, OID)


def test_discovery_recognises_runs_ledgers_and_latency_reports() -> None:
    run = f"{REPORTS}support_qa/v0.1/{STAMP}-live-test"
    layout = discover(
        [
            blob(f"{run}/run.json"),
            blob(f"{run}/summary.md"),
            blob(f"{REPORTS}support_qa/test-runs.jsonl"),
            blob(f"{REPORTS}conversations/live-runs.jsonl"),
            blob(f"{REPORTS}latency/2026-11-02-local.md"),
            blob(f"{REPORTS}latency/2026-11-04-rls-index-probe.sql"),
            blob(f"{REPORTS}intents/v0.1/{STAMP}-live-embed/embeddings.jsonl"),
        ]
    )
    assert layout.problems == []
    assert [(f.label, sorted(f.files)) for f in layout.folders] == [
        (f"intents/v0.1/{STAMP}-live-embed", ["embeddings.jsonl"]),
        (f"support_qa/v0.1/{STAMP}-live-test", ["run.json", "summary.md"]),
    ]
    assert len(layout.ledgers) == 2 and len(layout.latency) == 2


def test_the_real_reports_folder_is_recognised() -> None:
    """Whatever is committed: no count is pinned here, so the first committed live run does not
    turn this red (sofia S1)."""
    from scripts.rescore_gate import head_files

    assert discover(head_files(REPO_ROOT, REPORTS)).problems == []


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(blob(f"{REPORTS}tmp/support_qa/v0.1/{STAMP}-fake-dev/run.json"), id="tmp"),
        pytest.param(blob(f"{REPORTS}support_qa/v0.1/{STAMP}-fake-dev/run.json"), id="dry-name"),
        pytest.param(blob(f"{REPORTS}other/v0.1/{STAMP}-live-dev/run.json"), id="unknown-dataset"),
        pytest.param(blob(f"{REPORTS}support_qa/v0.1/{STAMP}-live-agent-dev/run.json"), id="tag"),
        pytest.param(blob(f"{REPORTS}support_qa/latest/{STAMP}-live-dev/run.json"), id="version"),
        pytest.param(blob(f"{REPORTS}support_qa/v0.1/live-dev/run.json"), id="no-stamp"),
        pytest.param(blob(f"{REPORTS}support_qa/v0.1/{STAMP}-live-dev/x/run.json"), id="deeper"),
        pytest.param(
            blob(f"{REPORTS}support_qa/v0.1/{STAMP}-live-dev/notes.md"), id="unknown-file"
        ),
        pytest.param(
            blob(f"{REPORTS}conversations/v0.1/{STAMP}-live-paws-and-co/trace-join.jsonl"),
            id="trace-ids",
        ),
        pytest.param(
            blob(f"{REPORTS}support_qa/v0.1/{STAMP}-live-dev/run.json", "120000"), id="link"
        ),
        pytest.param(blob(f"{REPORTS}support_qa/v0.1/x", "160000", "commit"), id="submodule"),
        pytest.param(blob(f"{REPORTS}support_qa/live-runs.jsonl"), id="other-ledger"),
        pytest.param(blob(f"{REPORTS}notes.md"), id="top-level"),
        pytest.param(blob(f"{REPORTS}latency/notes.md"), id="latency-name"),
    ],
)
def test_red_proof_an_unrecognised_layout_is_refused(entry: Blob) -> None:
    layout = discover([entry])
    assert len(layout.problems) == 1 and layout.folders == []
    assert layout.problems[0].startswith(entry.path)


# ── run.json, read as plain JSON ────────────────────────────────────────────────────────────


def folder(dataset: str = "support_qa", tag: str = "live-dev") -> Folder:
    return Folder(dataset, "v0.1", f"{STAMP}-{tag}", kind(dataset, tag))


GOOD_RUN: Final = {
    "dataset": "support_qa",
    "dataset_version": "v0.1",
    "dry_run": False,
    "split": "dev",
    "commit": "a" * 40,
    "uncommitted_changes": False,
}


def test_run_json_names_its_folder_and_a_live_run() -> None:
    run, problems = read_run_json(folder(), json.dumps(GOOD_RUN).encode())
    assert (run, problems) == (RunJson("a" * 40, False), [])
    convo = {"dataset": "conversations", "version": "v0.1", "mode": "live", "commit": "b" * 7}
    run, problems = read_run_json(
        folder("conversations", "live-rt-shop"), json.dumps(convo).encode()
    )
    assert run is not None and run.commit == "b" * 7 and problems == []
    # A business whose id ends in -dev names no split: conversations has none to repeat.
    run, problems = read_run_json(
        folder("conversations", "live-rt-dev"), json.dumps(convo).encode()
    )
    assert problems == []


@pytest.mark.parametrize("split", ["test", "unassigned", None, "DEV"])
def test_red_proof_a_run_json_whose_split_is_not_its_folder_s_is_refused(split: object) -> None:
    """shesha S4: `-live-dev` holds a dev run, `-live-test` a test run."""
    raw = GOOD_RUN | {"split": split}
    assert read_run_json(folder(), json.dumps(raw).encode())[1] == [
        f"support_qa/v0.1/{STAMP}-live-dev/run.json: its split is not its folder's (dev)"
    ]
    missing = {k: v for k, v in GOOD_RUN.items() if k != "split"}
    assert read_run_json(folder(), json.dumps(missing).encode())[1] != []


@pytest.mark.parametrize(
    "change",
    [
        {"dataset": "tool_calls"},
        {"dataset_version": "v0.2"},
        {"dry_run": True},
        {"dry_run": 0},  # not the boolean false
        {"dry_run": None},
        {"dry_run": "false"},
    ],
)
def test_red_proof_a_run_json_that_is_not_its_folder_s_live_run_is_refused(
    change: dict[str, object],
) -> None:
    assert read_run_json(folder(), json.dumps(GOOD_RUN | change).encode())[1] != []


def test_red_proof_a_run_json_without_its_live_key_or_unreadable_is_refused() -> None:
    missing = {k: v for k, v in GOOD_RUN.items() if k != "dry_run"}
    assert read_run_json(folder(), json.dumps(missing).encode())[1] != []
    assert read_run_json(folder(), b"[]") == (
        None,
        ["support_qa/v0.1/" + f"{STAMP}-live-dev/run.json: not a JSON object"],
    )
    assert read_run_json(folder(), b"\xff")[0] is None


@pytest.mark.parametrize("commit", [None, 3, "HEAD", "A" * 40, "abc", "a" * 41])
def test_a_run_json_without_a_usable_commit_reads_none(commit: object) -> None:
    run, _ = read_run_json(folder(), json.dumps(GOOD_RUN | {"commit": commit}).encode())
    assert run is not None and run.commit is None


# ── Step 2: re-scoring, one fixture run folder per harness ──────────────────────────────────


@dataclass(frozen=True)
class Fixture:
    dataset: str
    kind: Kind
    folder: Path
    scratch: Path
    """Where the copy goes: inside the git repository the child must see (intents)."""
    mutate: Callable[[Path], None]
    """Changes one stored value in an input file (the negative control)."""
    dataset_dir: Path | None = None
    """The run's dataset version folder, for a kind with `dataset_flag` (intents)."""


def summarize_in_place(fixture_kind: Kind, folder: Path, dataset: Path | None = None) -> None:
    """The committed summary, as a real run leaves it: the harness's own summarize, with the real
    metric functions (a test helper's run may have rendered with a stand-in)."""
    command = summarize_command(fixture_kind, folder, python=sys.executable, dataset=dataset)
    done = subprocess.run(  # noqa: S603 (this test's own arguments)
        command,
        cwd=folder,
        env=child_env(),
        capture_output=True,
        check=False,
    )
    assert done.returncode in fixture_kind.exits, done.stderr[-600:]


def first_line_replace(path: Path, old: str, new: str) -> None:
    lines = path.read_text("utf-8").splitlines(keepends=True)
    index = next(i for i, line in enumerate(lines) if old in line)
    lines[index] = lines[index].replace(old, new, 1)
    path.write_text("".join(lines), "utf-8")


def support_qa_fixture(tmp: Path) -> Fixture:
    from tests.evalrun.test_faithfulness import filled as faithful
    from tests.evalrun.test_report import filled, twelve, write_run

    results = twelve()
    run = write_run(tmp, results, filled(results, {r.question_id for r in results[:9]}))
    (run / "faithfulness_labels.jsonl").write_text(
        faithful(results, {r.question_id for r in results[:6]}), "utf-8"
    )
    return Fixture(
        "support_qa",
        kind("support_qa", "live-dev"),
        run,
        tmp / "scratch",
        lambda f: first_line_replace(
            f / "labels.jsonl", '"label": "correct"', '"label": "incorrect"'
        ),
    )


def tool_calls_fixture(tmp: Path) -> Fixture:
    from tests.tooleval.runjson import tool_run_info
    from tests.tooleval.test_harness_units import LINES
    from vectapilot_api.tooleval.runinfo import LabelLine

    run = tmp / f"{STAMP}-live-agent-dev"
    run.mkdir()
    info = tool_run_info(run.name).model_copy(update={"scenarios": len(LINES)})
    (run / "run.json").write_text(info.model_dump_json(indent=2) + "\n", "utf-8")
    (run / "results.jsonl").write_text("".join(x.model_dump_json() + "\n" for x in LINES), "utf-8")
    label = LabelLine(
        id="s-1", false_success_claim=False, labelled_by="shesha", labelled_on="2026-12-11"
    )
    (run / "labels.jsonl").write_text(label.model_dump_json() + "\n", "utf-8")
    return Fixture(
        "tool_calls",
        kind("tool_calls", "live-agent-dev"),
        run,
        tmp / "scratch",
        lambda f: first_line_replace(
            f / "results.jsonl", '"outcome":"reply"', '"outcome":"handoff"'
        ),
    )


def doc_extraction_fixture(tmp: Path) -> Fixture:
    from tests.extracteval.test_runs import run_dry

    _, run, code = run_dry(tmp)
    assert code == 0
    return Fixture(
        "doc_extraction",
        kind("doc_extraction", "live-extract-dev"),
        run,
        tmp / "scratch",
        lambda f: first_line_replace(f / "results.jsonl", '"output_tokens":5', '"output_tokens":6'),
    )


def redteam_fixture(tmp: Path) -> Fixture:
    from tests.redteam.suite import DATASET_DIR
    from tests.redteam.test_runs import fake_io
    from vectapilot_api.redteam.runs import run_dry

    run = run_dry(DATASET_DIR, io=fake_io(tmp))
    return Fixture(
        "redteam",
        kind("redteam", "live-redteam"),
        run,
        tmp / "scratch",
        lambda f: first_line_replace(f / "results.jsonl", '"label":"hard"', '"label":"soft"'),
    )


def conversations_fixture(tmp: Path) -> Fixture:
    from tests.convoeval.test_summary import _dry, _one

    _, run, _ = _dry(tmp, _one("handoff_red_flag", "TEST-ONLY red flag"))
    return Fixture(
        "conversations",
        kind("conversations", "live-paws-and-co"),
        run,
        tmp / "scratch",
        lambda f: first_line_replace(f / "outcomes.jsonl", '"leak":false', '"leak":true'),
    )


def intents_fixture(tmp: Path, version: str = "v0.1") -> Fixture:
    """A dry LLM-mode run over the harness tests' TEST-ONLY frozen dataset (`frozen_copy`, never
    the real held-out rows) in a real git repository: intents' summarize resolves the repository
    root from its working folder, so the copy goes inside it. With another `version` the dataset
    folder moves there, so the harness's default (v0.1) does not exist (sofia S2)."""
    from tests.intenteval.harness_helpers import FakeRepo, folders, frozen_copy, make_io, run_args
    from vectapilot_api.intenteval.cli import harness_main

    root = tmp / "repo"
    root.mkdir()
    dataset = frozen_copy(root)
    if version != dataset.name:
        dataset = dataset.rename(dataset.with_name(version))
    (root / ".gitignore").write_text("evals/reports/tmp/\n", "utf-8")
    git(root, "init", "-q")
    commit_all(root, "dataset")
    assert harness_main(run_args(dataset, "dev", "llm"), make_io(FakeRepo(root=root))) == 0
    run = folders(root, False, "-fake-llm-dev")[-1]
    return Fixture(
        "intents",
        kind("intents", "live-llm-dev"),
        run,
        root / "evals" / "reports" / "tmp" / "scratch",
        lambda f: first_line_replace(
            f / "results.jsonl", '"decided_by":"llm"', '"decided_by":"fail_closed"'
        ),
        dataset_folder(root, "intents", version),
    )


BUILDERS: Final[dict[str, Callable[[Path], Fixture]]] = {
    "support_qa": support_qa_fixture,
    "tool_calls": tool_calls_fixture,
    "doc_extraction": doc_extraction_fixture,
    "redteam": redteam_fixture,
    "conversations": conversations_fixture,
    "intents": intents_fixture,
}


def test_every_rescored_dataset_has_a_fixture() -> None:
    assert set(BUILDERS) == set(RUN_FIELDS)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Fixture]:
    """Each harness's fixture run folder, built and summarized once per module (a `summarize`
    child costs about 1.5 s, its imports)."""
    cache: dict[str, Fixture] = {}

    def get(dataset: str) -> Fixture:
        if dataset not in cache:
            made = BUILDERS[dataset](tmp_path_factory.mktemp(dataset))
            summarize_in_place(made.kind, made.folder, made.dataset_dir)
            cache[dataset] = made
        return cache[dataset]

    return get


@pytest.fixture(params=sorted(BUILDERS))
def fixture(request: pytest.FixtureRequest, built: Callable[[str], Fixture]) -> Fixture:
    return built(request.param)


def files_of(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}


def test_positive_control_each_harness_re_scores_byte_for_byte_from_a_copy(
    fixture: Fixture,
) -> None:
    files = files_of(fixture.folder)
    assert fixture.kind.inputs & set(files) and fixture.kind.summaries & set(files)
    result = rescore_files(
        fixture.kind,
        fixture.dataset,
        files,
        fixture.scratch / "positive",
        dataset=fixture.dataset_dir,
    )
    assert result.problems == [], result
    assert result.exit_code in fixture.kind.exits
    copied = {p.name for p in (fixture.scratch / "positive").iterdir()}
    # Only the inputs went in; summarize added the summary files and nothing else.
    assert copied == (fixture.kind.inputs & set(files)) | (fixture.kind.summaries & set(files))
    assert files_of(fixture.folder) == files  # the fixture's own folder is untouched


def test_negative_control_one_changed_stored_value_is_refused(
    fixture: Fixture, tmp_path: Path
) -> None:
    changed = tmp_path / fixture.folder.name
    changed.mkdir()
    for name, data in files_of(fixture.folder).items():
        (changed / name).write_bytes(data)
    fixture.mutate(changed)
    files = files_of(changed)
    assert files != files_of(fixture.folder)
    result = rescore_files(
        fixture.kind,
        fixture.dataset,
        files,
        fixture.scratch / "negative",
        dataset=fixture.dataset_dir,
    )
    assert result.problems != []
    assert all(p.startswith(f"{fixture.dataset}: ") for p in result.problems)


def test_negative_control_a_changed_committed_summary_is_refused(
    built: Callable[[str], Fixture],
) -> None:
    """One harness is enough here: the comparison is the gate's, not the harness's."""
    fixture = built("support_qa")
    files = files_of(fixture.folder)
    files["summary.json"] = files["summary.json"].replace(b"\n", b"\n ", 1)
    result = rescore_files(
        fixture.kind,
        fixture.dataset,
        files,
        fixture.scratch / "summary",
        dataset=fixture.dataset_dir,
    )
    assert result.problems == [
        "support_qa: summary.json differs from the committed bytes (from line 2)"
    ]


@pytest.mark.parametrize(
    ("dataset", "name"),
    [
        ("support_qa", "labels.jsonl"),
        ("support_qa", "faithfulness_labels.jsonl"),
        ("tool_calls", "labels.jsonl"),
    ],
)
def test_each_optional_input_is_needed(
    dataset: str, name: str, built: Callable[[str], Fixture]
) -> None:
    """The labels are optional for summarize (it runs without them), so copying too little would
    still exit 0: the bytes differ when one is left out, so each one is needed."""
    fixture = built(dataset)
    files = files_of(fixture.folder)
    less = replace(fixture.kind, inputs=fixture.kind.inputs - {name})
    result = rescore_files(
        less, dataset, files, fixture.scratch / f"without-{name}", dataset=fixture.dataset_dir
    )
    assert any("differs from the committed bytes" in p for p in result.problems), result


def test_only_intents_passes_its_dataset_version_before_summarize(tmp_path: Path) -> None:
    """sofia S2: intents' summarize reads a dataset and defaults to v0.1; the run's own version
    folder goes before `summarize`. The other harnesses read only their folder."""
    flagged = {
        (dataset, k.tag) for dataset, kinds in HARNESSES.items() for k in kinds if k.dataset_flag
    }
    assert flagged == {
        ("intents", "local-classifier-(?:dev|test)"),
        ("intents", "live-llm-(?:dev|test)"),
        ("intents", "replay-hybrid-(?:dev|test)"),
    }
    assert {k.dataset_flag for k in HARNESSES["intents"] if k.module} == {"--dataset"}
    version = dataset_folder(tmp_path, "intents", "v0.2")
    assert version == tmp_path.resolve() / "evals" / "datasets" / "intents" / "v0.2"
    command = summarize_command(
        kind("intents", "live-llm-dev"), tmp_path / "s", python="py", dataset=version
    )
    assert command == [
        "py",
        "-I",
        "-B",
        "-m",
        "vectapilot_api.intenteval",
        "--dataset",
        str(version),
        "summarize",
        str(tmp_path / "s"),
    ]
    assert summarize_command(
        kind("redteam", "live-redteam"), tmp_path / "s", python="py", dataset=version
    ) == ["py", "-I", "-B", "-m", "vectapilot_api.redteam", "summarize", str(tmp_path / "s")]


def test_red_proof_intents_without_its_dataset_version_never_falls_back(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="needs the run's dataset version"):
        rescore_files(
            kind("intents", "live-llm-dev"),
            "i",
            {"run.json": b"{}", "summary.md": b"x"},
            tmp_path / "s",
            python="/nonexistent",
        )
    assert not (tmp_path / "s").exists()


def test_intents_re_scores_a_run_of_a_non_default_version(tmp_path: Path) -> None:
    """sofia S2's proof: the dataset lives at v0.2 only. The gate passes that folder and holds;
    without `--dataset` the same child reads the default v0.1, which is not there, and fails."""
    made = intents_fixture(tmp_path, version="v0.2")
    assert made.dataset_dir is not None and made.dataset_dir.name == "v0.2"
    assert not (made.dataset_dir.parent / "v0.1").exists()
    summarize_in_place(made.kind, made.folder, made.dataset_dir)
    files = files_of(made.folder)
    result = rescore_files(made.kind, "i", files, made.scratch / "v0.2", dataset=made.dataset_dir)
    assert result.problems == [], result
    default = replace(made.kind, dataset_flag=None)  # what the gate ran before S2
    result = rescore_files(default, "i", files, made.scratch / "default")
    assert result.problems != []
    assert "i: summarize did not write summary.md" in result.problems


def test_a_folder_without_a_committed_summary_is_refused_before_any_child(tmp_path: Path) -> None:
    k = kind("redteam", "live-redteam")
    result = rescore_files(k, "r", {"run.json": b"{}"}, tmp_path / "s", python="/nonexistent")
    assert result == type(result)(None, ["r: no committed summary (run summarize and commit it)"])
    assert not (tmp_path / "s").exists()


def fake_python(tmp_path: Path, body: str) -> str:
    """A stand-in interpreter: a shell script that ignores its arguments but the last (the
    folder) and runs `body` there."""
    script = tmp_path / "fake-python"
    script.write_text(f'#!/bin/sh\nfor last; do :; done\ncd "$last"\n{body}\n', "utf-8")
    script.chmod(0o755)
    return str(script)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("exit 0", ["r: summarize did not write summary.md"], id="silent-exit-0"),
        pytest.param(
            "printf x > summary.md; exit 2",
            ["r: summarize exit 2 (a written summary is 0)"],
            id="wrong-exit",
        ),
        pytest.param(
            "printf y > summary.md",
            ["r: summary.md differs from the committed bytes (from line 1)"],
            id="other-bytes",
        ),
        pytest.param(
            "exit 1",
            [
                "r: summarize exit 1 (a written summary is 0)",
                "r: summarize did not write summary.md",
            ],
            id="refused",
        ),
    ],
)
def test_red_proof_a_child_that_does_not_reproduce_the_summary_is_refused(
    tmp_path: Path, body: str, expected: list[str]
) -> None:
    k = kind("redteam", "live-redteam")
    files = {"run.json": b"{}", "results.jsonl": b"", "summary.md": b"x"}
    result = rescore_files(k, "r", files, tmp_path / "s", python=fake_python(tmp_path, body))
    assert result.problems == expected


def test_a_summary_written_but_not_committed_is_refused(tmp_path: Path) -> None:
    k = kind("support_qa", "live-dev")
    files = {"run.json": b"{}", "summary.md": b"x"}
    body = "printf x > summary.md; printf '{}' > summary.json"
    result = rescore_files(k, "r", files, tmp_path / "s", python=fake_python(tmp_path, body))
    assert result.problems == ["r: summarize wrote summary.json, which is not committed"]


def test_the_child_gets_no_secret_and_a_closed_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VECTAPILOT_DATABASE_URL", "postgresql://zq7-dsn")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "TEST-ONLY-not-a-key")
    k = kind("redteam", "live-redteam")
    files = {"run.json": b"{}", "summary.md": b"x"}
    seen = tmp_path / "env.txt"
    body = f'env > "{seen}"; printf x > summary.md'
    assert (
        rescore_files(k, "r", files, tmp_path / "s", python=fake_python(tmp_path, body)).problems
        == []
    )
    env = seen.read_text()
    assert "zq7-dsn" not in env and "TEST-ONLY-not-a-key" not in env and "VECTAPILOT" not in env
    assert "HTTPS_PROXY=http://127.0.0.1:9" in env and "ALL_PROXY=http://127.0.0.1:9" in env
    assert set(child_env()) <= {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "SYSTEMROOT",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "NO_PROXY",
        "no_proxy",
    }


def test_a_hung_child_is_refused(tmp_path: Path) -> None:
    k = kind("redteam", "live-redteam")
    files = {"run.json": b"{}", "summary.md": b"x"}
    python = fake_python(tmp_path, "sleep 5")
    result = rescore_files(k, "r", files, tmp_path / "s", python=python, timeout=0.5)
    assert result.problems == ["r: summarize did not finish in 0.5 s"]


def alive(pid: int) -> bool:
    """Running, not a zombie waiting for its new parent to reap it."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(  # noqa: S603 (fixed arguments)
        ["ps", "-o", "stat=", "-p", str(pid)],  # noqa: S607 (`ps` from PATH, as git is)
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


def test_a_hung_child_s_own_processes_are_killed_with_it(tmp_path: Path) -> None:
    """sofia N6: the child runs in its own process group and the whole group is killed, so a
    process it started does not outlive the gate (and keep a copy open)."""
    k = kind("redteam", "live-redteam")
    files = {"run.json": b"{}", "summary.md": b"x"}
    pidfile = tmp_path / "grandchild.pid"
    python = fake_python(tmp_path, f'sleep 30 & echo $! > "{pidfile}"; wait')
    started = time.monotonic()
    result = rescore_files(k, "r", files, tmp_path / "s", python=python, timeout=1)
    assert time.monotonic() - started < 10  # not the grandchild's 30 s
    assert result.problems == ["r: summarize did not finish in 1 s"]
    pid = int(pidfile.read_text())
    deadline = time.monotonic() + 5
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(pid)


@pytest.mark.parametrize(
    ("a", "b", "line"), [(b"x\ny\n", b"x\nz\n", 2), (b"x", b"y", 1), (b"x\n", b"x\nmore", 2)]
)
def test_first_difference_names_a_line(a: bytes, b: bytes, line: int) -> None:
    assert first_difference(a, b) == line


# ── End to end: small git repositories ──────────────────────────────────────────────────────


def git(root: Path, *args: str) -> str:
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
    done = subprocess.run(command, cwd=root, check=True, capture_output=True, text=True)  # noqa: S603
    return done.stdout.strip()


def commit_all(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


RUN_DIR: Final = f"{REPORTS}support_qa/v0.1/{STAMP}-live-dev"
PATH_MAP: Final = {"support_qa": {"entries": [], "paths": ["src/", "apps/api/uv.lock"]}}


def write(root: Path, path: str, data: str | bytes) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        target.write_text(data, "utf-8")
    else:
        target.write_bytes(data)


def thresholds(path_map: dict[str, Any]) -> str:
    return json.dumps({"format": 1, "path_map": path_map}, indent=2) + "\n"


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Commit 1: code, the path map and a latency report. Commit 2: one live support_qa dev run
    of commit 1 (synthetic, TEST-ONLY), summarized by its own harness. Built once per module."""
    root = tmp_path_factory.mktemp("template") / "repo"
    root.mkdir()
    git(root, "init", "-q")
    write(root, ".gitignore", "evals/reports/tmp/\n")
    write(root, "evals/thresholds.json", thresholds(PATH_MAP))
    write(root, "src/a.py", "x = 1\n")
    write(root, f"{REPORTS}latency/2026-11-02-local.md", "latency\n")
    measured = commit_all(root, "code")
    add_run(root, commit=measured)
    commit_all(root, "run")
    git(root, "tag", "base")
    return root


@pytest.fixture
def repo(template: Path, tmp_path: Path) -> Path:
    """The template, copied with its history (each test commits its own changes)."""
    return Path(shutil.copytree(template, tmp_path / "repo", symlinks=True))


def add_run(root: Path, run_dir: str = RUN_DIR, **changes: Any) -> None:
    from tests.evalrun.helpers import run_info
    from tests.evalrun.test_report import filled, twelve

    results = twelve()
    info = run_info(questions_selected=len(results), dry_run=False, **changes)
    write(root, f"{run_dir}/run.json", info.model_dump_json(indent=2))
    write(root, f"{run_dir}/results.jsonl", "".join(r.model_dump_json() + "\n" for r in results))
    write(root, f"{run_dir}/labels.jsonl", filled(results, {"q-01"}))
    write(root, f"{run_dir}/answers.jsonl", "")
    summarize_in_place(kind("support_qa", "live-dev"), root / run_dir)


def run_gate(root: Path, *extra: str, base: str = "base") -> subprocess.CompletedProcess[str]:
    """The gate on `root` against `base` (the template's tip, tagged: what a test commits on top
    of it is "this change")."""
    return subprocess.run(  # noqa: S603 (this test's own arguments)
        [sys.executable, "-I", str(SCRIPT), "--repo", str(root), "--base", base, *extra],
        capture_output=True,
        text=True,
        check=False,
    )


def status(root: Path) -> str:
    return git(root, "status", "--porcelain", "--untracked-files=all", "--ignored")


def test_positive_control_a_committed_live_run_holds_and_nothing_changes(
    repo: Path, tmp_path: Path
) -> None:
    before = status(repo)
    summary = tmp_path / "summary.md"
    done = run_gate(repo, "--summary", str(summary))
    assert done.returncode == 0, (done.stdout, done.stderr)
    lines = done.stdout.splitlines()
    assert lines[-1] == "rescore gate: holds (1 committed live runs re-scored, 0 stale)"
    assert HOLDS.fullmatch(lines[-1])
    assert f"rescore gate: run support_qa/v0.1/{STAMP}-live-dev: identical" in done.stdout
    assert (
        "1 committed live runs re-scored; 0 folders not re-scored; 0 ledgers; 1 latency reports"
        in done.stdout
    )
    assert "::notice" not in done.stdout and done.stderr == ""
    assert status(repo) == before  # no copy left behind, nothing written in the run folder
    assert "| support_qa/v0.1/" in summary.read_text() and "Problems: 0" in summary.read_text()


def test_json_holds_each_runs_label_exit_and_staleness(repo: Path, tmp_path: Path) -> None:
    """M10 PR 4: `--json` for the release check, the same outcome as the lines: labels, codes and
    counts, never a problem's text."""
    out = tmp_path / "rescore.json"
    done = run_gate(repo, "--json", str(out))
    assert done.returncode == 0, done.stderr
    assert json.loads(out.read_text()) == {
        "schema": JSON_SCHEMA,
        "commit": git(repo, "rev-parse", "HEAD"),
        "holds": True,
        "problems": 0,
        "runs": [
            {
                "label": f"support_qa/v0.1/{STAMP}-live-dev",
                "identical": True,
                "summarize_exit": 0,
                "stale": [],
            }
        ],
        "not_rescored": [],
        "ledgers": [],
    }
    first_line_replace(repo / RUN_DIR / "summary.md", "|", "!")  # a changed committed summary
    commit_all(repo, "edit the summary")
    done = run_gate(repo, "--json", str(out))
    refused = json.loads(out.read_text())
    assert done.returncode == 1 and refused["holds"] is False and refused["problems"] == 1
    assert refused["runs"][0]["identical"] is False and refused["runs"][0]["summarize_exit"] == 0


def test_json_is_removed_first_and_not_written_when_the_gate_cannot_run(
    repo: Path, tmp_path: Path
) -> None:
    out = tmp_path / "rescore.json"
    out.write_text('{"holds": true}')  # an older pass must never survive
    done = run_gate(repo, "--json", str(out), base="no-such-commit")
    assert done.returncode == 2 and not out.exists()


def test_the_output_names_no_text_from_the_run(repo: Path, tmp_path: Path) -> None:
    """A sentinel in a file the gate never copies, and in the question text, reaches no output."""
    from tests.evalrun.helpers import SENTINEL_QUESTION

    write(repo, f"{RUN_DIR}/answers.jsonl", json.dumps({"answer": "TEST-ONLY SENTINEL zq9"}) + "\n")
    commit_all(repo, "answers")
    summary = tmp_path / "summary.md"
    done = run_gate(repo, "--summary", str(summary))
    shown = done.stdout + done.stderr + summary.read_text()
    assert done.returncode == 0
    assert "zq9" not in shown and SENTINEL_QUESTION not in shown


def test_the_gate_opens_no_blob_but_run_json_the_inputs_and_the_summaries(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sofia N2, end to end: every blob read is named; `answers.jsonl` is listed, never read."""
    import scripts.rescore_gate as gate

    write(repo, f"{RUN_DIR}/answers.jsonl", json.dumps({"answer": "TEST-ONLY zq8"}) + "\n")
    commit_all(repo, "answers")
    names = {}
    for line in git(repo, "ls-tree", "HEAD", f"{RUN_DIR}/").splitlines():
        meta, _, path = line.partition("\t")
        names[meta.split(" ")[2]] = path.rsplit("/", 1)[1]
    read: list[str] = []
    real = gate.blob_bytes

    def spy(root: Path, oid: str) -> bytes:
        read.append(names.get(oid, oid))
        return real(root, oid)

    monkeypatch.setattr(gate, "blob_bytes", spy)
    outcome = evaluate(repo, "base")
    assert outcome.problems == [] and len(outcome.rows) == 1
    assert sorted(read) == [
        "labels.jsonl",
        "results.jsonl",
        "run.json",
        "summary.json",
        "summary.md",
    ]


@pytest.mark.parametrize(
    ("make", "mode"),
    [
        pytest.param(lambda p: p.symlink_to("elsewhere"), "120000", id="symlink"),
        pytest.param(lambda p: p.write_text("x\n"), "100644", id="file"),
    ],
)
def test_red_proof_a_reports_path_that_is_not_a_folder_is_refused(
    repo: Path, make: Callable[[Path], None], mode: str
) -> None:
    """sofia N3: `git ls-tree` lists nothing under a symlinked `evals/reports`, so without this
    check the gate would hold on 0 runs. Nothing else is read or written then."""
    git(repo, "rm", "-r", "-q", "evals/reports")
    shutil.rmtree(repo / "evals" / "reports", ignore_errors=True)
    make(repo / "evals" / "reports")
    commit_all(repo, "reports replaced")
    done = run_gate(repo)
    assert done.returncode == 1, done.stdout
    assert done.stdout.splitlines()[-1] == "rescore gate: REFUSED (1 problems)"
    assert done.stderr == (
        f"rescore gate: evals/reports: not a folder in HEAD (mode {mode}): nothing under it is"
        " read\n"
    )


def test_a_scratch_folder_outside_the_repository_cannot_run(repo: Path, tmp_path: Path) -> None:
    """A working tree whose `evals/reports` links elsewhere (HEAD unchanged) would put the copies
    outside the repository: the gate stops before writing any."""
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.move(repo / "evals" / "reports", outside / "reports")
    (repo / "evals" / "reports").symlink_to(outside / "reports")
    done = run_gate(repo)
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert "outside the repository" in done.stderr
    assert not (outside / "reports" / "tmp").exists()


def test_the_copies_are_removed_when_a_child_step_fails(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sofia N6: the copy folder goes in `finally`, so an error leaves nothing under tmp/."""
    import scripts.rescore_gate as gate

    def broken(*args: Any, **kwargs: Any) -> Any:
        copy = args[3]
        copy.mkdir(parents=True)
        (copy / "run.json").write_text("{}")
        raise RuntimeError("TEST-ONLY")

    monkeypatch.setattr(gate, "rescore_files", broken)
    with pytest.raises(RuntimeError, match="TEST-ONLY"):
        evaluate(repo, "base")
    assert list((repo / REPORTS / "tmp").iterdir()) == []


def test_zero_committed_live_runs_says_so(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    git(root, "init", "-q")
    write(root, ".gitignore", "evals/reports/tmp/\n")
    write(root, "evals/thresholds.json", thresholds(PATH_MAP))
    commit_all(root, "nothing measured yet")
    done = run_gate(root, base="HEAD")
    assert done.returncode == 0, done.stderr
    assert "rescore gate: 0 committed live runs re-scored;" in done.stdout
    assert (
        done.stdout.splitlines()[-1]
        == "rescore gate: holds (0 committed live runs re-scored, 0 stale)"
    )


def test_negative_control_a_committed_stored_value_changed_is_refused(repo: Path) -> None:
    first_line_replace(
        repo / RUN_DIR / "labels.jsonl", '"label": "correct"', '"label": "incorrect"'
    )
    commit_all(repo, "edit a label without re-summarizing")
    done = run_gate(repo)
    assert done.returncode == 1
    # A changed label moves both the Markdown and the JSON summary: two problems.
    assert done.stdout.splitlines()[-1] == "rescore gate: REFUSED (2 problems)"
    for name in ("summary.json", "summary.md"):
        assert (
            f"support_qa/v0.1/{STAMP}-live-dev: {name} differs from the committed bytes"
            in done.stderr
        )


def test_the_gate_reads_head_not_the_working_tree(repo: Path) -> None:
    """An uncommitted edit neither fails nor passes the check: HEAD's bytes are re-scored."""
    first_line_replace(
        repo / RUN_DIR / "labels.jsonl", '"label": "correct"', '"label": "incorrect"'
    )
    assert run_gate(repo).returncode == 0


@pytest.mark.parametrize(
    ("path", "data"),
    [
        (f"{RUN_DIR}/notes.md", "x\n"),
        (f"{REPORTS}support_qa/v0.1/{STAMP}-fake-dev/run.json", "{}\n"),
        (f"{REPORTS}scratch.txt", "x\n"),
    ],
)
def test_red_proof_an_unrecognised_committed_file_is_refused(
    repo: Path, path: str, data: str
) -> None:
    write(repo, path, data)
    commit_all(repo, "a stray file")
    done = run_gate(repo)
    assert done.returncode == 1
    assert f"rescore gate: {path}:" in done.stderr


def test_red_proof_a_committed_tmp_file_is_refused(repo: Path) -> None:
    write(repo, f"{REPORTS}tmp/support_qa/x.json", "{}\n")
    git(repo, "add", "-f", f"{REPORTS}tmp/support_qa/x.json")
    git(repo, "commit", "-q", "-m", "force-added dry output")
    done = run_gate(repo)
    assert done.returncode == 1
    assert "dry runs are never committed" in done.stderr


def test_red_proof_a_deleted_summary_is_refused(repo: Path) -> None:
    git(repo, "rm", "-q", f"{RUN_DIR}/summary.md", f"{RUN_DIR}/summary.json")
    git(repo, "commit", "-q", "-m", "drop the summary")
    done = run_gate(repo)
    assert done.returncode == 1
    assert "no committed summary" in done.stderr


def test_a_spend_only_folder_is_listed_not_re_scored(repo: Path) -> None:
    other = f"{REPORTS}support_qa/v0.1/20261211T100000Z-live-test"
    write(repo, f"{other}/recorded-spend.json", "{}\n")
    commit_all(repo, "a run that ended before run.json")
    done = run_gate(repo)
    assert done.returncode == 0, done.stderr
    assert (
        "not re-scored support_qa/v0.1/20261211T100000Z-live-test: only recorded-spend.json"
        in done.stdout
    )
    # sofia N4: the count is of runs re-scored; the listed folder is not one of them.
    assert "1 committed live runs re-scored; 1 folders not re-scored" in done.stdout
    assert done.stdout.splitlines()[-1] == (
        "rescore gate: holds (1 committed live runs re-scored, 0 stale)"
    )


def test_a_folder_without_run_json_or_spend_is_refused(repo: Path) -> None:
    write(repo, f"{REPORTS}support_qa/v0.1/20261211T100000Z-live-test/llm_call_log.jsonl", "")
    commit_all(repo, "a stray log")
    done = run_gate(repo)
    assert done.returncode == 1 and "no run.json" in done.stderr


def test_red_proof_a_folder_with_spend_and_results_but_no_run_json_is_refused(
    repo: Path,
) -> None:
    """sofia B1, her reproduction: a live dev folder with results, labels, answers and
    `recorded-spend.json`, its run.json and summaries deleted, held with exit 0 as "spend only".
    Only a folder holding `recorded-spend.json` and nothing else is listed as not re-scored."""
    git(repo, "rm", "-q", f"{RUN_DIR}/run.json", f"{RUN_DIR}/summary.md", f"{RUN_DIR}/summary.json")
    write(repo, f"{RUN_DIR}/recorded-spend.json", "{}\n")
    commit_all(repo, "drop run.json and the summaries, keep the results")
    assert sorted(p.name for p in (repo / RUN_DIR).iterdir()) == [
        "answers.jsonl",
        "labels.jsonl",
        "recorded-spend.json",
        "results.jsonl",
    ]
    done = run_gate(repo)
    assert done.returncode == 1, done.stdout
    # Since S4 the removed run.json is a second problem: the run's record changed.
    assert done.stdout.splitlines()[-1] == "rescore gate: REFUSED (2 problems)"
    assert f"rescore gate: support_qa/v0.1/{STAMP}-live-dev: no run.json" in done.stderr
    assert "rescore gate: not re-scored" not in done.stdout


def test_red_proof_a_new_folder_with_spend_and_results_but_no_run_json_is_refused(
    repo: Path,
) -> None:
    """B1 alone (no committed record changed): a new folder holding results, labels, answers and
    `recorded-spend.json` but no run.json is a problem, never "spend only"."""
    other = f"{REPORTS}support_qa/v0.1/20261211T100000Z-live-test"
    for name in ("results.jsonl", "labels.jsonl", "answers.jsonl", "recorded-spend.json"):
        write(repo, f"{other}/{name}", "{}\n")
    commit_all(repo, "a folder without run.json")
    done = run_gate(repo)
    assert done.returncode == 1, done.stdout
    assert done.stdout.splitlines()[-1] == "rescore gate: REFUSED (1 problems)"
    assert done.stderr == (
        "rescore gate: support_qa/v0.1/20261211T100000Z-live-test: no run.json\n"
    )


def test_red_proof_a_dry_run_json_in_a_live_folder_is_refused(repo: Path) -> None:
    raw = json.loads((repo / RUN_DIR / "run.json").read_text())
    write(repo, f"{RUN_DIR}/run.json", json.dumps(raw | {"dry_run": True}))
    commit_all(repo, "dry")
    done = run_gate(repo)
    assert done.returncode == 1 and "not a live run (dry_run is not false)" in done.stderr


# ── Staleness ───────────────────────────────────────────────────────────────────────────────


def measured(root: Path, *, commit: str | None = None, dirty: object = False) -> RunJson:
    return RunJson(git(root, "rev-parse", "HEAD~1") if commit is None else commit, dirty)


def stale_of(root: Path, run: RunJson | None = None) -> list[str]:
    """Step 3 alone (no summarize child): the template's run, or `run`, against HEAD."""
    return stale_reasons(root, "support_qa", run or measured(root), path_map(root))


def test_the_template_run_is_not_stale(repo: Path) -> None:
    assert stale_of(repo) == []
    raw = json.loads((repo / RUN_DIR / "run.json").read_text())
    assert raw["commit"] == git(repo, "rev-parse", "HEAD~1")  # what stale_of reads by default


def test_a_mapped_path_changed_since_the_run_makes_it_stale_without_blocking(repo: Path) -> None:
    write(repo, "src/a.py", "x = 2\n")
    write(repo, "apps/api/uv.lock", "x\n")
    commit_all(repo, "change measured code")
    assert stale_of(repo, measured(repo, commit=git(repo, "rev-parse", "HEAD~2"))) == [
        "mapped_paths_changed:2"
    ]
    done = run_gate(repo)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == (
        "rescore gate: holds (1 committed live runs re-scored, 1 stale)"
    )
    assert "live eval needed (shesha): mapped_paths_changed:2" in done.stdout
    assert (
        "::notice title=Live eval needed (shesha)::1 of 1 committed live runs are stale"
        in done.stdout
    )


def test_an_unmapped_path_changed_since_the_run_is_not_stale(repo: Path) -> None:
    write(repo, "docs/notes.md", "x\n")
    commit_all(repo, "docs only")
    assert stale_of(repo, measured(repo, commit=git(repo, "rev-parse", "HEAD~2"))) == []


def test_fail_closed_a_dataset_missing_from_the_map_is_stale(repo: Path) -> None:
    run = measured(repo)
    write(repo, "evals/thresholds.json", thresholds({"tool_calls": PATH_MAP["support_qa"]}))
    commit_all(repo, "map without support_qa")
    assert stale_of(repo, run) == ["no_path_map_entry"]


@pytest.mark.parametrize(
    "entry",
    [{"paths": []}, {"paths": "src/"}, {"paths": ["../x"]}, {"paths": [":(glob)*"]}, {}, []],
)
def test_fail_closed_an_unusable_map_entry_is_stale(repo: Path, entry: object) -> None:
    run = measured(repo)
    write(repo, "evals/thresholds.json", thresholds({"support_qa": entry}))
    commit_all(repo, "a broken entry")
    assert stale_of(repo, run) == ["no_path_map_entry"]


def test_fail_closed_a_run_commit_not_reachable_from_head_is_stale(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "side")
    write(repo, "elsewhere.txt", "x\n")
    side = commit_all(repo, "a commit main never merged")
    git(repo, "checkout", "-q", "-")
    assert stale_of(repo, measured(repo, commit=side)) == ["run_commit_not_reachable"]


@pytest.mark.parametrize(
    ("commit", "reason"), [("f" * 40, "run_commit_unknown"), (None, "no_run_commit")]
)
def test_fail_closed_an_unknown_run_commit_is_stale(
    repo: Path, commit: str | None, reason: str
) -> None:
    assert stale_of(repo, RunJson(commit, False)) == [reason]


@pytest.mark.parametrize("dirty", [True, None, "false", 0])
def test_fail_closed_a_run_with_uncommitted_changes_or_none_recorded_is_stale(
    repo: Path, dirty: object
) -> None:
    assert stale_of(repo, measured(repo, dirty=dirty)) == ["uncommitted_changes_at_run"]


def test_a_short_run_commit_resolves(repo: Path) -> None:
    assert stale_of(repo, measured(repo, commit=git(repo, "rev-parse", "HEAD~1")[:12])) == []


# ── Run records are immutable (shesha S4, 2026-12-11) ───────────────────────────────────────

LABEL: Final = f"support_qa/v0.1/{STAMP}-live-dev"
SUBJECT: Final = f"run:{LABEL}"


def resummarize(root: Path, run_dir: str = RUN_DIR) -> None:
    summarize_in_place(kind("support_qa", "live-dev"), root / run_dir)


def edit_results(root: Path, run_dir: str = RUN_DIR) -> None:
    first_line_replace(root / run_dir / "results.jsonl", '"score":0.9', '"score":0.8')
    resummarize(root, run_dir)


def decide(
    root: Path, subject: str = SUBJECT, *, ident: str = "run-fix", by: str = "shesha"
) -> None:
    doc = json.loads((root / "evals/thresholds.json").read_text())
    doc.setdefault("decisions", []).append(
        {
            "id": ident,
            "date": "2026-12-11",
            "decided_by": by,
            "subjects": [subject],
            "reason": "TEST-ONLY",
        }
    )
    write(root, "evals/thresholds.json", json.dumps(doc, indent=2) + "\n")


def refused_for(done: subprocess.CompletedProcess[str], label: str, how: str) -> bool:
    return (
        done.returncode == 1
        and (f"rescore gate: {label}: its record changed after it was committed ({how})")
        in done.stderr
    )


def test_the_thresholds_gate_knows_the_datasets_with_run_folders() -> None:
    """Its `run:` subjects (S4) name a dataset this gate finds run folders for."""
    from scripts.thresholds_gate import RUN_DATASETS, RUN_SUBJECT

    assert set(HARNESSES) == RUN_DATASETS
    assert RUN_SUBJECT.fullmatch(f"run:{LABEL}") is not None


def test_the_record_files_are_pinned() -> None:
    records = {
        (dataset, k.tag): set(k.records) for dataset, kinds in HARNESSES.items() for k in kinds
    }
    raw = {"run.json", "results.jsonl"}
    assert {key: value for key, value in records.items() if value} == {
        ("support_qa", "live-(?:dev|test)"): raw,
        ("tool_calls", "live-agent-(?:dev|test)"): raw,
        ("doc_extraction", "live-extract-(?:dev|test)"): raw,
        ("redteam", "live-redteam"): raw,
        ("conversations", "live-[a-z0-9]+(?:-[a-z0-9]+)*"): {"run.json", "outcomes.jsonl"},
        ("intents", "local-classifier-(?:dev|test)"): raw,
        ("intents", "live-llm-(?:dev|test)"): raw,
        ("intents", "replay-hybrid-(?:dev|test)"): raw,
        ("intents", "live-embed"): {"run.json", "embeddings.jsonl"},
        ("gateway_smoke", "live"): {"summary.md", "summary.json", "calls_made.jsonl"},
    }
    for kinds in HARNESSES.values():
        for k in kinds:
            assert k.records <= k.files, k.tag


EMBED_DIR: Final = f"{REPORTS}intents/v0.1/{STAMP}-live-embed"
SMOKE_DIR: Final = f"{REPORTS}gateway_smoke/v0.1/{STAMP}-live"
NOT_RESCORED: Final = {
    EMBED_DIR: {"run.json": "{}\n", "embeddings.jsonl": "TEST-ONLY zq6 vectors\n"},
    SMOKE_DIR: {
        "summary.md": "TEST-ONLY\n",
        "summary.json": "{}\n",
        "calls_made.jsonl": "TEST-ONLY zq6 call\n",
    },
}


@pytest.fixture
def kept_repo(repo: Path) -> Path:
    """The template plus an intents `-live-embed` and a gateway_smoke `-live` folder, the new
    base: folders listed as not re-scored, whose records are still immutable (Q2)."""
    for folder, files in NOT_RESCORED.items():
        for name, data in files.items():
            write(repo, f"{folder}/{name}", data)
    commit_all(repo, "an embedding run and a smoke run")
    git(repo, "tag", "-f", "base")
    return repo


def test_a_not_re_scored_run_s_record_is_compared_by_blob_id_never_read(
    kept_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scripts.rescore_gate as gate

    kept = {
        line.split(" ")[2]
        for folder in NOT_RESCORED
        for line in git(kept_repo, "ls-tree", "HEAD", f"{folder}/").splitlines()
    }
    read: list[str] = []
    real = gate.blob_bytes

    def spy(root: Path, oid: str) -> bytes:
        read.append(oid)
        return real(root, oid)

    monkeypatch.setattr(gate, "blob_bytes", spy)
    outcome = evaluate(kept_repo, "base")
    assert outcome.problems == [] and len(outcome.skipped) == 2
    assert read and not kept & set(read)


@pytest.mark.parametrize(
    ("folder", "name"),
    [
        pytest.param(EMBED_DIR, "embeddings.jsonl", id="embeddings"),
        pytest.param(EMBED_DIR, "run.json", id="embed-run-json"),
        pytest.param(SMOKE_DIR, "calls_made.jsonl", id="smoke-calls"),
        pytest.param(SMOKE_DIR, "summary.json", id="smoke-summary"),
    ],
)
def test_red_proof_an_edited_record_of_a_not_re_scored_run_is_refused(
    kept_repo: Path, folder: str, name: str
) -> None:
    write(kept_repo, f"{folder}/{name}", "TEST-ONLY edited\n")
    commit_all(kept_repo, "edit a record")
    done = run_gate(kept_repo)
    label = folder.removeprefix(REPORTS)
    assert refused_for(done, label, "in this change, modified"), done.stderr
    assert "zq6" not in done.stdout + done.stderr


def test_positive_control_relabelling_and_resummarizing_holds(repo: Path) -> None:
    first_line_replace(
        repo / RUN_DIR / "labels.jsonl", '"label": "correct"', '"label": "incorrect"'
    )
    resummarize(repo)
    commit_all(repo, "re-label and re-summarize")
    done = run_gate(repo)
    assert done.returncode == 0, done.stderr
    assert "run record" not in done.stdout


def test_red_proof_an_edited_results_file_is_refused(repo: Path) -> None:
    edit_results(repo)
    commit_all(repo, "edit a result and re-summarize")
    done = run_gate(repo)
    assert refused_for(done, LABEL, "in this change, modified"), done.stderr
    assert f"a dated decision by shesha added in this change naming {SUBJECT}" in done.stderr
    assert done.stdout.splitlines()[-1] == "rescore gate: REFUSED (1 problems)"


def test_red_proof_an_edited_run_json_is_refused(repo: Path) -> None:
    """The uncommitted-changes flag cleared afterwards, so the run would no longer read stale."""
    other = f"{REPORTS}support_qa/v0.1/20261211T100000Z-live-dev"
    add_run(repo, other, commit=git(repo, "rev-parse", "HEAD"), uncommitted_changes=True)
    commit_all(repo, "a run with uncommitted changes")
    git(repo, "tag", "base2")
    raw = json.loads((repo / other / "run.json").read_text())
    write(repo, f"{other}/run.json", json.dumps(raw | {"uncommitted_changes": False}, indent=2))
    resummarize(repo, other)
    commit_all(repo, "clear the flag")
    done = run_gate(repo, base="base2")
    label = "support_qa/v0.1/20261211T100000Z-live-dev"
    assert refused_for(done, label, "in this change, modified"), done.stderr


def test_red_proof_a_renamed_run_folder_is_refused(repo: Path) -> None:
    renamed = f"{REPORTS}support_qa/v0.1/20261211T100000Z-live-dev"
    git(repo, "mv", RUN_DIR, renamed)
    commit_all(repo, "rename the run folder")
    done = run_gate(repo)
    assert refused_for(done, LABEL, "in this change, removed"), done.stderr


def test_red_proof_a_deleted_run_folder_is_refused(repo: Path) -> None:
    git(repo, "rm", "-r", "-q", RUN_DIR)
    commit_all(repo, "drop the run")
    assert refused_for(run_gate(repo), LABEL, "in this change, removed")


def test_red_proof_a_folder_split_that_run_json_does_not_repeat_is_refused(repo: Path) -> None:
    other = f"{REPORTS}support_qa/v0.1/20261211T100000Z-live-test"
    add_run(repo, other, commit=git(repo, "rev-parse", "HEAD"))  # run.json: split dev
    commit_all(repo, "a dev run in a test folder")
    done = run_gate(repo)
    assert done.returncode == 1
    assert (
        "rescore gate: support_qa/v0.1/20261211T100000Z-live-test/run.json: its split is not its"
        " folder's (test)\n"
    ) in done.stderr


def test_positive_control_a_decision_added_in_this_change_allows_it(repo: Path) -> None:
    edit_results(repo)
    decide(repo)
    commit_all(repo, "edit a result, with shesha's decision")
    done = run_gate(repo)
    assert done.returncode == 0, done.stderr
    assert (
        f"rescore gate: run record {LABEL} changed (in this change, modified): allowed by run-fix"
        in done.stdout
    )
    # Later changes still hold: the decision stays in the append-only list.
    git(repo, "tag", "base2")
    write(repo, "src/b.py", "y = 1\n")
    commit_all(repo, "later work")
    later = run_gate(repo, base="base2")
    assert later.returncode == 0, later.stderr
    assert f"run record {LABEL} changed (modified): allowed by run-fix" in later.stdout


def test_red_proof_a_decision_from_before_the_change_does_not_allow_a_new_edit(
    repo: Path,
) -> None:
    decide(repo)
    commit_all(repo, "a decision first")
    git(repo, "tag", "base2")
    edit_results(repo)
    commit_all(repo, "then the edit")
    assert refused_for(run_gate(repo, base="base2"), LABEL, "in this change, modified")


@pytest.mark.parametrize(
    ("subject", "by"),
    [(SUBJECT, "noah"), (f"run:{LABEL}x", "shesha"), (f"entry:{LABEL}", "shesha")],
)
def test_red_proof_a_decision_that_is_not_shesha_s_for_this_run_does_not_allow_it(
    repo: Path, subject: str, by: str
) -> None:
    edit_results(repo)
    decide(repo, subject, by=by)
    commit_all(repo, "edit with the wrong decision")
    assert refused_for(run_gate(repo), LABEL, "in this change, modified")


def merge_with(repo: Path, change: Callable[[Path], None]) -> None:
    """A merge commit whose resolution makes `change`: no commit's own diff shows it."""
    git(repo, "checkout", "-q", "-b", "side")
    write(repo, "src/side.py", "z = 1\n")
    commit_all(repo, "side work")
    git(repo, "checkout", "-q", "-")
    write(repo, "src/main.py", "w = 1\n")
    commit_all(repo, "main work")
    git(repo, "merge", "-q", "--no-ff", "--no-commit", "side")
    change(repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "merge, with a change")
    git(repo, "tag", "merged")


@pytest.mark.parametrize(
    ("change", "how"),
    [
        pytest.param(edit_results, "modified", id="edited"),
        pytest.param(lambda r: git(r, "rm", "-r", "-q", RUN_DIR), "removed", id="removed"),
    ],
)
def test_red_proof_a_record_changed_inside_a_merge_commit_is_refused(
    repo: Path, change: Callable[[Path], None], how: str
) -> None:
    """Against the blob the adding commit wrote, and the paths ever added: also once the merge is
    behind the base, where the base-to-HEAD comparison sees nothing."""
    merge_with(repo, change)
    assert git(repo, "log", "--format=%H", "--diff-filter=MD", "HEAD", "--", RUN_DIR) == ""
    assert refused_for(run_gate(repo), LABEL, f"in this change, {how}")
    assert refused_for(run_gate(repo, base="merged"), LABEL, how)


def test_red_proof_a_record_edited_then_restored_is_refused(repo: Path) -> None:
    """HEAD's bytes match the adding commit's, but a commit modified the record in between: only
    the full history shows it (shesha: never modified after the adding commit)."""
    original = (repo / RUN_DIR / "results.jsonl").read_bytes()
    edit_results(repo)
    commit_all(repo, "edit")
    (repo / RUN_DIR / "results.jsonl").write_bytes(original)
    resummarize(repo)
    commit_all(repo, "restore")
    assert git(repo, "diff", "base", "HEAD", "--", RUN_DIR) == ""
    done = run_gate(repo)
    assert refused_for(done, LABEL, "modified"), done.stderr


def test_red_proof_a_record_changed_before_the_base_still_needs_its_decision(repo: Path) -> None:
    """Full history: a change that reached main without a decision keeps every later change red
    until one is added."""
    edit_results(repo)
    commit_all(repo, "an unchecked edit")
    git(repo, "tag", "base2")
    write(repo, "src/b.py", "y = 1\n")
    commit_all(repo, "later work")
    done = run_gate(repo, base="base2")
    assert refused_for(done, LABEL, "modified"), done.stderr
    assert "added in this change" not in done.stderr


def test_red_proof_a_record_no_commit_adds_cannot_be_checked(repo: Path) -> None:
    other = f"{REPORTS}support_qa/v0.1/20261211T100000Z-live-test"
    git(repo, "checkout", "-q", "-b", "side")
    write(repo, "src/side.py", "z = 1\n")
    commit_all(repo, "side work")
    git(repo, "checkout", "-q", "-")
    git(repo, "merge", "-q", "--no-ff", "--no-commit", "side")
    add_run(repo, other, commit=git(repo, "rev-parse", "HEAD"), split="test")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a run added inside a merge")
    done = run_gate(repo)
    assert done.returncode == 1
    assert (
        f"rescore gate: {other}/run.json: no commit in this history adds it (its record cannot be"
        " checked)"
    ) in done.stderr


@pytest.mark.parametrize("base", ["", "f" * 40])
def test_no_usable_base_cannot_run(repo: Path, base: str) -> None:
    done = run_gate(repo, base=base)
    assert done.returncode == 2 and "rescore gate: cannot run:" in done.stderr


def test_a_base_that_reads_as_an_option_cannot_run(repo: Path) -> None:
    import scripts.rescore_gate as gate

    with pytest.raises(gate.Unreadable, match="no base commit"):
        evaluate(repo, "--all")


# ── Cannot run (exit 2) ─────────────────────────────────────────────────────────────────────


def test_a_shallow_checkout_cannot_run(repo: Path, tmp_path: Path) -> None:
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow))
    done = run_gate(shallow)
    assert done.returncode == 2
    assert "shallow checkout" in done.stderr and done.stdout == ""


def test_no_thresholds_file_cannot_run(repo: Path) -> None:
    git(repo, "rm", "-q", "evals/thresholds.json")
    git(repo, "commit", "-q", "-m", "no thresholds")
    assert run_gate(repo).returncode == 2


@pytest.mark.parametrize("content", ["{", "[]", '{"path_map": []}'])
def test_an_unreadable_path_map_cannot_run(repo: Path, content: str) -> None:
    write(repo, "evals/thresholds.json", content)
    commit_all(repo, "broken")
    assert run_gate(repo).returncode == 2


def test_a_scratch_folder_that_git_would_see_cannot_run(repo: Path) -> None:
    write(repo, ".gitignore", "\n")
    commit_all(repo, "tmp not ignored")
    done = run_gate(repo)
    assert done.returncode == 2 and "not git-ignored" in done.stderr


def test_not_a_repository_cannot_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "plain").mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        assert main(["--repo", str(tmp_path / "plain"), "--base", "HEAD"]) == 2
    assert "rescore gate: cannot run:" in capsys.readouterr().err


def test_a_child_that_writes_under_the_reports_folder_is_refused(
    repo: Path, tmp_path: Path
) -> None:
    """The working tree is compared before and after: a summarize that wrote into the real run
    folder (instead of its copy) is refused even when the bytes it left in the copy match."""
    committed = (repo / RUN_DIR / "summary.md").read_bytes()
    stray = repo / RUN_DIR / "stray.txt"
    copy_back = tmp_path / "summary.md"
    copy_back.write_bytes(committed)
    committed_json = tmp_path / "summary.json"
    committed_json.write_bytes((repo / RUN_DIR / "summary.json").read_bytes())
    body = f'cp "{copy_back}" summary.md; cp "{committed_json}" summary.json; printf x > "{stray}"'
    outcome = evaluate(repo, "base", python=fake_python(tmp_path, body))
    assert outcome.problems == [
        f"a summarize child changed files under {REPORTS} (it must write only its copy)"
    ]
