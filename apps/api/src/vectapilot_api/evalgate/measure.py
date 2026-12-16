"""Measured counts for a thresholds entry, read from its baseline run's committed summary.

Only what a harness already wrote and PR 3's re-score gate reproduced byte for byte is read,
through that harness's own model: never a raw result, answer or case file. A dataset and metric
with no reader here gives no count, and the release check then says "no reader" and blocks
`pilot`: it never derives a number another way. Readers are added with each dataset's first live
run, when there is a real summary to test them against.

Built now (M10 PR 4): support_qa's §6 targets (hit@5, correctness, faithfulness) per business,
from `summary.json` (`evalrun.report.Summary`), with decision 10's inputs for H2
(`targets.target_verdict`). Not yet: the hard rows of every dataset (red-team, conversations,
intents, tool calls, support_qa safety) and the count entries: their summaries are Markdown or
carry no per-business recall line, so the count would have to be derived (the release check's
"no reader" line names each).
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

from pydantic import ValidationError

from vectapilot_api.evalgate.targets import RunFacts
from vectapilot_api.evalrun.report import TARGET_HIT_K, Summary, TargetRow


@dataclass(frozen=True)
class Measured:
    """One entry's count from one run, with decision 10's inputs."""

    successes: int
    n: int
    run: RunFacts
    pending: str | None
    """The run-level reason this metric gets no verdict (`targets.target_verdict`'s `pending`)."""
    none_measured: str
    summary_verdict: str
    """The verdict the committed summary itself recorded (evalrun's `_target_row`): H2's must
    agree, or the release check blocks on the drift."""
    frozen_total: int | None = None
    """A hard entry's frozen hard-set size N (its dataset version's `freeze.json`), which every
    hard reader must supply: H2 claims "k of k" only when all N were scored and passed
    (`targets.hard_verdict`). None (the target readers) blocks a hard entry in `pilot`."""


class NoCount(Exception):
    """The summary cannot give this entry's count (the message names fields, never text)."""


_NONE: Final = {
    "hit@5": "none scored",
    "correctness": "none labelled",
    "faithfulness": "no shown answer",
}
"""`evalrun.report._NONE_MEASURED` without its "no verdict: " prefix (a test pins the two)."""


def support_qa_target(summary_json: bytes, metric: str, business: str) -> Measured:
    """`metric`'s target row for `business` in a support_qa `summary.json`."""
    try:
        summary = Summary.model_validate_json(summary_json)
    except ValidationError:
        raise NoCount("summary.json does not validate as evalrun's Summary") from None
    group = f"business {business}"
    rows: tuple[TargetRow, ...] = (
        summary.faithfulness.targets if metric == "faithfulness" else summary.targets
    )
    found = [r for r in rows if r.metric == metric and r.group == group]
    if len(found) != 1:
        raise NoCount(f"summary.json has no single {metric} row for {group}")
    row = found[0]
    run = summary.run
    pending: str | None = None
    if metric == "hit@5" and run.config.metric_k != TARGET_HIT_K:
        pending = f"this run's metric k is {run.config.metric_k}, the target is hit@{TARGET_HIT_K}"
    elif metric == "correctness" and summary.unlabelled:
        pending = f"{summary.unlabelled} answer(s) not labelled yet"
    elif metric == "faithfulness" and summary.faithfulness.shown_by_group.get(group, 0):
        missing = len(summary.faithfulness.unlabelled)
        if missing:
            pending = f"{missing} shown answer(s) not labelled for faithfulness yet"
    return Measured(
        successes=row.stat.x,
        n=row.stat.n,
        run=RunFacts(dry_run=run.dry_run, status=run.status, rate_min_n=run.rate_min_n),
        pending=pending,
        none_measured=_NONE[metric],
        summary_verdict=row.verdict,
    )


Reader = Callable[[bytes, str, str], Measured]
READERS: Final[Mapping[tuple[str, str], tuple[str, Reader]]] = {
    ("support_qa", "hit@5"): ("summary.json", support_qa_target),
    ("support_qa", "correctness"): ("summary.json", support_qa_target),
    ("support_qa", "faithfulness"): ("summary.json", support_qa_target),
}
"""(dataset, metric) → (the summary file read, its reader)."""
