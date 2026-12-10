"""Merge the shards' JUnit reports into one, for the gates that read a single report.

    uv run python scripts/junit_merge.py pytest.xml pytest-shard-1.xml ... pytest-shard-4.xml

CI runs the API tests as N parallel jobs (tests/sharding.py), each with its own report; the
canary, red-team and parity gates each read one report of the whole suite. This writes one
`<testsuites>` holding every input's `<testsuite>` elements unchanged (cases, properties, and the
shard property `scripts/shard_gate.py` checks), so a gate that reads every `<testcase>` sees each
shard's tests. It checks only that each input is a JUnit report; that every test ran in exactly
one shard is `scripts/shard_gate.py`'s job, run on the same inputs first.

Fails, writing nothing, on: no input, an input that is also the output, an unreadable input, or
an input without a `<testsuite>`. Its messages name files and counts, never a test's output.

Standalone on purpose, like the gates: run by path, it imports nothing from the project.

Exit code: 0 if the merged report was written, 1 otherwise.
"""

import sys
import xml.etree.ElementTree as ElementTree
from collections.abc import Sequence
from pathlib import Path


class MergeError(Exception):
    """An input that cannot be merged."""


def suites_of(path: Path) -> list[ElementTree.Element]:
    """An input report's `<testsuite>` elements (its root, or the children of `<testsuites>`)."""
    try:
        # S314: the reports come from this workflow's own shard jobs, not from outside.
        root = ElementTree.fromstring(path.read_bytes())  # noqa: S314
    except OSError as error:
        raise MergeError(f"{path.name}: cannot read the report ({error.strerror})") from error
    except ElementTree.ParseError as error:
        raise MergeError(f"{path.name}: not a readable JUnit report ({error})") from error
    if root.tag == "testsuite":
        return [root]
    suites = root.findall("testsuite") if root.tag == "testsuites" else []
    if not suites:
        raise MergeError(f"{path.name}: not a JUnit report (no <testsuite>)")
    return suites


def merge(output: Path, inputs: Sequence[Path]) -> tuple[int, int]:
    """Write `output` from `inputs`; the numbers of suites and test cases written."""
    if not inputs:
        raise MergeError("no report to merge")
    if output.resolve() in {path.resolve() for path in inputs}:
        raise MergeError(f"{output.name}: the output is also an input")
    merged = ElementTree.Element("testsuites", {"name": "pytest (merged shards)"})
    for path in inputs:
        merged.extend(suites_of(path))
    cases = sum(1 for _ in merged.iter("testcase"))
    ElementTree.ElementTree(merged).write(output, encoding="utf-8", xml_declaration=True)
    return len(merged), cases


def main(argv: Sequence[str]) -> int:
    if len(argv) < 2:
        print("usage: junit_merge.py <output.xml> <report.xml> [<report.xml> ...]", file=sys.stderr)
        return 1
    output, *inputs = (Path(arg) for arg in argv)
    try:
        suites, cases = merge(output, inputs)
    except MergeError as error:
        print(f"junit merge: {error}", file=sys.stderr)
        return 1
    print(f"junit merge: {len(inputs)} reports, {suites} suites, {cases} test cases -> {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
