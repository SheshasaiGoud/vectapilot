"""Edge spans by wrapping (M9 PR 3; O4, leo 1, 2, 7, ananya A3, zara 2, Z8).

**Four delegating wrappers** around the collaborators `create_app` already injects into
`AgentService` (`agent/service.py`'s `router`, `answers`, `loop` and `store`), each typed against
its protocol (`IntentRouter`, `AnswerSource`, `TurnLoop`, `ProposalStore`):

- `TracedRouter`, span `router`: `intent`, `decided_by`, `priority`; `router_artifact` (below);
- `TracedAnswers`, span `answer`: `outcome`, `reason`, `model_called`, the counts `hits`,
  `evidence` and `cited`, and `top_score`;
- `TracedLoop`, span `loop`: `kind`; a hand-off's `reason` (status `handoff`); a proposal's `tool`;
- `TracedProposalStore`, span `proposal.store`: the proposal's `tool` and the stored
  `PendingAction`'s `action_id`.

They are built only by `create_app` and only when `trace_store = "on"` (`traced`), at the
`agent_service(...)` factory's arguments, outside `ScreeningProposalStore`, once per branch and
shared by both guarded services, so "every argument but `profiles` is the same object" (M7 G13)
still holds. Never inside `build_action_services`, never a reassignment of `app.state.*`, and no
harness builds one (tests/trace/test_edges.py). With tracing off nothing here is built, so M7's
G13 identity tests and the red-team gate see exactly what they saw before M9.

**Transparent** (O4, leo 7): every argument is forwarded as the same object (`progress`
included), the return value is returned as the same object, and an exception (a cancel
included) leaves unchanged, through `span()`, whose exit is synchronous and never suppresses.
The service's `propagate` types (`GuardRefused`, `GuardWithheld`, `GuardFailed`, the harness's
`CapReached`) end the span `refused`, never `error`. A wrapper inside `AgentService`'s own
`asyncio.timeout` sees that limit's expiry as `cancelled`, so a report never reads a timeout or a
hand-off reason from a wrapper's span (leo 7): it reads a turn's kind and reason from the
`widget_turns` row, then the route's `turn` span (`turn_attrs`, below), then the `agent_turn`
record, and a `turn` span the bound ended (`timeout` without `error_type`) makes the turn timed
out (`opsreport.traffic`). A wrapper never raises an exception of its own: reading the return
value is guarded, and an unexpected type sets nothing (counted).

**Never from arguments** (O1's wrapper rule, zara Z8, leo 4): no message, question, step model,
tool context, `customer_ref`, proposal arguments or summary, and no `repr`. `action_id` only from
`PendingAction.id` (here) or the confirm result (`confirm_attrs`); `router_artifact` only when the
sha256 the service records equals the loaded artifact's own, compared at construction (zara 2):
anything else is left out and counted (`SpanHandle.reject`).

`unwrap` returns the object a wrapper holds (`.inner`), or the object itself: trace-on variants of
M7's identity tests compare through it and allow only `TRACE_WRAPPERS` as the extra layer.

**The route modules' inline spans** (M8 code, O4) read their attributes here too: `turn_attrs`
for the response a widget turn sends (the reconciliation source for a turn without a
`widget_turns` row: a guard's hand-off has no `agent_turn`, noah F2) and `confirm_attrs` for the
confirm result. Unlike the wrappers they run at every setting, into the buffer the no-op sink
discards at the default (PR 1's design; leo and zara, review of PR 3). Nothing here formats a
value, keeps one, or logs.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from starlette.responses import Response

from vectapilot_api.actions.types import ConfirmResponse, PendingAction
from vectapilot_api.agent.responses import (
    AnswerKindResponse,
    ConfirmationResponse,
    HandoffResponse,
    ReplyResponse,
)
from vectapilot_api.agent.routing import IntentRouter, RouterProgress
from vectapilot_api.agent.service import AnswerSource, ProposalStore
from vectapilot_api.agent.types import (
    ConfirmationRequired,
    LoopLimits,
    StepModel,
    ToolRunner,
    TurnHandoff,
    TurnLoop,
    TurnOutcome,
    TurnReply,
)
from vectapilot_api.answer.types import AnswerRun
from vectapilot_api.intents.decide import RouteDecision
from vectapilot_api.intents.policy import RoutePolicy
from vectapilot_api.tools.types import ToolContext, WriteProposal
from vectapilot_api.trace.context import SpanHandle, span
from vectapilot_api.trace.types import SpanName, SpanStatus

Refused = tuple[type[BaseException], ...]
"""The service's `propagate` types: a span they end is `refused`."""


def _read(handle: SpanHandle, read: Callable[[], None]) -> None:
    """Run `read` (which only calls `handle.set` and `handle.mark` with closed fields); if it
    fails, count it and go on: a wrapper never raises an exception of its own."""
    try:
        read()
    except Exception:
        handle.reject()


class TracedRouter:
    """`IntentRouter`, with a `router` span (module docstring).

    Its `intent` is what the router returned, not necessarily the decision the service followed:
    a router that swallows its limit's cancel and returns ends this span `ok` with an intent,
    while the service drops that decision and hands off `router_failed` (leo 4, review of PR 3).
    The decision followed is the `agent_turn` record's; a report never reads it from here.

    `router_artifact`'s source rule compares `artifact` (the sha256 the service records) with
    `loaded` (the loaded router model's). In `create_app` both are the one `router_model`'s
    `artifact_sha256`, which `load_router_model` hashes from the artifact file's bytes, so zara 2
    holds by construction there and the comparison only guards a later miswiring of `artifact=`
    (leo 2, zara 3, review of PR 3)."""

    __slots__ = ("_artifact", "_foreign", "_refused", "inner")

    def __init__(
        self,
        inner: IntentRouter,
        *,
        refused: Refused,
        artifact: str | None,
        loaded: str | None,
    ) -> None:
        self.inner = inner
        self._refused = refused
        self._artifact = artifact
        """The sha256 the service records under `agent_router = on` (None: none)."""
        self._foreign = artifact is not None and artifact != loaded
        """Not the loaded artifact's own (zara 2): never set, and counted on each span."""

    async def route(
        self,
        message: str,
        *,
        policy: RoutePolicy,
        business_id: str,
        trace_id: str,
        progress: RouterProgress,
    ) -> RouteDecision:
        async with span(SpanName.ROUTER, refused=self._refused) as handle:
            if self._foreign:
                handle.reject()
            elif self._artifact is not None:
                handle.set(router_artifact=self._artifact)
            decision = await self.inner.route(
                message,
                policy=policy,
                business_id=business_id,
                trace_id=trace_id,
                progress=progress,
            )
            _read(handle, lambda: _decision_attrs(handle, decision))
            return decision


def _decision_attrs(handle: SpanHandle, decision: object) -> None:
    if not isinstance(decision, RouteDecision):
        handle.reject()
        return
    handle.set(
        intent=decision.intent,
        decided_by=decision.decided_by,
        priority=decision.route.priority,
    )


class TracedAnswers:
    """`AnswerSource`, with an `answer` span (module docstring). The rag route's records
    (`embedding_call`, `llm_call`, `rag_answer`) land under it, in emission order."""

    __slots__ = ("_refused", "inner")

    def __init__(self, inner: AnswerSource, *, refused: Refused) -> None:
        self.inner = inner
        self._refused = refused

    async def answer(self, business_id: str, question: str, *, trace_id: str) -> AnswerRun:
        async with span(SpanName.ANSWER, refused=self._refused) as handle:
            run = await self.inner.answer(business_id, question, trace_id=trace_id)
            _read(handle, lambda: _answer_attrs(handle, run))
            return run


def _answer_attrs(handle: SpanHandle, run: object) -> None:
    """O1's answer attributes: `outcome`, `reason`, `model_called`, the counts and the top score.
    Never a chunk or source id (zara Z5, ananya B1); the threshold (`min_score`) is the
    `rag_answer` child span's, which is configuration, not the return value."""
    if not isinstance(run, AnswerRun):
        handle.reject()
        return
    response = run.response
    handle.set(
        outcome=response.outcome,
        reason=run.reason,
        model_called=run.model_called,
        hits=len(run.hits),
        evidence=len(run.evidence),
        cited=len(response.sources),
        top_score=response.confidence.value,
    )


class TracedLoop:
    """`TurnLoop` (M5's H1 `run_turn`, called, never edited), with a `loop` span (module
    docstring). Its steps' `llm_call` and `tool_call` records land under it."""

    __slots__ = ("_refused", "inner")

    def __init__(self, inner: TurnLoop, *, refused: Refused) -> None:
        self.inner = inner
        self._refused = refused

    async def __call__(
        self, message: str, *, step_model: StepModel, tools: ToolRunner, limits: LoopLimits
    ) -> TurnOutcome:
        async with span(SpanName.LOOP, refused=self._refused) as handle:
            outcome = await self.inner(message, step_model=step_model, tools=tools, limits=limits)
            _read(handle, lambda: _outcome_attrs(handle, outcome))
            return outcome


def _outcome_attrs(handle: SpanHandle, outcome: object) -> None:
    if isinstance(outcome, TurnReply):
        handle.set(kind="reply")
    elif isinstance(outcome, TurnHandoff):
        handle.set(kind="handoff", reason=outcome.reason)
        handle.mark(SpanStatus.HANDOFF)
    elif isinstance(outcome, ConfirmationRequired) and isinstance(outcome.proposal, WriteProposal):
        handle.set(kind="confirmation_required", tool=outcome.proposal.tool)
    else:  # not an outcome: the service hands it off as `agent_error` (its record says so)
        handle.reject()


class TracedProposalStore:
    """`ProposalStore`, with a `proposal.store` span (module docstring), outside
    `ScreeningProposalStore`: a withheld ticket's `GuardWithheld` ends it `refused`. Only `create`
    exists here: the service calls nothing else, and `create_withheld` is the screening store's
    own call on the store inside it."""

    __slots__ = ("_refused", "inner")

    def __init__(self, inner: ProposalStore, *, refused: Refused) -> None:
        self.inner = inner
        self._refused = refused

    async def create(self, proposal: WriteProposal, context: ToolContext) -> PendingAction:
        async with span(SpanName.PROPOSAL_STORE, refused=self._refused) as handle:
            # `proposal.tool` is the one argument field O1 allows (a closed code).
            _read(handle, lambda: _proposal_attrs(handle, proposal))
            action = await self.inner.create(proposal, context)
            _read(handle, lambda: _action_attrs(handle, action))
            return action


def _proposal_attrs(handle: SpanHandle, proposal: object) -> None:
    if isinstance(proposal, WriteProposal):
        handle.set(tool=proposal.tool)
    else:
        handle.reject()


def _action_attrs(handle: SpanHandle, action: object) -> None:
    """`action_id` only from the stored `PendingAction` (zara 2); never its summary or token."""
    if isinstance(action, PendingAction):
        handle.set(action_id=action.id)
    else:
        handle.reject()


TRACE_WRAPPERS: Final = (TracedRouter, TracedAnswers, TracedLoop, TracedProposalStore)
"""The closed set of extra layers a trace-on `AgentService` may hold (leo 1, ananya A3)."""


def unwrap(value: object) -> object:
    """The object a trace wrapper holds, or `value` itself (module docstring)."""
    if isinstance(value, TRACE_WRAPPERS):
        return value.inner
    return value


@dataclass(frozen=True, slots=True)
class Collaborators:
    """What `create_app`'s `agent_service(...)` factory hands `AgentService` besides its
    profiles, gateway and limits: one set per branch, shared by both guarded services."""

    store: ProposalStore
    answers: AnswerSource
    loop: TurnLoop
    router: IntentRouter | None


def traced(
    plain: Collaborators, *, refused: Refused, artifact: str | None, loaded: str | None
) -> Collaborators:
    """`plain`, each wrapped once (module docstring): `create_app`'s alone, with `trace_store =
    "on"`. `refused` is the services' `propagate`; `artifact` the sha256 they record and `loaded`
    the loaded router model's own."""
    router = plain.router
    return Collaborators(
        store=TracedProposalStore(plain.store, refused=refused),
        answers=TracedAnswers(plain.answers, refused=refused),
        loop=TracedLoop(plain.loop, refused=refused),
        router=None
        if router is None
        else TracedRouter(router, refused=refused, artifact=artifact, loaded=loaded),
    )


# ── The route modules' inline spans (M8 code) ────────────────────────────────────────────────


def turn_attrs(handle: SpanHandle, turn: object, *, timed_out: bool) -> None:
    """The widget `turn` span's attributes, from the response the route sends: its kind, and a
    hand-off's reason, priority and intent (status `handoff`, or `timeout` when the outer bound
    ended the turn and `turn` is its `turn_timeout` hand-off); a limit's 429 (`refused`, with its
    status). Never text or guidance.

    **The reconciliation source for a turn without a `widget_turns` row** (noah F1, F2, review
    of PR 3): a guard's hand-off (red flag, language, budget, `guard_error`,
    `guards_not_configured`) has no `agent_turn` record, and an outer-bound timeout's
    `agent_turn` says only `error`; so the ops report (`opsreport.traffic`) reads a turn's kind and
    reason from the row, then from this span, then from `agent_turn`, and counts a turn whose span
    this function marked `timeout` as timed out. Only that mark leaves `timeout` without
    `error_type`: a stray `TimeoutError` leaving the span (`bounded_turn` re-raises one that is not
    its bound's) also ends it `timeout`, with `error_type`, and is not counted (diego 1, round 2).
    `priority` and `intent` are recorded for the same reconciliation, but the report reads neither
    today (no priority cell; the intent stays `agent_turn`'s). They are the response's own closed
    fields, the row's values, read outside `AgentService`'s timeout (not a wrapper's status,
    leo 7)."""

    def read() -> None:
        if isinstance(turn, HandoffResponse):
            handle.set(
                kind="handoff", reason=turn.reason, priority=turn.priority, intent=turn.intent
            )
            handle.mark(SpanStatus.TIMEOUT if timed_out else SpanStatus.HANDOFF)
        elif isinstance(turn, ReplyResponse | ConfirmationResponse | AnswerKindResponse):
            handle.set(kind=turn.kind)
        elif isinstance(turn, Response):
            handle.set(http_status=turn.status_code)
            handle.mark(SpanStatus.REFUSED)
        else:
            handle.reject()

    _read(handle, read)


def confirm_attrs(handle: SpanHandle, result: object) -> None:
    """The widget `confirm` span's attributes, from the confirm result: `action_id` (zara 2),
    `tool` and `outcome` (`executed` or `failed`). Never the result's output or message.

    `outcome` reads `executed` for a first confirm and for a W5 replay alike: a report takes the
    confirm's outcome from the child `tool_call` record (phase `confirm`), never from this span
    (noah F5, review of PR 3)."""

    def read() -> None:
        if not isinstance(result, ConfirmResponse):
            handle.reject()
            return
        handle.set(action_id=result.action_id, tool=result.tool, outcome=result.status)

    _read(handle, read)
