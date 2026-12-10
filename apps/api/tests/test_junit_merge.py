"""The shards' JUnit merge (scripts/junit_merge.py): one report for the canary, red-team and
parity gates, every case and property kept."""

import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Final

import pytest

from scripts.canary_gate import gate_problems, suite_counts
from scripts.junit_merge import main, merge

OUTPUT_MARKER: Final = "TEST-OUTPUT-MARKER-51c9"


def suite(shard: str, *cases: tuple[str, str]) -> str:
    body = "".join(
        f'<testcase classname="{classname}" name="{name}"><properties>'
        f'<property name="outcome" value="allowed"/></properties></testcase>'
        for classname, name in cases
    )
    return (
        f'<testsuite name="pytest"><properties><property name="vectapilot_test_shard"'
        f' value="{shard}"/></properties>{body}</testsuite>'
    )


def write(path: Path, text: str) -> Path:
    path.write_text(text, "utf-8")
    return path


def test_the_merged_report_holds_every_suite_case_and_property(tmp_path: Path) -> None:
    first = write(
        tmp_path / "1.xml",
        "<testsuites>" + suite("1/2", ("tests.canary.test_a", "test_x")) + "</testsuites>",
    )
    second = write(  # a bare <testsuite> root is read too
        tmp_path / "2.xml", suite("2/2", ("tests.canary.test_b", "test_y"), ("tests.c", "test_z"))
    )
    output = tmp_path / "merged.xml"

    assert merge(output, [first, second]) == (2, 3)
    root = ElementTree.parse(output).getroot()  # noqa: S314 (written by this test)
    assert root.tag == "testsuites"
    shards = [
        p.get("value") for p in root.iter("property") if p.get("name") == "vectapilot_test_shard"
    ]
    assert shards == ["1/2", "2/2"]
    assert [case.get("name") for case in root.iter("testcase")] == ["test_x", "test_y", "test_z"]
    assert sum(1 for p in root.iter("property") if p.get("name") == "outcome") == 3
    # A gate that reads one report sees both shards' tests.
    assert suite_counts(output.read_text("utf-8")).passed == 2


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            f"<testsuites><testsuite><testcase name='{OUTPUT_MARKER}'",
            "2.xml: not a readable JUnit report",
        ),
        ("<testsuites/>", "2.xml: not a JUnit report (no <testsuite>)"),
        (f"<html>{OUTPUT_MARKER}</html>", "2.xml: not a JUnit report (no <testsuite>)"),
    ],
    ids=["malformed", "no suite", "not junit"],
)
def test_red_proof_a_bad_input_fails_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, message: str
) -> None:
    good = write(tmp_path / "1.xml", suite("1/2", ("tests.a", "test_x")))
    bad = write(tmp_path / "2.xml", text)
    output = tmp_path / "merged.xml"

    assert main([str(output), str(good), str(bad)]) == 1
    err = capsys.readouterr().err
    assert message in err
    assert OUTPUT_MARKER not in err
    assert not output.exists()


def test_a_missing_input_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(tmp_path / "merged.xml"), str(tmp_path / "absent.xml")]) == 1
    assert "absent.xml: cannot read the report" in capsys.readouterr().err


def test_no_input_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(tmp_path / "merged.xml")]) == 1
    assert "usage:" in capsys.readouterr().err


def test_the_output_cannot_be_an_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = write(tmp_path / "1.xml", suite("1/1", ("tests.a", "test_x")))

    assert main([str(report), str(report)]) == 1
    assert "the output is also an input" in capsys.readouterr().err
    assert "test_x" in report.read_text("utf-8")  # untouched


def test_main_reports_counts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = write(tmp_path / "1.xml", suite("1/1", ("tests.a", "test_x")))

    assert main([str(tmp_path / "merged.xml"), str(report)]) == 0
    assert "junit merge: 1 reports, 1 suites, 1 test cases" in capsys.readouterr().out


def test_red_proof_a_canary_test_skipped_in_one_shard_fails_the_gate_on_the_merge(
    tmp_path: Path,
) -> None:
    # The M10 plan's PR A red proof: a skip in any one shard reaches the canary gate.
    first = write(tmp_path / "1.xml", suite("1/2", ("tests.canary.test_a", "test_x")))
    second = write(
        tmp_path / "2.xml",
        '<testsuite name="pytest"><properties><property name="vectapilot_test_shard"'
        ' value="2/2"/></properties><testcase classname="tests.canary.test_b" name="test_y">'
        f'<skipped type="pytest.skip" message="{OUTPUT_MARKER}"/></testcase></testsuite>',
    )
    output = tmp_path / "merged.xml"
    merge(output, [first, second])

    problems = gate_problems(suite_counts(output.read_text("utf-8")))

    assert problems == ["skipped: tests.canary.test_b::test_y"]
