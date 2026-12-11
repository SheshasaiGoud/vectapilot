"""The shard gate (scripts/shard_gate.py): every collected test ran in exactly one shard."""

import html
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import pytest

from scripts.shard_gate import (
    SHARD_PROPERTY,
    GateError,
    junit_name,
    main,
    read_collection,
)
from tests.sharding import JUNIT_PROPERTY, SHARD_ENV

API_ROOT: Final = Path(__file__).resolve().parents[1]
WORKFLOW: Final = API_ROOT.parents[1] / ".github" / "workflows" / "ci.yml"
PYPROJECT: Final = API_ROOT / "pyproject.toml"

COLLECTED: Final = [
    "tests/test_a.py::test_one",
    "tests/test_a.py::test_two[x-1]",
    "tests/sub/test_b.py::TestB::test_three",
    "tests/sub/test_b.py::TestB::test_four[a::b/c.py]",
    "tests/test_c.py::test_five",
]
OUTPUT_MARKER: Final = "TEST-OUTPUT-MARKER-7f3a"
"""Written into the reports' failure messages and captured output; never in the gate's output."""


def listing(nodeids: list[str], summary: str | None = None) -> str:
    count = len(nodeids)
    last = summary or f"{count} test{'s' if count != 1 else ''} collected in 0.12s"
    return "\n".join([*nodeids, "", last, ""])


def report(
    shard: str | None,
    nodeids: list[str],
    *,
    suites: str = "testsuites",
    failed: Sequence[str] = (),
    errored: Sequence[str] = (),
    extra_shards: Sequence[str] = (),
) -> str:
    """A JUnit report as pytest writes it, with noise the gate must never print: every test's
    captured output, and the message and text of each failed (`<failure>`) or errored
    (`<error>`) test."""
    values = ([] if shard is None else [shard]) + list(extra_shards)
    properties = (
        "<properties>{}</properties>".format(
            "".join(f'<property name="{SHARD_PROPERTY}" value="{value}"/>' for value in values)
        )
        if values
        else ""
    )

    def outcome(nodeid: str) -> str:
        for tag, nodeids in (("failure", failed), ("error", errored)):
            if nodeid in nodeids:
                return f'<{tag} message="{OUTPUT_MARKER}">{OUTPUT_MARKER}</{tag}>'
        return ""

    cases = "".join(
        '<testcase classname="{}" name="{}" time="0.01">{}<system-out>{}</system-out>'
        "</testcase>".format(
            *(html.escape(part) for part in junit_name(nodeid)), outcome(nodeid), OUTPUT_MARKER
        )
        for nodeid in nodeids
    )
    suite = f'<testsuite name="pytest" tests="{len(nodeids)}">{properties}{cases}</testsuite>'
    return suite if suites == "testsuite" else f"<testsuites>{suite}</testsuites>"


def run_gate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    reports: list[str],
    *,
    shards: int = 2,
    collected: str | None = None,
) -> tuple[int, str]:
    listed = tmp_path / "collected.txt"
    listed.write_text(listing(COLLECTED) if collected is None else collected, "utf-8")
    paths = []
    for number, text in enumerate(reports, start=1):
        path = tmp_path / f"pytest-shard-{number}.xml"
        path.write_text(text, "utf-8")
        paths.append(str(path))
    code = main(["--shards", str(shards), "--collected", str(listed), *paths])
    out, err = capsys.readouterr()
    written = out + err
    assert OUTPUT_MARKER not in written  # ids and counts only, never a test's output or message
    return code, written


GOOD: Final = [report("1/2", COLLECTED[:3]), report("2/2", COLLECTED[3:])]


# ── pytest's JUnit names ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("nodeid", "name"),
    [
        ("tests/test_a.py::test_one", ("tests.test_a", "test_one")),
        ("tests/sub/test_b.py::TestB::test_c", ("tests.sub.test_b.TestB", "test_c")),
        ("tests/test_a.py::test_d[x::y/z.py]", ("tests.test_a", "test_d[x::y/z.py]")),
        ("tests/test_a.py::TestE::TestF::test_g[1]", ("tests.test_a.TestE.TestF", "test_g[1]")),
    ],
)
def test_junit_name_follows_pytests_rule(nodeid: str, name: tuple[str, str]) -> None:
    assert junit_name(nodeid) == name


CHILD_TESTS: Final = """
import pytest

def test_plain():
    pass

@pytest.mark.parametrize("value", ["a::b", "c/d.py", "[e]", "f.py", "g h", "\\u00e9", 1.5, None])
def test_odd_ids(value):
    pass

class TestOuter:
    class TestInner:
        @pytest.mark.parametrize("n", [1, 2])
        def test_nested(self, n):
            pass
"""


def test_junit_name_matches_a_real_pytest_report(tmp_path: Path) -> None:
    # A child pytest in its own root (no conftest of this suite): its collection listing and its
    # JUnit report must name the same tests the same way the gate maps them.
    (tmp_path / "pytest.ini").write_text("[pytest]\n", "utf-8")
    package = tmp_path / "pkg" / "sub"
    package.mkdir(parents=True)
    (package / "test_child.py").write_text(CHILD_TESTS, "utf-8")
    environ = {k: v for k, v in os.environ.items() if k not in (SHARD_ENV, "PYTEST_ADDOPTS")}
    command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--rootdir", "."]

    def child(*args: str) -> str:
        # Fixed arguments, no shell (S603: the arguments are ours).
        done = subprocess.run(  # noqa: S603
            [*command, *args],
            cwd=tmp_path,
            env=environ,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert done.returncode == pytest.ExitCode.OK, done.stdout[-2000:] + done.stderr[-2000:]
        return done.stdout

    collected = read_collection(child("--collect-only", "-q"))
    child("-q", "--junit-xml=child.xml")
    reported = re.findall(
        r'<testcase classname="([^"]*)" name="([^"]*)"', (tmp_path / "child.xml").read_text("utf-8")
    )

    assert len(collected) == 1 + 8 + 2
    assert sorted(junit_name(nodeid) for nodeid in collected) == sorted(reported)


# ── The collection listing ────────────────────────────────────────────────────────────────────


def test_the_listing_is_read() -> None:
    assert read_collection(listing(COLLECTED)) == COLLECTED
    assert read_collection(listing(COLLECTED[:1])) == COLLECTED[:1]  # "1 test collected"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "is empty"),
        (listing(COLLECTED, "3/5 tests collected (2 deselected) in 0.1s"), "does not end with"),
        (listing(COLLECTED, "5 tests collected, 1 error in 0.1s"), "does not end with"),
        ("\n".join(COLLECTED), "does not end with"),
        (listing(COLLECTED, "6 tests collected in 0.1s"), "names 5 tests but says 6"),
        (listing([*COLLECTED, COLLECTED[0]], "6 tests collected in 0.1s"), "twice"),
        (
            listing(["<Module tests/test_a.py>", *COLLECTED[1:]], "5 tests collected in 0.1s"),
            "line 1",
        ),
    ],
    ids=["empty", "sharded", "errors", "no summary", "count", "twice", "not an id"],
)
def test_a_bad_listing_is_refused(text: str, message: str) -> None:
    with pytest.raises(GateError, match=re.escape(message)):
        read_collection(text)


# ── The gate ──────────────────────────────────────────────────────────────────────────────────


def test_the_gate_passes_when_every_test_ran_in_exactly_one_shard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, written = run_gate(tmp_path, capsys, GOOD)

    assert code == 0, written
    assert "5 collected tests, each in exactly one of 2 shards (1/2: 3, 2/2: 2)" in written


def test_a_bare_testsuite_root_is_read_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reports = [report("1/2", COLLECTED[:3], suites="testsuite"), GOOD[1]]

    assert run_gate(tmp_path, capsys, reports)[0] == 0


def test_red_proof_a_missing_test_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, written = run_gate(tmp_path, capsys, [GOOD[0], report("2/2", COLLECTED[3:4])])

    assert code == 1
    assert "1 collected tests are in no shard: tests.test_c::test_five" in written


def test_red_proof_a_test_in_two_shards_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, written = run_gate(tmp_path, capsys, [GOOD[0], report("2/2", COLLECTED[2:])])

    assert code == 1
    assert "1 tests are reported more than once: tests.sub.test_b.TestB::test_three" in written


def test_red_proof_a_test_twice_in_one_shard_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, written = run_gate(
        tmp_path, capsys, [GOOD[0], report("2/2", [*COLLECTED[3:], COLLECTED[4]])]
    )

    assert code == 1
    assert "reported more than once: tests.test_c::test_five" in written


def test_red_proof_a_reported_test_that_was_not_collected_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    extra = "tests/test_c.py::test_six"
    code, written = run_gate(tmp_path, capsys, [GOOD[0], report("2/2", [*COLLECTED[3:], extra])])

    assert code == 1
    assert "1 reported tests were not collected: tests.test_c::test_six" in written


def test_red_proof_an_id_that_changes_between_runs_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The run's id differs from the collection's (a repr with a memory address): both lists.
    drifted = "tests/test_c.py::test_five[<Formatter object at 0x10a2>]"
    collected = listing(
        [*COLLECTED[:4], "tests/test_c.py::test_five[<Formatter object at 0x9f1c>]"]
    )
    reports = [GOOD[0], report("2/2", [COLLECTED[3], drifted])]

    code, written = run_gate(tmp_path, capsys, reports, collected=collected)

    assert code == 1
    assert "changes between runs" in written


@pytest.mark.parametrize(
    "reports", [GOOD[:1], [*GOOD, report("2/2", [])]], ids=["3 of 4", "3 for 2"]
)
def test_red_proof_a_wrong_number_of_reports_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], reports: list[str]
) -> None:
    code, written = run_gate(tmp_path, capsys, reports)

    assert code == 1
    assert f"{len(reports)} shard reports for --shards 2" in written


def test_red_proof_a_report_of_another_shard_count_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, written = run_gate(tmp_path, capsys, [report("1/3", COLLECTED[:3]), GOOD[1]])

    assert code == 1
    assert "shard '1/3' is not k/2" in written
    assert "no report of shard 1/2" in written


@pytest.mark.parametrize("value", ["3/2", "0/2", "1-2", ""], ids=["above", "zero", "form", "empty"])
def test_red_proof_a_malformed_shard_property_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    code, written = run_gate(tmp_path, capsys, [report(value, COLLECTED[:3]), GOOD[1]])

    assert code == 1
    assert "pytest-shard-1.xml: shard" in written


def test_red_proof_two_reports_of_one_shard_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, written = run_gate(tmp_path, capsys, [report("2/2", COLLECTED[:3]), GOOD[1]])

    assert code == 1
    assert "shard 2/2 has 2 reports" in written
    assert "no report of shard 1/2" in written


def test_red_proof_a_report_with_two_shard_properties_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reports = [report("1/2", COLLECTED[:3], extra_shards=["1/2"]), GOOD[1]]

    code, written = run_gate(tmp_path, capsys, reports)

    assert code == 1
    assert "pytest-shard-1.xml: 2 'vectapilot_test_shard' properties" in written


@pytest.mark.parametrize("kind", ["failed", "errored"])
def test_red_proof_a_report_with_a_failed_or_errored_test_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    # CI uploads a report only after green tests; this holds even if that ever stops being so.
    broken = [COLLECTED[4]]
    bad = report(
        "2/2",
        COLLECTED[3:],
        failed=broken if kind == "failed" else [],
        errored=broken if kind == "errored" else [],
    )

    code, written = run_gate(tmp_path, capsys, [GOOD[0], bad])

    assert code == 1
    assert (
        "pytest-shard-2.xml: 1 failed or errored tests (a shard reported green with failures?):"
        " tests.test_c::test_five"
    ) in written


def test_red_proof_a_report_without_its_shard_property_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, written = run_gate(tmp_path, capsys, [report(None, COLLECTED[:3]), GOOD[1]])

    assert code == 1
    assert "pytest-shard-1.xml: 0 'vectapilot_test_shard' properties" in written


def test_red_proof_an_empty_shard_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, written = run_gate(tmp_path, capsys, [report("1/2", COLLECTED), report("2/2", [])])

    assert code == 1
    assert "pytest-shard-2.xml: no test in this shard's report (an empty shard)" in written


@pytest.mark.parametrize(
    "text",
    [
        f"<testsuites><testsuite><testcase name='{OUTPUT_MARKER}'",
        "",
        "not xml",
        f"<a>{OUTPUT_MARKER}</b>",
    ],
    ids=["truncated", "empty", "text", "mismatched"],
)
def test_red_proof_a_malformed_report_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    code, written = run_gate(tmp_path, capsys, [GOOD[0], text])

    assert code == 1
    assert "pytest-shard-2.xml: not a readable JUnit report" in written


def test_red_proof_a_report_without_a_testsuite_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, written = run_gate(tmp_path, capsys, [GOOD[0], "<testsuites/>"])

    assert code == 1
    assert "pytest-shard-2.xml: not a JUnit report (no <testsuite>)" in written


def test_red_proof_a_sharded_collection_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    collected = listing(COLLECTED[:3], "3/5 tests collected (2 deselected) in 0.1s")

    code, written = run_gate(tmp_path, capsys, GOOD, collected=collected)

    assert code == 1
    assert "does not end with" in written


def test_a_missing_report_file_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    listed = tmp_path / "collected.txt"
    listed.write_text(listing(COLLECTED), "utf-8")

    code = main(["--shards", "1", "--collected", str(listed), str(tmp_path / "absent.xml")])

    assert code == 1
    assert "absent.xml: cannot read the report" in capsys.readouterr().err


def test_the_property_name_is_the_one_the_suite_writes() -> None:
    assert SHARD_PROPERTY == JUNIT_PROPERTY


# ── ci.yml ────────────────────────────────────────────────────────────────────────────────────


def job(name: str) -> str:
    """One job's text in ci.yml, from its key to the next job's."""
    workflow = WORKFLOW.read_text("utf-8")
    start = workflow.index(f"\n  {name}:\n")
    following = re.search(r"\n(  # [^\n]*\n)*  [a-z0-9-]+:\n", workflow[start + 1 :])
    return workflow[start : start + 1 + (following.start() if following else len(workflow))]


def test_ci_runs_four_shards_and_checks_four() -> None:
    tests = job("api-tests")
    final = job("api")
    matrix = re.search(r"shard: \[([0-9, ]+)\]", tests)

    assert matrix is not None
    shards = [int(n) for n in matrix[1].split(",")]
    assert shards == [1, 2, 3, 4]
    assert "fail-fast: false" in tests
    assert "VECTAPILOT_TEST_SHARD: ${{ matrix.shard }}/${{ strategy.job-total }}" in tests
    assert 'RUN_INTEGRATION: "1"' in tests
    assert f"scripts/shard_gate.py --shards {len(shards)} " in final
    assert f"scripts/coverage_inputs.py --shards {len(shards)}\n" in final  # all four, usable
    assert "VECTAPILOT_TEST_SHARD:" not in final  # the gate's collection is the whole suite


def test_ci_shard_runs_its_tests_with_nothing_that_hides_a_failure() -> None:
    tests = job("api-tests")
    command = (
        '          uv run coverage run -m pytest --junit-xml="$RUNNER_TEMP/shard/pytest-shard-'
        '$SHARD.xml"\n'
    )

    assert command in tests  # the whole line: nothing after it (no `|| true`, no `; exit 0`)


NEEDS_STEP: Final = """\
    steps:
      # A matrix job's result is `success` only when every shard succeeded.
      - name: Lint, types, the eval gate and every shard succeeded
        working-directory: .
        env:
          LINT_RESULT: ${{ needs.api-lint.result }}
          EVAL_RESULT: ${{ needs.eval-gate.result }}
          TESTS_RESULT: ${{ needs.api-tests.result }}
        run: |
          echo "api (lint, types): $LINT_RESULT"
          echo "api eval gate: $EVAL_RESULT"
          echo "api tests (4 shards): $TESTS_RESULT"
          if [ "$LINT_RESULT" != success ] || [ "$EVAL_RESULT" != success ] ||
            [ "$TESTS_RESULT" != success ]; then
            echo "::error::a needed job did not succeed (failed, cancelled or skipped)"
            exit 1
          fi

      - uses: actions/checkout@v7
"""
"""The required check's first step, verbatim: after it, nothing looks at the tests' outcomes
except the shard gate's failure check, so an `exit 0` or a `continue-on-error` here would let
failing tests pass."""


def test_ci_required_check_fails_unless_every_needed_job_succeeded() -> None:
    final = job("api")

    assert "    name: api (lint, types, tests)\n" in final  # the required check's name
    assert "    needs: [api-lint, eval-gate, api-tests]\n" in final  # M10 PR 2: the eval gate
    assert "    if: always()\n" in final  # never skipped: a skipped required check passes
    assert NEEDS_STEP in final  # verbatim, and first: before checkout, before any gate
    assert final.count("    steps:\n") == 1
    for step in ("format --check", "ruff check", "mypy"):
        assert step in job("api-lint")


@pytest.mark.parametrize("name", ["api-lint", "eval-gate", "api-tests", "api"])
def test_ci_api_jobs_have_nothing_that_turns_a_failure_into_a_pass(name: str) -> None:
    text = job(name)

    assert "continue-on-error" not in text
    assert re.search(r"\|\|\s*(true|:|exit 0)", text) is None
    assert "set +e" not in text


def test_ci_runs_the_shard_gate_before_the_merged_report_gates() -> None:
    final = job("api")
    order = [
        "uv run pytest --collect-only -q -p no:cacheprovider",
        "uv run python scripts/shard_gate.py",
        "uv run python scripts/junit_merge.py",
        'uv run python scripts/canary_gate.py "$RUNNER_TEMP/pytest.xml"',
        "uv run python scripts/coverage_inputs.py --shards 4",
        'uv run coverage combine "$RUNNER_TEMP"/shards/api-shard-*/coverage-shard-*.data',
        "run: uv run python scripts/coverage_gate.py",
    ]

    assert [final.index(step) for step in order] == sorted(final.index(step) for step in order)


UPLOAD_STEP: Final = """\
      - name: Upload this shard's report and coverage data
        uses: actions/upload-artifact@v7
        with:
          name: api-shard-${{ matrix.shard }}
          path: ${{ runner.temp }}/shard/
          if-no-files-found: error
          retention-days: 1
          overwrite: true # "Re-run all jobs" uploads the same name again
"""
"""The public artifact, verbatim: one day, this one folder (no hidden files), and no `if:`, so
it is uploaded only after green tests and never carries a failure's message or traceback."""


def test_ci_keeps_the_shard_artifacts_short_lived_and_narrow() -> None:
    tests = job("api-tests")

    assert tests.endswith(UPLOAD_STEP)  # the job's last step, exactly this text
    assert "always()" not in tests
    assert "include-hidden-files" not in tests
    assert ".env" not in tests


def test_ci_tokens_stay_read_only() -> None:
    """Read-only everywhere but one job: `deploy-image-push` may write packages (M10 PR 13,
    D5 (i)), on a push to main only (tests/deploy/test_dockerfile_deploy.py)."""
    workflow = WORKFLOW.read_text("utf-8")

    assert workflow.count("permissions:") == 2  # the workflow's, and the push job's below
    # The workflow-level block holds `contents: read` and nothing more (zara's PR 13 review, S2):
    # the next line is not another indented permission (`  id-token: write` would be).
    assert re.search(r"\npermissions:\n  contents: read\n(?!  )", workflow) is not None
    assert "\n    permissions:\n      packages: write\n    outputs:\n" in job("deploy-image-push")


def test_junit_reports_carry_no_captured_output() -> None:
    # pytest's default `junit_logging = "no"`; any other value would put captured logs, of
    # passing tests too (`junit_log_passing_tests` defaults to true), into the public artifact.
    workflow = WORKFLOW.read_text("utf-8")
    for text in (workflow, PYPROJECT.read_text("utf-8")):
        assert re.search(r"junit_log\w*\s*=", text) is None  # an ini key or an `-o` override
    assert "PYTEST_ADDOPTS" not in workflow


def test_ci_never_cancels_a_run_on_main() -> None:
    """A newer push cancels an outdated branch run, never a run on main (M10 plan, PR A)."""
    text = WORKFLOW.read_text(encoding="utf-8")
    block = (
        "concurrency:\n"
        "  group: ci-${{ github.ref }}\n"
        "  cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}\n"
    )
    assert text.count(block) == 1
    assert text.count("cancel-in-progress") == 1
