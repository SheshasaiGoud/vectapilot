"""CI gate for the sharded test run: every collected test ran in exactly one shard.

    uv run pytest --collect-only -q -p no:cacheprovider > collected.txt     # 1. the full list
    uv run python scripts/shard_gate.py --shards 4 --collected collected.txt \\
        pytest-shard-1.xml pytest-shard-2.xml pytest-shard-3.xml pytest-shard-4.xml  # 2. this

CI runs the API tests as N parallel jobs (`VECTAPILOT_TEST_SHARD=k/N`, tests/sharding.py), each
writing its own JUnit report. A shard that ran the wrong files, a test lost between shards, or a
job that never reported would all leave the other reports green, so this compares the reports
with a full `pytest --collect-only -q` (same environment, `VECTAPILOT_TEST_SHARD` unset) and fails
closed on any of:
- a number of reports other than `--shards`;
- a report that is not readable XML, or has no `<testsuite>`;
- a report without exactly one `vectapilot_test_shard` suite property, one whose value is not
  `k/N` with N = `--shards`, or two reports of the same shard;
- a report with no test (an empty shard);
- a report with a failed or errored test (`<failure>` or `<error>`, a strict XPASS included):
  CI uploads a report only after its shard's tests passed, so this is a second, independent
  barrier behind the `api` job's check that every shard job succeeded;
- a collection listing without its "<n> tests collected in ..." line (a collection error, or a
  sharded or filtered collection), with a count that is not its number of tests, or with a
  test listed twice;
- a collected test that no report lists (missing), one that two reports or one report twice
  list (duplicated), or a reported test that the collection does not list (unexpected).

The reports name tests as pytest's JUnit writer does (`classname`, `name`, from the node id:
`junit_name` below). Output: counts and test ids only, never a test's output or message.

Standalone on purpose, like `canary_gate.py`: run by path, Python does not put apps/api on the
import path, so this file imports nothing from the project (tests import it instead).

Exit code: 0 if the gate holds, 1 otherwise.
"""

import argparse
import re
import sys
import xml.etree.ElementTree as ElementTree
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

SHARD_PROPERTY: Final = "vectapilot_test_shard"
"""The suite property tests/conftest.py writes ("k/N"); tests pin it to tests/sharding.py's."""
SHARD_VALUE: Final = re.compile(r"(?P<index>[1-9][0-9]*)/(?P<total>[1-9][0-9]*)", re.ASCII)
SUMMARY: Final = re.compile(r"(?P<count>[0-9]+) tests? collected in .+", re.ASCII)
"""`pytest --collect-only -q`'s last line. A filtered or sharded collection says
"<k>/<n> tests collected (<m> deselected) in ..." and does not match."""
SHOWN: Final = 20
"""Ids listed per problem; the rest are counted."""


class GateError(Exception):
    """An input the gate cannot read."""


def junit_name(nodeid: str) -> tuple[str, str]:
    """A node id's JUnit `classname` and `name`, as pytest writes them.

    pytest's own rule (`_pytest.junitxml.mangle_test_address`): split on `::` up to the first
    `[`, the file path becomes a dotted module path without `.py`, the last part is the name with
    its parameters put back. tests/test_shard_gate.py checks it against a real pytest run.
    """
    path, bracket, params = nodeid.partition("[")
    names = path.split("::")
    names[0] = re.sub(r"\.py$", "", names[0].replace("/", "."))
    names[-1] += bracket + params
    return ".".join(names[:-1]), names[-1]


def read_collection(text: str) -> list[str]:
    """The node ids of a `pytest --collect-only -q` listing, checked against its count line."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise GateError("the collection listing is empty")
    summary = SUMMARY.fullmatch(lines[-1])
    if summary is None:
        raise GateError(
            "the collection listing does not end with '<n> tests collected in ...' (a collection"
            " error, or a collection run with a shard, -k, -m or --deselect)"
        )
    nodeids = lines[:-1]
    for number, line in enumerate(nodeids, start=1):
        if "::" not in line or line != line.strip():
            raise GateError(f"line {number} of the collection listing is not a test id")
    if len(nodeids) != int(summary["count"]):
        raise GateError(
            f"the collection listing names {len(nodeids)} tests but says {summary['count']}"
        )
    twice = sorted(nodeid for nodeid, count in Counter(nodeids).items() if count > 1)
    if twice:
        raise GateError(f"the collection lists {len(twice)} test ids twice: {shown(twice)}")
    return nodeids


@dataclass(frozen=True)
class ShardReport:
    path: Path
    shard: str | None
    """The single `vectapilot_test_shard` value, or None when there is none or several."""
    shard_values: int
    tests: list[tuple[str, str]]
    failed: list[tuple[str, str]]
    """Tests with a `<failure>` or `<error>` element (only their names are kept)."""


def read_report(path: Path) -> ShardReport:
    """One shard's JUnit report: its shard property and its tests (`classname`, `name`)."""
    try:
        # S314: the reports come from this workflow's own shard jobs, not from outside.
        root = ElementTree.fromstring(path.read_bytes())  # noqa: S314
    except OSError as error:
        raise GateError(f"{path.name}: cannot read the report ({error.strerror})") from error
    except ElementTree.ParseError as error:
        raise GateError(f"{path.name}: not a readable JUnit report ({error})") from error
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if root.tag not in ("testsuite", "testsuites") or not suites:
        raise GateError(f"{path.name}: not a JUnit report (no <testsuite>)")
    values = [
        prop.get("value")
        for suite in suites
        for properties in suite.findall("properties")
        for prop in properties.findall("property")
        if prop.get("name") == SHARD_PROPERTY
    ]
    cases = [case for suite in suites for case in suite.iter("testcase")]
    tests = [(case.get("classname", ""), case.get("name", "")) for case in cases]
    failed = [
        (case.get("classname", ""), case.get("name", ""))
        for case in cases
        if case.find("failure") is not None or case.find("error") is not None
    ]
    shard = values[0] if len(values) == 1 else None
    return ShardReport(path=path, shard=shard, shard_values=len(values), tests=tests, failed=failed)


def shown(ids: Sequence[str]) -> str:
    listed = ", ".join(ids[:SHOWN])
    return listed if len(ids) <= SHOWN else f"{listed}, … and {len(ids) - SHOWN} more"


def _ids(names: Iterable[tuple[str, str]]) -> list[str]:
    return sorted(f"{classname}::{name}" for classname, name in names)


def shard_problems(reports: Sequence[ShardReport], shards: int) -> list[str]:
    """The reports against `--shards`: count, shard properties and empty shards."""
    problems: list[str] = []
    if len(reports) != shards:
        problems.append(f"{len(reports)} shard reports for --shards {shards}")
    seen: Counter[int] = Counter()
    for report in reports:
        name = report.path.name
        if report.shard is None:
            problems.append(
                f"{name}: {report.shard_values} '{SHARD_PROPERTY}' properties (exactly one is"
                " needed: was VECTAPILOT_TEST_SHARD set?)"
            )
        else:
            value = SHARD_VALUE.fullmatch(report.shard)
            if value is None or int(value["total"]) != shards:
                problems.append(f"{name}: shard {report.shard!r} is not k/{shards}")
            elif int(value["index"]) > shards:
                problems.append(f"{name}: shard {report.shard!r} is above {shards}")
            else:
                seen[int(value["index"])] += 1
        if not report.tests:
            problems.append(f"{name}: no test in this shard's report (an empty shard)")
        if report.failed:
            failed = _ids(report.failed)
            problems.append(
                f"{name}: {len(failed)} failed or errored tests (a shard reported green with"
                f" failures?): {shown(failed)}"
            )
    problems.extend(
        f"shard {index}/{shards} has {count} reports"
        for index, count in sorted(seen.items())
        if count > 1
    )
    if len(reports) == shards:
        absent = [index for index in range(1, shards + 1) if index not in seen]
        problems.extend(f"no report of shard {index}/{shards}" for index in absent)
    return problems


def placement_problems(collected: Sequence[str], reports: Sequence[ShardReport]) -> list[str]:
    """Every collected test in exactly one report, and nothing else."""
    expected = Counter(junit_name(nodeid) for nodeid in collected)
    clashes = _ids(name for name, count in expected.items() if count > 1)
    reported: Counter[tuple[str, str]] = Counter(
        test for report in reports for test in report.tests
    )
    missing = _ids(name for name in expected if name not in reported)
    duplicated = _ids(name for name, count in reported.items() if count > 1)
    unexpected = _ids(name for name in reported if name not in expected)
    problems: list[str] = []
    if clashes:
        problems.append(
            f"{len(clashes)} JUnit names stand for two collected tests: {shown(clashes)}"
        )
    if missing:
        problems.append(f"{len(missing)} collected tests are in no shard: {shown(missing)}")
    if duplicated:
        problems.append(f"{len(duplicated)} tests are reported more than once: {shown(duplicated)}")
    if unexpected:
        problems.append(f"{len(unexpected)} reported tests were not collected: {shown(unexpected)}")
    if missing and unexpected:
        problems.append(
            "tests both missing and unexpected: a test id that changes between runs (an object's"
            " repr with its address as a parameter id?) looks like this"
        )
    return problems


def shard_index(value: str | None) -> int:
    match = SHARD_VALUE.fullmatch(value or "")
    return 0 if match is None else int(match["index"])


def summary(collected: Sequence[str], reports: Sequence[ShardReport], shards: int) -> str:
    sizes = ", ".join(
        f"{report.shard}: {len(report.tests)}"
        for report in sorted(reports, key=lambda report: shard_index(report.shard))
    )
    return (
        f"shard gate: {len(collected)} collected tests, each in exactly one of {shards} shards"
        f" ({sizes})"
    )


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="shard_gate.py", description="every collected test ran in exactly one shard"
    )
    parser.add_argument("--shards", type=int, required=True, help="the shard count N")
    parser.add_argument(
        "--collected", type=Path, required=True, help="`pytest --collect-only -q` output"
    )
    parser.add_argument("reports", type=Path, nargs="+", help="one JUnit report per shard")
    args = parser.parse_args(argv)
    if args.shards < 1:
        print("shard gate: --shards is at least 1", file=sys.stderr)
        return 1
    try:
        collected = read_collection(args.collected.read_text(encoding="utf-8"))
        reports = [read_report(path) for path in args.reports]
    except OSError as error:
        print(f"shard gate: cannot read {args.collected.name} ({error.strerror})", file=sys.stderr)
        return 1
    except GateError as error:
        print(f"shard gate: {error}", file=sys.stderr)
        return 1
    problems = shard_problems(reports, args.shards) + placement_problems(collected, reports)
    for problem in problems:
        print(f"shard gate: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(summary(collected, reports, args.shards))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
