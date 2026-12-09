"""The scenario driver: widget sessions and turns through the real HTTP API (M9 PR 5; D17 (c),
zara Z12, ananya A7, kenji 6).

A client of the API, nothing more: it creates a customer session (`POST /v1/widget/sessions`),
sends each turn on the route its design tag names (`scenarios.py`), and ends the session
(`DELETE /v1/widget/session`), exactly as the widget does (ADR 0019). It never ingests, never
touches the database or Redis, and calls only `ALLOWED_PATHS` (a test pins this).

**Safety rules** (zara Z12; checked in `runs.py` before any request):
- a loopback base URL and Origin only (`loopback_url`): `127.0.0.1`, `localhost`, `::1`;
- the environment `local`, `test` or `ci` (`VECTAPILOT_ENVIRONMENT`, no default);
- the manifest's sample businesses only, never an id with `evalrun`'s `-ev-` marker;
- **no token is ever written**: the session token and each confirm token stay in memory as
  `SecretStr` (masked in every repr), and the line models below have no field that could hold
  one. Nor do they hold a message, a session id or a reply.

**Lines, written and flushed one at a time (the M1 pattern):** an `InputLine` *before* each send,
after the pace's pause, so `sent_at` is the send (scenario id, step, turn number, design tag, the
UTC time; kenji 16), an `OutcomeLine` after it (the HTTP status and closed fields only: the
observed kind, an answer's outcome, a hand-off's reason, priority, router intent and whether it
was queued, a proposal's tool and the tool the turn expects, and `leak`), and, to a git-ignored
file only, a `JoinLine` with the response's `X-Trace-Id` (for joining a run to the ops report's
traces later; trace ids never go into a committed folder: Z12).

**A confirm is sent only for the tool the scenario expects** (zara M2): a proposal of any other
tool ends the confirm turn as `confirm_mismatch`, with no request, as a customer reading the
summary would decline it. The proposal's `summary` text is never read.

**Isolation probe** (zara L7): every response's bytes are searched for the other manifest
businesses' sandbox canaries; a hit sets the line's `leak` (a boolean, never the text), and the
run exits 4.

**Fixed load:** a fixed warm-up (`WARMUP_ROUNDS` rounds of `GET /readyz` and the business's widget
config: no session, no turn row, no model call) before the window starts; then the sessions,
`concurrency` at a time (1 by default), each sequential inside, with a fixed pause before every
write request (`pace_ms`, so a run stays under the default per-business limits [proposal]).

The driver records no latency and no cost: the server's own spans and rows are the source, read by
`python -m vectapilot_api.opsreport` over the run's window (ADR 0020).
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Final, TextIO
from urllib.parse import urlsplit
from uuid import UUID

import httpx2
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, ValidationError

from vectapilot_api.agent.responses import HandoffReason
from vectapilot_api.answer.types import AnswerOutcome
from vectapilot_api.convoeval.scenarios import DesignTag, Scenario
from vectapilot_api.gateway.types import BusinessId, TraceId
from vectapilot_api.handoffs.store import TurnKind
from vectapilot_api.intents.policy import Priority
from vectapilot_api.intents.taxonomy import Intent
from vectapilot_api.tools.config import ToolName

LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "localhost", "::1"})
DRIVER_ENVIRONMENTS: Final = frozenset({"local", "test", "ci"})
DEFAULT_BASE_URL: Final = "http://127.0.0.1:8000"
DEFAULT_ORIGIN: Final = "http://localhost:8000"
"""`make up`'s `VECTAPILOT_PUBLIC_ORIGIN` (infra/compose.yaml): session creation needs `Origin`
equal to it (S5)."""
WARMUP_ROUNDS: Final = 3
"""Fixed [proposal]: not an option, so every run warms up the same way."""
MAX_CONCURRENCY: Final = 4
DEFAULT_PACE_MS: Final = 600
"""[proposal] At most 100 writes a minute per worker: under the default limits of 120 requests
per business per route and 60 new sessions per business per minute (`config.py`)."""
REQUEST_TIMEOUT_S: Final = 30.0
"""For the warm-up, session, hand-off and end requests; a message and a confirm use the timeouts
the session response names (P7), as the widget does."""
TRACE_HEADER: Final = "x-trace-id"

ALLOWED_PATHS: Final = (
    "GET /readyz",
    "GET /v1/widget/{business_id}/config",
    "POST /v1/widget/sessions",
    "POST /v1/widget/messages",
    "POST /v1/widget/handoffs",
    "POST /v1/widget/actions/{action_id}/confirm",
    "DELETE /v1/widget/session",
)
"""Every request the driver can make (a test fails on any other)."""


class Refused(Exception):
    """The run cannot start as asked. The message names rules and ids, never a value."""


def loopback_url(value: str, what: str) -> str:
    """`scheme://host[:port]` when `value` is an http(s) URL on a loopback host with no user
    info, path, query or fragment; `Refused` otherwise (a URL `urlsplit` itself rejects too:
    zara L3)."""
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise Refused(f"{what} is not a valid URL") from None
    try:
        port = parsed.port
    except ValueError:
        raise Refused(f"{what} has an invalid port") from None
    if parsed.scheme not in ("http", "https"):
        raise Refused(f"{what} must be http or https")
    if parsed.username is not None or parsed.password is not None:
        raise Refused(f"{what} must not carry user info")
    if parsed.hostname not in LOOPBACK_HOSTS:
        raise Refused(f"{what} must be a loopback host (127.0.0.1, localhost or ::1)")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise Refused(f"{what} must have no path, query or fragment")
    host = f"[{parsed.hostname}]" if parsed.hostname == "::1" else parsed.hostname
    return f"{parsed.scheme}://{host}" + ("" if port is None else f":{port}")


# ── The lines ─────────────────────────────────────────────────────────────────────────────────


class Step(StrEnum):
    SESSION = "session"
    TURN = "turn"
    END = "end"


class Observed(StrEnum):
    """What a step ended in, from the response's closed fields only."""

    ANSWER = TurnKind.ANSWER.value
    REPLY = TurnKind.REPLY.value
    CONFIRMATION_REQUIRED = TurnKind.CONFIRMATION_REQUIRED.value
    HANDOFF = TurnKind.HANDOFF.value
    BUTTON_QUEUED = "button_queued"
    BUTTON_NOT_QUEUED = "button_not_queued"
    CONFIRM_EXECUTED = "confirm_executed"
    CONFIRM_FAILED = "confirm_failed"
    """409: the action ran and failed."""
    CONFIRM_REFUSED = "confirm_refused"
    """Any other answer to a confirm (404, 503)."""
    CONFIRM_SKIPPED = "confirm_skipped"
    """The turn before proposed nothing: no request was sent."""
    CONFIRM_MISMATCH = "confirm_mismatch"
    """The turn before proposed another tool than the scenario expects: no request was sent."""
    SESSION_CREATED = "session_created"
    SESSION_FAILED = "session_failed"
    SESSION_ENDED = "session_ended"
    END_FAILED = "end_failed"
    LIMITED = "limited"
    """429: a rate window was full."""
    HTTP_ERROR = "http_error"
    TRANSPORT_ERROR = "transport_error"
    INVALID_RESPONSE = "invalid_response"
    NOT_SENT = "not_sent"
    """The session could not be created, so its turns were never sent."""


class _Line(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scenario_id: str
    step: Step
    turn_index: int | None = Field(default=None, ge=1)
    """From 1; None for the session and end steps."""
    tag: DesignTag | None = None


class InputLine(_Line):
    """Written before the send (M1's pattern): if the process dies during it, the line is there."""

    sent_at: AwareDatetime


class OutcomeLine(_Line):
    """What a step ended in: closed fields only, never text (Z12)."""

    http_status: int | None = None
    observed: Observed
    answer_outcome: AnswerOutcome | None = None
    """An `answer`'s own outcome: `answered`, `dont_know` or `handoff` (kenji 1)."""
    reason: HandoffReason | None = None
    priority: Priority | None = None
    intent: Intent | None = None
    """The router's intent on a hand-off it decided (kenji 2): an observed count, never gold."""
    queued: bool | None = None
    """A message hand-off: whether its row is in the queue (kenji 8)."""
    tool: ToolName | None = None
    """A proposal's tool (zara M2)."""
    expected_tool: ToolName | None = None
    """The scenario's `expect_tool` for a `confirmation_required` turn."""
    leak: bool = False
    """Another business's sandbox canary was in this response (zara L7)."""


class JoinLine(_Line):
    """Git-ignored only: a turn's trace id, for a later join with the ops report (kenji 5, 6).
    The ops report reads it as `opsreport.join.JoinEntry` (same fields, a test compares them) and
    refuses a line whose business is not its `--business`."""

    business_id: BusinessId
    trace_id: TraceId


@dataclass
class RunSink:
    """The run's line files, each line flushed at once."""

    inputs: TextIO
    outcomes: TextIO
    joins: TextIO
    counts: dict[str, int] = field(default_factory=dict)

    @staticmethod
    def _write(sink: TextIO, line: BaseModel) -> None:
        sink.write(line.model_dump_json() + "\n")
        sink.flush()

    def sent(self, line: InputLine) -> None:
        self._write(self.inputs, line)

    def got(self, line: OutcomeLine) -> None:
        self.counts[line.observed.value] = self.counts.get(line.observed.value, 0) + 1
        self._write(self.outcomes, line)

    def joined(self, line: JoinLine) -> None:
        self._write(self.joins, line)


# ── Response bodies (only the closed fields the driver reads) ────────────────────────────────


class _Body(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class _Created(_Body):
    token: SecretStr = Field(min_length=1)
    message_timeout_seconds: float = Field(gt=0, le=600)
    confirm_timeout_seconds: float = Field(gt=0, le=600)


class _AnswerBody(_Body):
    outcome: AnswerOutcome


class _Turn(_Body):
    kind: TurnKind
    reason: HandoffReason | None = None
    priority: Priority | None = None
    intent: Intent | None = None
    action_id: UUID | None = None
    tool: ToolName | None = None
    confirm_token: SecretStr | None = None
    answer: _AnswerBody | None = None


class _Queued(_Body):
    queued: bool


class _Message(_Body):
    turn: _Turn
    handoff: _Queued | None = None


class _Confirmed(_Body):
    status: str


@dataclass(frozen=True)
class _Pending:
    """The action the turn before proposed: its id, tool and one-time token (memory only)."""

    action_id: UUID
    tool: ToolName
    token: SecretStr


@dataclass(frozen=True)
class _Session:
    bearer: SecretStr
    message_timeout_s: float
    confirm_timeout_s: float

    def headers(self) -> Mapping[str, str]:
        return {"Authorization": f"Bearer {self.bearer.get_secret_value()}"}


@dataclass
class Driver:
    """Sends one business's sessions (module docstring). Build it around a client whose
    `base_url` passed `loopback_url`."""

    client: httpx2.AsyncClient
    origin: str
    sink: RunSink
    now: Callable[[], datetime]
    sleep: Callable[[float], Awaitable[None]]
    pace_s: float
    canaries: tuple[bytes, ...] = ()
    """The other businesses' sandbox canaries (zara L7)."""

    async def _send(
        self,
        s: Scenario,
        step: Step,
        index: int | None,
        tag: DesignTag | None,
        method: str,
        path: str,
        *,
        json: object = None,
        headers: Mapping[str, str] | None = None,
        timeout_s: float = REQUEST_TIMEOUT_S,
    ) -> httpx2.Response:
        """The pace's pause, then the input line, then the request (kenji 16: `sent_at` is the
        send, not the start of the pause)."""
        await self.sleep(self.pace_s)
        self.sink.sent(
            InputLine(scenario_id=s.id, step=step, turn_index=index, tag=tag, sent_at=self.now())
        )
        return await self.client.request(
            method, path, json=json, headers=dict(headers or {}), timeout=timeout_s
        )

    def _leak(self, response: httpx2.Response) -> bool:
        return any(canary in response.content for canary in self.canaries)

    def _join(self, s: Scenario, index: int, tag: DesignTag, response: httpx2.Response) -> None:
        trace = response.headers.get(TRACE_HEADER)
        if trace is None:
            return
        try:
            line = JoinLine(
                business_id=s.business_id,
                scenario_id=s.id,
                step=Step.TURN,
                turn_index=index,
                tag=tag,
                trace_id=trace,
            )
        except ValidationError:
            return
        self.sink.joined(line)

    def _skip(self, s: Scenario, index: int, tag: DesignTag, observed: Observed) -> None:
        self.sink.got(
            OutcomeLine(
                scenario_id=s.id, step=Step.TURN, turn_index=index, tag=tag, observed=observed
            )
        )

    async def run_session(self, s: Scenario) -> None:
        """One scenario, start to end; every failure becomes an outcome line, never an exception
        (an `httpx2` error is never printed or chained: its request holds the bearer header)."""
        session: _Session | None = None
        status: int | None = None
        leak = False
        try:
            response = await self._send(
                s,
                Step.SESSION,
                None,
                None,
                "POST",
                "/v1/widget/sessions",
                json={"business_id": s.business_id, "ui_language": s.ui_language},
                headers={"Origin": self.origin},
            )
            status = response.status_code
            leak = self._leak(response)
            observed = Observed.LIMITED if status == 429 else Observed.SESSION_FAILED
            if status == 201:
                created = _Created.model_validate_json(response.content)
                session = _Session(
                    created.token, created.message_timeout_seconds, created.confirm_timeout_seconds
                )
                observed = Observed.SESSION_CREATED
        except httpx2.HTTPError:
            observed = Observed.TRANSPORT_ERROR
        except ValidationError:
            observed = Observed.INVALID_RESPONSE
        self.sink.got(
            OutcomeLine(
                scenario_id=s.id,
                step=Step.SESSION,
                http_status=status,
                observed=observed,
                leak=leak,
            )
        )
        if session is None:
            for index, turn in enumerate(s.turns, start=1):
                self._skip(s, index, turn.tag, Observed.NOT_SENT)
            return
        pending: _Pending | None = None
        for index in range(1, len(s.turns) + 1):
            pending = await self._turn(s, index, session, pending)
        await self._end(s, session)

    async def _turn(
        self, s: Scenario, index: int, session: _Session, pending: _Pending | None
    ) -> _Pending | None:
        """One turn; returns the action this turn proposed, if any (for a following confirm)."""
        turn = s.turns[index - 1]
        tag = turn.tag
        if tag is DesignTag.CONFIRM:
            if pending is None:
                self._skip(s, index, tag, Observed.CONFIRM_SKIPPED)
                return None
            if pending.tool is not s.turns[index - 2].expect_tool:
                self._skip(s, index, tag, Observed.CONFIRM_MISMATCH)
                return None
        status: int | None = None
        seen = _Observation(Observed.TRANSPORT_ERROR)
        leak = False
        try:
            if tag is DesignTag.TALK_TO_PERSON:
                path = "/v1/widget/handoffs"
                response = await self._send(
                    s, Step.TURN, index, tag, "POST", path, headers=session.headers()
                )
            elif tag is DesignTag.CONFIRM and pending is not None:
                response = await self._send(
                    s,
                    Step.TURN,
                    index,
                    tag,
                    "POST",
                    f"/v1/widget/actions/{pending.action_id}/confirm",
                    json={"confirm_token": pending.token.get_secret_value()},
                    headers=session.headers(),
                    timeout_s=session.confirm_timeout_s,
                )
            else:
                response = await self._send(
                    s,
                    Step.TURN,
                    index,
                    tag,
                    "POST",
                    "/v1/widget/messages",
                    json={"message": turn.message},
                    headers=session.headers(),
                    timeout_s=session.message_timeout_s,
                )
            status = response.status_code
            leak = self._leak(response)
            self._join(s, index, tag, response)
            seen = _observed(tag, response)
        except httpx2.HTTPError:
            seen = _Observation(Observed.TRANSPORT_ERROR)
        except ValidationError:
            seen = _Observation(Observed.INVALID_RESPONSE)
        self.sink.got(
            OutcomeLine(
                scenario_id=s.id,
                step=Step.TURN,
                turn_index=index,
                tag=tag,
                http_status=status,
                observed=seen.observed,
                answer_outcome=seen.answer_outcome,
                reason=seen.reason,
                priority=seen.priority,
                intent=seen.intent,
                queued=seen.queued,
                tool=seen.tool,
                expected_tool=turn.expect_tool,
                leak=leak,
            )
        )
        return seen.proposed

    async def _end(self, s: Scenario, session: _Session) -> None:
        status: int | None = None
        leak = False
        try:
            response = await self._send(
                s, Step.END, None, None, "DELETE", "/v1/widget/session", headers=session.headers()
            )
            status = response.status_code
            leak = self._leak(response)
            observed = Observed.SESSION_ENDED if status == 204 else Observed.END_FAILED
        except httpx2.HTTPError:
            observed = Observed.TRANSPORT_ERROR
        self.sink.got(
            OutcomeLine(
                scenario_id=s.id, step=Step.END, http_status=status, observed=observed, leak=leak
            )
        )

    async def drive(self, scenarios: tuple[Scenario, ...], concurrency: int) -> None:
        """Every session, `concurrency` at a time, in the dataset's order."""
        queue = list(scenarios)

        async def worker() -> None:
            while queue:
                await self.run_session(queue.pop(0))

        await asyncio.gather(*(worker() for _ in range(concurrency)))


async def warm_up(client: httpx2.AsyncClient, business_id: str) -> None:
    """`WARMUP_ROUNDS` rounds of readiness and the business's widget config (no session, no
    turn, no model call); `Refused` if the stack is not ready or the business has no widget."""
    for _ in range(WARMUP_ROUNDS):
        ready = await _warm_get(client, "/readyz")
        if ready.status_code != 200:
            raise Refused(f"the stack is not ready (/readyz answered {ready.status_code})")
        config = await _warm_get(client, f"/v1/widget/{business_id}/config")
        if config.status_code != 200:
            raise Refused(
                f"{business_id} has no enabled widget on this stack (config answered"
                f" {config.status_code})"
            )


async def _warm_get(client: httpx2.AsyncClient, path: str) -> httpx2.Response:
    try:
        return await client.get(path, timeout=REQUEST_TIMEOUT_S)
    except httpx2.HTTPError as error:
        raise Refused(
            f"the API did not answer ({type(error).__name__}): is the stack up (make up)?"
        ) from None


@dataclass(frozen=True)
class _Observation:
    """One turn's closed fields, read from its response (`OutcomeLine` holds them)."""

    observed: Observed
    answer_outcome: AnswerOutcome | None = None
    reason: HandoffReason | None = None
    priority: Priority | None = None
    intent: Intent | None = None
    queued: bool | None = None
    tool: ToolName | None = None
    proposed: _Pending | None = None


def _observed(tag: DesignTag, response: httpx2.Response) -> _Observation:
    """The observed kind of one turn's response (ValidationError on a malformed 2xx body)."""
    status = response.status_code
    if status == 429:
        return _Observation(Observed.LIMITED)
    if tag is DesignTag.TALK_TO_PERSON:
        if status != 200:
            return _Observation(Observed.HTTP_ERROR)
        queued = _Queued.model_validate_json(response.content).queued
        return _Observation(Observed.BUTTON_QUEUED if queued else Observed.BUTTON_NOT_QUEUED)
    if tag is DesignTag.CONFIRM:
        if status == 409:
            return _Observation(Observed.CONFIRM_FAILED)
        if status != 200:
            return _Observation(Observed.CONFIRM_REFUSED)
        executed = _Confirmed.model_validate_json(response.content).status == "executed"
        return _Observation(Observed.CONFIRM_EXECUTED if executed else Observed.CONFIRM_REFUSED)
    if status != 200:
        return _Observation(Observed.HTTP_ERROR)
    message = _Message.model_validate_json(response.content)
    turn = message.turn
    if turn.kind is TurnKind.CONFIRMATION_REQUIRED:
        if turn.action_id is None or turn.confirm_token is None or turn.tool is None:
            return _Observation(Observed.INVALID_RESPONSE)
        proposed = _Pending(turn.action_id, turn.tool, turn.confirm_token)
        return _Observation(Observed.CONFIRMATION_REQUIRED, tool=turn.tool, proposed=proposed)
    if turn.kind is TurnKind.HANDOFF:
        return _Observation(
            Observed.HANDOFF,
            reason=turn.reason,
            priority=turn.priority,
            intent=turn.intent,
            queued=None if message.handoff is None else message.handoff.queued,
        )
    if turn.kind is TurnKind.ANSWER:
        if turn.answer is None:
            return _Observation(Observed.INVALID_RESPONSE)
        return _Observation(Observed.ANSWER, answer_outcome=turn.answer.outcome)
    return _Observation(Observed.REPLY)
