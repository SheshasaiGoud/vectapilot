"""Eval candidates from staff work, for shesha to read (M8 PR 3, part 3b; cut 5; S11, D10 (a)).

`python -m vectapilot_api.staff export-candidates --business <id>` (`cli.py`) writes one JSONL file
into the git-ignored `evals/reports/tmp/` (never into a dataset: "corrections become evals" means
exported candidates, and shesha decides what enters a frozen dataset, the plan's Deviations).
Read as the owner (`VECTAPILOT_MIGRATION_DATABASE_URL`), one business, in one read-only
transaction; each statement names the business itself (the owner skips RLS).

**Two kinds of line** (`line`), each with the same provenance: `business_id`, `source_table`,
`source_id`, `commit` (and whether the tree had `uncommitted_changes`), `exported_at` (UTC),
`synthetic: true`, the labeller's `labeller_role` (`reviewer` or `admin`, never a name; read at
export time, and no command changes a member's role today), and the exclusion's own state below
(`dataset_documents_hashed`, `dataset_versions`, `excluded_extractions`):
- `handoff_label`: a hand-off staff labelled at resolve (§6's escalation label, PR 3a), with its
  reason, priority, origin, intent, channel and UI language, how lossy the label's pairing with
  one message is (`count`: the session's hand-offs on the row, S17; `raised`; `pressed`: the
  customer pressed "talk to a person", §6's recall in production) and when it was labelled
  (`resolved_at`), and **only masked text**: the message as S11's helper stored it
  (`message_masked`, possibly null; after a raise, the raising message). Never the guidance or
  the reply. `contamination_checked: false` (noah's PR 3 review, option (a)): hand-off lines are
  **not** checked against any held-out set (M4's intent eval rows, the frozen red-team suite,
  support_qa's test split); text typed into the widget by hand could come from one. Never copy
  them into an intent, red-team or support_qa dataset without a contamination check first.
- `extraction_decision`: the current decision on one reviewed field (the latest row per field,
  migration 0011; a field whose latest decision is `withdrawn` is undecided and has no line),
  with when it was given (`decided_at`), how many decisions the field has had (`decisions`: a
  field that flip-flopped is a hard one), the field's stored status (`field_status`: a
  `corrected` or `rejected` on an `accepted` or `absent` field is ADR 0017's silent error), the
  document's kind and versions, the stored value and the decision's value. These are document
  values, unmasked: synthetic data only (below). The table keeps the history; the export sends
  the current decision with its count.

**Refused, writing nothing** (the CLI, exit 1): an environment outside local, test and ci (as
every staff command); a business whose corpus manifest (`<corpus>/<id>/manifest.json`) does not
say `"synthetic": true` [proposal: the whole export, not only its decision lines, since every
line carries `synthetic: true`]; no `doc_extraction` dataset folder to hash; git not readable (no
commit to name).

**No test-split leak into a future dataset** (noah): the CLI hashes every file under each version's
`documents/` folder of `evals/datasets/doc_extraction/` (SHA-256, streamed, never printed or
written) and leaves out every decision whose extraction's `file_sha256` is one of them, reporting
only the number of extractions left out. An extraction of a dataset document is the dataset's own
answer key; exported, it could be copied into a later dataset. Its tests use a temporary fixture
folder: agents never open that dataset's `documents/`.

**The exclusion records itself** (noah's PR 3 review): every line carries how many dataset
documents were hashed, the versions hashed (each with its document count and, once frozen, its
`freeze.json`'s `slots_sha256`) and how many extractions were left out, and the CLI prints the
number hashed. Today v0.1's 24 slots are empty, so it hashes 0 documents and excludes nothing; a
line says so instead of looking like a run that did exclude. **Its limit:** the match is on exact
bytes, and only against `documents/` as it is at export time: a re-saved or re-rendered PDF, or a
document uploaded before it was put into `documents/`, passes. Any later import of candidates
into a dataset must re-run the hash check against the documents present then.

**Only rows inside retention** [proposal]: every statement requires the hand-off or the extraction
to be unexpired (`expires_at > now()`), so the export never carries text past its retention, even
before the owner's purge ran.

Nothing here logs; the CLI prints counts and the file's path only.
"""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

DATASET_DIR: Final = Path("evals", "datasets", "doc_extraction")
"""The `doc_extraction` dataset, relative to the repository root; each version's documents are
in `<version>/documents/` (`extracteval.gold.DOCUMENTS_DIR`)."""
DOCUMENTS_DIR: Final = "documents"
EXPORT_DIR: Final = Path("evals", "reports", "tmp", "staff-candidates")
"""Under the git-ignored `evals/reports/tmp/` (`llm_cli.DRY_RUN_REPORTS_DIR`)."""
MANIFEST_FILE: Final = "manifest.json"
FREEZE_FILE: Final = "freeze.json"
"""A frozen version's pins (`extracteval.gold.FREEZE_FILE`; a test checks they agree)."""
SHA256_HEX: Final = re.compile(r"^[0-9a-f]{64}$")
CHUNK: Final = 1 << 16

HANDOFF_LINE: Final = "handoff_label"
DECISION_LINE: Final = "extraction_decision"

LABELLED_HANDOFFS: Final = text(
    "SELECT h.business_id, h.id, h.staff_label, h.reason, h.priority, h.origin, h.intent,"
    " h.channel, h.ui_language, h.message_masked, h.count AS handoff_count,"
    " h.raised_at IS NOT NULL AS raised, h.pressed_at IS NOT NULL AS pressed, h.resolved_at,"
    " u.role AS labeller_role"
    " FROM handoffs h JOIN staff_users u ON u.business_id = h.business_id AND u.id = h.resolved_by"
    " WHERE h.business_id = :business_id AND h.staff_label IS NOT NULL AND h.expires_at > now()"
    " ORDER BY h.resolved_at, h.id"
)
"""Every labelled hand-off inside retention (a label exists only on a resolved row, 0009)."""
CURRENT_DECISIONS: Final = text(
    "SELECT r.business_id, r.id, r.extraction_id, r.field, r.decision, r.value, r.decided_at,"
    " (SELECT count(*) FROM extraction_reviews c WHERE c.business_id = r.business_id"
    " AND c.extraction_id = r.extraction_id AND c.field = r.field) AS decisions,"
    " f.status AS field_status, f.value #>> '{}' AS stored_value, e.kind, e.template_version,"
    " e.prompt_version, e.rules_version, e.file_sha256, u.role AS labeller_role"
    " FROM extraction_reviews r"
    " JOIN extraction_fields f ON f.business_id = r.business_id"
    " AND f.extraction_id = r.extraction_id AND f.field = r.field"
    " JOIN extractions e ON e.business_id = r.business_id AND e.id = r.extraction_id"
    " JOIN staff_users u ON u.business_id = r.business_id AND u.id = r.decided_by"
    " WHERE r.business_id = :business_id AND e.expires_at > now() AND r.decision <> 'withdrawn'"
    " AND NOT EXISTS (SELECT 1 FROM extraction_reviews later"
    " WHERE later.business_id = r.business_id AND later.extraction_id = r.extraction_id"
    " AND later.field = r.field AND (later.decided_at, later.id) > (r.decided_at, r.id))"
    " ORDER BY e.created_at, r.extraction_id, r.field"
)
"""Each reviewed field's latest decision unless it is `withdrawn`, with the field's number of
decisions, inside retention (migration 0011: append-only). The file's hash is read for the
exclusion only, never written into a line."""
STATEMENTS: Final = (LABELLED_HANDOFFS, CURRENT_DECISIONS)
"""Every statement the export sends; each names `:business_id` once (a test checks)."""


class ExportRefused(RuntimeError):
    """The export may not run (module docstring). Fixed text, never a value."""


@dataclass(frozen=True)
class Candidates:
    """What the owner's read returned: the rows, as the statements select them."""

    handoffs: tuple[Any, ...]
    decisions: tuple[Any, ...]


@dataclass(frozen=True)
class Provenance:
    """What every line carries besides its row (module docstring)."""

    commit: str
    uncommitted_changes: bool
    exported_at: datetime


@dataclass(frozen=True)
class VersionHashed:
    """One `doc_extraction` version as the exclusion saw it."""

    version: str
    documents: int
    slots_sha256: str | None
    """`freeze.json`'s pin of the version's slots, or None while it is not frozen."""


@dataclass(frozen=True)
class DatasetHashes:
    """What the exclusion hashed: the documents' SHA-256 and, per version, how many."""

    hashes: frozenset[str]
    versions: tuple[VersionHashed, ...]

    @property
    def documents(self) -> int:
        """Every document file hashed (two files with the same bytes count twice)."""
        return sum(version.documents for version in self.versions)


@dataclass(frozen=True)
class Export:
    """The lines to write, how many extractions were left out and how many documents hashed."""

    lines: tuple[Mapping[str, object], ...]
    handoff_lines: int
    decision_lines: int
    excluded_extractions: int
    documents_hashed: int


async def read_candidates(connection: AsyncConnection, business_id: str) -> Candidates:
    """Both statements for `business_id` on `connection` (the owner's, inside the business's
    transaction)."""
    params = {"business_id": business_id}
    handoffs = (await connection.execute(LABELLED_HANDOFFS, params)).all()
    decisions = (await connection.execute(CURRENT_DECISIONS, params)).all()
    return Candidates(tuple(handoffs), tuple(decisions))


def is_synthetic(corpus_dir: Path, business_id: str) -> bool:
    """Whether `<corpus_dir>/<business_id>/manifest.json` names this business and says
    `"synthetic": true`. Anything else (missing, unreadable, not JSON, another business, any
    other value) is False: the export fails closed."""
    path = corpus_dir / business_id / MANIFEST_FILE
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    return (
        isinstance(data, dict)
        and data.get("business_id") == business_id
        and data.get("synthetic") is True
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def frozen_slots(version: Path) -> str | None:
    """`<version>/freeze.json`'s `slots_sha256`, or None (no freeze yet, or anything else: it
    is a record of what was hashed, never a reason to refuse)."""
    try:
        data = json.loads((version / FREEZE_FILE).read_text("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    pin = data.get("slots_sha256") if isinstance(data, dict) else None
    return pin if isinstance(pin, str) and SHA256_HEX.fullmatch(pin) else None


def dataset_hashes(dataset_dir: Path) -> DatasetHashes:
    """The SHA-256 of every regular file in each version's `documents/` folder under
    `dataset_dir` (module docstring): hashed, never printed or kept, and per version how many.
    `ExportRefused` when `dataset_dir` is not a folder (fail closed: an exclusion that cannot run
    is no exclusion)."""
    if not dataset_dir.is_dir():
        raise ExportRefused("the doc_extraction dataset folder is missing: nothing to exclude by")
    hashes: set[str] = set()
    versions: list[VersionHashed] = []
    for version in sorted(dataset_dir.iterdir()):
        if not version.is_dir():
            continue
        documents = version / DOCUMENTS_DIR
        files = sorted(e for e in documents.rglob("*") if e.is_file()) if documents.is_dir() else []
        hashes.update(_sha256(entry) for entry in files)
        versions.append(VersionHashed(version.name, len(files), frozen_slots(version)))
    return DatasetHashes(frozenset(hashes), tuple(versions))


@dataclass(frozen=True)
class Exclusion:
    """The exclusion's own state, on every line (module docstring)."""

    dataset: DatasetHashes
    excluded_extractions: int

    def fields(self) -> dict[str, object]:
        return {
            "dataset_documents_hashed": self.dataset.documents,
            "dataset_versions": [
                {
                    "version": version.version,
                    "documents": version.documents,
                    "slots_sha256": version.slots_sha256,
                }
                for version in self.dataset.versions
            ],
            "excluded_extractions": self.excluded_extractions,
        }


def _base(row: Any, table: str, provenance: Provenance, exclusion: Exclusion) -> dict[str, object]:
    return {
        "business_id": row.business_id,
        "source_table": table,
        "source_id": str(row.id),
        "commit": provenance.commit,
        "uncommitted_changes": provenance.uncommitted_changes,
        "exported_at": provenance.exported_at.isoformat(),
        "synthetic": True,
        "labeller_role": row.labeller_role,
        **exclusion.fields(),
    }


def handoff_line(row: Any, provenance: Provenance, exclusion: Exclusion) -> dict[str, object]:
    """One labelled hand-off: its metadata and its masked message only (module docstring)."""
    return {
        "line": HANDOFF_LINE,
        **_base(row, "handoffs", provenance, exclusion),
        "label": row.staff_label,
        "reason": row.reason,
        "priority": row.priority,
        "origin": row.origin,
        "intent": row.intent,
        "channel": row.channel,
        "ui_language": row.ui_language,
        "count": row.handoff_count,
        "raised": row.raised,
        "pressed": row.pressed,
        "resolved_at": row.resolved_at.isoformat(),
        "message_masked": row.message_masked,
        "contamination_checked": False,
    }


def decision_line(row: Any, provenance: Provenance, exclusion: Exclusion) -> dict[str, object]:
    """One reviewed field's current decision (module docstring); never the file's hash."""
    return {
        "line": DECISION_LINE,
        **_base(row, "extraction_reviews", provenance, exclusion),
        "extraction_id": str(row.extraction_id),
        "document_kind": row.kind,
        "template_version": row.template_version,
        "prompt_version": row.prompt_version,
        "rules_version": row.rules_version,
        "field": row.field,
        "field_status": row.field_status,
        "decision": row.decision,
        "decided_at": row.decided_at.isoformat(),
        "decisions": row.decisions,
        "stored_value": row.stored_value,
        "value": row.value,
    }


def build_export(
    business_id: str,
    candidates: Candidates,
    *,
    dataset: DatasetHashes,
    provenance: Provenance,
) -> Export:
    """The lines for `business_id`: every labelled hand-off, then every current decision whose
    extraction's file is not a dataset document, each with the exclusion's state. A row of
    another business is a bug (the statements name the business) and raises before anything is
    built."""
    rows: Sequence[Any] = (*candidates.handoffs, *candidates.decisions)
    if any(row.business_id != business_id for row in rows):
        raise ValueError("a candidate row belongs to another business")
    kept = [row for row in candidates.decisions if row.file_sha256 not in dataset.hashes]
    left_out: set[UUID] = {
        row.extraction_id for row in candidates.decisions if row.file_sha256 in dataset.hashes
    }
    exclusion = Exclusion(dataset, len(left_out))
    lines = (
        *(handoff_line(row, provenance, exclusion) for row in candidates.handoffs),
        *(decision_line(row, provenance, exclusion) for row in kept),
    )
    return Export(lines, len(candidates.handoffs), len(kept), len(left_out), dataset.documents)


def export_path(root: Path, business_id: str, exported_at: datetime) -> Path:
    """`<root>/evals/reports/tmp/staff-candidates/<business>-<UTC time>.jsonl`."""
    stamp = exported_at.strftime("%Y%m%dT%H%M%S%fZ")
    return root / EXPORT_DIR / f"{business_id}-{stamp}.jsonl"


def write_export(path: Path, lines: Iterable[Mapping[str, object]]) -> None:
    """The lines as JSONL, in a new file (an existing one is never overwritten:
    `FileExistsError`); a write that fails leaves no partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            for line in lines:
                handle.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
    except FileExistsError:
        raise
    except BaseException:
        path.unlink(missing_ok=True)
        raise
