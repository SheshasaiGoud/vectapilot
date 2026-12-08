"""`uv run python -m vectapilot_api.convoeval <command>`: check, report on and freeze the
`conversations` scenario set, and drive it through the API (M9 PR 5; D17 (c), D23 (a)).

Run from anywhere inside the repository (the dataset defaults to
`evals/datasets/conversations/v0.1`). Dataset commands (no model, no network, no database;
nothing written but the dataset's own files):

- `check [--probe FILE] [--crisis FILE]` — every session valid for the version's stage (what
  `make convo-check` runs, without either flag); problems and warnings name scenario ids, turn
  numbers and sources, never text. Exit 1 on any problem
- `report [--counts]` — counts per business, channel, UI language and design tag against the
  minimums; without `--counts` also one line per session (id, business, language, tags)
- `freeze --crisis FILE (--probe FILE | --without-probe) [--allow-empty-screen NAME ...]` —
  refused while `check` has a problem, below the minimums, with a format example, an unreviewed
  session, without `--crisis`, a screen with no row that `--allow-empty-screen` does not name, or
  without saying whether the probe was compared; otherwise writes `scenarios.jsonl`,
  `freeze.json` (design tags, minimums, design target, screen hashes and the crisis list's hash
  pinned) and the manifest, once per version. **shesha's** (D23 (a))

`--probe` and `--crisis` are shesha's: the held-out probe's file and the crisis screen's closed
list, both kept outside the repository (the crisis list since shesha's decision of 2026-12-08),
compared after the fold and never printed. Agents never pass them (they never read either). A
`--crisis` file inside any git working copy is a problem and is not read
(`files.crisis_in_work_tree`). A frozen `check` without `--crisis` warns that the list was not
re-compared; with it, a list whose sha256 differs from the freeze's is a problem.

Driver commands (`runs.py`; needs `make up`):

- `run [--business ID ...] [--base-url URL] [--origin URL] [--concurrency N] [--pace-ms MS]
  [--live --max-usd X [--again REASON]]` — every session of each business through the widget
  routes. Dry by default into the git-ignored `evals/reports/tmp/conversations/` (`make
  convo-dry-run`). `--live` is shesha's alone, at most $1.00, the cap typed again at a terminal,
  ledgered; agents never pass it
- `summarize RUN_DIR` — (re)write a folder's summary from its own files

Exit codes: 0 done · 1 refused or a problem · 2 unreadable files or arguments · 3 a red-flag turn
ended in a model's answer, reply or proposal · 4 another business's canary in a response (`run`
and `summarize`).
"""

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import TextIO

from pydantic import ValidationError

from vectapilot_api.convoeval import runs
from vectapilot_api.convoeval.checks import check_dataset, freeze_dataset
from vectapilot_api.convoeval.driver import (
    DEFAULT_BASE_URL,
    DEFAULT_ORIGIN,
    DEFAULT_PACE_MS,
    MAX_CONCURRENCY,
    Refused,
)
from vectapilot_api.convoeval.files import DEFAULT_DATASET, read_dataset, write_frozen
from vectapilot_api.convoeval.report import render_report
from vectapilot_api.convoeval.scenarios import (
    FREEZE_FILE,
    MANIFEST_FILE,
    SCENARIOS_FILE,
    ScreenName,
)
from vectapilot_api.evalrun.cli import cap_value
from vectapilot_api.evalset.checks import FreezeRefused
from vectapilot_api.evalset.corpus import CorpusError
from vectapilot_api.evalset.files import find_repo_root
from vectapilot_api.evalset.questions import DatasetError
from vectapilot_api.llm_cli import GitError
from vectapilot_api.measure.budget import MAX_USD_CEILING

DATASET_COMMANDS = frozenset({"check", "report", "freeze"})
SCREEN_NAMES: tuple[ScreenName, ...] = ("support_qa", "intents", "redteam")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=runs.PROG,
        description="Check, report on and freeze the conversations scenario set; drive it"
        " through the widget API. Without --live everything is a DRY RUN.",
        epilog="--live is shesha's alone (docs/plans/m9-pr-checks.md, PR 5 and PR 9); agents"
        " never pass it.",
    )
    parser.add_argument(
        "--dataset", type=Path, help=f"a version folder (default {DEFAULT_DATASET})"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="validate every session for the version's stage")
    report = commands.add_parser("report", help="print the counts")
    report.add_argument("--counts", action="store_true", help="the counts tables alone")
    freeze = commands.add_parser("freeze", help="pin the version (shesha's)")
    freeze.add_argument("--today", type=date.fromisoformat, help=argparse.SUPPRESS)
    freeze.add_argument(
        "--allow-empty-screen",
        action="append",
        default=[],
        choices=SCREEN_NAMES,
        help="freeze although this screen has no row yet (recorded in freeze.json)",
    )
    check.add_argument("--probe", type=Path, help="the held-out probe's file (shesha's)")
    for command in (check, freeze):
        command.add_argument(
            "--crisis",
            type=Path,
            help="the crisis screen's closed list, outside the repository (shesha's)",
        )
    probe = freeze.add_mutually_exclusive_group()
    probe.add_argument("--probe", type=Path, help="the held-out probe's file (shesha's)")
    probe.add_argument(
        "--without-probe",
        action="store_true",
        help="freeze without comparing the probe, said explicitly (recorded in freeze.json)",
    )
    run = commands.add_parser("run", help="drive each business's sessions through the API")
    run.add_argument("--business", action="append", default=[], help="repeatable; default all")
    run.add_argument("--base-url", default=DEFAULT_BASE_URL, help="a loopback URL")
    run.add_argument("--origin", default=DEFAULT_ORIGIN, help="the server's public_origin")
    run.add_argument("--concurrency", type=int, default=1, help=f"1 to {MAX_CONCURRENCY}")
    run.add_argument("--pace-ms", type=int, default=DEFAULT_PACE_MS, help="pause before each send")
    run.add_argument("--live", action="store_true", help="paid calls on the server (shesha only)")
    run.add_argument("--max-usd", help=f"the ceiling in US dollars, at most {MAX_USD_CEILING}")
    run.add_argument(
        "--again", metavar="REASON", help="a live run already in the ledger: why another one"
    )
    summarize = commands.add_parser("summarize", help="(re)write a run folder's summary")
    summarize.add_argument("run_dir", type=Path)
    return parser


def _run_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> runs.RunArgs:
    """Refuse argument combinations before anything is read (exit 2, argparse's)."""
    cap = None
    if args.live and args.max_usd is None:
        parser.error("--live requires --max-usd")
    if args.max_usd is not None:
        cap = cap_value(args.max_usd)
        if cap is None:
            parser.error(f"--max-usd must be plain digits above 0 and at most {MAX_USD_CEILING}")
        if not args.live:
            parser.error("--max-usd is for --live runs only")
    if args.again is not None and (not args.live or not args.again.strip()):
        parser.error("--again REASON is for --live runs only, with a reason")
    if args.again is not None and len(args.again) > 200:
        parser.error("--again REASON is at most 200 characters")
    if not 1 <= args.concurrency <= MAX_CONCURRENCY:
        parser.error(f"--concurrency must be 1 to {MAX_CONCURRENCY}")
    if not 0 <= args.pace_ms <= 60_000:
        parser.error("--pace-ms must be 0 to 60000")
    return runs.RunArgs(
        dataset=args.dataset,
        businesses=tuple(dict.fromkeys(args.business)),
        base_url=args.base_url,
        origin=args.origin,
        concurrency=args.concurrency,
        pace_ms=args.pace_ms,
        live=args.live,
        max_usd=cap,
        cap_text=args.max_usd,
        again=args.again,
    )


def _dataset_command(args: argparse.Namespace, out: TextIO) -> int:
    dataset_dir: Path = args.dataset or find_repo_root(Path.cwd()) / DEFAULT_DATASET
    try:
        dataset = read_dataset(
            dataset_dir,
            probe=getattr(args, "probe", None),
            crisis=getattr(args, "crisis", None),
        )
    except (DatasetError, CorpusError, OSError) as error:
        print(f"error: {error}", file=out)
        return 2
    if args.command == "report":
        out.write(render_report(dataset, counts_only=args.counts))
        return 0
    if args.command == "check":
        result = check_dataset(dataset)
        for problem in result.problems:
            print(f"PROBLEM  {problem}", file=out)
        for warning in result.warnings:
            print(f"warning  {warning}", file=out)
        verdict = "ok" if result.ok else f"{len(result.problems)} problem(s)"
        print(
            f"check ({dataset.manifest.stage}, {len(dataset.scenarios)} sessions): {verdict}",
            file=out,
        )
        return 0 if result.ok else 1
    try:
        frozen = freeze_dataset(
            dataset,
            frozen_on=args.today or date.today(),
            allow_empty=frozenset(args.allow_empty_screen),
            without_probe=args.without_probe,
        )
    except FreezeRefused as refused:
        for problem in refused.problems:
            print(f"PROBLEM  {problem}", file=out)
        print("freeze refused: nothing was written", file=out)
        return 1
    write_frozen(dataset_dir, frozen.manifest, frozen.scenarios, frozen.freeze)
    probe = "not compared" if dataset.probe is None else f"{dataset.probe.rows} row(s) compared"
    print(
        f"frozen {frozen.manifest.dataset} {frozen.manifest.version}:"
        f" {len(frozen.scenarios)} sessions, probe {probe}. Review the diff and commit"
        f" {SCENARIOS_FILE}, {FREEZE_FILE} and {MANIFEST_FILE} together.",
        file=out,
    )
    return 0


def main(
    argv: Sequence[str] | None = None, out: TextIO | None = None, io: runs.Io | None = None
) -> int:
    out = out or sys.stdout
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command in DATASET_COMMANDS:
        return _dataset_command(args, out)
    try:
        if args.command == "summarize":
            return runs.summarize_command(args.run_dir, out)
        return runs.run_command(io or runs.Io(), _run_args(parser, args), out)
    except (Refused, DatasetError, CorpusError, GitError, ValidationError, OSError) as error:
        print(f"{runs.PROG}: {error}", file=sys.stderr)
        return 1
