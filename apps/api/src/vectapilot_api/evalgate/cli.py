"""`python -m vectapilot_api.evalgate release --level demo|pilot --environment staging|production
[--summary FILE]` (M10 PR 4; `--environment` since ledger N11, zara's S2).

Run inside `apps/api/` (`uv run python -m vectapilot_api.evalgate release --level pilot
--environment staging`), from a checkout with full history and no tracked change. Reads files
only: HEAD's thresholds file, ledgers, committed run folders (through PR 3's re-score gate), the
red-team version's `freeze.json`, `graduated.json` and the review record, and the target
environment's `deploy/env/<environment>.env` for its database CA pin (ledger N11); no database,
no network, no model, and never `.env`. It refuses to run with a provider key in its environment.
`--environment` is required (a release is for one deployed environment, and PR 14's deploy names
it): missing or anything but staging or production is a bad argument, exit 2.

Exit codes: 0 passed · 1 blocked (every reason printed) · 2 unreadable (a file it rests on, git,
a shallow checkout, the re-score child, bad arguments, the `--summary` file, any unexpected error:
its type name only) or refused (a provider key present). Nothing is printed before every step,
the `--summary` write included, has succeeded, so a printed verdict is a finished one. The
last line of stdout is the verdict: `release check: passed (<level>)` or `release check: BLOCKED
at <level> (<n> reasons)`; a caller (the deploy, PR 14) requires the first exactly. Output: ids,
codes, counts, run folder names and file names, never a case's, question's or answer's text.
"""

import argparse
from collections.abc import Sequence
from pathlib import Path

from vectapilot_api.evalgate.release import (
    ENVIRONMENTS,
    LEVELS,
    decide,
    gather,
    provider_keys_present,
    refused_lines,
)
from vectapilot_api.evalgate.repo import DEFAULT_REPO, Unreadable


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="python -m vectapilot_api.evalgate")
    commands = top.add_subparsers(dest="command", required=True)
    release = commands.add_parser("release", help="the release check (demo or pilot)")
    release.add_argument("--level", choices=LEVELS, required=True)
    release.add_argument(
        "--environment",
        choices=ENVIRONMENTS,
        required=True,
        help="the deployed environment the release is for (its template's database CA pin)",
    )
    release.add_argument(
        "--summary", type=Path, help="append the lines here ($GITHUB_STEP_SUMMARY)"
    )
    release.add_argument("--repo", type=Path, default=DEFAULT_REPO, help=argparse.SUPPRESS)
    return top


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = parser().parse_args(argv)
    except SystemExit as stop:  # argparse's own exit (2 for bad arguments, 0 for --help)
        return int(stop.code or 0)
    keys = provider_keys_present()
    if keys:
        for line in refused_lines(keys):
            print(line)
        return 2
    try:
        inputs = gather(args.repo, level=args.level, environment=args.environment)
        report = decide(inputs, args.level)
        lines = report.output()
        if args.summary is not None:
            with args.summary.open("a", encoding="utf-8") as out:
                out.write("\n### Release check\n\n```\n" + "\n".join(lines) + "\n```\n")
    except (Unreadable, OSError) as error:
        print(f"release check: cannot run: {error}")
        return 2
    except Exception as error:  # never exit 1 ("blocked") for a crash; type only, never text
        print(f"release check: cannot run: unexpected {type(error).__name__}")
        return 2
    for line in lines:  # only now: the verdict line follows every step that could fail
        print(line)
    return 1 if report.blocked else 0
