"""The coverage input check (scripts/coverage_inputs.py): every shard's data, each usable."""

import sqlite3
from pathlib import Path
from typing import Final

import pytest
from coverage import CoverageData

from scripts.coverage_inputs import main

MEASURED_PATH: Final = "/runner/work/marker-91c4/vectapilot_api/module.py"
"""A measured file's path: never in the check's output (names and counts only)."""


def good(path: Path) -> Path:
    """A data file as a shard writes it with `branch = true`: measured files with arcs."""
    data = CoverageData(basename=str(path))
    data.add_arcs({MEASURED_PATH: {(-1, 1), (1, 2), (2, -1)}})
    data.write()
    return path


def lines_only(path: Path) -> Path:
    data = CoverageData(basename=str(path))
    data.add_lines({MEASURED_PATH: {1, 2}})
    data.write()
    return path


def no_files(path: Path) -> Path:
    data = CoverageData(basename=str(path))
    data.add_arcs({})  # a valid database, in branch mode, that measured nothing
    data.write()
    return path


def shard_files(tmp_path: Path, count: int = 4) -> list[Path]:
    return [good(tmp_path / f"coverage-shard-{k}.data") for k in range(1, count + 1)]


def run(capsys: pytest.CaptureFixture[str], files: list[Path], shards: int = 4) -> tuple[int, str]:
    code = main(["--shards", str(shards), *map(str, files)])
    out, err = capsys.readouterr()
    written = out + err
    assert "marker-91c4" not in written
    return code, written


def test_four_usable_files_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, written = run(capsys, shard_files(tmp_path))

    assert code == 0, written
    assert "4 shard data files, each with measured branch data" in written


def test_red_proof_a_missing_file_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, written = run(capsys, shard_files(tmp_path)[:3])

    assert code == 1
    assert "3 coverage data files for --shards 4" in written
    assert "no coverage data file of shard 4/4" in written


def test_red_proof_no_file_at_all_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, written = run(capsys, [])

    assert code == 1
    assert "0 coverage data files for --shards 4" in written


def test_red_proof_a_listed_file_that_does_not_exist_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = [*shard_files(tmp_path, 3), tmp_path / "coverage-shard-4.data"]

    code, written = run(capsys, files)

    assert code == 1
    assert "coverage-shard-4.data: no such file" in written


def test_red_proof_an_empty_file_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "coverage-shard-4.data"
    empty.write_bytes(b"")

    code, written = run(capsys, [*shard_files(tmp_path, 3), empty])

    assert code == 1
    assert "coverage-shard-4.data: no measured file" in written


def test_red_proof_a_corrupt_file_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    corrupt = tmp_path / "coverage-shard-4.data"
    corrupt.write_bytes(b"marker-91c4 is not a database " * 40)

    code, written = run(capsys, [*shard_files(tmp_path, 3), corrupt])

    assert code == 1
    assert "coverage-shard-4.data: not readable coverage data (DataError)" in written


def test_red_proof_a_database_that_is_not_coverage_data_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "coverage-shard-4.data"
    with sqlite3.connect(other) as connection:
        connection.execute("CREATE TABLE marker (value TEXT)")
    connection.close()

    code, written = run(capsys, [*shard_files(tmp_path, 3), other])

    # coverage.py reads it without an error and finds nothing measured: refused all the same.
    assert code == 1
    assert "coverage-shard-4.data: no measured file" in written


def test_red_proof_a_file_that_measured_nothing_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = [*shard_files(tmp_path, 3), no_files(tmp_path / "coverage-shard-4.data")]

    code, written = run(capsys, files)

    assert code == 1
    assert "coverage-shard-4.data: no measured file" in written


def test_red_proof_a_file_without_branch_data_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = [*shard_files(tmp_path, 3), lines_only(tmp_path / "coverage-shard-4.data")]

    code, written = run(capsys, files)

    assert code == 1
    assert "coverage-shard-4.data: no branch data" in written


def test_red_proof_two_files_of_one_shard_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = shard_files(tmp_path, 3)
    again = tmp_path / "again"
    again.mkdir()
    files.append(good(again / "coverage-shard-3.data"))

    code, written = run(capsys, files)

    assert code == 1
    assert "shard 3/4 has 2 coverage data files" in written
    assert "no coverage data file of shard 4/4" in written


@pytest.mark.parametrize(
    "name", ["coverage-shard-5.data", "coverage-shard-0.data", ".coverage", "shard-4.data"]
)
def test_red_proof_a_misnamed_file_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    files = [*shard_files(tmp_path, 3), good(tmp_path / name)]

    code, written = run(capsys, files)

    assert code == 1
    assert f"{name}: not named coverage-shard-<k>.data with k <= 4" in written
    assert "no coverage data file of shard 4/4" in written


def test_a_shard_count_below_one_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--shards", "0"]) == 1
    assert "--shards is at least 1" in capsys.readouterr().err
