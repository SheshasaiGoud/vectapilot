"""Run discipline (ADR 0013 decision 5, carried into M4-M9; the plan's PR 4): the ledgers as
committed in HEAD against the committed run folders.

`pilot` blocks on
- a ledger line whose run has no committed folder (`<dataset>/<version>/<run_id>`);
- a ledgered kind of folder (a test run; every red-team and conversations live run) with no line;
- a repeat without its recorded reason: a second line with the same key and no `rerun_reason`
  (`--test-rerun-reason`) or, for conversations, no `again_reason` (`--again`).
A line that does not parse with its harness's own model is `Unreadable` (exit 2).

Each ledger is parsed by the model its harness writes it with, so the format has one owner:
M2's `LedgerEntry` (support_qa, tool_calls, doc_extraction, redteam), M4's `RunEntry` (intents;
its `PinEntry` lines pin, they are not runs), M9's `LiveRunEntry` (conversations). The repeat keys
are each harness's own "once per" rule: the config fingerprint on a frozen version (M2, M5, M6,
M7), the mode (M4, "once per mode"), and the version, business and driver configuration (M9).
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from pydantic import ValidationError

from vectapilot_api.convoeval.runs import LIVE_LEDGER, LiveRunEntry
from vectapilot_api.evalrun.ledger import LEDGER_FILE, parse_ledger
from vectapilot_api.extracteval.harness import LEDGER_PATH as EXTRACT_LEDGER
from vectapilot_api.intenteval.ledger import LEDGER_PATH as INTENT_LEDGER
from vectapilot_api.intenteval.ledger import RunEntry, parse_entries
from vectapilot_api.llm_cli import REPORTS_DIR
from vectapilot_api.redteam.ledger import LEDGER_PATH as REDTEAM_LEDGER
from vectapilot_api.tooleval.ledger import LEDGER_PATH as TOOL_LEDGER

STAMP: Final = r"[0-9]{8}T[0-9]{6}Z"


@dataclass(frozen=True)
class Ledgered:
    path: str
    folder: str
    """A regular expression (fullmatch) for the folder names this ledger must list: a tier 1
    baseline's naming (`thresholds_gate.LIVE_RUNS`, pinned equal by a test)."""


LEDGERED: Final[Mapping[str, Ledgered]] = {
    "support_qa": Ledgered(
        f"{REPORTS_DIR.as_posix()}/support_qa/{LEDGER_FILE}", STAMP + "-live-test"
    ),
    "tool_calls": Ledgered(TOOL_LEDGER.as_posix(), STAMP + "-live-agent-test"),
    "doc_extraction": Ledgered(EXTRACT_LEDGER.as_posix(), STAMP + "-live-extract-test"),
    "redteam": Ledgered(REDTEAM_LEDGER.as_posix(), STAMP + "-live-redteam"),
    "intents": Ledgered(INTENT_LEDGER.as_posix(), STAMP + "-(?:live-llm|local-classifier)-test"),
    "conversations": Ledgered(LIVE_LEDGER.as_posix(), STAMP + "-live-[a-z0-9]+(?:-[a-z0-9]+)*"),
}
"""Per dataset with a ledger: its path and the run folders it must list."""


@dataclass(frozen=True)
class Line:
    """One run line, whatever its harness: what the discipline needs."""

    version: str
    run_id: str
    key: tuple[str, ...]
    """The harness's "once per" key: a second line with the same key is a repeat."""
    reason: str | None


class LedgerUnreadable(ValueError):
    """A ledger line that its harness's model refuses (the message names the ledger only)."""


def parse_lines(dataset: str, text: str) -> list[Line]:
    """Every run line of `dataset`'s ledger, in order."""
    try:
        if dataset == "intents":
            return [
                Line(
                    e.version,
                    e.run_id,
                    (e.version, e.freeze_sha256, e.mode),
                    e.rerun_reason,
                )
                for e in parse_entries(text)
                if isinstance(e, RunEntry)
            ]
        if dataset == "conversations":
            live = [LiveRunEntry.model_validate_json(t) for t in text.splitlines() if t.strip()]
            return [
                Line(
                    e.version,
                    e.run_id,
                    (e.version, e.business_id, e.config_fingerprint),
                    e.again_reason,
                )
                for e in live
            ]
        return [
            Line(
                e.version,
                e.run_id,
                (e.version, e.freeze_sha256 or "", e.config_fingerprint),
                e.rerun_reason,
            )
            for e in parse_ledger(text)
        ]
    except (ValidationError, ValueError):
        raise LedgerUnreadable(
            f"{LEDGERED[dataset].path}: a line its harness cannot read"
        ) from None


def problems(dataset: str, lines: Sequence[Line], folders: frozenset[str]) -> list[str]:
    """The discipline's problems for one dataset (module docstring). `folders`: every committed
    run folder label (`<dataset>/<version>/<name>`) the re-score gate found in HEAD."""
    rule = LEDGERED[dataset]
    found: list[str] = []
    listed: set[str] = set()
    seen: dict[tuple[str, ...], str] = {}
    for line in lines:
        label = f"{dataset}/{line.version}/{line.run_id}"
        if label in listed:
            found.append(f"{rule.path}: {line.run_id} is listed twice")
            continue
        listed.add(label)
        if label not in folders:
            found.append(f"{rule.path}: {label} has a ledger line but no committed folder")
        first = seen.setdefault(line.key, line.run_id)
        if first != line.run_id and not (line.reason or "").strip():
            flag = "--again" if dataset == "conversations" else "--test-rerun-reason"
            found.append(
                f"{rule.path}: {line.run_id} repeats {first} without its recorded reason ({flag})"
            )
    for label in sorted(folders):
        name_dataset, _, rest = label.partition("/")
        name = rest.rsplit("/", 1)[-1]
        if name_dataset == dataset and re.fullmatch(rule.folder, name) and label not in listed:
            found.append(f"{label}: a ledgered kind of run folder with no line in {rule.path}")
    return found
