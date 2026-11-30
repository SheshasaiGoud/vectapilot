"""The actions view without a database (M8 PR 3, part 3a; leo's target; ADR 0016 W2, W3, W6):
only the plan's fields, the state as the query derives it, the typed result and failure, and the
summary re-rendered by each tool's fixed template from typed columns, with ticket text through
S11's helper, or None. Over `ScriptedConnection` with Paws & Co's committed `tools.json`."""

from collections.abc import Mapping
from dataclasses import fields
from typing import Any, Final
from uuid import UUID

import pytest

from tests.auth.fakes import BUSINESS, OTHER, ScriptedConnection, as_connection
from tests.staff.rows import action_row, slot_row
from tests.tools.helpers import SANDBOX_DIR
from vectapilot_api.actions.confirm import LOCK_ACTION
from vectapilot_api.auth.store import customer_ref_for
from vectapilot_api.staff import actions
from vectapilot_api.staff.actions import (
    ACTIONS,
    ACTIONS_MAX,
    BOOKING_SLOT,
    SLOT,
    ActionState,
    ActionView,
    action_views,
)
from vectapilot_api.tools.book import BookOutput
from vectapilot_api.tools.config import TICKET_SUMMARY_MAX, ToolsConfig
from vectapilot_api.tools.files import load_tools_dir
from vectapilot_api.tools.types import WriteFailure

pytestmark = pytest.mark.anyio

CUSTOMER: Final = customer_ref_for(UUID("c0570000-0000-4000-8000-0000000000c1"))
PLAN_FIELDS: Final = {
    "tool",
    "state",
    "created_at",
    "expires_at",
    "confirmed_at",
    "finished_at",
    "failure_reason",
    "result",
    "summary",
}
"""The plan's list (PR 3, "The actions view"), and nothing else."""


@pytest.fixture(scope="module")
def config() -> ToolsConfig:
    return load_tools_dir(SANDBOX_DIR)[BUSINESS].config


async def view(
    script: list[Any], config: ToolsConfig | None
) -> tuple[tuple[ActionView, ...], ScriptedConnection]:
    connection = ScriptedConnection(script)
    found = await action_views(as_connection(connection), BUSINESS, CUSTOMER, config=config)
    return found, connection


def test_the_view_holds_exactly_the_plans_fields() -> None:
    assert {field.name for field in fields(ActionView)} == PLAN_FIELDS
    selected = ACTIONS.text.split(" FROM ")[0]
    for forbidden in ("confirm_token_sha256", "customer_ref", "trace_id", " id,", " status,"):
        assert forbidden not in selected, forbidden
    # The arguments are read to render the summary, and stay in `ActionRow` (never a view field).
    assert "arguments" in selected and "arguments" not in PLAN_FIELDS


def test_the_query_derives_expired_by_the_database_clock() -> None:
    # W6: the state comes from the query, never from the API's clock, read when the row is, as
    # confirm's `LOCK_ACTION` (leo's PR 3 review), never the transaction's start (`now()`).
    assert "WHEN expires_at <= clock_timestamp() THEN 'expired'" in ACTIONS.text
    assert "expires_at <= clock_timestamp() AS expired" in LOCK_ACTION.text  # the same line
    assert "now()" not in ACTIONS.text
    assert "business_id = :business_id AND customer_ref = :customer_ref" in ACTIONS.text
    assert "label" not in SLOT.text and "label" not in BOOKING_SLOT.text  # typed columns only


async def test_a_ticket_is_rendered_by_its_template_with_its_text_masked(
    config: ToolsConfig,
) -> None:
    arguments = {"category": "other", "summary": "Call me on 9876543210 about Bella"}
    [found], connection = await view([[action_row(arguments=arguments)]], config)

    [(statement, params)] = connection.executed
    assert statement == ACTIONS.text
    assert params == {"business_id": BUSINESS, "customer_ref": CUSTOMER, "limit": ACTIONS_MAX}
    assert found.state is ActionState.PENDING and found.result is None
    assert found.summary is not None
    assert found.summary.startswith("Send a message to staff (Something else).\n")
    assert "Your message to staff:" in found.summary
    assert "9876543210" not in found.summary  # S11's helper ran on the ticket text
    assert "Bella" in found.summary


@pytest.mark.parametrize(
    "arguments",
    [
        {"category": "unknown_category", "summary": "hello"},
        {"category": "other"},
        {"category": "other", "summary": "hello", "extra": "x"},
    ],
    ids=["a category the business lacks", "a missing summary", "an extra argument"],
)
async def test_a_ticket_that_cannot_be_rendered_exactly_has_no_summary(
    config: ToolsConfig, arguments: Mapping[str, object]
) -> None:
    [found], _ = await view([[action_row(arguments=arguments)]], config)
    assert found.summary is None


async def test_masking_that_fails_leaves_no_summary(
    config: ToolsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(actions, "mask_at_rest", lambda raw: None)
    [found], _ = await view([[action_row()]], config)
    assert found.summary is None


async def test_a_masked_text_over_the_templates_bound_leaves_no_summary(
    config: ToolsConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    too_long = "x" * (2 * TICKET_SUMMARY_MAX + 1)  # with its quotes, over `TicketFields.quoted`
    monkeypatch.setattr(actions, "mask_at_rest", lambda raw: too_long)
    [found], _ = await view([[action_row()]], config)
    assert found.summary is None


async def test_an_executed_booking_shows_its_typed_result_and_its_slot(
    config: ToolsConfig,
) -> None:
    row = action_row(
        tool="book",
        arguments={"slot_id": "S-17"},
        state="executed",
        result={"booking_id": "B-9", "slot_id": "S-17"},
    )
    [found], connection = await view([[row], [slot_row()]], config)

    assert found.state is ActionState.EXECUTED
    assert found.result == BookOutput(booking_id="B-9", slot_id="S-17")
    assert found.summary == (
        "Book Vaccinations on Tuesday 1 December 2026 at 09:30 (15 minutes, Asia/Kolkata),"
        " slot S-17."
    )
    assert connection.executed[1] == (SLOT.text, {"business_id": BUSINESS, "slot_id": "S-17"})


@pytest.mark.parametrize(
    "slots",
    [[], [slot_row(), slot_row()], [slot_row(business_id=OTHER)], [slot_row(service="surgery")]],
    ids=["gone", "two rows", "another business's row", "a service the business lacks"],
)
async def test_a_booking_whose_slot_cannot_be_read_exactly_has_no_summary(
    config: ToolsConfig, slots: list[object]
) -> None:
    row = action_row(tool="book", arguments={"slot_id": "S-17"})
    [found], _ = await view([[row], slots], config)
    assert found.summary is None


async def test_a_reschedule_reads_the_sessions_booking_and_the_new_slot(
    config: ToolsConfig,
) -> None:
    row = action_row(tool="reschedule", arguments={"booking_id": "B-9", "new_slot_id": "S-18"})
    old = slot_row(id="S-17")
    new = slot_row(id="S-18", service="grooming", duration_minutes=30)
    [found], connection = await view([[row], [old], [new]], config)

    assert found.summary == (
        "Move booking B-9 from Vaccinations on Tuesday 1 December 2026 at 09:30 to Grooming on"
        " Tuesday 1 December 2026 at 09:30 (30 minutes, Asia/Kolkata), slot S-18."
    )
    assert connection.executed[1] == (
        BOOKING_SLOT.text,
        {"business_id": BUSINESS, "customer_ref": CUSTOMER, "booking_id": "B-9"},
    )


@pytest.mark.parametrize("missing", ["old", "new"])
async def test_a_reschedule_with_a_slot_gone_has_no_summary(
    config: ToolsConfig, missing: str
) -> None:
    row = action_row(tool="reschedule", arguments={"booking_id": "B-9", "new_slot_id": "S-18"})
    old = [] if missing == "old" else [slot_row()]
    new = [] if missing == "new" else [slot_row(id="S-18")]
    [found], _ = await view([[row], old, new], config)
    assert found.summary is None


async def test_without_a_tool_configuration_there_is_no_summary_and_no_slot_read() -> None:
    row = action_row(tool="book", arguments={"slot_id": "S-17"})
    [found], connection = await view([[row]], None)
    assert found.summary is None and len(connection.executed) == 1


@pytest.mark.parametrize(
    ("changes", "failure", "result"),
    [
        (
            {"state": "failed", "failure_reason": "slot_unavailable"},
            WriteFailure.SLOT_UNAVAILABLE,
            None,
        ),
        ({"state": "failed", "failure_reason": "not_a_known_reason"}, None, None),
        ({"state": "executed", "result": {"ticket": "not the output"}}, None, None),
        ({"state": "expired", "result": {"ticket_id": str(UUID(int=7))}}, None, None),
    ],
    ids=["a typed failure", "an unknown failure", "a result that does not validate", "expired"],
)
async def test_failures_and_results_are_typed_or_absent(
    config: ToolsConfig, changes: dict[str, object], failure: WriteFailure | None, result: object
) -> None:
    [found], _ = await view([[action_row(**changes)]], config)
    assert (found.failure_reason, found.result) == (failure, result)


async def test_an_executed_ticket_result_is_its_output_model(config: ToolsConfig) -> None:
    ticket = UUID(int=7)
    row = action_row(state="executed", result={"ticket_id": str(ticket)})
    [found], _ = await view([[row]], config)
    assert found.result is not None and found.result.model_dump() == {"ticket_id": ticket}


async def test_a_read_tool_is_never_rendered(config: ToolsConfig) -> None:
    # Migration 0006's CHECK keeps read tools out of `pending_actions`; if one ever appeared it
    # would render nothing.
    row = action_row(tool="check_slots", arguments={})
    [found], _ = await view([[row]], config)
    assert found.summary is None


def test_a_finished_action_keeps_its_stored_state_after_it_expires() -> None:
    # Mutation probe A04: the stored outcome wins over the clock; only a still-pending action
    # reads `expired`.
    assert (
        " CASE WHEN status = 'executed' THEN 'executed'"
        " WHEN status = 'failed' THEN 'failed'"
        " WHEN expires_at <= clock_timestamp() THEN 'expired'"
        " ELSE 'pending' END AS state"
    ) in ACTIONS.text


def test_the_view_reads_the_newest_fifty() -> None:
    # Mutation probes A06/A12: the bound keeps the newest actions (PR 3's [proposal]).
    assert ACTIONS.text.endswith(" ORDER BY created_at DESC, id DESC LIMIT :limit")
    assert ACTIONS_MAX == 50


def test_a_reschedule_reads_only_the_sessions_own_booking() -> None:
    # Mutation probe A08: the old slot comes from this session's booking (S4's customer_ref),
    # never another customer's booking with the same id in the business.
    assert (
        " WHERE b.business_id = :business_id AND b.customer_ref = :customer_ref"
        " AND b.id = :booking_id"
    ) in BOOKING_SLOT.text
