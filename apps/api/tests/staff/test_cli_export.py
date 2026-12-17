"""M8 PR 3, part 3b: `python -m vectapilot_api.staff export-candidates|purge-handoffs` without a
database (S11, cut 5). The owner's transaction is replaced by a recorder, git by a fixed answer,
and the repository root by a temporary folder holding a fixture corpus manifest and a fixture
`doc_extraction` dataset (made-up bytes: agents never open the real dataset's `documents/`).
Against Postgres: `test_export_db.py`."""

import hashlib
import io
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError

from tests.auth.fakes import BUSINESS
from tests.retention.helpers import corpus_copy, retention_copy, retention_file
from tests.staff.rows import current_decision_row, labelled_row
from vectapilot_api.llm_cli import GitError, GitInfo
from vectapilot_api.retention.config import HELD
from vectapilot_api.staff.cli import (
    Command,
    ExportCandidates,
    Outcome,
    PurgeHandoffs,
    StaffCliSettings,
    main,
)
from vectapilot_api.staff.export import DATASET_DIR, EXPORT_DIR, Candidates
from vectapilot_api.staff.purge import PURGE_REFUSED, PurgeRefused

OWNER: Final = "postgresql+asyncpg://owner:not-a-real-secret@127.0.0.1:1/db"
COMMIT: Final = "fedcba9876543210fedcba9876543210fedcba98"
NOW: Final = datetime(2026, 11, 30, 12, 0, 0, 7, tzinfo=UTC)
DATASET_DOCUMENT: Final = b"%PDF a fixture dataset document"
MARKER: Final = "zqxmarker"
EXPORT: Final = ("export-candidates", "--business", BUSINESS)
PURGE: Final = ("purge-handoffs", "--business", BUSINESS)


class Recorder:
    def __init__(self, outcome: Outcome = None, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, Command]] = []
        self.environments: list[str] = []
        self.outcome = outcome
        self.error = error

    def __call__(self, url: str, command: Command, environment: str, actor: str) -> Outcome:
        self.calls.append((url, command))
        self.environments.append(environment)
        if self.error is not None:
            raise self.error
        return self.outcome


def repository(root: Path, *, synthetic: bool = True, dataset: bool = True) -> Path:
    """A temporary repository root: the business's corpus manifest under `data/sample` and a
    `doc_extraction` dataset with one fixture document."""
    manifest = root / "data" / "sample" / BUSINESS / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"business_id": BUSINESS, "synthetic": synthetic}), "utf-8")
    if dataset:
        documents = root / DATASET_DIR / "v0.1" / "documents"
        documents.mkdir(parents=True)
        (documents / "doc-1.pdf").write_bytes(DATASET_DOCUMENT)
    return root


class Refusals:
    """Stands in for `owner.audit.record_refusal_now` (the real one: tests/owner)."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str, str, str, str]] = []
        self.error = error

    def __call__(self, url: str, environment: str, business: str, command: str, actor: str) -> None:
        self.calls.append((url, environment, business, command, actor))
        if self.error is not None:
            raise self.error


def run(
    *argv: str,
    root: Path,
    environment: str = "local",
    url: str | None = OWNER,
    recorder: Recorder | None = None,
    refusals: Refusals | None = None,
    git: Callable[[], GitInfo] | None = None,
    **fields: Any,
) -> tuple[int, str, str, Recorder]:
    recording = recorder or Recorder()
    values: dict[str, Any] = {"environment": environment, **fields}
    out, err = io.StringIO(), io.StringIO()
    code = main(
        list(argv),
        settings=lambda: StaffCliSettings.model_validate(values),
        url=lambda: url,
        run=recording,
        refusal=refusals if refusals is not None else Refusals(),
        git=git or (lambda: GitInfo(root=root, commit=COMMIT, uncommitted_changes=True)),
        clock=lambda: NOW,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), recording


def candidates() -> Candidates:
    in_dataset = hashlib.sha256(DATASET_DOCUMENT).hexdigest()
    return Candidates(
        (labelled_row(message_masked=f"call me at [PHONE] {MARKER}"),),
        (
            current_decision_row(value=f"{MARKER}-value"),
            current_decision_row(extraction_id=UUID(int=5), id=UUID(int=6), file_sha256=in_dataset),
        ),
    )


def written(root: Path) -> list[Path]:
    folder = root / EXPORT_DIR
    return sorted(folder.iterdir()) if folder.is_dir() else []


# ── export-candidates ────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_the_export_writes_one_new_file_and_prints_counts_only(
    tmp_path: Path, environment: str
) -> None:
    root = repository(tmp_path)

    code, out, err, recorder = run(
        *EXPORT, root=root, environment=environment, recorder=Recorder(candidates())
    )

    assert (code, err) == (0, "")
    assert recorder.calls == [(OWNER, ExportCandidates(BUSINESS))]
    [path] = written(root)
    assert path.name == f"{BUSINESS}-20261130T120000000007Z.jsonl"
    lines = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    assert [line["line"] for line in lines] == ["handoff_label", "extraction_decision"]
    assert {line["commit"] for line in lines} == {COMMIT}
    assert {line["uncommitted_changes"] for line in lines} == {True}
    assert {line["synthetic"] for line in lines} == {True}
    assert out == (
        f"staff export-candidates: {BUSINESS}: 1 hand-off label line(s), 1 extraction decision"
        " line(s); 1 doc_extraction dataset document file(s) hashed, 1 extraction(s) left out"
        " (their file is one of them, by exact bytes)\n"
        f"written to {EXPORT_DIR / path.name} (git-ignored)\n"
    )
    assert MARKER not in out  # counts and the path, never a line


def test_a_configured_corpus_folder_is_read_instead_of_the_sample(tmp_path: Path) -> None:
    root = repository(tmp_path / "repo", synthetic=False)
    corpus = tmp_path / "corpus"
    (corpus / BUSINESS).mkdir(parents=True)
    (corpus / BUSINESS / "manifest.json").write_text(
        json.dumps({"business_id": BUSINESS, "synthetic": True}), "utf-8"
    )

    code, _, err, _ = run(*EXPORT, root=root, recorder=Recorder(candidates()), corpus_dir=corpus)

    assert (code, err) == (0, "")


def refused(code: int, out: str, err: str, recorder: Recorder, root: Path) -> str:
    assert (code, out) == (1, "")
    assert written(root) == []
    assert err.startswith("staff export-candidates refused: ")
    return err


EXPORT_REFUSED: Final = (
    "export-candidates runs only in local, test and ci: a deployed stack's texts may hold real"
    " personal data (R11), which the export would pull toward the repository"
)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_on_a_deployed_environment_the_export_is_refused_and_the_refusal_audited(
    tmp_path: Path, environment: str
) -> None:
    # M10 PR 8 (D11 (a), R11): staging is public, so its texts may hold real personal data; the
    # export would pull them toward the repository. Nothing is read; one refused row is written.
    root = repository(tmp_path)
    refusals = Refusals()
    code, out, err, recorder = run(
        *EXPORT, root=root, environment=environment, owner_actor="shesha", refusals=refusals
    )

    assert refused(code, out, err, recorder, root) == (
        f"staff export-candidates refused: {EXPORT_REFUSED} (owner_audit row written)\n"
    )
    assert recorder.calls == []
    assert refusals.calls == [(OWNER, environment, BUSINESS, "staff-export-candidates", "shesha")]


def test_a_deployed_refusal_without_an_owner_url_is_refused_unaudited(tmp_path: Path) -> None:
    root = repository(tmp_path)
    refusals = Refusals()
    code, out, err, recorder = run(
        *EXPORT, root=root, environment="staging", owner_actor="shesha", url=None, refusals=refusals
    )

    assert refused(code, out, err, recorder, root) == (
        f"staff export-candidates refused: {EXPORT_REFUSED}; not audited:"
        " VECTAPILOT_MIGRATION_DATABASE_URL is not set\n"
    )
    assert (recorder.calls, refusals.calls) == ([], [])


def test_a_deployed_refusal_on_another_environments_database_is_not_audited(
    tmp_path: Path,
) -> None:
    from vectapilot_api.db import DEPLOYMENT_MISMATCH, DeploymentMismatch

    root = repository(tmp_path)
    refusals = Refusals(DeploymentMismatch(DEPLOYMENT_MISMATCH))
    code, out, err, recorder = run(
        *EXPORT, root=root, environment="staging", owner_actor="shesha", refusals=refusals
    )

    assert refused(code, out, err, recorder, root) == (
        f"staff export-candidates refused: {EXPORT_REFUSED}; not audited: {DEPLOYMENT_MISMATCH}\n"
    )


def test_a_deployed_refusal_whose_row_cannot_be_written_says_so(tmp_path: Path) -> None:
    from vectapilot_api.owner.audit import AuditUnwritten

    root = repository(tmp_path)
    unwritten = AuditUnwritten("the refused row could not be written to owner_audit: OSError")
    code, out, err, recorder = run(
        *EXPORT,
        root=root,
        environment="staging",
        owner_actor="shesha",
        refusals=Refusals(unwritten),
    )

    assert refused(code, out, err, recorder, root) == (
        f"staff export-candidates refused: {EXPORT_REFUSED}; and {unwritten}\n"
    )


def test_a_deployed_refusal_needs_the_actor_first(tmp_path: Path) -> None:
    root = repository(tmp_path)
    refusals = Refusals()
    code, out, err, recorder = run(*EXPORT, root=root, environment="staging", refusals=refusals)

    assert "set VECTAPILOT_OWNER_ACTOR" in refused(code, out, err, recorder, root)
    assert (recorder.calls, refusals.calls) == ([], [])


def test_a_business_that_is_not_synthetic_is_refused_before_any_connection(
    tmp_path: Path,
) -> None:
    root = repository(tmp_path, synthetic=False)
    code, out, err, recorder = run(*EXPORT, root=root, recorder=Recorder(candidates()))

    assert '"synthetic": true' in refused(code, out, err, recorder, root)
    assert recorder.calls == []


def test_a_business_without_a_manifest_is_refused(tmp_path: Path) -> None:
    root = repository(tmp_path)
    code, out, err, recorder = run(
        "export-candidates", "--business", "sunrise-clinic", root=root, recorder=Recorder()
    )

    refused(code, out, err, recorder, root)
    assert recorder.calls == []


def test_without_the_dataset_folder_there_is_no_exclusion_so_no_export(tmp_path: Path) -> None:
    root = repository(tmp_path, dataset=False)
    code, out, err, recorder = run(*EXPORT, root=root, recorder=Recorder(candidates()))

    assert "doc_extraction dataset folder is missing" in refused(code, out, err, recorder, root)
    assert recorder.calls == []


@pytest.mark.parametrize("error", [GitError("no repository"), OSError("no git")])
def test_without_a_commit_to_name_the_export_is_refused(tmp_path: Path, error: Exception) -> None:
    root = repository(tmp_path)

    def failing() -> GitInfo:
        raise error

    code, out, err, recorder = run(*EXPORT, root=root, git=failing)

    assert "git cannot name a commit" in refused(code, out, err, recorder, root)
    assert recorder.calls == []


def test_without_an_owner_url_the_export_is_refused(tmp_path: Path) -> None:
    root = repository(tmp_path)
    code, out, err, recorder = run(*EXPORT, root=root, url=None)

    assert "VECTAPILOT_MIGRATION_DATABASE_URL" in refused(code, out, err, recorder, root)


def test_a_database_error_writes_nothing_and_prints_its_type_only(tmp_path: Path) -> None:
    root = repository(tmp_path)
    error = OperationalError("SELECT", {}, OSError(MARKER))

    code, out, err, _ = run(*EXPORT, root=root, recorder=Recorder(error=error))

    assert "OperationalError" in refused(code, out, err, Recorder(), root)
    assert MARKER not in err


def test_an_existing_file_of_the_same_time_is_never_overwritten(tmp_path: Path) -> None:
    root = repository(tmp_path)
    first = run(*EXPORT, root=root, recorder=Recorder(candidates()))
    [path] = written(root)
    before = path.read_bytes()

    code, out, err, _ = run(*EXPORT, root=root, recorder=Recorder(candidates()))

    assert first[0] == 0
    assert (code, out) == (1, "")
    assert "could not be written" in err and "FileExistsError" in err
    assert written(root) == [path] and path.read_bytes() == before


# ── purge-handoffs ───────────────────────────────────────────────────────────────────────────


def test_the_purge_reports_how_many_hand_offs_lost_their_text(tmp_path: Path) -> None:
    code, out, err, recorder = run(*PURGE, root=tmp_path, recorder=Recorder(3))

    assert (code, err) == (0, "")
    assert recorder.calls == [(OWNER, PurgeHandoffs(BUSINESS))]
    assert out == (
        f"staff purge-handoffs: {BUSINESS}: 3 expired hand-off(s) had their text removed;"
        " metadata and labels kept, unexpired hand-offs untouched\n"
    )


def test_the_purge_outside_its_businesss_transaction_is_refused(tmp_path: Path) -> None:
    code, out, err, _ = run(
        *PURGE, root=tmp_path, recorder=Recorder(error=PurgeRefused(PURGE_REFUSED))
    )

    assert (code, out) == (1, "")
    assert err == "staff purge-handoffs refused: the purge ran outside its business's transaction\n"


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_the_purge_outside_local_test_and_ci_is_refused_and_audited(
    tmp_path: Path, environment: str
) -> None:
    refusals = Refusals()
    code, _, err, recorder = run(
        *PURGE, root=tmp_path, environment=environment, owner_actor="shesha", refusals=refusals
    )

    assert code == 1 and recorder.calls == []
    assert err == (
        "staff purge-handoffs refused: purge-handoffs runs only in local, test and ci: on a"
        " deployed environment the scheduled purge blanks expired hand-offs' text (python -m"
        " vectapilot_api.retention purge, E3b) (owner_audit row written)\n"
    )
    assert refusals.calls == [(OWNER, environment, BUSINESS, "staff-purge-handoffs", "shesha")]


def test_a_database_error_in_the_purge_prints_its_type_and_sqlstate_only(tmp_path: Path) -> None:
    error = OperationalError("UPDATE", {}, OSError(MARKER))
    code, out, err, _ = run(*PURGE, root=tmp_path, recorder=Recorder(error=error))

    assert (code, out) == (1, "")
    assert err == "staff purge-handoffs failed, nothing changed: OperationalError\n"


def test_the_purge_of_a_held_business_is_refused_before_any_connection(tmp_path: Path) -> None:
    # M10 PR 11 (zara Q4): with a retention folder set, an open M11 window holds the purge.
    corpus = corpus_copy(tmp_path / "corpus")
    held = retention_copy(
        tmp_path / "held",
        {
            "paws-and-co": retention_file("paws-and-co", m11_window_open=True),
            "sunrise-clinic": retention_file("sunrise-clinic"),
        },
    )

    code, out, err, recorder = run(
        *PURGE, root=tmp_path, retention_config_dir=held, corpus_dir=corpus
    )
    open_code, _, _, opened = run(
        *PURGE,
        root=tmp_path,
        recorder=Recorder(0),
        retention_config_dir=retention_copy(tmp_path / "open"),
        corpus_dir=corpus,
    )

    assert (code, out, recorder.calls) == (1, "", [])
    assert err == f"staff purge-handoffs refused: {HELD}\n"
    assert (open_code, opened.calls) == (0, [(OWNER, PurgeHandoffs(BUSINESS))])
