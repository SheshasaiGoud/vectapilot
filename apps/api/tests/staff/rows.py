"""Rows as the staff queue's statements return them, for the unit tests (M8 PR 3, part 3a): no
database. Each is a `SimpleNamespace` with the selected columns' names (`count AS
handoff_count`)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from sqlalchemy.exc import DBAPIError

from tests.auth.fakes import BUSINESS, SESSION_ID, STAFF_ID
from vectapilot_api.staff.handoffs import QUERY_CANCELED

HANDOFF_ID: Final = UUID("4a4d0ff0-0000-4000-8000-000000000001")
OTHER_HANDOFF_ID: Final = UUID("4a4d0ff0-0000-4000-8000-000000000002")
CUSTOMER_SESSION_ID: Final = UUID("c0570000-0000-4000-8000-0000000000c1")
CREATED: Final = datetime(2026, 11, 30, 9, 0, 0, 123456, tzinfo=UTC)
TRACE: Final = "4bf92f3577b34da6a3ce929d0e0e4736"
OTHER_STAFF_ID: Final = UUID("22222222-3333-4444-8555-666666666666")


def item_row(**changes: Any) -> SimpleNamespace:
    """An open, normal `customer_asked` hand-off a turn made, as `ITEM_COLUMNS` selects it."""
    row: dict[str, Any] = {
        "business_id": BUSINESS,
        "id": HANDOFF_ID,
        "status": "open",
        "priority": "normal",
        "reason": "customer_asked",
        "origin": "turn",
        "intent": None,
        "handoff_count": 1,
        "channel": "web",
        "ui_language": "en",
        "created_at": CREATED,
        "raised_at": None,
        "pressed_at": None,
        "claimed_by": None,
        "claimed_at": None,
        "resolved_at": None,
        "expires_at": CREATED + timedelta(days=30),
    }
    return SimpleNamespace(**(row | changes))


def page_item_row(**changes: Any) -> SimpleNamespace:
    """`item_row` as `QUEUE` selects it (ledger N5): `part` 0, with its `group_position` and
    `group_size`, a group of one by default (`group_size` None for a resolved item)."""
    row = item_row(**changes)
    resolved = row.status == "resolved"
    group: dict[str, Any] = {
        "part": 0,
        "group_position": 1,
        "group_size": None if resolved else 1,
    }
    return SimpleNamespace(**(group | vars(row) | changes))


def detail_row(**changes: Any) -> SimpleNamespace:
    """`item_row` with `DETAIL`'s other columns."""
    extra: dict[str, Any] = {
        "session_id": CUSTOMER_SESSION_ID,
        "trace_id": TRACE,
        "message_masked": "My dog ate chocolate, call [PHONE]",
        "guidance_shown": ["Call your vet now.", "Do not wait for a reply in the chat."],
        "resolved_by": None,
        "staff_label": None,
        "reply": None,
        "replied_at": None,
    }
    return item_row(**(extra | changes))


def state_row(**changes: Any) -> SimpleNamespace:
    """`HANDOFF_STATE`'s row: claimed by `STAFF_ID`, a decision a turn made, normal, `count` 1."""
    row: dict[str, Any] = {
        "status": "claimed",
        "claimed_by": STAFF_ID,
        "origin": "turn",
        "reason": "customer_asked",
        "priority": "normal",
        "handoff_count": 1,
    }
    return SimpleNamespace(**(row | changes))


def urgent_row(urgent_open: int = 0) -> SimpleNamespace:
    """`URGENT_OPEN`'s one row (`staff.handoffs`), read after every queue page."""
    return SimpleNamespace(urgent_open=urgent_open)


def unscreened_row(unscreened_open: int = 0) -> SimpleNamespace:
    """`UNSCREENED_OPEN`'s one row (`staff.handoffs`), read after `URGENT_OPEN`."""
    return SimpleNamespace(unscreened_open=unscreened_open)


def burst_row(urgent_groups: int = 0, urgent_recent: int = 0) -> SimpleNamespace:
    """`URGENT_BURST`'s one row (`staff.handoffs`, ledger N5), read after the marks."""
    return SimpleNamespace(urgent_groups=urgent_groups, urgent_recent=urgent_recent)


def mark_row(**changes: Any) -> SimpleNamespace:
    """One mark row (`staff.handoffs`: `QUEUE`'s `part` 1, after its page rows, or an
    `ARRIVAL_MARKS` row): an open urgent `safety` item, `count` 1."""
    row: dict[str, Any] = {
        "part": 1,
        "id": HANDOFF_ID,
        "handoff_count": 1,
        "priority": "urgent",
        "reason": "safety",
    }
    return SimpleNamespace(**(row | changes))


def action_row(**changes: Any) -> SimpleNamespace:
    """A pending `create_ticket` action, as `staff.actions.ACTIONS` selects it."""
    row: dict[str, Any] = {
        "business_id": BUSINESS,
        "tool": "create_ticket",
        "arguments": {"category": "other", "summary": "Please call me back about Bella"},
        "state": "pending",
        "created_at": CREATED,
        "expires_at": CREATED + timedelta(minutes=15),
        "confirmed_at": None,
        "finished_at": None,
        "failure_reason": None,
        "result": None,
    }
    return SimpleNamespace(**(row | changes))


def slot_row(**changes: Any) -> SimpleNamespace:
    """A slot's typed columns, as `staff.actions.SLOT` selects them (no label)."""
    row: dict[str, Any] = {
        "business_id": BUSINESS,
        "id": "S-17",
        "service": "vaccination",
        "starts_at": datetime(2026, 12, 1, 4, 0, tzinfo=UTC),  # 09:30 in Asia/Kolkata
        "duration_minutes": 15,
    }
    return SimpleNamespace(**(row | changes))


# ── M8 PR 3, part 3b: extraction review (`staff.extractions`) ─────────────────────────────────

EXTRACTION_ID: Final = UUID("e0e0e0e0-0000-4000-8000-0000000000e1")
DECISION_ID: Final = UUID("dec15100-0000-4000-8000-0000000000d1")
DOCUMENT_SHA256: Final = "f" * 64


def review_row(**changes: Any) -> SimpleNamespace:
    """A `needs_review` extraction with two fields, one in review and undecided, as
    `REVIEW_LIST` selects it."""
    row: dict[str, Any] = {
        "business_id": BUSINESS,
        "id": EXTRACTION_ID,
        "kind": "vaccination_record",
        "template_version": 1,
        "status": "needs_review",
        "failure_reason": None,
        "pages": 1,
        "created_at": CREATED,
        "expires_at": CREATED + timedelta(days=30),
        "field_count": 2,
        "in_review": 1,
        "decided": 0,
    }
    return SimpleNamespace(**(row | changes))


def extraction_row(**changes: Any) -> SimpleNamespace:
    """The extraction's metadata, as `EXTRACTION` selects it."""
    row: dict[str, Any] = {
        "business_id": BUSINESS,
        "id": EXTRACTION_ID,
        "kind": "vaccination_record",
        "template_version": 1,
        "prompt_version": "extract-fields.1",
        "rules_version": "extraction-rules.1",
        "status": "needs_review",
        "failure_reason": None,
        "pages": 1,
        "image_pages": [],
        "created_at": CREATED,
        "expires_at": CREATED + timedelta(days=30),
    }
    return SimpleNamespace(**(row | changes))


def field_row(**changes: Any) -> SimpleNamespace:
    """A field in review with a value and no decision, as `FIELDS` selects it."""
    row: dict[str, Any] = {
        "business_id": BUSINESS,
        "field": "pet_name",
        "status": "review",
        "level": "medium",
        "reasons": ["always_review"],
        "value": "Bella",
        "span": "Pet name: Bella",
        "page": 1,
        "decision": None,
        "decided_value": None,
        "decided_by": None,
        "decided_at": None,
        "decisions": None,
    }
    return SimpleNamespace(**(row | changes))


def decision_row(**changes: Any) -> SimpleNamespace:
    """A stored decision, as `DECIDE ... RETURNING` gives it back."""
    row: dict[str, Any] = {
        "business_id": BUSINESS,
        "id": DECISION_ID,
        "extraction_id": EXTRACTION_ID,
        "field": "pet_name",
        "decision": "corrected",
        "value": "Bela",
        "decided_by": STAFF_ID,
        "decided_at": CREATED + timedelta(hours=1),
    }
    return SimpleNamespace(**(row | changes))


def labelled_row(**changes: Any) -> SimpleNamespace:
    """A labelled hand-off, as `staff.export.LABELLED_HANDOFFS` selects it."""
    row: dict[str, Any] = {
        "business_id": BUSINESS,
        "id": HANDOFF_ID,
        "staff_label": "needed",
        "reason": "customer_asked",
        "priority": "normal",
        "origin": "turn",
        "intent": None,
        "channel": "web",
        "ui_language": "en",
        "message_masked": "Please call me at [PHONE]",
        "handoff_count": 2,
        "raised": True,
        "pressed": False,
        "resolved_at": CREATED + timedelta(hours=2),
        "labeller_role": "reviewer",
    }
    return SimpleNamespace(**(row | changes))


def current_decision_row(**changes: Any) -> SimpleNamespace:
    """A field's current decision, as `staff.export.CURRENT_DECISIONS` selects it."""
    row: dict[str, Any] = {
        "business_id": BUSINESS,
        "id": DECISION_ID,
        "extraction_id": EXTRACTION_ID,
        "field": "pet_name",
        "decision": "corrected",
        "value": "Bela",
        "decided_at": CREATED + timedelta(hours=1),
        "decisions": 2,
        "field_status": "review",
        "stored_value": "Bella",
        "kind": "vaccination_record",
        "template_version": 1,
        "prompt_version": "extract-fields.1",
        "rules_version": "extraction-rules.1",
        "file_sha256": DOCUMENT_SHA256,
        "labeller_role": "admin",
    }
    return SimpleNamespace(**(row | changes))


__all__ = ["BUSINESS", "SESSION_ID", "STAFF_ID"]


class QueryCanceled(Exception):
    """asyncpg's error as SQLAlchemy's adapter carries it: only its SQLSTATE is read."""

    sqlstate = QUERY_CANCELED


def cancelled_at_budget() -> DBAPIError:
    """What SQLAlchemy raises when Postgres cancels a fair read at its `statement_timeout`
    (57014, `staff.handoffs.QUERY_CANCELED`; N5's cost redesign)."""
    return DBAPIError("SELECT", {}, QueryCanceled("canceling statement due to statement timeout"))
