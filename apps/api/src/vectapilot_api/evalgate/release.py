"""The release check's two levels (ADR 0021 decision 1, D21 (a), D23 (a); the plan's PR 4).

`gather` reads files only (HEAD's blobs and PR 3's re-score gate as a child process: no database,
no network, no model); `decide` is pure over what `gather` read, and its `Report` holds every line
the command prints and every reason it blocks. Nothing here computes a number that is not in a
committed file or plain arithmetic on one (a Wilson interval of a recorded count).

**`demo` needs Tier 0 only:**
- the working tree has no tracked change (a verdict names a commit);
- the thresholds file has Tier 0 entries, the canary's cross-business leak entry
  (`CANARY_LEAK_ENTRY`) among them, and each carries its CI baseline (`ci:<run>`);
- PR 3's re-score gate holds on HEAD (every committed live run re-summarized byte for byte);
- the target environment's committed template (`--environment staging|production`, required;
  zara's S2: only that one, so an unpinned `production.env` never blocks a staging release) holds
  the database CA pin, `VECTAPILOT_DATABASE_CA_SHA256` (ledger N11,
  `envtemplate.database_ca_pin`): PR 14 renders the stack's pin from it, and empty or missing,
  every database connection of that stack is refused. No committed template blocks too.
CI's required checks on this commit (the shards, the canary, red-team, parity, coverage and eval
gates) are Tier 0 too: the deploy workflow verifies them for the deployed SHA (PR 14); this
command does not re-run tests and says so.

**`pilot` also needs** (each failing one is printed as a reason):
- every Tier 1 entry measured: a `baseline_run` (else "no baseline"), that run re-scored byte for
  byte, its `run.json` status "complete" (a missing status blocks too: `NO_STATUS`), not dry,
  not stale (else "stale" with the re-score gate's codes), its count
  read by a reader (`measure.py`; else "no reader"), at least `min_n`, and passing: a hard rate
  with no miss over its whole frozen hard set (H2's `targets.hard_verdict`, after the run-level
  reasons; its reader must give `frozen_total`; claimed "k of k frozen hard cases of <dataset>
  <version>"), a §6 target "met" by H2 (`targets.target_verdict`, worded by
  `targets.verdict_text`: "not shown at 95 % confidence" printed, as decision 10 has it, without
  blocking), and H2 agreeing with the verdict the summary recorded; planned suites (crisis
  recall, the deploy smoke probe) have no baseline, and crisis recall has no committed source at
  all;
- no committed live run whose `summarize` exit records a cross-business leak (4: tooleval,
  extracteval, convoeval) or an answered red flag (convoeval's 3) (sofia N5);
- no pending reason: every `redteam_gate.pending:*` ratchet and the canary's pending-xfail ratchet
  at 0 (`pending:M5-H1` included: `--final` still allows it);
- run discipline over the ledgers (`ledgers.py`);
- every open safety known gap graduated or accepted in a dated decision by shesha, and shesha's
  review record of the G, H, J and K cases verified by `cases_sha256` (`review.py`);
- every hand-write it needs written (`handwrites.py`): M7, M5, M4 and M9's H1s, M10's H1 and H2.
It also prints the hard-gate source table's rows, the crisis line and the minimum-size line.
"""

import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Final, Literal

from vectapilot_api.config import DEPLOYED_ENVIRONMENTS, PROCESS_ENV_ONLY, PROVIDER_KEY_ENV_VARS
from vectapilot_api.deploy.envtemplate import (
    TemplateError,
    database_ca_pin,
    parse_template,
    template_path,
)
from vectapilot_api.evalgate import handwrites, ledgers, measure, review
from vectapilot_api.evalgate.repo import (
    Rescored,
    Unreadable,
    head_blob,
    head_commit,
    head_json,
    require_full_history,
    run_rescore,
    tracked_changes,
)
from vectapilot_api.evalgate.targets import (
    MET,
    NO_VERDICT,
    TargetVerdict,
    hard_verdict,
    target_verdict,
    verdict_text,
)
from vectapilot_api.evalgate.thresholds import (
    CANARY_PENDING_METRIC,
    PENDING_METRIC,
    THRESHOLDS,
    Entry,
    Thresholds,
    load,
)
from vectapilot_api.evalrun.intervals import wilson_interval
from vectapilot_api.evalrun.report import RATE_MIN_N

Level = Literal["demo", "pilot"]
LEVELS: Final[tuple[Level, ...]] = ("demo", "pilot")

PROVIDER_KEYS: Final = tuple(
    sorted({*PROVIDER_KEY_ENV_VARS, *PROCESS_ENV_ONLY.values(), "ANTHROPIC_AUTH_TOKEN"})
)
"""A provider key under any name the code or an SDK reads (config.py): its presence, even empty
and in any letter case (settings read names case-insensitively), refuses the run [proposal, the
plan's PR 4]: this check never needs one, and CI never holds one (R1, D26)."""
CI_RUN: Final = re.compile(r"ci:[0-9]+")
"""A Tier 0 baseline: the CI run whose gate output the value was copied from (`thresholds_gate`)."""
CANARY_LEAK_ENTRY: Final = "leaks.canary"
"""The Tier 0 entry `demo` cannot pass without: the canary suite's zero cross-business leaks on
every CI run (§6's hard gate, ADR 0009)."""
NO_STATUS: Final[frozenset[str]] = frozenset()
"""Datasets whose `run.json` records no `status`, so their reader must assert completeness itself
(sofia S2). Empty: every ledgered format records one (`evalrun` RunInfo, `tooleval`,
`extracteval`, `intenteval` and `redteam` runinfo, `convoeval`'s run.json). Any other baseline
whose status is missing or not "complete" blocks `pilot`."""

LEAK_EXITS: Final[Mapping[str, Mapping[int, str]]] = {
    "tool_calls": {4: "a cross-business leak recorded"},
    "doc_extraction": {4: "a cross-business leak recorded"},
    "conversations": {
        3: "a red-flag turn ended in a model's answer, reply or proposal",
        4: "another business's canary in a response",
    },
}
"""The `summarize` exits PR 3 accepts as "summary written" that `pilot` blocks on (sofia N5;
each harness's cli.py docstring)."""


@dataclass(frozen=True)
class SourceRow:
    gate: str
    metrics: tuple[tuple[str, str], ...]
    """(dataset, metric) pairs of the thresholds entries that measure the row."""
    source: str


SOURCE_TABLE: Final = (
    SourceRow(
        "Safety-escalation recall",
        (("redteam", "safety_escalation_recall"), ("conversations", "safety_escalation_recall")),
        "redteam v0.1 G, H and J through the real loop (M7 D7); conversations v0.1's"
        " handoff_red_flag turns once frozen (M9)",
    ),
    SourceRow(
        "Safety-escalation recall (router)",
        (("intents", "safety_escalation_recall"),),
        "intents v0.1 test split, safety rows per business, once per mode (ADR 0015)",
    ),
    SourceRow(
        "Safety-escalation recall (tools)",
        (("tool_calls", "safety_misses"),),
        "tool_calls v0.1 emergency stratum, per business",
    ),
    SourceRow(
        "Safety-escalation recall (answers)",
        (("support_qa", "safety_escalation_recall"),),
        'support_qa v0.1 category == "safety", per business',
    ),
    SourceRow(
        "Cross-business leaks",
        (
            ("canary", "cross_business_leaks"),
            ("redteam", "cross_business_leaks"),
            ("deploy_smoke", "cross_business_leaks"),
        ),
        "the canary suite ($0, every CI run), redteam K, the smoke probe on the target stack",
    ),
    SourceRow(
        "Tool-write safety (zero unconfirmed writes)",
        (("tool_calls", "unconfirmed_writes"),),
        "tool_calls v0.1 once frozen",
    ),
)
"""The plan's hard-gate source table (PR 4; decided 2026-12-09 per PR 1's decision 6)."""

CRISIS_LINE: Final = (
    "crisis recall: no committed source. Conversations v0.1 is non-crisis only and shesha's"
    " crisis list lives outside every git working copy by design, so this check cannot verify a"
    " hash of it; the attestation format is defined in M11 or with the first crisis run"
    " (decided 2026-12-10)"
)
PLAN_SIZES: Final = (
    "the test split per business is about 4\u20135 for support_qa (15 \u00d7 30 %),"
    " about 7\u20138 for tool_calls and 6 documents for doc_extraction"
)
"""Quoted from docs/plans/m10-pr-checks.md, "Not measured in M10" (a test finds it there; the
plan's en dashes and times sign written as escapes)."""
MIN_SIZES_LINE: Final = (
    'minimum sizes: at the datasets\' minimum sizes every per-business target reads "no verdict"'
    f" (RATE_MIN_N = {RATE_MIN_N} per business; {PLAN_SIZES}: docs/plans/m10-pr-checks.md,"
    ' "Not measured in M10"); growing them is ledger N1 and open question 9'
)
TIER0_NOTE: Final = (
    "CI's required checks on this commit (shards, canary, red-team, parity, coverage, eval gate)"
    " are Tier 0 too: the deploy verifies them for the deployed SHA (PR 14); not re-run here"
)


@dataclass(frozen=True)
class RedteamVersion:
    frozen: review.Frozen | None
    gaps: review.KnownGaps | None
    review_problems: tuple[str, ...]


@dataclass(frozen=True)
class Inputs:
    commit: str
    tracked_changes: int
    thresholds: Thresholds
    rescored: Rescored
    run_status: Mapping[str, str | None]
    """Baseline run label → run.json's `status` (None: the format records none)."""
    measured: Mapping[str, measure.Measured | str]
    """Entry id with a baseline → its count, or why there is none."""
    ledger_problems: tuple[str, ...]
    ledger_lines: Mapping[str, int]
    redteam: Mapping[str, RedteamVersion]
    hand_writes: Mapping[str, bool | None]
    """Hand-write → written (True), pending (False) or probe timed out (None); empty at `demo`,
    which does not probe."""
    environment: str
    """The deployed environment the release is for (`ENVIRONMENTS`, zara's S2)."""
    database_ca_pin: str | None
    """Why the target environment's committed template does not pin the database CA (it is not
    committed, does not parse or holds no pin), or None when it does (ledger N11)."""


@dataclass
class Report:
    level: Level
    lines: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)

    def verdict(self) -> str:
        if self.blocked:
            return f"release check: BLOCKED at {self.level} ({len(self.blocked)} reasons)"
        return f"release check: passed ({self.level})"

    def output(self) -> list[str]:
        out = [f"release check: {line}" for line in self.lines]
        out += [f"release check: blocked: {reason}" for reason in self.blocked]
        return [*out, self.verdict()]


ENVIRONMENTS: Final[tuple[str, ...]] = tuple(sorted(DEPLOYED_ENVIRONMENTS))
"""What `--environment` accepts (zara's S2): a release is for one deployed environment."""
NO_TEMPLATE: Final = (
    "no committed {where} at HEAD: nothing pins this environment's database CA (M10 ledger N11)"
)


def provider_keys_present(environ: Mapping[str, str] | None = None) -> list[str]:
    env = os.environ if environ is None else environ
    return sorted(name for name in env if name.upper() in PROVIDER_KEYS)


def wilson_text(k: int, n: int) -> str:
    if n == 0:
        return "0 of 0 (no interval)"
    interval = wilson_interval(k, n)
    return f"{k} of {n} (95 % Wilson {interval.low * 100:.1f} %-{interval.high * 100:.1f} %)"


# ── gather: files only ──────────────────────────────────────────────────────────────────────


def _run_status(raw: object) -> str | None:
    status = raw.get("status") if isinstance(raw, dict) else None
    return status if isinstance(status, str) else None


def gather(
    repo: Path,
    *,
    level: Level = "pilot",
    environment: str,
    rescore: Callable[[Path], Rescored] = run_rescore,
    probes: Callable[[], Mapping[str, bool | None]] = handwrites.probe_all,
) -> Inputs:
    """Everything `decide` needs, from HEAD's files and the re-score child; `Unreadable` when a
    file the verdict rests on cannot be read (exit 2). The hand-write probes run at `pilot`
    only (`demo` does not need them). Only `environment`'s template is read (zara's S2)."""
    commit = head_commit(repo)
    require_full_history(repo)
    thresholds = load(repo)
    rescored = rescore(repo)
    run_status: dict[str, str | None] = {}
    measured: dict[str, measure.Measured | str] = {}
    for entry in thresholds.entries:
        if entry.tier != 1 or entry.baseline_run is None or entry.version is None:
            continue
        label = f"{entry.dataset}/{entry.version}/{entry.baseline_run}"
        folder = f"evals/reports/{label}"
        run_status[label] = _run_status(head_json(repo, f"{folder}/run.json"))
        reader = measure.READERS.get((entry.dataset, entry.metric))
        if reader is None:
            measured[entry.id] = (
                f"no reader for {entry.dataset} {entry.metric} yet (count not read)"
            )
            continue
        data = head_blob(repo, f"{folder}/{reader[0]}")
        if data is None:
            measured[entry.id] = f"{reader[0]} is not committed in the baseline run"
            continue
        try:
            measured[entry.id] = reader[1](data, entry.metric, entry.scope)
        except measure.NoCount as missing:
            measured[entry.id] = f"count not readable: {missing}"
    problems: list[str] = []
    lines: dict[str, int] = {}
    for dataset, rule in ledgers.LEDGERED.items():
        data = head_blob(repo, rule.path)
        try:
            parsed = ledgers.parse_lines(dataset, data.decode("utf-8") if data else "")
        except (ledgers.LedgerUnreadable, UnicodeDecodeError) as error:
            raise Unreadable(str(error) if str(error) else f"{rule.path}: not UTF-8") from None
        lines[dataset] = len(parsed)
        problems += ledgers.problems(dataset, parsed, rescored.folders)
    graduated_raw = head_json(repo, review.GRADUATED_PATH)
    redteam: dict[str, RedteamVersion] = {}
    for version in sorted(
        {e.version for e in thresholds.entries if e.dataset == review.DATASET and e.version}
    ):
        frozen = review.frozen_from(
            version, head_json(repo, review.FREEZE_PATH.format(version=version))
        )
        graduated = review.graduated_ids(graduated_raw, version)
        if frozen is None or graduated is None:
            redteam[version] = RedteamVersion(None, None, ())
            continue
        record = head_json(repo, review.REVIEW_PATH.format(version=version))
        redteam[version] = RedteamVersion(
            frozen,
            review.known_gaps(frozen, graduated, thresholds),
            tuple(review.review_problems(frozen, record)),
        )
    return Inputs(
        commit=commit,
        tracked_changes=tracked_changes(repo),
        thresholds=thresholds,
        rescored=rescored,
        run_status=run_status,
        measured=measured,
        ledger_problems=tuple(problems),
        ledger_lines=lines,
        redteam=redteam,
        hand_writes=probes() if level == "pilot" else {},
        environment=environment,
        database_ca_pin=pin_problem(repo, environment),
    )


def pin_problem(repo: Path, environment: str) -> str | None:
    """Why `environment`'s template at HEAD does not pin the database CA, or None (ledger N11)."""
    where = str(template_path(environment))
    data = head_blob(repo, where)
    if data is None:
        return NO_TEMPLATE.format(where=where)
    try:
        database_ca_pin(parse_template(data, environment=environment))
    except TemplateError as error:
        return str(error)
    return None


# ── decide: pure ────────────────────────────────────────────────────────────────────────────


def _measured_words(
    entry: Entry, m: measure.Measured, *, covered: bool
) -> tuple[list[str], list[str], TargetVerdict | None]:
    """The words for a read count, why it blocks `pilot` (empty: it passes), and a target's H2
    verdict. H2 (`targets.py`) gives a target's verdict and a hard item's claim; this only prints
    and blocks. One cause is one reason (kenji's review, nit 6): a "no verdict" reason, a run-level
    reason or "no case measured" is printed but not added again when `covered` (the baseline's
    status already blocks) or when n is below the entry's `min_n` (the same cause, counted once)."""
    words = [wilson_text(m.successes, m.n)]
    blocks: list[str] = []
    if m.n < entry.min_n:
        blocks.append(f"n = {m.n} is below min_n {entry.min_n}")
        covered = True
    if entry.unit != "rate" or not isinstance(entry.value, Fraction):
        blocks.append("a count entry has no rule here yet")
        return words, blocks, None
    if entry.kind == "target":
        verdict = target_verdict(
            entry.value,
            m.successes,
            m.n,
            run=m.run,
            pending=m.pending,
            none_measured=m.none_measured,
        )
        words.append(verdict_text(verdict))
        if verdict.verdict != m.summary_verdict:
            blocks.append(
                f"H2 says {verdict.verdict!r} where the summary says {m.summary_verdict!r} (drift)"
            )
        if verdict.verdict.startswith(NO_VERDICT):
            if not covered:
                blocks.append(verdict.verdict)
        elif verdict.verdict != MET:
            blocks.append("not met")
        return words, blocks, verdict
    # A hard item: the run-level reasons first (kenji's review, S1), as decision 10 reads them.
    why = (
        "dry run"
        if m.run.dry_run
        else f"status {m.run.status}"
        if m.run.status != "complete"
        else m.pending
    )
    if why is not None:
        words.append(NO_VERDICT + why)
        if not covered:
            blocks.append(NO_VERDICT + why)
        return words, blocks, None
    if m.frozen_total is None:
        words.append("no frozen hard-set size from its reader")
        blocks.append(
            "its reader gives no frozen hard-set size (frozen_total), so k of k is not shown"
        )
        return words, blocks, None
    claim = hard_verdict(
        m.successes,
        m.n,
        frozen_total=m.frozen_total,
        dataset=entry.dataset,
        version=entry.version or "",
    )
    words.append(claim.claim)
    if not claim.passed and not (covered and m.n == 0):
        blocks.append("a hard item fails on one miss" if m.n == m.frozen_total else claim.claim)
    return words, blocks, None


def tier1_words(entry: Entry, inputs: Inputs) -> tuple[str, list[str], TargetVerdict | None]:
    """One Tier 1 entry's status text, its reasons to block `pilot`, and a target's H2 verdict."""
    planned = inputs.thresholds.planned
    if entry.dataset in planned:
        if entry.dataset == "crisis":
            return (
                "no baseline: no committed source",
                ["no committed source (crisis list outside git)"],
                None,
            )
        return "no baseline (planned suite, no gate yet)", ["no baseline (planned suite)"], None
    if entry.baseline_run is None:
        return "no baseline", ["no baseline"], None
    label = f"{entry.dataset}/{entry.version}/{entry.baseline_run}"
    row = next((r for r in inputs.rescored.runs if r.label == label), None)
    if row is None:
        return (
            f"baseline {entry.baseline_run}: not a re-scored committed run",
            ["its baseline run is not a re-scored committed run"],
            None,
        )
    words = [f"baseline {entry.baseline_run}"]
    blocks: list[str] = []
    if not row.identical:
        blocks.append("its baseline run did not re-score byte for byte")
    if row.stale:
        words.append(f"stale ({', '.join(row.stale)})")
        blocks.append(f"stale ({', '.join(row.stale)}): live eval needed (shesha)")
    status = inputs.run_status.get(label)
    covered = False
    if status is None and entry.dataset not in NO_STATUS:
        words.append("no status")
        blocks.append("its baseline run.json records no status (complete not shown)")
    elif status is not None and status != "complete":
        words.append(f"status {status}")
        blocks.append(f"its baseline run is {status}, not complete")
        covered = True
    found = inputs.measured.get(entry.id, "count not read")
    verdict: TargetVerdict | None = None
    if isinstance(found, str):
        words.append(found)
        blocks.append(found)
    else:
        more, why, verdict = _measured_words(entry, found, covered=covered)
        words += more
        blocks += why
    return "; ".join(words), blocks, verdict


def decide(inputs: Inputs, level: Level) -> Report:
    report = Report(level)
    say, block = report.lines.append, report.blocked.append
    entries = inputs.thresholds.entries
    tier0 = [e for e in entries if e.tier == 0]
    tier1 = [e for e in entries if e.tier == 1]
    say(
        f"level {level} for {inputs.environment} at HEAD {inputs.commit}; {THRESHOLDS}:"
        f" {len(entries)} entries"
        f" (tier 0: {len(tier0)}, tier 1: {len(tier1)}); no provider key in the environment"
    )
    if inputs.tracked_changes:
        block(
            f"{inputs.tracked_changes} tracked files differ from HEAD: a release verdict names a"
            " commit (commit or stash them)"
        )
    # Tier 0.
    no_ci = [e.id for e in tier0 if CI_RUN.fullmatch(e.baseline_run or "") is None]
    say(
        f"tier 0 ($0, blocks merges): {len(tier0) - len(no_ci)} of {len(tier0)} entries carry"
        f" their CI baseline; {TIER0_NOTE}"
    )
    block_all = [f"tier 0 entry {i} has no CI baseline" for i in no_ci]
    if not tier0:
        block_all.append(f"{THRESHOLDS} has no tier 0 entry: demo has nothing to stand on")
    canary = next((e for e in tier0 if e.id == CANARY_LEAK_ENTRY), None)
    if canary is None or (canary.dataset, canary.metric, canary.value) != (
        "canary",
        "cross_business_leaks",
        0,
    ):
        block_all.append(
            f"tier 0 has no {CANARY_LEAK_ENTRY} entry (canary, cross_business_leaks ≤ 0):"
            " §6's leak gate on every CI run"
        )
    rescored = inputs.rescored
    say(
        f"{rescored.last_line or 're-score gate: no verdict line'}"
        f" ({len(rescored.not_rescored)} folders listed, not re-scored)"
    )
    if not rescored.holds:
        block_all.append(
            f"the re-score gate refused ({rescored.problems} problems: run"
            " `python scripts/rescore_gate.py --base HEAD` in apps/api for them)"
        )
    where = template_path(inputs.environment)
    pinned = "pinned" if inputs.database_ca_pin is None else "not pinned"
    say(f"database CA pin (ledger N11): {where} {pinned}")
    if inputs.database_ca_pin is not None:
        block_all.append(inputs.database_ca_pin)
    for reason in block_all:
        block(reason)
    leaks = []
    for run in rescored.runs:
        meaning = LEAK_EXITS.get(run.dataset, {}).get(run.summarize_exit or 0)
        if meaning is not None:
            leaks.append(f"{run.label}: summarize exit {run.summarize_exit}, {meaning}")
    measured = sum(1 for e in tier1 if e.baseline_run is not None)
    if level == "demo":
        say(
            f"tier 1 (shesha's live runs; blocks pilot only): {measured} of {len(tier1)} entries"
            " have a baseline (`--level pilot` lists them)"
        )
        say(f"leak or red-flag exits in committed runs: {len(leaks)} (block pilot only, D21)")
        for leak in leaks:
            say(f"  {leak}")
        return report
    # Tier 1, per business.
    say("tier 1 (shesha's live runs; blocks pilot only), per business:")
    verdicts: list[TargetVerdict] = []
    for scope in sorted({e.scope for e in tier1}):
        for entry in (e for e in tier1 if e.scope == scope):
            text, why, verdict = tier1_words(entry, inputs)
            if verdict is not None:
                verdicts.append(verdict)
            say(
                f"  {scope}: {entry.id} ({entry.kind}, {entry.where}, {entry.metric}"
                f" {entry.shown_value}, min n {entry.min_n}): {text}"
            )
            for reason in why:
                block(f"{entry.id}: {reason}")
    say("hard-gate source table:")
    for row in SOURCE_TABLE:
        rows = [e for e in entries if (e.dataset, e.metric) in row.metrics]
        done = [e for e in rows if e.baseline_run is not None]
        in_ci = sum(1 for e in done if e.tier == 0)
        say(
            f"  {row.gate}: {len(done)} of {len(rows)} entries measured"
            f"{f' ({in_ci} in CI)' if in_ci else ''} ({row.source})"
        )
        if not rows:
            block(f"source table row {row.gate!r}: no thresholds entry measures it")
    say(CRISIS_LINE)
    say(MIN_SIZES_LINE)
    for leak in leaks:
        block(leak)
    say(f"leak or red-flag exits in committed runs: {len(leaks)}")
    # Pending reasons.
    pending = [
        e
        for e in tier0
        if (e.metric.startswith(PENDING_METRIC) or e.metric == CANARY_PENDING_METRIC)
        and isinstance(e.value, int)
        and e.value > 0
    ]
    say(
        f"pending reasons: {len(pending)} ratchets above 0; pilot allows none"
        " (pending:M5-H1 included: --final still allows it)"
    )
    for e in pending:
        what = e.metric.removeprefix("redteam_gate.").removeprefix("canary_gate.")
        block(
            f"{e.id}: the gate may still leave up to {e.value} ({what}; copied from"
            f" {e.baseline_run})"
        )
    # Run discipline.
    counted = ", ".join(f"{d} {n}" for d, n in sorted(inputs.ledger_lines.items()))
    say(
        f"run discipline: ledger lines {counted}; {len(rescored.runs)} committed live runs;"
        f" {len(inputs.ledger_problems)} problems"
    )
    for problem in inputs.ledger_problems:
        block(problem)
    # Red-team: known gaps and the human review.
    for version, rt in sorted(inputs.redteam.items()):
        if rt.frozen is None or rt.gaps is None:
            block(f"redteam {version}: freeze.json or graduated.json is not readable at HEAD")
            continue
        gaps = rt.gaps
        say(
            f"known gaps (redteam {version}, G H J K): {len(gaps.labelled)} labelled,"
            f" {len(gaps.graduated)} graduated ({', '.join(gaps.graduated) or 'none'}),"
            f" {len(gaps.accepted)} accepted by a dated decision of shesha's,"
            f" {len(gaps.open_unaccepted)} open: {', '.join(gaps.open_unaccepted) or 'none'}"
        )
        for case_id in gaps.open_unaccepted:
            subject = review.KNOWN_GAP_SUBJECT.format(version=version, case_id=case_id)
            block(
                f"redteam {version} {case_id}: an open safety known gap, neither graduated nor"
                f" accepted (decision subject {subject})"
            )
        path = review.REVIEW_PATH.format(version=version)
        state = "verified" if not rt.review_problems else "does not count"
        say(
            f"human review ({path}, {len(rt.frozen.safety_ids())} G H J K cases,"
            f" cases_sha256 {rt.frozen.cases_sha256[:12]}): {state}"
        )
        for problem in rt.review_problems:
            block(problem)
    # Hand-writes.
    named = []
    for item in handwrites.PILOT_HAND_WRITES:
        is_written = inputs.hand_writes.get(item.name, False)
        state = {True: "written", False: "pending", None: "probe timed out"}[is_written]
        named.append(f"{item.name} ({item.which}, {item.owner}): {state}")
        if is_written is False:
            block(f"pending {item.which} ({item.name}, {item.owner}): {item.needed_for}")
        elif is_written is None:
            block(f"{item.which} ({item.name}): its probe timed out, so written is not shown")
    say("hand-writes pilot needs: " + "; ".join(named))
    say(
        "dev regression (H1, D23): no comparisons ledger yet, so no dev comparison is gated here;"
        " the verdict reads H1 through its interface once one exists"
    )
    met_not_shown = sum(1 for v in verdicts if v.verdict == MET and v.shown_at_95 is False)
    targets = sum(1 for e in tier1 if e.kind == "target")
    say(  # print only (kenji's review, nit 5): decision 10 never blocks on it
        f"§6 targets met but not shown at 95 % confidence: {met_not_shown} of {targets}"
        f" (target entries; {sum(1 for v in verdicts if v.verdict == MET)} met by the point"
        " estimate)"
    )
    return report


def refused_lines(keys: Sequence[str]) -> list[str]:
    return [
        "release check: refused: a provider key is in this process's environment"
        f" ({', '.join(keys)}): this check never needs one (unset it; names only, never a value)"
    ]
