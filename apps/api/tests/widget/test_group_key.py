"""Ledger N5 (I1): the queue's network key never refuses, delays or changes the widget's guarded
response or the red-flag path. Unit: the real app with the guards on (`tests.widget.guarded`),
`FakeLimiter`, the in-memory `RecordingHandoffStore`, a real IP peer on the ASGI scope.

- A red-flag message with every window full still hands off urgent, with the guidance, queued,
  and its row carries the network key (`ClientHasher.network_key` of the peer).
- That successful request, from a real IP peer, logs and traces neither the key nor the peer's
  address: every record and everything the trace sink got is searched by value (zara S5: a name
  sweep cannot see a key copied out under another name).
- A hasher that raises, a missing hasher, and a value that is not 16 hex characters each store
  NULL, with the same response and `queued: true`; the failure is logged by class name only.
- No IP client (the TestClient's `testclient`) stores NULL: no shared "unknown" group.
- "Talk to a person" stores the key too; a later raise keeps the row's first key (S17).
"""

import json
import logging
from typing import Any, Final

import pytest

from tests.auth.fakes import BUSINESS, customer_row
from tests.trace.sinks import as_text, use_memory_sink
from tests.widget.guarded import (
    BEARER,
    HANDOFFS,
    RAT_POISON,
    GuardedServed,
    RecordingHandoffStore,
    serve_guarded,
)
from tests.widget.helpers import guidance_of
from vectapilot_api.guards.clients import ClientHasher
from vectapilot_api.guards.fake_limiter import FakeLimiter
from vectapilot_api.trace.types import Traced
from vectapilot_api.widget.messages import GROUP_FAILED

PEER: Final = ("203.0.113.7", 51000)
GUIDANCE: Final = guidance_of(BUSINESS)


def fixed_hasher(salt: bytes = b"k") -> ClientHasher:
    return ClientHasher(clock=lambda: 0.0, salt=lambda size: salt * size)


class RaisingHasher:
    def network_key(self, business_id: str, host: str | None) -> str:
        raise RuntimeError("a bug in the hasher")


class WrongHasher:
    def network_key(self, business_id: str, host: str | None) -> str:
        return "not-16-hex"


def emergency(served: GuardedServed, store: RecordingHandoffStore) -> dict[str, Any]:
    served.script()
    served.use_store(store)
    response = served.client.post(
        "/v1/widget/messages", json={"message": RAT_POISON}, headers=BEARER
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def same_turn(body: dict[str, Any]) -> tuple[object, ...]:
    """What the customer sees of a turn, its trace id aside."""
    turn = body["turn"]
    return (
        turn["kind"],
        turn["reason"],
        turn["priority"],
        turn["guidance"],
        body["handoff"]["queued"],
    )


def test_a_red_flag_over_every_full_window_hands_off_urgent_with_guidance_and_a_key() -> None:
    store = RecordingHandoffStore()
    with serve_guarded(limiter=FakeLimiter(limit="refuse"), peer=PEER) as served:
        served.app.state.client_hasher = fixed_hasher()
        body = emergency(served, store)

    assert same_turn(body) == ("handoff", "safety", "urgent", GUIDANCE, True)
    [row] = store.written
    assert row.client_group == fixed_hasher().network_key(BUSINESS, PEER[0])
    assert row.client_group is not None
    assert row.client_group not in repr(row)  # never in a repr, so never in a traceback


def test_the_successful_red_flag_request_logs_and_traces_neither_the_key_nor_the_address(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sink = use_memory_sink(monkeypatch)  # before `create_app`, which asks for its sink
    store = RecordingHandoffStore()
    with serve_guarded(limiter=FakeLimiter(limit="refuse"), peer=PEER, trace_store="on") as served:
        served.app.state.client_hasher = fixed_hasher()
        root = logging.getLogger()
        root.addHandler(caplog.handler)  # after `create_app`, which installs the app's handlers
        try:
            with caplog.at_level(logging.DEBUG):
                body = emergency(served, store)
        finally:
            root.removeHandler(caplog.handler)

    key = fixed_hasher().network_key(BUSINESS, PEER[0])
    [row] = store.written
    # Positive controls: this request made the key, wrote records and was traced.
    assert key is not None and row.client_group == key
    assert same_turn(body) == ("handoff", "safety", "urgent", GUIDANCE, True)
    assert caplog.records and sink.traces
    traced: list[Traced] = [*sink.traces, *sink.business_level, *sink.errors]
    searched = [json.dumps(vars(record), default=str) for record in caplog.records]
    searched += [as_text(one) for one in traced]
    assert [text for text in searched if key in text or PEER[0] in text] == []


@pytest.mark.parametrize(
    "hasher",
    [RaisingHasher(), WrongHasher(), None],
    ids=["raises", "not 16 hex", "missing"],
)
def test_a_key_that_cannot_be_made_stores_null_and_changes_nothing_else(
    hasher: object, caplog: pytest.LogCaptureFixture
) -> None:
    good, bad = RecordingHandoffStore(), RecordingHandoffStore()
    with serve_guarded(limiter=FakeLimiter(limit="refuse"), peer=PEER) as served:
        served.app.state.client_hasher = fixed_hasher()
        expected = emergency(served, good)
        if hasher is None:
            del served.app.state.client_hasher
        else:
            served.app.state.client_hasher = hasher
        root = logging.getLogger()
        root.addHandler(caplog.handler)  # after `create_app`, which installs the app's handlers
        try:
            with caplog.at_level(logging.DEBUG):
                found = emergency(served, bad)
        finally:
            root.removeHandler(caplog.handler)

    assert same_turn(found) == same_turn(expected)  # same response, `queued: true`
    [row] = bad.written
    assert row.client_group is None
    failed = [record for record in caplog.records if record.getMessage() == GROUP_FAILED]
    if isinstance(hasher, WrongHasher):
        assert failed == []  # nothing failed: the value is dropped, not logged
    else:
        [record] = failed
        assert getattr(record, "reason") in ("RuntimeError", "AttributeError")  # noqa: B009
        assert getattr(record, "trace_id") == found["turn"]["trace_id"]  # noqa: B009
    assert caplog.records  # positive control: the request's own records were captured
    for record in caplog.records:  # neither the address nor a key, in any record
        shown = json.dumps(vars(record), default=str)
        assert PEER[0] not in shown and "a bug in the hasher" not in shown
        assert str(fixed_hasher().network_key(BUSINESS, PEER[0])) not in shown


def test_a_request_without_an_ip_client_stores_no_key() -> None:
    store = RecordingHandoffStore()
    with serve_guarded() as served:  # the TestClient's own "testclient" peer
        body = emergency(served, store)

    assert body["handoff"]["queued"] is True
    assert [row.client_group for row in store.written] == [None]


def test_a_press_stores_the_key_and_a_later_raise_keeps_the_rows_first_key() -> None:
    """The route's side: a press passes the key and a later raise passes a new one. That the row
    keeps its first is shown here by the in-memory store only (`RecordingHandoffStore` copies S17's
    rule); the real store's statement is proved against Postgres by
    `tests/test_migration_0019.py::test_the_app_role_stores_a_key_once_and_can_never_change_it`
    (zara N9)."""
    store = RecordingHandoffStore()
    with serve_guarded(peer=PEER) as served:
        served.app.state.client_hasher = fixed_hasher(b"a")
        served.script([customer_row()])
        served.use_store(store)
        pressed = served.client.post(HANDOFFS, headers=BEARER)
        served.app.state.client_hasher = fixed_hasher(b"b")  # the hourly key rotated meanwhile
        raised = served.client.post(
            "/v1/widget/messages", json={"message": RAT_POISON}, headers=BEARER
        )

    assert pressed.json()["queued"] is True and raised.json()["handoff"]["queued"] is True
    first = fixed_hasher(b"a").network_key(BUSINESS, PEER[0])
    assert [press.client_group for press in store.presses] == [first]
    [(_, open_row)] = [(key, found.handoff) for key, found in store.open.items()]
    assert open_row.reason.value == "safety"  # raised by the red flag...
    assert open_row.client_group == first  # ...and still in its first network's group
