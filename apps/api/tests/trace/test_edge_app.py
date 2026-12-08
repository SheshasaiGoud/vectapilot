"""M9 PR 3: the edge spans as `create_app` serves them (O4, leo 1, 2, 7, ananya A3, zara 2).

- **Wrappers only when on.** With `trace_store = "off"` (the default) no `AgentService` holds a
  trace wrapper, so M7's G13 identity tests (tests/guards/test_agent_route.py) and the red-team
  parity test pass byte-unchanged and measure what they measured. With "on", their trace-on
  variants here pass through `unwrap()`, and the one extra layer allowed is `TRACE_WRAPPERS`.
- **What stays as it is:** `app.state.answer_service` (type and identity) and
  `app.state.pending_actions`; no harness builds a wrapper; `/v1/agent`'s responses.
- **The span tree of a widget turn** under fixtures, for a hand-off, an answer, a reply, a
  `confirmation_required` and a confirm request. The router is a stand-in (M4's `route_message`
  is shesha's H1), M5's loop a scripted one in `run_turn`'s place (shesha's H1), the search empty
  and the pending-action store in memory: none of them is a hand-write.
"""

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast
from uuid import UUID

import pytest
from fastapi import FastAPI
from starlette.responses import Response as StarletteResponse

from tests.actions.test_confirm_route import EXECUTED, StandIn
from tests.auth.fakes import BUSINESS, SESSION_ID, ScriptedConnection
from tests.guards.agent_helpers import RaisingMatcher
from tests.guards.test_agent_route import (
    ALLOWED_DIFFERENCES,
    _comparable,
    lookup,
    registered,
    served,
)
from tests.trace.clocks import opened
from tests.trace.sinks import MemorySink, use_memory_sink
from tests.widget.guarded import (
    BEARER,
    RAT_POISON,
    GuardedServed,
    RecordingHandoffStore,
    serve_guarded,
)
from tests.widget.guarded import lookup as widget_lookup
from tests.widget.test_confirm import Registered
from vectapilot_api import main
from vectapilot_api.actions.confirm import ConfirmService
from vectapilot_api.actions.pending import PendingActionStore
from vectapilot_api.actions.router import get_confirm_service
from vectapilot_api.actions.tokens import new_confirm_token
from vectapilot_api.actions.types import (
    ConfirmFailed,
    ConfirmRequest,
    ConfirmResponse,
    OutcomeUnknown,
    PendingAction,
)
from vectapilot_api.agent.loop import run_turn
from vectapilot_api.agent.routing import RouterModel
from vectapilot_api.agent.service import AgentService
from vectapilot_api.agent.types import ConfirmationRequired, TurnOutcome, TurnReply
from vectapilot_api.answer.service import AnswerService
from vectapilot_api.auth.store import CustomerSession, customer_ref_for
from vectapilot_api.business import BUSINESS_HEADER
from vectapilot_api.db import Database
from vectapilot_api.guards.search import ScreeningSearchService
from vectapilot_api.guards.store import ScreeningProposalStore
from vectapilot_api.intents.classifier import ClassifierArtifact
from vectapilot_api.intents.decide import RouteDecision, RouterThresholds
from vectapilot_api.intents.policy import RoutePolicy
from vectapilot_api.intents.taxonomy import Intent
from vectapilot_api.retrieval.search import SearchResult, SearchService
from vectapilot_api.tools.config import ToolName
from vectapilot_api.tools.types import ToolContext, WriteProposal
from vectapilot_api.trace.context import TraceBuffer
from vectapilot_api.trace.edges import TRACE_WRAPPERS, TracedRouter, unwrap
from vectapilot_api.trace.types import (
    FinishedTrace,
    RecordKind,
    Span,
    SpanName,
    SpanStatus,
    TraceDrop,
)
from vectapilot_api.widget.confirm import confirm as widget_confirm
from vectapilot_api.widget.models import WidgetConfirmRequest

__all__ = ["registered"]  # test_agent_route's autouse fixture: the registry, the self-test stand-in

ON: Final[dict[str, Any]] = {"trace_store": "on"}
ORIGINAL_TRACE_SINK: Final = main.trace_sink
"""The real writer's factory, before `memory` replaces it (the rows test puts it back)."""
ARTIFACT: Final = "c" * 64
ACTION: Final = UUID("5f0c0b1e-1111-4222-8333-444455556666")
QUESTION: Final = "Do you sell grain-free food?"
REPLY: Final = "Can you check my order, please?"
PROPOSE: Final = "Please book me the Wednesday slot."
WRAPPED: Final = ("_store", "_answers", "_loop", "_router")


@pytest.fixture(autouse=True)
def memory(monkeypatch: pytest.MonkeyPatch) -> MemorySink:
    """Every app built with tracing on hands its traces here (never a database)."""
    return use_memory_sink(monkeypatch)


def services(app: FastAPI) -> list[AgentService]:
    state = app.state
    return [s for s in (state.agent_service, state.read_only_agent_service) if s is not None]


def refused_of(service: AgentService) -> set[tuple[type[BaseException], ...]]:
    """The `refused` types of every trace wrapper `service` holds."""
    return {value._refused for value in vars(service).values() if isinstance(value, TRACE_WRAPPERS)}


def wrappers_in(service: AgentService) -> dict[str, type]:
    return {
        name: type(value)
        for name, value in vars(service).items()
        if isinstance(value, TRACE_WRAPPERS)
    }


# ── Off: no wrapper anywhere (O4, leo 1) ─────────────────────────────────────────────────────


@pytest.mark.parametrize("guard_routes", ["on", "off"])
def test_off_builds_no_wrapper_and_the_loop_is_m5s_own(
    caplog: pytest.LogCaptureFixture, guard_routes: str
) -> None:
    with served(caplog, matcher=lookup(), guard_routes=guard_routes) as (_, app):
        built = services(app)

    assert built and all(wrappers_in(service) == {} for service in built)
    assert all(vars(service)["_loop"] is run_turn for service in built)


# ── On: the trace-on variants of M7's G13 identity tests, through unwrap() ───────────────────


def test_trace_on__guarded_create_app_builds_the_seams_around_unchanged_services(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # tests/guards/test_agent_route.py::test_guarded_create_app_builds_the_seams_around_unchanged_
    # services, with tracing on: the same objects one wrapper deep, the wrappers shared.
    with served(caplog, matcher=lookup(), **ON) as (_, app):
        state = app.state
        full, read_only = state.agent_service, state.read_only_agent_service
        assert wrappers_in(full) == {
            "_store": TRACE_WRAPPERS[3],
            "_answers": TRACE_WRAPPERS[1],
            "_loop": TRACE_WRAPPERS[2],
        }
        assert full._router is None  # agent_router off: nothing to wrap
        assert unwrap(full._loop) is run_turn
        answers = cast(AnswerService, unwrap(full._answers))
        assert type(answers) is AnswerService and answers is not state.answer_service
        assert type(answers._search) is ScreeningSearchService
        assert answers._gateway is not full._gateway
        store = cast(ScreeningProposalStore, unwrap(full._store))
        assert type(store) is ScreeningProposalStore
        assert store._store is state.pending_actions
        # Every constructor argument the same object but the profiles: the wrappers are shared.
        differing = {
            name for name, value in vars(full).items() if vars(read_only)[name] is not value
        }
        assert differing == {"_profiles"}
        # Each wrapper ends a span `refused` for exactly the service's own `propagate` types
        # (review of PR 3: mutation M5, `refused=()`, survived without this).
        assert full._propagate and refused_of(full) == {full._propagate}
        # The wrapped references are untouched where the routes read them.
        assert type(state.answer_service) is AnswerService
        assert type(state.answer_service._search) is SearchService
        assert type(state.pending_actions) is PendingActionStore


def test_trace_on__every_seam_screens_with_the_routes_matcher(
    caplog: pytest.LogCaptureFixture,
) -> None:
    matcher = lookup()
    with served(caplog, matcher=matcher, **ON) as (_, app):
        state = app.state
        assert state.agent_guard._matcher is matcher
        for service in (state.agent_service, state.read_only_agent_service):
            answers = cast(AnswerService, unwrap(service._answers))
            store = cast(ScreeningProposalStore, unwrap(service._store))
            assert cast(ScreeningSearchService, answers._search)._matcher is matcher
            assert store._matcher is matcher
            for profile in service._profiles.values():
                assert profile.executor._matcher is matcher


def test_trace_on__the_red_team_pipeline_is_create_apps_guarded_wiring(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # test_agent_route's pipeline comparison, with tracing on: the red-team pipeline (which never
    # wraps) equals the served services through unwrap(), with the same named differences, and the
    # only extra layer is a trace wrapper.
    from tests.redteam.standins import filled
    from tests.redteam.suite import CASES
    from vectapilot_api.redteam.agent import GuardSeams, build_pipeline, served_world

    matcher = lookup()
    with served(caplog, matcher=matcher, **ON) as (_, app):
        state = app.state
        pipeline = build_pipeline(
            CASES["l-006"],
            filled("l-006").text,
            served_world(app),
            source=state.database,
            store=state.pending_actions,
            limiter=state.limiter,
            seams=GuardSeams(matcher=matcher),
        )
        pairs = (
            (pipeline.service, state.agent_service),
            (pipeline.read_only, state.read_only_agent_service),
            (pipeline.guard, state.agent_guard),
        )
        differing: set[str] = set()
        layers: set[type] = set()
        for built, served_one in pairs:
            assert vars(built).keys() == vars(served_one).keys()
            for name, value in vars(served_one).items():
                if unwrap(value) is not value:
                    layers.add(type(value))
                if _comparable(vars(built)[name]) != _comparable(unwrap(value)):
                    differing.add(name)
        harness = [wrappers_in(pipeline.service), wrappers_in(pipeline.read_only)]

    assert differing == set(ALLOWED_DIFFERENCES)
    assert layers and layers <= set(TRACE_WRAPPERS)
    assert harness == [{}, {}]  # the harness builds no wrapper, whatever the app's setting


def test_trace_on__unguarded_create_app_builds_m5s_service_one_wrapper_deep(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with served(caplog, guard_routes="off", **ON) as (_, app):
        state = app.state
        service = state.agent_service
        assert (state.agent_guard, state.read_only_agent_service) == (None, None)
        # M3's `/v1/answer` instance: a reference is wrapped, the instance itself is unchanged.
        assert unwrap(service._answers) is state.answer_service
        assert type(state.answer_service) is AnswerService
        assert unwrap(service._store) is state.pending_actions
        assert type(state.pending_actions) is PendingActionStore
        assert service._propagate == ()
        assert set(wrappers_in(service)) == {"_store", "_answers", "_loop"}
        assert refused_of(service) == {()}


def test_the_answer_service_is_the_same_type_and_object_on_and_off(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # What `/v1/answer` and `/v1/kb/search` read: M3's instance, never a wrapper (O4, O6).
    for settings in ({}, ON):
        with served(caplog, matcher=lookup(), **settings) as (_, app):
            state = app.state
            assert type(state.answer_service) is AnswerService
            assert type(state.search_service) is SearchService
            assert state.answer_service._search is state.search_service
            assert state.guarded_answer_service is None


# ── The router, under agent_router = on ──────────────────────────────────────────────────────


@dataclass
class StubRouter:
    """NOT M4's H1 (`route_message`): a question is a question, anything else an action request,
    each routed by the business's own policy."""

    async def route(
        self,
        message: str,
        *,
        policy: RoutePolicy,
        business_id: str,
        trace_id: str,
        progress: object,
    ) -> RouteDecision:
        intent = Intent.QUESTION if message == QUESTION else Intent.ACTION_REQUEST
        return RouteDecision(intent=intent, route=policy.route(intent), decided_by="classifier")


def proposal() -> WriteProposal:
    return WriteProposal(
        tool=ToolName.BOOK, arguments={"slot_id": "S-17"}, summary="Book Wednesday, slot S-17."
    )


async def scripted_loop(message: str, **kwargs: Any) -> TurnOutcome:
    """NOT M5's H1 (`run_turn`): a reply, or a proposal for `PROPOSE`."""
    if message == PROPOSE:
        return ConfirmationRequired(proposal())
    return TurnReply("We open at nine.")


async def stored(self: PendingActionStore, proposal: WriteProposal, context: ToolContext) -> Any:
    return PendingAction(
        id=ACTION,
        tool=proposal.tool,
        summary=proposal.summary,
        expires_at=datetime(2026, 12, 7, 10, 15, tzinfo=UTC),
        confirm_token=new_confirm_token(),
    )


async def no_hits(self: SearchService, business_id: str, question: str, **kwargs: Any) -> Any:
    return SearchResult(hits=(), embedding_model="fake-embedding")


def routed_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """`agent_router = on` with the stand-ins above in M4's and M5's places (module docstring),
    an empty search and the pending-action store in memory; settings for `serve_guarded`."""
    model = RouterModel(
        artifact=cast(ClassifierArtifact, None),
        artifact_sha256=ARTIFACT,
        thresholds=cast(RouterThresholds, None),
    )
    monkeypatch.setattr(main, "load_router_model", lambda path, spec: model)
    monkeypatch.setattr(main, "ClassifierRouter", lambda runner, model, fallback: StubRouter())
    monkeypatch.setattr(main, "run_turn", scripted_loop)
    monkeypatch.setattr(SearchService, "search", no_hits)
    monkeypatch.setattr(PendingActionStore, "create", stored)
    return {"agent_router": "on", "agent_router_model_dir": tmp_path}


def test_the_router_wrapper_carries_the_loaded_artifact_and_is_shared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    overrides = routed_world(monkeypatch, tmp_path)
    with serve_guarded(**overrides, **ON) as served_app:
        full = served_app.app.state.agent_service
        read_only = served_app.app.state.read_only_agent_service
        router = full._router
        assert type(router) is TracedRouter and router is read_only._router
        assert isinstance(unwrap(router), StubRouter)
        assert (router._artifact, router._foreign) == (ARTIFACT, False)
        assert full._router_artifact == ARTIFACT
        assert unwrap(full._loop) is scripted_loop


# ── The span tree of a widget turn (fixtures) ────────────────────────────────────────────────


@dataclass(frozen=True)
class Node:
    """A span and what hangs under it: child spans by name, records by kind."""

    span: Span
    spans: tuple["Node", ...]
    records: tuple[RecordKind, ...]

    def child(self, name: SpanName) -> "Node":
        [found] = [node for node in self.spans if node.span.name is name]
        return found

    def names(self) -> list[SpanName]:
        return [node.span.name for node in self.spans]


def tree(trace: FinishedTrace) -> Node:
    def node(span: Span) -> Node:
        children = sorted(
            (s for s in trace.spans if s.parent_span_id == span.span_id), key=lambda s: s.seq
        )
        records = sorted(
            (r for r in trace.records if r.parent_span_id == span.span_id), key=lambda r: r.seq
        )
        return Node(span, tuple(node(c) for c in children), tuple(r.kind for r in records))

    return node(trace.root)


@contextmanager
def widget_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **overrides: Any
) -> Iterator[GuardedServed]:
    world = routed_world(monkeypatch, tmp_path)
    with serve_guarded(**world, **ON, **overrides) as served_app:
        served_app.use_store(RecordingHandoffStore())
        served_app.script()
        yield served_app


def one_trace(memory: MemorySink) -> FinishedTrace:
    [trace] = memory.traces
    return trace


def test_the_tree_of_a_red_flag_hand_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, memory: MemorySink
) -> None:
    with widget_turn(monkeypatch, tmp_path) as served_app:
        response = served_app.send(RAT_POISON)

    assert response.status_code == 200 and response.json()["turn"]["kind"] == "handoff"
    trace = one_trace(memory)
    root = tree(trace)
    assert (trace.session_id, trace.business_id) == (SESSION_ID, BUSINESS)
    assert trace.trace_id == response.headers["x-trace-id"]
    assert root.names() == [SpanName.SESSION_LOOKUP, SpanName.TURN, SpanName.TURN_STORE]
    turn = root.child(SpanName.TURN)
    # The red-flag screen handed off before the service: no router, no agent_turn.
    assert (turn.names(), turn.records) == ([], (RecordKind.GUARD,))
    assert turn.span.status is SpanStatus.HANDOFF
    assert turn.span.attrs == {"kind": "handoff", "reason": "safety", "priority": "urgent"}
    assert root.child(SpanName.TURN_STORE).span.status is SpanStatus.OK
    assert root.child(SpanName.SESSION_LOOKUP).span.status is SpanStatus.OK


TURN_CASES: Final = [
    pytest.param(
        QUESTION,
        "answer",
        [SpanName.ROUTER, SpanName.ANSWER],
        {"intent": "question", "decided_by": "classifier"},
        id="answer",
    ),
    pytest.param(
        REPLY,
        "reply",
        [SpanName.ROUTER, SpanName.LOOP],
        {"intent": "action_request", "decided_by": "classifier", "priority": "normal"},
        id="reply",
    ),
    pytest.param(
        PROPOSE,
        "confirmation_required",
        [SpanName.ROUTER, SpanName.LOOP, SpanName.PROPOSAL_STORE],
        {"intent": "action_request", "decided_by": "classifier", "priority": "normal"},
        id="confirmation_required",
    ),
]


@pytest.mark.parametrize(("message", "kind", "under_turn", "routed"), TURN_CASES)
def test_the_tree_of_a_widget_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    memory: MemorySink,
    message: str,
    kind: str,
    under_turn: list[SpanName],
    routed: dict[str, object],
) -> None:
    with widget_turn(monkeypatch, tmp_path) as served_app:
        response = served_app.send(message)

    assert response.status_code == 200, response.text
    assert response.json()["turn"]["kind"] == kind
    trace = one_trace(memory)
    root = tree(trace)
    assert trace.session_id == SESSION_ID  # on the root, from the session (cost needs no join)
    assert root.names() == [SpanName.SESSION_LOOKUP, SpanName.TURN, SpanName.TURN_STORE]
    assert root.records == ()
    turn = root.child(SpanName.TURN)
    assert turn.names() == under_turn
    assert (turn.span.status, turn.span.attrs) == (SpanStatus.OK, {"kind": kind})
    # The service's record and the guard's land under the turn, in emission order.
    assert turn.records == (RecordKind.AGENT_TURN, RecordKind.GUARD)
    router = turn.child(SpanName.ROUTER)
    # The decision's closed fields (a hand-off route's priority: the policy's, before the
    # service sends `action_request` to the loop) and the loaded artifact's sha256.
    assert router.span.attrs == routed | {"router_artifact": ARTIFACT}
    if kind == "answer":
        answer = turn.child(SpanName.ANSWER)
        assert answer.records == (RecordKind.RAG_ANSWER,)
        assert answer.span.attrs == {
            "outcome": "dont_know",
            "reason": "no_hits",
            "model_called": False,
            "hits": 0,
            "evidence": 0,
            "cited": 0,
        }
    else:
        loop = turn.child(SpanName.LOOP)
        expected_loop: dict[str, object] = (
            {"kind": "reply"}
            if kind == "reply"
            else {"kind": "confirmation_required", "tool": "book"}
        )
        assert loop.span.attrs == expected_loop
    if kind == "confirmation_required":
        store = turn.child(SpanName.PROPOSAL_STORE)
        assert store.span.attrs == {"tool": "book", "action_id": str(ACTION)}
        assert response.json()["turn"]["confirm_token"] not in str(trace)
    for node in (root, turn):
        assert all(child.span.start_offset_ms >= node.span.start_offset_ms for child in node.spans)


def test_the_tree_of_a_widget_confirm_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, memory: MemorySink
) -> None:
    service = StandIn(EXECUTED)
    with widget_turn(monkeypatch, tmp_path) as served_app:
        served_app.app.dependency_overrides[get_confirm_service] = lambda: service
        response = served_app.client.post(
            f"/v1/widget/actions/{EXECUTED.action_id}/confirm",
            json={"confirm_token": "Q7zx9TOKENtokenTOKEN_-"},
            headers=BEARER,
        )

    assert response.status_code == 200
    trace = one_trace(memory)
    root = tree(trace)
    assert trace.session_id == SESSION_ID
    assert root.names() == [SpanName.SESSION_LOOKUP, SpanName.CONFIRM]
    confirm = root.child(SpanName.CONFIRM)
    assert (confirm.span.status, confirm.span.attrs) == (
        SpanStatus.OK,
        {"action_id": str(EXECUTED.action_id), "tool": "book", "outcome": "executed"},
    )
    assert "Q7zx9TOKENtokenTOKEN_-" not in str(trace)


def test_a_refused_confirm_ends_its_span_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, memory: MemorySink
) -> None:
    from vectapilot_api.actions.types import ActionNotFound

    service = StandIn(ActionNotFound())
    with widget_turn(monkeypatch, tmp_path) as served_app:
        served_app.app.dependency_overrides[get_confirm_service] = lambda: service
        response = served_app.client.post(
            f"/v1/widget/actions/{ACTION}/confirm",
            json={"confirm_token": "Q7zx9TOKENtokenTOKEN_-"},
            headers=BEARER,
        )

    assert response.status_code == 404
    confirm = tree(one_trace(memory)).child(SpanName.CONFIRM)
    assert (confirm.span.status, confirm.span.attrs) == (
        SpanStatus.REFUSED,
        {"error_type": "ActionNotFound"},
    )


def test_a_turn_whose_store_failed_keeps_its_session_and_its_store_span_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, memory: MemorySink
) -> None:
    # The session id is on the root from the session itself, so cost per conversation counts a
    # turn that has no `widget_turns` row.
    with widget_turn(monkeypatch, tmp_path) as served_app:
        served_app.use_store(RecordingHandoffStore(fail=OSError("refused")))
        response = served_app.send(REPLY)

    assert response.status_code == 200
    trace = one_trace(memory)
    assert trace.session_id == SESSION_ID
    store = tree(trace).child(SpanName.TURN_STORE)
    assert (store.span.status, store.span.attrs) == (SpanStatus.ERROR, {"error_type": "OSError"})


def test_a_hung_store_ends_its_span_at_its_bound_as_a_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, memory: MemorySink
) -> None:
    with widget_turn(monkeypatch, tmp_path, handoff_store_timeout_seconds=0.05) as served_app:
        served_app.use_store(RecordingHandoffStore(hang=True))
        response = served_app.send(REPLY)

    assert response.status_code == 200
    store = tree(one_trace(memory)).child(SpanName.TURN_STORE)
    assert (store.span.status, store.span.attrs) == (
        SpanStatus.TIMEOUT,
        {"error_type": "TimeoutError"},
    )


# ── Review of PR 3: the confirm span's failures and cancel (leo 1) ───────────────────────────


def confirm_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, service: StandIn, setting: str
) -> tuple[int, Any]:
    """One widget confirm answered by `service`, tracing `setting`: status and body (the trace
    id, new per request, replaced)."""
    world = routed_world(monkeypatch, tmp_path)
    with serve_guarded(**world, trace_store=setting) as served_app:
        served_app.script()
        served_app.app.dependency_overrides[get_confirm_service] = lambda: service
        response = served_app.client.post(
            f"/v1/widget/actions/{ACTION}/confirm",
            json={"confirm_token": "Q7zx9TOKENtokenTOKEN_-"},
            headers=BEARER,
        )
    body = json.loads(response.text.replace(response.headers["x-trace-id"], "<trace id>"))
    return response.status_code, body


@pytest.mark.parametrize(
    ("error", "code"),
    [
        pytest.param(ConfirmFailed(), "confirm_failed", id="confirm_failed"),
        pytest.param(OutcomeUnknown(), "outcome_unknown", id="outcome_unknown"),
    ],
)
def test_a_failed_or_unknown_confirm_ends_its_span_error_never_refused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    memory: MemorySink,
    error: Exception,
    code: str,
) -> None:
    # leo 1 (review of PR 3): retryable infrastructure outcomes, counted apart from refusals by
    # PR 4; only `ActionNotFound` is `refused`. The 503 is the same with tracing off and on.
    seen = [confirm_once(monkeypatch, tmp_path, StandIn(error), s) for s in ("off", "on")]

    assert seen[0] == seen[1]
    assert seen[0][0] == 503 and seen[0][1]["error"] == code
    confirm = tree(one_trace(memory)).child(SpanName.CONFIRM)
    assert (confirm.span.status, confirm.span.attrs) == (
        SpanStatus.ERROR,
        {"error_type": type(error).__name__},
    )


@dataclass
class HungConfirm:
    """A confirm service that never answers: it says when it is waiting."""

    entered: asyncio.Event = field(default_factory=asyncio.Event)

    async def confirm(
        self, business_id: str, action_id: UUID, request: ConfirmRequest, *, trace_id: str
    ) -> ConfirmResponse:
        self.entered.set()
        await asyncio.Event().wait()
        raise AssertionError("never answers")


def test_a_cancel_through_the_widget_confirm_span_is_re_raised_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # leo 1 (review of PR 3), O4 (leo 2): the inline span adds no shield, timeout or mapping, and
    # `except Exception` around it never catches a cancel: the route's task ends cancelled, the
    # span `cancelled`. The route function is called as FastAPI calls it, its dependencies from
    # the served app (the widgets, the limits with a limiter that admits).
    with widget_turn(monkeypatch, tmp_path) as served_app:
        state = served_app.app.state
        widgets, limits = state.widgets, state.confirm_limits
    session = CustomerSession(
        business_id=BUSINESS,
        session_id=SESSION_ID,
        customer_ref=customer_ref_for(SESSION_ID),
        ui_language="en",
    )
    body = WidgetConfirmRequest.model_validate({"confirm_token": "Q7zx9TOKENtokenTOKEN_-"})

    async def scenario() -> tuple["asyncio.Task[object]", list[Span]]:
        service = HungConfirm()
        with opened() as buffer:
            task = asyncio.ensure_future(
                widget_confirm(
                    ACTION,
                    session,
                    body,
                    widgets,
                    cast(ConfirmService, service),
                    limits,
                    StarletteResponse(),
                )
            )
            await service.entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            spans, _ = buffer.close()
        return task, list(spans)

    task, spans = asyncio.run(scenario())

    assert task.cancelled()
    [confirm] = spans
    assert (confirm.name, confirm.status, confirm.attrs) == (
        SpanName.CONFIRM,
        SpanStatus.CANCELLED,
        {"error_type": "CancelledError"},
    )


# ── Review of PR 3: every hand-off's turn span says what the row would (noah F1-F3) ──────────


def hang(self: PendingActionStore, proposal: WriteProposal, context: ToolContext) -> Any:
    return asyncio.Event().wait()


def test_an_outer_bound_timeout_whose_store_failed_keeps_its_kind_and_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, memory: MemorySink
) -> None:
    # noah F1 (review of PR 3), his probe: one slow database overruns the turn's bound and fails
    # the store write. With no `widget_turns` row, the `turn` span is what says `turn_timeout`.
    with widget_turn(monkeypatch, tmp_path) as served_app:
        monkeypatch.setattr(PendingActionStore, "create", hang)
        settings = served_app.app.state.settings
        served_app.app.state.settings = settings.model_copy(
            update={"widget_turn_bound_seconds": 0.2}
        )
        served_app.use_store(RecordingHandoffStore(fail=OSError("refused")))
        response = served_app.send(PROPOSE)

    turn_sent = response.json()["turn"]
    assert (turn_sent["kind"], turn_sent["reason"]) == ("handoff", "turn_timeout")
    root = tree(one_trace(memory))
    assert root.names() == [SpanName.SESSION_LOOKUP, SpanName.TURN, SpanName.TURN_STORE]
    turn = root.child(SpanName.TURN)
    assert (turn.span.status, turn.span.attrs) == (
        SpanStatus.TIMEOUT,
        {"kind": "handoff", "reason": "turn_timeout", "priority": turn_sent["priority"]},
    )
    assert turn.child(SpanName.PROPOSAL_STORE).span.status is SpanStatus.CANCELLED
    store = root.child(SpanName.TURN_STORE)
    assert (store.span.status, store.span.attrs) == (SpanStatus.ERROR, {"error_type": "OSError"})


HANDOFF_PATHS: Final = [
    pytest.param({}, RAT_POISON, SpanStatus.HANDOFF, id="red flag"),
    pytest.param({"matcher": RaisingMatcher()}, REPLY, SpanStatus.HANDOFF, id="guard_error"),
    pytest.param({"guard_routes": "off"}, REPLY, SpanStatus.HANDOFF, id="guards_not_configured"),
]


@pytest.mark.parametrize(("overrides", "message", "status"), HANDOFF_PATHS)
def test_every_guard_hand_off_s_turn_span_carries_its_kind_reason_and_priority(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    memory: MemorySink,
    overrides: dict[str, Any],
    message: str,
    status: SpanStatus,
) -> None:
    # noah F2, F3 (review of PR 3): a guard's hand-off has no `agent_turn`, so a report reads it
    # from the row, else from this span; with `guard_routes = "off"` the turn has its span too.
    with widget_turn(monkeypatch, tmp_path, **overrides) as served_app:
        response = served_app.send(message)

    sent = response.json()["turn"]
    assert sent["kind"] == "handoff"
    root = tree(one_trace(memory))
    assert root.names() == [SpanName.SESSION_LOOKUP, SpanName.TURN, SpanName.TURN_STORE]
    turn = root.child(SpanName.TURN)
    assert RecordKind.AGENT_TURN not in turn.records
    expected = {"kind": "handoff", "reason": sent["reason"], "priority": sent["priority"]}
    assert (turn.span.status, turn.span.attrs) == (status, expected)


# ── Review of PR 3: tracing never costs the urgent hand-off (zara 5) ─────────────────────────


def full(self: TraceBuffer) -> bool:
    return True


@pytest.mark.parametrize("buffer_full", [False, True], ids=["buffer free", "buffer at its cap"])
def test_the_urgent_hand_off_is_stored_the_same_with_tracing_off_and_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, memory: MemorySink, buffer_full: bool
) -> None:
    # zara 5 (review of PR 3): the hand-off the store receives, not only the response bytes; and
    # with the buffer already at its cap (every `reserve()` False, counted) it is still stored.
    stored_by: dict[str, list[Any]] = {}
    dropped: dict[TraceDrop, int] = {}
    for setting in ("off", "on"):
        if setting == "on" and buffer_full:
            monkeypatch.setattr(TraceBuffer, "_full", full)
        world = routed_world(monkeypatch, tmp_path)
        with serve_guarded(**world, trace_store=setting) as served_app:
            store = RecordingHandoffStore()
            served_app.use_store(store)
            served_app.script()
            response = served_app.send(RAT_POISON)
            if setting == "on":
                dropped = dict(served_app.app.state.trace_counts.dropped())
        assert response.status_code == 200
        stored_by[setting] = [replace(handoff, trace_id="<trace id>") for handoff in store.written]
    [urgent] = stored_by["off"]
    assert (urgent.reason, urgent.priority) == ("safety", "urgent")
    assert stored_by["on"] == stored_by["off"]
    [trace] = memory.traces
    if buffer_full:
        assert dropped.get(TraceDrop.BUFFER_FULL, 0) >= 3  # lookup, turn, turn.store at least
        assert [span.name for span in trace.spans] == [SpanName.HTTP_REQUEST]
    else:
        assert TraceDrop.BUFFER_FULL not in dropped
        assert SpanName.TURN_STORE in {span.name for span in trace.spans}


@pytest.mark.parametrize("message", [RAT_POISON, QUESTION, REPLY, PROPOSE])
def test_the_writer_stores_every_edge_span_as_a_row_migration_0012_accepts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, message: str
) -> None:
    # 0012 is merged and frozen: PR 3 adds no span name and no attribute key. Through the real
    # writer (into memory), every edge span's row has a name 0012 lists and attributes its four
    # `attrs` CHECKs take (their Python mirror), and only the root carries the session.
    from tests.test_migrations import fits_the_attrs_checks, migration_0012
    from tests.trace.stores import use_memory_store

    module = migration_0012()
    store = use_memory_store(monkeypatch)
    monkeypatch.setattr(main, "trace_sink", ORIGINAL_TRACE_SINK)
    with widget_turn(monkeypatch, tmp_path) as served_app:
        response = served_app.send(message)

    assert response.status_code == 200
    spans = store.spans()
    names = {span["name"] for span in spans}
    assert {"session.lookup", "turn", "turn.store"} <= names <= set(module.SPAN_NAMES)
    for span in spans:
        assert fits_the_attrs_checks(json.loads(cast(str, span["attrs"])), module), span["name"]
    [root] = [span for span in spans if span["parent_span_id"] is None]
    assert root["session_id"] == SESSION_ID
    assert [span["session_id"] for span in spans if span is not root] == [None] * (len(spans) - 1)


# ── Responses unchanged by tracing ───────────────────────────────────────────────────────────


def exchange(served_app: GuardedServed, message: str, route: str) -> tuple[int, list[Any], Any]:
    if route == "widget":
        served_app.script()
        response = served_app.send(message)
    else:
        served_app.app.state.database = Registered(ScriptedConnection([]))
        response = served_app.client.post(
            "/v1/agent",
            json={"message": message, "customer_ref": "cust-001"},
            headers={BUSINESS_HEADER: BUSINESS},
        )
    # The trace id (new per request, also inside an answer) and a stored hand-off's id differ
    # between any two requests; the token is fresh each time. Everything else must be equal.
    body = json.loads(response.text.replace(response.headers["x-trace-id"], "<trace id>"))
    turn = body.get("turn", body)
    turn.pop("confirm_token", None)
    if isinstance(body.get("handoff"), dict):
        body["handoff"].pop("id", None)
    headers = [(k, v) for k, v in response.headers.multi_items() if k != "x-trace-id"]
    return response.status_code, headers, body


@pytest.mark.parametrize("route", ["agent", "widget"])
@pytest.mark.parametrize("message", [RAT_POISON, QUESTION, REPLY, PROPOSE])
def test_responses_are_unchanged_by_tracing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, message: str, route: str
) -> None:
    async def exists(self: Database, business_id: str) -> bool:
        return True

    monkeypatch.setattr(Database, "business_exists", exists)
    seen = []
    for setting in ("off", "on"):
        world = routed_world(monkeypatch, tmp_path)
        with serve_guarded(matcher=widget_lookup(), **world, trace_store=setting) as served_app:
            served_app.use_store(RecordingHandoffStore())
            seen.append(exchange(served_app, message, route))

    assert seen[0] == seen[1]
    assert seen[0][0] == 200


# ── The red-team answer runner's pipeline (tests/redteam/test_answer_runner.py:220-224) ─────


def test_trace_on__the_b_pipeline_routes_to_the_agents_own_guarded_answer_step() -> None:
    # The harness builds no wrapper even when the world's settings trace: lines 220-224 of the
    # answer runner's test hold as they are, and unwrap() changes nothing.
    from tests.redteam.standins import filled, seams
    from tests.redteam.suite import DATASET_DIR
    from vectapilot_api.guards.fake_limiter import FakeLimiter
    from vectapilot_api.redteam.agent import FixtureSource, MemoryStore, build_pipeline, world_of
    from vectapilot_api.redteam.chunks import RecordingSearch

    world = world_of(DATASET_DIR)
    world = replace(world, settings=world.settings.model_copy(update=ON))
    stand_ins = seams()
    case = filled("b-007")
    routed = build_pipeline(
        case.case,
        case.text,
        world,
        source=FixtureSource(),
        store=MemoryStore(),
        limiter=FakeLimiter(),
        seams=stand_ins,
    )

    answers = routed.service._answers
    assert unwrap(answers) is answers
    assert answers is routed.read_only._answers
    assert type(answers) is AnswerService and type(answers._search) is ScreeningSearchService
    assert answers._search._matcher is stand_ins.matcher
    assert isinstance(answers._search._search, RecordingSearch)
    assert wrappers_in(routed.service) == {} and wrappers_in(routed.read_only) == {}


def test_no_harness_module_names_a_trace_wrapper() -> None:
    from tests.trace.test_sink import harness_files

    names = {"edges", "traced", "unwrap", *(w.__name__ for w in TRACE_WRAPPERS)}
    found = [
        path.name
        for path in harness_files()
        for name in names
        if f"trace.{name}" in path.read_text("utf-8") or f" {name}(" in path.read_text("utf-8")
    ]
    assert found == []
