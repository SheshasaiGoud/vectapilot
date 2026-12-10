"""CI check of the shards' coverage data before `coverage combine`: all N files, each usable.

    uv run python scripts/coverage_inputs.py --shards 4 coverage-shard-*.data   # 1. this
    uv run coverage combine coverage-shard-*.data                              # 2. combine
    uv run python scripts/coverage_gate.py                                     # 3. the gate

`coverage combine` only warns, and exits 0, when an input is broken: a corrupt file is skipped
("1 file errored") and an empty one adds nothing. The gate would then judge the packages on less
data than the suite measured, and could pass. So this fails closed first, on any of:
- a number of files other than `--shards`;
- a file not named `coverage-shard-<k>.data` with 1 <= k <= N, or two files of one shard, or a
  shard with no file;
- a file that is missing, not coverage data (coverage.py cannot read it), has no measured file,
  or has no branch data (the suite runs with `branch = true`, pyproject.toml).

Output: file names and counts only. Standalone like the other gates (run by path): it imports
coverage.py, a dev dependency of this project, and nothing from the project itself.

Exit code: 0 if every file is usable, 1 otherwise.
"""

import argparse
import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from coverage import CoverageData
from coverage.exceptions import CoverageException

NAME: Final = re.compile(r"coverage-shard-(?P<index>[1-9][0-9]*)\.data", re.ASCII)
"""The data file of shard k, as CI's `api-tests` job names it (`COVERAGE_FILE`)."""


def file_problems(path: Path) -> list[str]:
    """What makes one data file unusable (empty when it is usable)."""
    name = path.name
    if not path.is_file():
        return [f"{name}: no such file"]
    data = CoverageData(basename=str(path))
    try:
        data.read()
        measured = len(data.measured_files())
        arcs = data.has_arcs()
    except (CoverageException, sqlite3.Error) as error:
        # The type only: coverage.py's message repeats the absolute path and SQLite's text.
        return [f"{name}: not readable coverage data ({type(error).__name__})"]
    problems: list[str] = []
    if measured == 0:
        problems.append(f"{name}: no measured file (an empty or unfinished run?)")
    if not arcs:
        problems.append(f"{name}: no branch data (was `branch = true` in effect?)")
    return problems


def input_problems(paths: Sequence[Path], shards: int) -> list[str]:
    """The files against `--shards`: count, names, and each file's content."""
    problems: list[str] = []
    if len(paths) != shards:
        problems.append(f"{len(paths)} coverage data files for --shards {shards}")
    seen: Counter[int] = Counter()
    for path in paths:
        match = NAME.fullmatch(path.name)
        if match is None or int(match["index"]) > shards:
            problems.append(f"{path.name}: not named coverage-shard-<k>.data with k <= {shards}")
        else:
            seen[int(match["index"])] += 1
        problems.extend(file_problems(path))
    problems.extend(
        f"shard {index}/{shards} has {count} coverage data files"
        for index, count in sorted(seen.items())
        if count > 1
    )
    problems.extend(
        f"no coverage data file of shard {index}/{shards}"
        for index in range(1, shards + 1)
        if index not in seen
    )
    return problems


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="coverage_inputs.py", description="every shard's coverage data is there and usable"
    )
    parser.add_argument("--shards", type=int, required=True, help="the shard count N")
    parser.add_argument("files", type=Path, nargs="*", help="one coverage data file per shard")
    args = parser.parse_args(argv)
    if args.shards < 1:
        print("coverage inputs: --shards is at least 1", file=sys.stderr)
        return 1
    problems = input_problems(args.files, args.shards)
    for problem in problems:
        print(f"coverage inputs: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"coverage inputs: {len(args.files)} shard data files, each with measured branch data")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
