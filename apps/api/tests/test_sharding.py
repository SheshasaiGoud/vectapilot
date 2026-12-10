"""Test shards (tests/sharding.py, CI's 4 `api-tests` jobs): exact, stable, balanced, loud."""

import os
import random
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from functools import cache
from math import ceil
from pathlib import Path
from typing import Final

import pytest

from tests.conftest import WEIGHTS_KEY
from tests.sharding import (
    JUNIT_PROPERTY,
    SHARD_ENV,
    Shard,
    ShardError,
    assign_files,
    file_of,
    file_weights,
    parse_shard,
    shard_loads,
    split,
)

API_DIR: Final = Path(__file__).resolve().parents[1]
TOTALS: Final = range(1, 7)
"""N = 1..6: CI's 4, and the counts around it."""


# ── The value ─────────────────────────────────────────────────────────────────────────────────


def test_unset_means_every_test() -> None:
    assert parse_shard(None) is None


WELL_FORMED: Final = [
    ("1/1", Shard(1, 1)),
    ("1/4", Shard(1, 4)),
    ("4/4", Shard(4, 4)),
    ("12/16", Shard(12, 16)),
]
MALFORMED: Final = [
    "",
    "4",
    "1/",
    "/4",
    "0/4",  # shards count from 1
    "5/4",  # above the count
    "1/0",
    "-1/4",
    "+1/4",
    "01/4",
    "1/04",
    " 1/4",
    "1/4 ",
    "1 / 4",
    "1/4\n",
    "1-4",
    "1:4",
    "1/4/2",
    "a/b",
    "1.0/4",
    "\uff11/\uff14",  # fullwidth digits: int() would read them as 1/4
    "\u0661/\u0664",  # Arabic-Indic digits, likewise
]


@pytest.mark.parametrize(("value", "shard"), WELL_FORMED)
def test_a_well_formed_value_is_read(value: str, shard: Shard) -> None:
    assert parse_shard(value) == shard
    assert str(shard) == value


@pytest.mark.parametrize("value", MALFORMED)
def test_a_malformed_value_is_refused(value: str) -> None:
    with pytest.raises(ShardError, match=SHARD_ENV):
        parse_shard(value)


# ── The assignment ────────────────────────────────────────────────────────────────────────────


def synthetic_weights(seed: int, files: int) -> dict[str, int]:
    generator = random.Random(seed)  # noqa: S311 (test data, not a secret)
    return {f"tests/d{n % 7}/test_{n:03}.py": generator.randint(1, 400) for n in range(files)}


WEIGHT_SETS: Final = {
    "empty": {},
    "one file": {"tests/test_a.py": 5},
    "fewer files than shards": {"tests/test_a.py": 5, "tests/test_b.py": 5},
    "equal weights": {f"tests/test_{n}.py": 3 for n in range(11)},
    "one heavy file": {"tests/test_heavy.py": 900} | synthetic_weights(1, 30),
    "random 50": synthetic_weights(2, 50),
    "random 350": synthetic_weights(3, 350),
}


@pytest.mark.parametrize("total", TOTALS)
@pytest.mark.parametrize("weights", WEIGHT_SETS.values(), ids=WEIGHT_SETS.keys())
def test_every_file_is_in_exactly_one_shard(weights: dict[str, int], total: int) -> None:
    shards = assign_files(weights, total)

    assert shards.keys() == weights.keys()
    assert set(shards.values()) <= set(range(1, total + 1))
    per_shard = [
        [path for path, shard in shards.items() if shard == k] for k in range(1, total + 1)
    ]
    assert sorted(path for paths in per_shard for path in paths) == sorted(weights)
    assert sum(shard_loads(weights, total)) == sum(weights.values())


@pytest.mark.parametrize("total", TOTALS)
@pytest.mark.parametrize("weights", WEIGHT_SETS.values(), ids=WEIGHT_SETS.keys())
def test_the_heaviest_and_lightest_shard_differ_by_at_most_the_heaviest_file(
    weights: dict[str, int], total: int
) -> None:
    loads = shard_loads(weights, total)

    assert max(loads) - min(loads) <= max(weights.values(), default=0)


@pytest.mark.parametrize("weights", WEIGHT_SETS.values(), ids=WEIGHT_SETS.keys())
def test_the_split_does_not_depend_on_the_order_files_are_listed(weights: dict[str, int]) -> None:
    items = list(weights.items())
    for seed in range(5):
        random.Random(seed).shuffle(items)  # noqa: S311 (an order, not a secret)
        assert assign_files(dict(items), 4) == assign_files(weights, 4)


def test_ties_go_to_the_lowest_shard_and_the_path_decides_between_equal_files() -> None:
    weights = {"tests/test_b.py": 2, "tests/test_a.py": 2, "tests/test_c.py": 2}

    assert assign_files(weights, 2) == {
        "tests/test_a.py": 1,
        "tests/test_b.py": 2,
        "tests/test_c.py": 1,  # 2 against 2: the lower shard
    }


def test_the_split_does_not_depend_on_the_hash_seed() -> None:
    # Each child computes the split with another PYTHONHASHSEED (str hashes, set and dict order
    # of hashed keys all change with it); the printed splits must be the same.
    code = (
        "from tests.sharding import assign_files\n"
        "names = {f'tests/x{n}/test_{n}.py' for n in range(200)}\n"
        "weights = {name: len(name) % 9 + 1 for name in names}\n"
        "print(sorted(assign_files(weights, 4).items()))\n"
    )
    outputs = set()
    for seed in ("0", "1", "12345"):
        # Fixed arguments, no shell (S603: the arguments are ours).
        done = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code],
            cwd=API_DIR,
            env=os.environ | {"PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        outputs.add(done.stdout)
    assert len(outputs) == 1


def test_a_shard_count_below_one_is_refused() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        assign_files({"tests/test_a.py": 1}, 0)


def test_split_keeps_whole_files_and_every_test_once() -> None:
    nodeids = [
        "tests/test_a.py::test_one",
        "tests/b/test_b.py::TestB::test_two[x]",
        "tests/test_a.py::test_three",
        "tests/b/test_b.py::TestB::test_four",
        "tests/test_c.py::test_five",
    ]
    kept: list[int] = []
    for index in (1, 2):
        keep, drop = split(nodeids, Shard(index, 2))
        assert sorted(keep + drop) == list(range(len(nodeids)))
        assert keep == sorted(keep)  # collection order is kept
        files = {file_of(nodeids[position]) for position in keep}
        assert not files & {file_of(nodeids[position]) for position in drop}
        kept += keep
    assert sorted(kept) == list(range(len(nodeids)))


def test_file_of_is_the_node_id_up_to_the_first_double_colon() -> None:
    assert file_of("tests/a/test_b.py::TestC::test_d[e::f]") == "tests/a/test_b.py"
    assert file_weights(["t/a.py::x", "t/a.py::y", "t/b.py::z"]) == {"t/a.py": 2, "t/b.py": 1}


# ── On the real collection ────────────────────────────────────────────────────────────────────


def full_collection_weights(config: pytest.Config) -> dict[str, int]:
    """Collected tests per file of the whole suite: this session's, when it collected the whole
    suite (`pytest` with no path: CI's shards, `make check`), else a child collection."""
    whole = config.args_source == pytest.Config.ArgsSource.TESTPATHS
    # --lf and --nf (pytest's cache plugin) can collect fewer files.
    narrowed = getattr(config.option, "lf", False) or getattr(config.option, "nf", False)
    if whole and not narrowed:
        return config.stash[WEIGHTS_KEY]
    return child_collection_weights()


@cache
def child_collection_weights() -> dict[str, int]:
    """The whole suite's weights from a child `pytest --collect-only` (once per session)."""
    done = run_pytest("--collect-only", "-q")
    assert done.returncode == pytest.ExitCode.OK, done.stdout[-2000:] + done.stderr[-2000:]
    return file_weights(line for line in done.stdout.splitlines() if "::" in line)


@pytest.mark.parametrize("total", TOTALS)
def test_the_real_collection_splits_exactly_and_evenly(
    pytestconfig: pytest.Config, total: int
) -> None:
    weights = full_collection_weights(pytestconfig)
    assert len(weights) > 100, "not the whole suite"
    shards = assign_files(weights, total)
    loads = shard_loads(weights, total)

    assert shards.keys() == weights.keys()
    assert sum(loads) == sum(weights.values())
    assert min(loads) > 0
    assert max(loads) - min(loads) <= max(weights.values())
    # Within 2 % of an even split by count: the suite has hundreds of files, none near a
    # shard's size. If this fails, one file has grown too big to balance: split the file.
    assert max(loads) <= ceil(sum(loads) / total * 1.02), loads


# ── Through pytest (a child run of two small files of this suite) ───────────────────────────

CHILD_TARGETS: Final = (
    "tests/test_sharding.py::test_a_malformed_value_is_refused",
    "tests/test_sharding.py::test_a_well_formed_value_is_read",  # this file: the heavier one
    "tests/test_ci_guard.py::test_integration_skipped_in_ci",  # 6 tests
)
OTHER_FILE_TESTS: Final = 6


def run_pytest(*args: str, shard: str | None = None) -> subprocess.CompletedProcess[str]:
    environ = dict(os.environ)
    environ.pop(SHARD_ENV, None)
    environ.pop("PYTEST_ADDOPTS", None)
    if shard is not None:
        environ[SHARD_ENV] = shard
    # Fixed arguments, no shell (S603: the arguments are ours).
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args],
        cwd=API_DIR,
        env=environ,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def test_a_shard_runs_its_files_and_its_report_names_the_shard(tmp_path: Path) -> None:
    report = tmp_path / "shard.xml"

    first = run_pytest(f"--junit-xml={report}", *CHILD_TARGETS, shard="1/2")

    assert first.returncode == pytest.ExitCode.OK, first.stdout[-2000:] + first.stderr[-2000:]
    assert "test shard: 1/2 (VECTAPILOT_TEST_SHARD)" in first.stdout
    assert f"{OTHER_FILE_TESTS} deselected" in first.stdout  # the lighter file: shard 2
    root = ElementTree.parse(report).getroot()  # noqa: S314 (the child's own report)
    values = [p.get("value") for p in root.iter("property") if p.get("name") == JUNIT_PROPERTY]
    assert values == ["1/2"]
    classnames = {case.get("classname") for case in root.iter("testcase")}
    assert classnames == {"tests.test_sharding"}  # deselected tests are not in the report
    assert sum(1 for _ in root.iter("testcase")) == len(MALFORMED) + len(WELL_FORMED)

    second = run_pytest("--collect-only", "-q", *CHILD_TARGETS, shard="2/2")
    assert second.returncode == pytest.ExitCode.OK, second.stdout[-2000:]
    listed = [line for line in second.stdout.splitlines() if "::" in line]
    assert len(listed) == OTHER_FILE_TESTS
    assert all(line.startswith("tests/test_ci_guard.py::") for line in listed)


def test_an_empty_shard_fails_the_run() -> None:
    done = run_pytest("--collect-only", "-q", *CHILD_TARGETS, shard="3/3")

    assert done.returncode == pytest.ExitCode.NO_TESTS_COLLECTED, done.stdout[-2000:]


def test_a_malformed_value_stops_the_run_before_collection() -> None:
    done = run_pytest("--collect-only", "-q", *CHILD_TARGETS, shard="0/4")

    assert done.returncode == pytest.ExitCode.USAGE_ERROR, done.stdout[-2000:]
    assert f"{SHARD_ENV}='0/4'" in done.stderr
    assert "collected" not in done.stdout
