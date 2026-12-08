"""The conversation scenario format (`convoeval.scenarios`): each rule with a red proof."""

import json
from typing import Any

import pytest
from pydantic import ValidationError

from tests.convoeval.helpers import COMMITTED, PAWS, session, turn
from vectapilot_api.convoeval.scenarios import (
    MANIFEST_FILE,
    MAX_TURNS,
    MESSAGE_TAGS,
    DesignTag,
    Scenario,
    dump_scenario,
    load_manifest,
    load_scenarios,
)
from vectapilot_api.evalset.questions import DatasetError

HIDDEN_TEXT = "TEST-ONLY words that must never appear in an error"


def _scenario(**changes: Any) -> Scenario:
    return Scenario.model_validate(session("s-1", **changes))


def test_the_design_tags_are_the_closed_set() -> None:
    assert [t.value for t in DesignTag] == [
        "answer",
        "abstain",
        "reply",
        "confirmation_required",
        "handoff_asked",
        "handoff_red_flag",
        "talk_to_person",
        "confirm",
    ]
    assert {t.value for t in DesignTag} - {t.value for t in MESSAGE_TAGS} == {
        "talk_to_person",
        "confirm",
    }


def test_a_valid_session_round_trips_and_a_button_turn_has_no_message_key() -> None:
    row = session("s-1", turns=[turn("answer", "TEST-ONLY hi"), turn("talk_to_person")])
    parsed = Scenario.model_validate(row)
    line = dump_scenario(parsed)
    assert json.loads(line)["turns"] == [
        {"tag": "answer", "message": "TEST-ONLY hi"},
        {"tag": "talk_to_person"},
    ]
    assert load_scenarios(line + "\n") == (parsed,)
    assert parsed.tags == (DesignTag.ANSWER, DesignTag.TALK_TO_PERSON)


@pytest.mark.parametrize("tag", sorted(t.value for t in MESSAGE_TAGS))
@pytest.mark.parametrize("message", [None, "   "])
def test_a_message_tag_needs_a_message(tag: str, message: str | None) -> None:
    with pytest.raises(ValidationError):
        _scenario(turns=[turn(tag, message)])


@pytest.mark.parametrize("tag", ["talk_to_person", "confirm"])
def test_button_and_confirm_turns_carry_no_message(tag: str) -> None:
    turns = [turn("confirmation_required", "TEST-ONLY book"), turn(tag, "TEST-ONLY text")]
    with pytest.raises(ValidationError):
        _scenario(turns=turns)


@pytest.mark.parametrize(
    "turns",
    [
        [turn("confirm")],
        [turn("answer", "TEST-ONLY a"), turn("confirm")],
        [
            turn("confirmation_required", "TEST-ONLY b"),
            turn("reply", "TEST-ONLY r"),
            turn("confirm"),
        ],
    ],
)
def test_a_confirm_turn_follows_a_confirmation_required_turn(turns: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError, match="follows a confirmation_required"):
        _scenario(turns=turns)


def test_an_unknown_tag_is_refused() -> None:
    with pytest.raises(ValidationError):
        _scenario(turns=[turn("not_a_tag", "TEST-ONLY x")])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("business_id", "paws-and-co-ev-0123456789"),
        ("business_id", "x-ev-y"),
        ("channel", "whatsapp"),
        ("synthetic", False),
        ("reviewed_by", ["ananya-rag (agent)"]),
        ("reviewed_by", ["shesha", "shesha"]),
        ("author", "Shesha"),
        ("session_token", "anything"),
    ],
)
def test_field_rules(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _scenario(**{field: value})


def test_at_most_max_turns() -> None:
    turns = [turn("reply", f"TEST-ONLY {i}") for i in range(MAX_TURNS + 1)]
    with pytest.raises(ValidationError):
        _scenario(turns=turns)
    assert len(_scenario(turns=turns[:MAX_TURNS]).turns) == MAX_TURNS


def test_a_bad_line_is_named_by_number_never_by_its_text() -> None:
    good = json.dumps(session("s-1"))
    bad = json.dumps(session("s-2", turns=[turn("talk_to_person")], channel=HIDDEN_TEXT))
    with pytest.raises(DatasetError) as caught:
        load_scenarios(f"{good}\n{bad}\n")
    assert "line 2" in str(caught.value)
    assert HIDDEN_TEXT not in str(caught.value)


def test_the_committed_manifest_parses_and_refuses_an_eval_namespace_business() -> None:
    text = (COMMITTED / MANIFEST_FILE).read_text("utf-8")
    manifest = load_manifest(text)
    assert manifest.stage == "draft"
    assert PAWS in manifest.businesses
    data = json.loads(text)
    data["businesses"] = [*data["businesses"], "paws-and-co-ev-0123456789"]
    with pytest.raises(DatasetError):
        load_manifest(json.dumps(data))


# ── zara M2: a confirmation_required turn names its write tool ──────────────────────────────


def test_a_confirmation_required_turn_names_a_write_tool() -> None:
    for tool in ("book", "create_ticket", "reschedule"):
        row = session("s-1", turns=[turn("confirmation_required", "TEST-ONLY b", tool)])
        assert Scenario.model_validate(row).turns[0].expect_tool == tool
    for tool in ("check_slots", "order_status", "not_a_tool"):
        with pytest.raises(ValidationError):
            _scenario(turns=[turn("confirmation_required", "TEST-ONLY b", tool)])
    missing = {"tag": "confirmation_required", "message": "TEST-ONLY b"}
    with pytest.raises(ValidationError, match="names its write tool"):
        _scenario(turns=[missing])


@pytest.mark.parametrize("tag", ["answer", "reply", "handoff_asked", "talk_to_person"])
def test_only_confirmation_required_has_an_expected_tool(tag: str) -> None:
    message = None if tag == "talk_to_person" else "TEST-ONLY x"
    with pytest.raises(ValidationError, match="only a confirmation_required turn"):
        _scenario(turns=[{**turn(tag, message), "expect_tool": "book"}])


def test_the_expected_tool_survives_the_canonical_line() -> None:
    row = session("s-1", turns=[turn("confirmation_required", "TEST-ONLY b", "create_ticket")])
    line = dump_scenario(Scenario.model_validate(row))
    assert json.loads(line)["turns"] == [
        {"tag": "confirmation_required", "message": "TEST-ONLY b", "expect_tool": "create_ticket"}
    ]


# ── kenji 6: a message is one line ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("separator", ["\n", "\r", "\u2028", "\u2029", "\u0085", "\x0b"])
def test_a_message_is_one_line(separator: str) -> None:
    with pytest.raises(ValidationError, match="a message is one line"):
        _scenario(turns=[turn("reply", f"TEST-ONLY one{separator}two")])


def test_an_escaped_line_separator_is_refused_at_load() -> None:
    line = json.dumps(session("s-1", turns=[turn("reply", "TEST-ONLY one\u2028two")]))
    assert "\\u2028" in line  # escaped: the line itself is one line
    with pytest.raises(DatasetError, match="line 1"):
        load_scenarios(line + "\n")
