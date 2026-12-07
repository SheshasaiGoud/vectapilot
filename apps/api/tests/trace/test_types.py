"""M9 PR 1: the closed names and statuses (P1, O1) and the typed attribute allow-list (O1, zara Z2).

The allow-list is checked two ways: as a model (an unknown key or a text-shaped value fails
validation, so a test catches it) and at runtime (`checked_attrs`: the key is dropped and counted,
nothing raises, and the validation error is never formatted, since its text would quote the value).
"""

import re
import secrets
import typing
import uuid
from datetime import UTC, datetime
from enum import EnumMeta, StrEnum
from pathlib import Path
from typing import Any, Final, get_args

import pytest
from pydantic import ValidationError

from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.agent.service import Routing
from vectapilot_api.answer.types import AbstainReason, AnswerOutcome
from vectapilot_api.embeddings.base import InputType
from vectapilot_api.guards.redact import METADATA_RECORDS
from vectapilot_api.guards.types import Check, DecidedBy, GuardAction
from vectapilot_api.intents.decide import DecidedBy as RouterDecidedBy
from vectapilot_api.intents.policy import Priority
from vectapilot_api.intents.taxonomy import Intent
from vectapilot_api.tools.config import ToolName
from vectapilot_api.tools.executor import AuditPhase
from vectapilot_api.tools.types import ToolKind
from vectapilot_api.trace.types import (
    ATTR_KEYS,
    SYSTEM_CLOCK,
    FinishedTrace,
    RecordKind,
    Span,
    SpanAttrs,
    SpanName,
    SpanStatus,
    TraceDrop,
    Untraced,
    checked_attrs,
    discard,
    new_span_id,
    valid_trace_id,
)

API_DIR: Final = Path(__file__).resolve().parents[2]
MARK: Final = "zq9tracecanary"
TEXT: Final = f"call me on +91 00000 20777, {MARK}"
"""Text-shaped: spaces, punctuation, a phone-like number and a free word."""


# ── P1: names, statuses, records ─────────────────────────────────────────────────────────────


def test_span_names_are_p1s_closed_list() -> None:
    assert [name.value for name in SpanName] == [
        "http.request",
        "session.lookup",
        "turn",
        "router",
        "answer",
        "loop",
        "proposal.store",
        "turn.store",
        "confirm",
        "llm_call",
        "embedding_call",
        "rag_answer",
        "agent_turn",
        "guard",
        "tool_call",
        "extraction",
    ]


def test_every_record_kind_is_a_span_name_and_a_metadata_record() -> None:
    kinds = {kind.value for kind in RecordKind}
    assert kinds <= {name.value for name in SpanName}
    # `extraction_not_stored` is a record line but not one of the plan's seven (Facts, "Records").
    assert kinds == METADATA_RECORDS - {"extraction_not_stored"}


def test_statuses_are_o1s_closed_list() -> None:
    assert [s.value for s in SpanStatus] == [
        "ok",
        "handoff",
        "error",
        "timeout",
        "cancelled",
        "refused",
    ]


def test_drop_and_untraced_codes_are_codes() -> None:
    code = re.compile(r"[a-z][a-z0-9_]{1,39}")
    for value in [*TraceDrop, *Untraced]:
        assert code.fullmatch(value), value


# ── O1: the allow-list as a model ────────────────────────────────────────────────────────────


def test_the_allow_list_is_o1s_keys_and_nothing_else() -> None:
    # A change here is a change to O1: zara reviews it.
    assert {
        "route",
        "method",
        "http_status",
        "error_type",
        "kind",
        "reason",
        "priority",
        "intent",
        "outcome",
        "decided_by",
        "action",
        "phase",
        "tool",
        "model_called",
        "audited",
        "hits",
        "evidence",
        "cited",
        "top_score",
        "min_score",
        "action_id",
        "router_artifact",
        "durations_ms",
        "spans_dropped",
        "records_dropped",
        # PR 2 (noah 2; zara reviews): what the record spans carry.
        "prompt_version",
        "routing",
        "router_timeout",
        "steps",
        "operation",
        "alias",
        "input_type",
        "model_requested",
        "model_answered",
        "catalog_version",
    } == ATTR_KEYS
    for never in (
        "message",
        "text",
        "question",
        "reply",
        "summary",
        "arguments",
        "customer_ref",
        "token",
        "token_sha256",
        "chunk_id",
        "source_id",
        "findings",
        "path",
        "query",
        "user_agent",
        "staff_id",
        "session_token",
        "headers",
    ):
        assert never not in ATTR_KEYS, never


def test_an_unknown_key_fails_validation() -> None:
    with pytest.raises(ValidationError):
        SpanAttrs.model_validate({"message": "hello"})


def string_keys() -> list[str]:
    """Every key whose value is a constrained string (codes, the route, the class name, the
    router artifact) or a literal (the method)."""
    return [
        "route",
        "method",
        "error_type",
        "kind",
        "reason",
        "priority",
        "intent",
        "outcome",
        "decided_by",
        "action",
        "phase",
        "tool",
        "router_artifact",
        "prompt_version",
        "routing",
        "operation",
        "alias",
        "input_type",
        "model_requested",
        "model_answered",
        "catalog_version",
    ]


MIGRATION_0009: Final = API_DIR / "migrations" / "versions" / "0009_handoffs_and_turns.py"


def turn_kinds() -> list[str]:
    """Migration 0009's `KINDS`: `/v1/agent`'s four response kinds."""
    [kinds] = re.findall(r"^KINDS: Final = \((.+)\)$", MIGRATION_0009.read_text(), re.MULTILINE)
    return re.findall(r'"([a-z_]+)"', kinds)


def values(*enums: Any) -> set[str]:
    out: set[str] = set()
    for enum in enums:
        members: list[Any] = list(enum) if isinstance(enum, EnumMeta) else []
        out |= {m.value for m in members} if members else set(get_args(enum))
    return out


CLOSED_SOURCES: Final[dict[str, set[str]]] = {
    "kind": set(turn_kinds()) | values(ToolKind),
    "reason": values(HandoffReason, Check, AbstainReason),
    "priority": values(Priority),
    "intent": values(Intent),
    "decided_by": values(DecidedBy, RouterDecidedBy),
    "action": values(GuardAction),
    "phase": values(AuditPhase),
    "tool": values(ToolName),
    # PR 2: `agent.service.Routing` (a union of two `Literal`s) and `embeddings.base.InputType`.
    "routing": {value for part in get_args(Routing) for value in get_args(part)},
    "input_type": values(InputType),
}
"""Each closed key and the enums it is filled from (zara, review of PR 1)."""


def literal_values(key: str) -> set[str]:
    hint = typing.get_type_hints(SpanAttrs, include_extras=True)[key]
    [literal, _none] = get_args(hint)
    return set(get_args(literal))


@pytest.mark.parametrize("key", sorted(CLOSED_SOURCES))
def test_each_closed_key_takes_exactly_its_source_enums_members(key: str) -> None:
    # Both ways: every member passes, and nothing else is in the `Literal`.
    assert literal_values(key) == CLOSED_SOURCES[key]
    for value in sorted(CLOSED_SOURCES[key]):
        assert checked_attrs({key: value}) == ({key: value}, 0), value


def test_the_guard_durations_are_keyed_by_check() -> None:
    hint = typing.get_type_hints(SpanAttrs, include_extras=True)["durations_ms"]
    [annotated, _none] = get_args(hint)
    [mapping, *_] = get_args(annotated)
    [key, _value] = get_args(mapping)
    assert set(get_args(key)) == values(Check)


CODE_SHAPED: Final = ("overdose", "chest_pain", "my_name_is_priya", "opening_hours")
"""Words of a closed code's shape that no source enum holds: what a wrapper reading a free field
by mistake would pass (zara, review of PR 1)."""


@pytest.mark.parametrize("key", sorted(CLOSED_SOURCES))
def test_a_code_shaped_word_outside_the_source_enums_fails_for_every_closed_key(key: str) -> None:
    for word in CODE_SHAPED:
        with pytest.raises(ValidationError):
            SpanAttrs.model_validate({key: word})
        assert checked_attrs({key: word}) == ({}, 1), word


def test_outcome_alone_is_checked_by_shape() -> None:
    # A tool call's outcome is a free `str` (leo 5): migration 0006's shape, nothing more.
    for value in [*get_args(AnswerOutcome), "ok", "proposed", "slot_unavailable", "overdose"]:
        assert checked_attrs({"outcome": value}) == ({"outcome": value}, 0), value
    closed = {k for k, v in SpanAttrs.model_fields.items() if "Literal" in str(v.annotation)}
    assert closed == set(CLOSED_SOURCES) | {"method", "durations_ms"}


@pytest.mark.parametrize("key", string_keys())
def test_a_text_shaped_value_fails_for_every_string_key(key: str) -> None:
    with pytest.raises(ValidationError):
        SpanAttrs.model_validate({key: TEXT})
    with pytest.raises(ValidationError):
        SpanAttrs.model_validate({key: "x" * 300})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("http_status", "200"),  # strict: no coercion from text
        ("http_status", True),
        ("http_status", 99),
        ("hits", -1),
        ("hits", 1.5),
        ("hits", "3"),
        ("model_called", 1),
        ("model_called", "true"),
        ("top_score", float("nan")),
        ("top_score", 2.0),
        ("top_score", "0.5"),
        ("action_id", str(uuid.UUID(int=7))),  # strict: a UUID object, not its text
        ("router_artifact", "A" * 64),
        ("method", "get"),
        ("route", "/v1/widget/sessions?token=abc"),
        ("route", "v1/no-leading-slash"),
        ("durations_ms", {"red_flag": -1.0}),
        ("durations_ms", {"screen": 1.0}),  # not a `Check`
        ("spans_dropped", -1),
        ("durations_ms", {"Not A Code": 1.0}),
        ("durations_ms", {f"c{i}": 1.0 for i in range(17)}),
        ("error_type", "RuntimeError: forced failure"),
        # PR 2's keys.
        ("prompt_version", "rag-answer"),  # no version number
        ("prompt_version", "Rag-Answer.1"),
        ("router_timeout", 1),
        ("steps", "2"),
        ("steps", -1),
        ("operation", "Rag Answer"),
        ("alias", "LARGE"),
        ("model_requested", "sk-ant-abc123"),  # secret-shaped: the gateway's own rule
        ("model_answered", "a" * 129),
        ("catalog_version", "2026 10 21"),
    ],
)
def test_a_wrong_type_or_shape_fails(key: str, value: object) -> None:
    with pytest.raises(ValidationError):
        SpanAttrs.model_validate({key: value})


def test_values_of_the_right_shape_pass() -> None:
    attrs = SpanAttrs.model_validate(
        {
            "route": "/v1/widget/actions/{action_id}/confirm",
            "method": "POST",
            "http_status": 200,
            "error_type": "RuntimeError",
            "kind": "confirmation_required",
            "outcome": "answered",
            "durations_ms": {"red_flag": 1.5, "output": 0},
            "model_called": True,
            "hits": 4,
            "top_score": 0.82,
            "action_id": uuid.UUID(int=7),
            "router_artifact": "a" * 64,
            "spans_dropped": 1,
            "records_dropped": 0,
            "prompt_version": "rag-answer.1",
            "routing": "off",
            "router_timeout": False,
            "steps": 2,
            "operation": "rag-answer",
            "alias": "large",
            "input_type": "query",
            "model_requested": "claude-model-1",
            "model_answered": "fake-embedding-1024",
            "catalog_version": "2026-10-21",
        }
    )
    assert attrs.model_dump(mode="json", exclude_none=True)["action_id"] == str(uuid.UUID(int=7))
    for template in ("unmatched", "/staff/", "/_next/static/{asset:path}", "/icon.svg"):
        assert SpanAttrs.model_validate({"route": template}).route == template


def test_only_decided_by_takes_a_family_and_a_code() -> None:
    assert checked_attrs({"decided_by": "red_flag:emergency"})[1] == 0
    assert checked_attrs({"reason": "red_flag:emergency"})[1] == 1
    assert checked_attrs({"decided_by": "red_flag:emergency:more"})[1] == 1


def test_the_code_pattern_is_migration_0006s() -> None:
    migration = (
        API_DIR / "migrations" / "versions" / "0006_sandbox_and_tool_tables.py"
    ).read_text()
    [pattern] = re.findall(r'^CODE: Final = "(.+)"$', migration, flags=re.MULTILINE)
    code_type = typing.get_type_hints(SpanAttrs, include_extras=True)["outcome"]
    [constraint] = [a for a in get_args(get_args(code_type)[0]) if hasattr(a, "pattern")]
    assert constraint.pattern == pattern


# ── O1 at runtime: drop and count, never raise, never format ─────────────────────────────────


def test_checked_attrs_keeps_the_good_keys_and_counts_the_bad_ones() -> None:
    class Kind(StrEnum):
        HANDOFF = "handoff"

    kept, rejected = checked_attrs(
        {
            "kind": Kind.HANDOFF,  # an enum member counts as its value
            "hits": 3,
            "message": TEXT,  # unknown key
            "reason": TEXT,  # text where a code belongs
            "outcome": None,  # not set: neither kept nor counted
        }
    )

    assert kept == {"kind": "handoff", "hits": 3}
    assert rejected == 2


def test_checked_attrs_never_formats_a_validation_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: object, *args: Any, **kwargs: Any) -> str:
        raise AssertionError("a validation error was formatted")

    for name in ("__str__", "__repr__", "errors", "json"):
        monkeypatch.setattr(ValidationError, name, refuse)

    assert checked_attrs({"reason": TEXT, "hits": "3"}) == ({}, 2)


def test_checked_attrs_survives_a_value_that_breaks_validation() -> None:
    class Hostile:
        def __eq__(self, other: object) -> bool:
            raise RuntimeError(TEXT)

        __hash__ = object.__hash__

        def __str__(self) -> str:
            raise RuntimeError(TEXT)

    assert checked_attrs({"reason": Hostile(), "kind": "reply"}) == ({"kind": "reply"}, 1)


# ── Ids, clock, sink ─────────────────────────────────────────────────────────────────────────


def test_span_ids_are_16_hex_digits_and_never_all_zeros(monkeypatch: pytest.MonkeyPatch) -> None:
    drawn = iter(["0" * 16, "00f067aa0ba902b7"])
    monkeypatch.setattr(secrets, "token_hex", lambda n: next(drawn))

    assert new_span_id() == "00f067aa0ba902b7"
    monkeypatch.undo()
    assert re.fullmatch(r"[0-9a-f]{16}", new_span_id())


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("4bf92f3577b34da6a3ce929d0e0e4736", True),
        ("0" * 32, False),
        ("4BF92F3577B34DA6A3CE929D0E0E4736", False),
        ("4bf92f3577b34da6a3ce929d0e0e473", False),
        ("4bf92f3577b34da6a3ce929d0e0e47366", False),
        ("4bf92f3577b34da6a3ce929d0e0e473g", False),
        (None, False),
        (b"4bf92f3577b34da6a3ce929d0e0e4736", False),
    ],
)
def test_a_trace_id_is_32_lowercase_hex_digits_not_all_zeros(value: object, valid: bool) -> None:
    assert valid_trace_id(value) == (value if valid else None)


def test_the_system_clock_is_monotonic_and_utc() -> None:
    first, second = SYSTEM_CLOCK.monotonic(), SYSTEM_CLOCK.monotonic()
    assert second >= first
    assert SYSTEM_CLOCK.wall().utcoffset() is not None


def test_the_no_op_sink_takes_a_trace() -> None:
    span = Span(
        span_id="00f067aa0ba902b7",
        parent_span_id=None,
        name=SpanName.HTTP_REQUEST,
        started_at=datetime(2026, 12, 1, tzinfo=UTC),
        start_offset_ms=0.0,
        duration_ms=1.0,
        status=SpanStatus.OK,
        attrs={},
    )
    trace = FinishedTrace("clinic-a", "4bf92f3577b34da6a3ce929d0e0e4736", None, (span,), ())

    discard(trace)

    assert trace.root is span
