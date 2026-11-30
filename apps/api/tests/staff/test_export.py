"""The eval-candidate export's pure parts without a database (M8 PR 3, part 3b; cut 5; S11):
`staff.export`. The dataset hash exclusion runs on a **temporary fixture folder** with made-up
bytes: agents never open `evals/datasets/doc_extraction/*/documents/`. The command itself:
`test_cli_export.py`; its statements against Postgres: `test_export_db.py`."""

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from uuid import UUID

import pytest

from tests.auth.fakes import BUSINESS, ScriptedConnection, as_connection
from tests.staff.rows import (
    DOCUMENT_SHA256,
    EXTRACTION_ID,
    current_decision_row,
    labelled_row,
)
from vectapilot_api.staff.export import (
    CURRENT_DECISIONS,
    DATASET_DIR,
    DECISION_LINE,
    EXPORT_DIR,
    HANDOFF_LINE,
    LABELLED_HANDOFFS,
    STATEMENTS,
    Candidates,
    DatasetHashes,
    ExportRefused,
    Provenance,
    build_export,
    dataset_hashes,
    export_path,
    is_synthetic,
    read_candidates,
    write_export,
)

pytestmark = pytest.mark.anyio

EXPORTED: Final = datetime(2026, 11, 30, 12, 0, 0, 123456, tzinfo=UTC)
PROVENANCE: Final = Provenance("0123456789abcdef0123456789abcdef01234567", False, EXPORTED)
PROVENANCE_KEYS: Final = {
    "line",
    "business_id",
    "source_table",
    "source_id",
    "commit",
    "uncommitted_changes",
    "exported_at",
    "synthetic",
    "labeller_role",
    "dataset_documents_hashed",
    "dataset_versions",
    "excluded_extractions",
}
HANDOFF_KEYS: Final = PROVENANCE_KEYS | {
    "label",
    "reason",
    "priority",
    "origin",
    "intent",
    "channel",
    "ui_language",
    "count",
    "raised",
    "pressed",
    "resolved_at",
    "message_masked",
    "contamination_checked",
}
DECISION_KEYS: Final = PROVENANCE_KEYS | {
    "extraction_id",
    "document_kind",
    "template_version",
    "prompt_version",
    "rules_version",
    "field",
    "field_status",
    "decision",
    "decided_at",
    "decisions",
    "stored_value",
    "value",
}
NO_DATASET: Final = DatasetHashes(frozenset(), ())
"""An exclusion that hashed nothing (no versions)."""
WRITES: Final = re.compile(r"\b(INSERT|UPDATE|DELETE|TRUNCATE|MERGE)\b", re.IGNORECASE)


def fixture_dataset(root: Path, documents: dict[str, bytes]) -> Path:
    """A temporary `doc_extraction` folder: version `v9.9` with `documents`, a version without a
    `documents/` folder, and a file at the top (both ignored)."""
    dataset = root / DATASET_DIR
    (dataset / "v9.9" / "documents").mkdir(parents=True)
    (dataset / "v0.0").mkdir()
    (dataset / "README.md").write_text("not a document\n", encoding="utf-8")
    (dataset / "v9.9" / "gold.jsonl").write_text("{}\n", encoding="utf-8")  # not in documents/
    for name, content in documents.items():
        (dataset / "v9.9" / "documents" / name).write_bytes(content)
    return dataset


# ── The statements ───────────────────────────────────────────────────────────────────────────


def test_each_statement_names_the_business_once_reads_inside_retention_and_writes_nothing() -> None:
    assert STATEMENTS == (LABELLED_HANDOFFS, CURRENT_DECISIONS)
    for statement in STATEMENTS:
        sql = statement.text
        assert sql.count("business_id = :business_id AND ") == 1, sql
        assert "expires_at > now()" in sql, sql
        assert not WRITES.search(sql), sql
    # Hand-offs: labelled ones, with the labeller's role (never a name), masked text only.
    labelled = LABELLED_HANDOFFS.text
    assert "h.staff_label IS NOT NULL" in labelled and "u.role AS labeller_role" in labelled
    for column in ("display_name", "guidance_shown", "reply"):
        assert column not in labelled
    # Decisions: the latest per field only, never a withdrawn one (the field is undecided).
    assert "NOT EXISTS (SELECT 1 FROM extraction_reviews later" in CURRENT_DECISIONS.text
    assert "(later.decided_at, later.id) > (r.decided_at, r.id)" in CURRENT_DECISIONS.text
    assert "AND r.decision <> 'withdrawn' AND NOT EXISTS" in CURRENT_DECISIONS.text
    assert "display_name" not in CURRENT_DECISIONS.text
    # Provenance (ananya's and noah's PR 3 reviews): the field's count of decisions over all its
    # rows, its stored status, and the hand-off's count, raise and press as metadata.
    assert (
        "(SELECT count(*) FROM extraction_reviews c WHERE c.business_id = r.business_id"
        " AND c.extraction_id = r.extraction_id AND c.field = r.field) AS decisions"
    ) in CURRENT_DECISIONS.text
    assert "f.status AS field_status" in CURRENT_DECISIONS.text
    for column in (
        "h.count AS handoff_count",
        "h.raised_at IS NOT NULL AS raised",
        "h.pressed_at IS NOT NULL AS pressed",
        "h.resolved_at",
    ):
        assert column in labelled, column


async def test_the_read_sends_both_statements_for_the_business() -> None:
    connection = ScriptedConnection([[labelled_row()], [current_decision_row()]])

    found = await read_candidates(as_connection(connection), BUSINESS)

    assert connection.executed == [
        (LABELLED_HANDOFFS.text, {"business_id": BUSINESS}),
        (CURRENT_DECISIONS.text, {"business_id": BUSINESS}),
    ]
    assert (len(found.handoffs), len(found.decisions)) == (1, 1)


# ── Synthetic only ───────────────────────────────────────────────────────────────────────────


def write_manifest(corpus: Path, business_id: str, content: str) -> None:
    folder = corpus / business_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(content, encoding="utf-8")


def test_a_manifest_that_says_synthetic_true_for_its_business_passes(tmp_path: Path) -> None:
    write_manifest(tmp_path, BUSINESS, json.dumps({"business_id": BUSINESS, "synthetic": True}))
    assert is_synthetic(tmp_path, BUSINESS) is True


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"business_id": BUSINESS, "synthetic": False}),
        json.dumps({"business_id": BUSINESS, "synthetic": "true"}),
        json.dumps({"business_id": BUSINESS, "synthetic": 1}),
        json.dumps({"business_id": BUSINESS}),
        json.dumps({"business_id": "sunrise-clinic", "synthetic": True}),
        json.dumps([{"business_id": BUSINESS, "synthetic": True}]),
        "{not json",
    ],
    ids=["false", "a string", "one", "missing", "another business", "a list", "not JSON"],
)
def test_anything_else_is_not_synthetic(tmp_path: Path, content: str) -> None:
    write_manifest(tmp_path, BUSINESS, content)
    assert is_synthetic(tmp_path, BUSINESS) is False


def test_a_missing_or_unreadable_manifest_is_not_synthetic(tmp_path: Path) -> None:
    assert is_synthetic(tmp_path, BUSINESS) is False
    (tmp_path / BUSINESS).mkdir()
    (tmp_path / BUSINESS / "manifest.json").write_bytes(b"\xff\xfe")
    assert is_synthetic(tmp_path, BUSINESS) is False


def test_the_committed_sample_businesses_are_synthetic() -> None:
    from tests.tools.helpers import CORPUS_DIR

    assert is_synthetic(CORPUS_DIR, "paws-and-co") and is_synthetic(CORPUS_DIR, "sunrise-clinic")


# ── The dataset's documents, hashed (a temporary fixture folder) ─────────────────────────────


def test_every_document_file_of_every_version_is_hashed_and_nothing_else(tmp_path: Path) -> None:
    documents = {"a.pdf": b"%PDF fixture a", "a.pdf.txt": b"fixture source a"}
    dataset = fixture_dataset(tmp_path, documents)
    (dataset / "v9.9" / "documents" / "nested").mkdir()
    (dataset / "v9.9" / "documents" / "nested" / "b.pdf").write_bytes(b"%PDF fixture b")

    hashed = dataset_hashes(dataset)

    expected = {
        hashlib.sha256(content).hexdigest() for content in (*documents.values(), b"%PDF fixture b")
    }
    assert hashed.hashes == expected
    assert hashlib.sha256(b"{}\n").hexdigest() not in hashed.hashes  # gold.jsonl: no document
    assert hashlib.sha256(b"not a document\n").hexdigest() not in hashed.hashes
    assert [(v.version, v.documents) for v in hashed.versions] == [("v0.0", 0), ("v9.9", 3)]
    assert hashed.documents == 3


def test_a_large_document_is_hashed_in_chunks(tmp_path: Path) -> None:
    content = bytes(range(256)) * 1024  # 256 KiB: several chunks
    dataset = fixture_dataset(tmp_path, {"big.pdf": content})
    assert dataset_hashes(dataset).hashes == {hashlib.sha256(content).hexdigest()}


def test_an_empty_dataset_hashes_nothing_and_a_missing_one_is_refused(tmp_path: Path) -> None:
    assert dataset_hashes(fixture_dataset(tmp_path, {})).hashes == frozenset()
    with pytest.raises(ExportRefused):
        dataset_hashes(tmp_path / "nowhere")


def test_an_exclusion_that_hashed_nothing_says_so_on_every_line(tmp_path: Path) -> None:
    # noah's PR 3 review: v0.1's slots are empty today, so a document uploaded while it was
    # drafted would pass; the line must show that nothing was hashed, never look like a run
    # that excluded.
    dataset = dataset_hashes(fixture_dataset(tmp_path, {}))
    candidates = Candidates((labelled_row(),), (current_decision_row(),))

    export = build_export(BUSINESS, candidates, dataset=dataset, provenance=PROVENANCE)

    assert (export.documents_hashed, export.excluded_extractions) == (0, 0)
    for line in export.lines:
        assert line["dataset_documents_hashed"] == 0
        assert line["excluded_extractions"] == 0
        assert line["dataset_versions"] == [
            {"version": "v0.0", "documents": 0, "slots_sha256": None},
            {"version": "v9.9", "documents": 0, "slots_sha256": None},
        ]


@pytest.mark.parametrize(
    ("content", "pin"),
    [
        (json.dumps({"slots_sha256": "a" * 64}), "a" * 64),
        (json.dumps({"slots_sha256": "A" * 64}), None),
        (json.dumps({"slots_sha256": 1}), None),
        (json.dumps(["a" * 64]), None),
        ("{not json", None),
    ],
    ids=["a pin", "not lower-case hex", "not text", "not an object", "not JSON"],
)
def test_a_frozen_versions_slots_pin_is_recorded_and_anything_else_is_none(
    tmp_path: Path, content: str, pin: str | None
) -> None:
    dataset = fixture_dataset(tmp_path, {"a.pdf": b"%PDF a"})
    (dataset / "v9.9" / "freeze.json").write_text(content, encoding="utf-8")

    versions = {v.version: v.slots_sha256 for v in dataset_hashes(dataset).versions}

    assert versions == {"v0.0": None, "v9.9": pin}


def test_the_freeze_file_is_extractevals() -> None:
    from vectapilot_api.extracteval.gold import FREEZE_FILE as EXTRACTEVAL_FREEZE_FILE
    from vectapilot_api.staff.export import FREEZE_FILE

    assert FREEZE_FILE == EXTRACTEVAL_FREEZE_FILE


# ── The lines ────────────────────────────────────────────────────────────────────────────────


def test_lines_carry_their_provenance_and_hand_off_lines_only_masked_text() -> None:
    candidates = Candidates(
        (labelled_row(),),
        (current_decision_row(),),
    )

    export = build_export(BUSINESS, candidates, dataset=NO_DATASET, provenance=PROVENANCE)

    assert (export.handoff_lines, export.decision_lines, export.excluded_extractions) == (1, 1, 0)
    handoff, decision = export.lines
    assert set(handoff) == HANDOFF_KEYS and set(decision) == DECISION_KEYS
    # noah: how lossy the label is (count, raise, press) and when each was given; the hand-off
    # text is not checked against any held-out set, and says so.
    assert (handoff["count"], handoff["raised"], handoff["pressed"]) == (2, True, False)
    assert handoff["resolved_at"] == "2026-11-30T11:00:00.123456+00:00"
    assert handoff["contamination_checked"] is False
    # ananya: the field's stored status (a silent error shows as a decision on `accepted`), the
    # count of its decisions, and when the current one was given.
    assert (decision["field_status"], decision["decisions"]) == ("review", 2)
    assert decision["decided_at"] == "2026-11-30T10:00:00.123456+00:00"
    for line in export.lines:
        assert line["business_id"] == BUSINESS
        assert line["synthetic"] is True
        assert line["commit"] == PROVENANCE.commit and line["uncommitted_changes"] is False
        assert line["exported_at"] == "2026-11-30T12:00:00.123456+00:00"
        assert "file_sha256" not in line and DOCUMENT_SHA256 not in json.dumps(line)
    assert (handoff["line"], handoff["source_table"], handoff["labeller_role"]) == (
        HANDOFF_LINE,
        "handoffs",
        "reviewer",
    )
    assert handoff["message_masked"] == "Please call me at [PHONE]"
    assert (decision["line"], decision["source_table"], decision["labeller_role"]) == (
        DECISION_LINE,
        "extraction_reviews",
        "admin",
    )
    assert (decision["stored_value"], decision["value"], decision["decision"]) == (
        "Bella",
        "Bela",
        "corrected",
    )
    assert decision["extraction_id"] == str(EXTRACTION_ID)


def test_an_extraction_of_a_dataset_document_is_left_out_and_counted(tmp_path: Path) -> None:
    document = b"%PDF a dataset document (fixture)"
    dataset = dataset_hashes(fixture_dataset(tmp_path, {"doc-1.pdf": document}))
    matching = hashlib.sha256(document).hexdigest()
    other = UUID(int=7)
    candidates = Candidates(
        (),
        (
            current_decision_row(field="pet_name", file_sha256=matching),
            current_decision_row(field="vaccine", file_sha256=matching),  # same extraction
            current_decision_row(extraction_id=other, id=UUID(int=8)),  # another file
        ),
    )

    export = build_export(BUSINESS, candidates, dataset=dataset, provenance=PROVENANCE)

    assert (export.decision_lines, export.excluded_extractions, export.documents_hashed) == (
        1,
        1,
        1,
    )
    [line] = export.lines
    assert line["extraction_id"] == str(other)
    assert (line["dataset_documents_hashed"], line["excluded_extractions"]) == (1, 1)


def test_a_row_of_another_business_raises_before_any_line() -> None:
    candidates = Candidates((labelled_row(business_id="sunrise-clinic"),), ())
    with pytest.raises(ValueError, match="another business"):
        build_export(BUSINESS, candidates, dataset=NO_DATASET, provenance=PROVENANCE)


def test_a_null_masked_message_stays_null() -> None:
    export = build_export(
        BUSINESS,
        Candidates((labelled_row(message_masked=None),), ()),
        dataset=NO_DATASET,
        provenance=PROVENANCE,
    )
    assert export.lines[0]["message_masked"] is None


# ── The file ─────────────────────────────────────────────────────────────────────────────────


def test_the_file_is_under_the_git_ignored_tmp_folder_named_by_business_and_time(
    tmp_path: Path,
) -> None:
    path = export_path(tmp_path, BUSINESS, EXPORTED)

    assert path == tmp_path / EXPORT_DIR / f"{BUSINESS}-20261130T120000123456Z.jsonl"
    assert EXPORT_DIR.parts[:3] == ("evals", "reports", "tmp")


def test_the_file_is_jsonl_new_and_never_overwritten(tmp_path: Path) -> None:
    path = export_path(tmp_path, BUSINESS, EXPORTED)
    lines: list[dict[str, object]] = [{"b": 2, "a": "క్ష"}, {"c": None}]

    write_export(path, lines)

    assert path.read_text("utf-8") == '{"a": "క్ష", "b": 2}\n{"c": null}\n'
    with pytest.raises(FileExistsError):
        write_export(path, [{"other": 1}])
    assert path.read_text("utf-8").count("\n") == 2  # the first file, unchanged


def test_a_write_that_fails_leaves_no_partial_file(tmp_path: Path) -> None:
    path = export_path(tmp_path, BUSINESS, EXPORTED)

    with pytest.raises(TypeError):
        write_export(path, [{"a": 1}, {"b": object()}])

    assert not path.exists()
