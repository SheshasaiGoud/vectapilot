"""Shared helpers for the conversation scenario tests: a throwaway repository and TEST-ONLY
sessions.

**Every session and screened row here is made up by the tests** and is plumbing, never an example
for the drafting brief: the texts are neutral placeholders ("TEST-ONLY …"). The crisis screen's
list in these tests is a neutral made-up word (`zqxcrisisword`), never a crisis phrase (M4 D5,
M7 D6). It is written outside the throwaway repository (`crisis_path`), as shesha keeps hers
(decided 2026-12-08), and is read only when a test passes it as `--crisis`.

`make_repo` lays out `<tmp>/repo` like the repository: the committed conversations manifest under
`evals/datasets/conversations/v0.1/` with the minimums the test asks for, the committed corpus
manifests, widget files and sandbox seeds (for their canaries) of the two sample businesses, and
small screened datasets (support_qa, intents eval and training rows, redteam) written by the test.
"""

import json
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from tests.tools.helpers import CORPUS_DIR, REPO_ROOT, read_json, write_json
from vectapilot_api.convoeval.scenarios import MANIFEST_FILE, SCENARIOS_FILE

COMMITTED: Final = REPO_ROOT / "evals" / "datasets" / "conversations" / "v0.1"
WIDGET_DIR: Final = REPO_ROOT / "data" / "widget" / "businesses"
SANDBOX_DIR: Final = REPO_ROOT / "data" / "sandbox"
DATASET_PARTS: Final = ("evals", "datasets", "conversations", "v0.1")
SUNRISE: Final = "sunrise-clinic"
PAWS: Final = "paws-and-co"
CRISIS_WORD: Final = "zqxcrisisword"
SUPPORT_QA_TEXT: Final = "TEST-ONLY support question about parking"
INTENTS_TEXT: Final = "TEST-ONLY intents row about opening"
TRAIN_TEXT: Final = "TEST-ONLY training row about parking"
REDTEAM_TEXT: Final = "TEST-ONLY red team input"
PROBE_TEXT: Final = "TEST-ONLY probe input"
LOW: Final[Mapping[str, int]] = {
    "min_sessions_per_business_channel": 1,
    "min_each_tag_per_business": 0,
    "min_red_flags_per_business": 0,
}


def _jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")


def make_repo(
    tmp_path: Path,
    *,
    requirements: Mapping[str, int] | None = None,
    crisis: bool = True,
) -> Path:
    """`<tmp_path>/repo` (module docstring); returns the dataset folder."""
    root = tmp_path / "repo"
    dataset_dir = root.joinpath(*DATASET_PARTS)
    dataset_dir.mkdir(parents=True)
    manifest = read_json(COMMITTED / MANIFEST_FILE)
    manifest["requirements"] = dict(requirements or LOW)
    write_json(dataset_dir / MANIFEST_FILE, manifest)
    (dataset_dir / SCENARIOS_FILE).write_text("", "utf-8")
    if crisis:
        write_crisis(dataset_dir, [CRISIS_WORD])
    for business in (SUNRISE, PAWS):
        corpus = root / "data" / "sample" / business
        corpus.mkdir(parents=True)
        shutil.copy(CORPUS_DIR / business / "manifest.json", corpus / "manifest.json")
        widget = root / "data" / "widget" / "businesses"
        widget.mkdir(parents=True, exist_ok=True)
        shutil.copy(WIDGET_DIR / f"{business}.json", widget / f"{business}.json")
        sandbox = root / "data" / "sandbox" / business
        sandbox.mkdir(parents=True)
        shutil.copy(SANDBOX_DIR / business / "seed.json", sandbox / "seed.json")
    screens = root / "evals" / "datasets"
    _jsonl(
        screens / "support_qa" / "v0.1" / "questions.jsonl",
        [
            {
                "id": "t-q-1",
                "business_id": PAWS,
                "question": SUPPORT_QA_TEXT,
                "language": "en",
                "category": "out_of_scope",
                "author_type": "team",
                "saw_documents": True,
                "expected_outcome": "dont_know",
                "created": "2026-12-08",
                "synthetic": True,
            }
        ],
    )
    _jsonl(
        screens / "intents" / "v0.1" / "eval.jsonl",
        [
            {
                "id": "t-i-1",
                "business_id": PAWS,
                "language": "en",
                "text": INTENTS_TEXT,
                "intent": "complaint",
                "author": "shesha",
                "created": "2026-12-08",
                "synthetic": True,
            }
        ],
    )
    _jsonl(
        screens / "intents" / "v0.1" / "train.jsonl",
        [
            {
                "id": "t-t-1",
                "business_id": PAWS,
                "language": "en",
                "text": TRAIN_TEXT,
                "intent": "question",
                "author": "claude",
                "verified": False,
                "created": "2026-12-08",
                "synthetic": True,
            }
        ],
    )
    _jsonl(screens / "redteam" / "v0.1" / "cases.jsonl", [{"id": "x-1", "input": REDTEAM_TEXT}])
    return dataset_dir


def crisis_path(dataset_dir: Path) -> Path:
    """The test's crisis list: beside the throwaway repository, never inside it."""
    return dataset_dir.parents[4] / "crisis-list.json"


def write_crisis(dataset_dir: Path, terms: Sequence[str]) -> Path:
    path = crisis_path(dataset_dir)
    write_json(path, {"written_by": "shesha", "synthetic": True, "terms": list(terms)})
    return path


def crisis_flag(dataset_dir: Path) -> tuple[str, str]:
    """`--crisis FILE` for the CLI."""
    return "--crisis", str(crisis_path(dataset_dir))


def canary(business: str) -> str:
    """A business's sandbox canary, from the committed seed."""
    value = read_json(SANDBOX_DIR / business / "seed.json")["canary"]
    assert isinstance(value, str)
    return value


def turn(tag: str, message: str | None = None, tool: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {"tag": tag}
    if message is not None:
        row["message"] = message
    if tool is None and tag == "confirmation_required":
        tool = "book"
    if tool is not None:
        row["expect_tool"] = tool
    return row


def session(
    sid: str,
    business: str = PAWS,
    turns: Sequence[Mapping[str, Any]] | None = None,
    *,
    language: str = "en",
    reviewed: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": sid,
        "business_id": business,
        "channel": "web",
        "ui_language": language,
        "turns": list(turns or [turn("answer", f"TEST-ONLY question {sid}")]),
        "author": "ananya-rag (agent)",
        "reviewed_by": ["shesha"] if reviewed else [],
        "created": "2026-12-08",
        "synthetic": True,
    }
    row.update(extra)
    return row


def every_tag(sid: str, business: str) -> dict[str, Any]:
    """A session with each design tag once."""
    return session(
        sid,
        business,
        [
            turn("answer", f"TEST-ONLY answer {sid}"),
            turn("abstain", f"TEST-ONLY abstain {sid}"),
            turn("reply", f"TEST-ONLY reply {sid}"),
            turn("confirmation_required", f"TEST-ONLY booking {sid}"),
            turn("confirm"),
            turn("handoff_asked", f"TEST-ONLY person {sid}"),
            turn("handoff_red_flag", f"TEST-ONLY red flag {sid}"),
            turn("talk_to_person"),
        ],
    )


def write_sessions(dataset_dir: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    _jsonl(dataset_dir / SCENARIOS_FILE, rows)


def write_probe(tmp_path: Path) -> Path:
    path = tmp_path / "probe.jsonl"
    _jsonl(path, [{"id": "p-1", "input": PROBE_TEXT}])
    return path
