"""An in-process stand-in for the widget routes, on `httpx2.MockTransport`: no stack, no socket.

Bodies are built from the API's own response models (`widget.models`, `agent.responses`,
`actions.types`, `answer.types`), so the driver parses exactly the shapes the real routes send.
What a message turns into is decided by a word in the TEST-ONLY message: `answer` an answered
answer, `abstain` a `dont_know` answer, `booking` a `book` proposal, `ticket` a `create_ticket`
proposal, `reply` a reply, `person` a `customer_asked` hand-off, `routed` the router's
`human_request` hand-off, `red flag` an urgent `safety` hand-off, `unqueued` a hand-off whose row
was not stored; anything else a `guard_error` hand-off (what today's stack answers). `reply_text`
lets a test plant another business's canary in a reply. Every trace id is `TRACE_CANARY` unless
`unique_traces` is set: then each response gets its own (`UNIQUE_TRACE_BASE` plus a counter,
recorded in `traces`), as the real API's, for the ops report's join (kenji 5).

The session and confirm tokens are canaries: a test asserts neither ever reaches a file. Each
request is recorded with the input lines on disk at that moment, so a test can prove each input
line was written before its send.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final
from uuid import UUID, uuid4

import httpx2

from vectapilot_api.actions.types import ActionStatus, ConfirmResponse
from vectapilot_api.agent.responses import (
    ConfirmationResponse,
    HandoffReason,
    HandoffResponse,
    ReplyResponse,
)
from vectapilot_api.answer.types import AnswerResponse
from vectapilot_api.intents.policy import Priority
from vectapilot_api.intents.taxonomy import Intent
from vectapilot_api.tools.config import ToolName
from vectapilot_api.widget.models import HandoffQueued, MessageResponse, SessionCreated

SESSION_CANARY: Final = "sesscanary-7f3a-ZZZZ-session-token-value"
CONFIRM_CANARY: Final = "cnfCANARY7f3aQQQQwwww1"  # 22 characters: a ConfirmToken
assert len(CONFIRM_CANARY) == 22
TRACE_CANARY: Final = "7f3a" * 8
UNIQUE_TRACE_BASE: Final = 0x7F3A0000
"""`unique_traces`' n-th trace id is `f"{UNIQUE_TRACE_BASE + n:032x}"` (n from 1)."""
ORIGIN: Final = "http://localhost:8000"
WHEN: Final = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


@dataclass
class Seen:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes
    input_lines: list[dict[str, object]]


@dataclass
class FakeWidget:
    """The widget routes (module docstring). `inputs_glob` finds the run's `inputs.jsonl`."""

    search_root: Path | None = None
    session_status: int = 201
    ready_status: int = 200
    config_status: int = 200
    reply_text: str = "TEST-ONLY reply text"
    unique_traces: bool = False
    seen: list[Seen] = field(default_factory=list)
    actions: dict[UUID, str] = field(default_factory=dict)
    traces: list[str] = field(default_factory=list)

    def _trace(self) -> str:
        if not self.unique_traces:
            return TRACE_CANARY
        self.traces.append(f"{UNIQUE_TRACE_BASE + len(self.traces) + 1:032x}")
        return self.traces[-1]

    def _inputs(self) -> list[dict[str, object]]:
        if self.search_root is None:
            return []
        found = sorted(self.search_root.rglob("inputs.jsonl"))
        if not found:
            return []
        text = found[-1].read_text("utf-8")
        return [json.loads(x) for x in text.splitlines() if x.strip()]

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append(
            Seen(
                request.method,
                request.url.path,
                dict(request.headers),
                request.content,
                self._inputs(),
            )
        )
        method, path = request.method, request.url.path
        headers = {"x-trace-id": self._trace()}
        if method == "GET" and path == "/readyz":
            return httpx2.Response(self.ready_status, json={"status": "ready"})
        if method == "GET" and path.endswith("/config"):
            return httpx2.Response(self.config_status, json={})
        if method == "POST" and path == "/v1/widget/sessions":
            if self.session_status != 201:
                return httpx2.Response(self.session_status, json={"error": "widget_not_found"})
            created = SessionCreated(
                token=SESSION_CANARY,  # pydantic wraps it in the Secret
                expires_at=WHEN + timedelta(hours=1),
                lifetime_seconds=3600,
                ui_language="en",
                message_timeout_seconds=50.0,
                confirm_timeout_seconds=20.0,
            )
            return httpx2.Response(201, content=created.model_dump_json().encode())
        if request.headers.get("authorization") != f"Bearer {SESSION_CANARY}":
            return httpx2.Response(401, json={"error": "unauthorized"})
        if method == "POST" and path == "/v1/widget/messages":
            message = json.loads(request.content)["message"]
            trace = headers["x-trace-id"]
            return httpx2.Response(200, content=self._turn(message, trace), headers=headers)
        if method == "POST" and path == "/v1/widget/handoffs":
            queued = HandoffQueued(id=uuid4(), queued=True, follow_up=True)
            return httpx2.Response(200, content=queued.model_dump_json().encode())
        if method == "POST" and path.startswith("/v1/widget/actions/"):
            action_id = UUID(path.split("/")[4])
            token = json.loads(request.content)["confirm_token"]
            if self.actions.get(action_id) != token:
                return httpx2.Response(404, json={"error": "action_not_found"}, headers=headers)
            done = ConfirmResponse(
                action_id=action_id,
                tool=ToolName.BOOK,
                status=ActionStatus.EXECUTED,
                message="booked",
            )
            return httpx2.Response(200, content=done.model_dump_json().encode(), headers=headers)
        if method == "DELETE" and path == "/v1/widget/session":
            return httpx2.Response(204)
        return httpx2.Response(404, json={"error": "no such route"})

    def _turn(self, message: str, trace: str) -> bytes:
        for word, outcome in (("answer", "answered"), ("abstain", "dont_know")):
            if word in message:
                answer = AnswerResponse.model_validate(
                    {
                        "outcome": outcome,
                        "answer": "TEST-ONLY answer text" if outcome == "answered" else None,
                        "sources": [],
                        "confidence": {"value": 0.5},
                        "trace_id": trace,
                        "prompt_version": "test-only",
                    }
                )
                body = {
                    "turn": {
                        "kind": "answer",
                        "trace_id": trace,
                        "answer": answer.model_dump(mode="json"),
                    },
                    "handoff": None,
                }
                return json.dumps(body).encode()
        for word, tool in (("booking", ToolName.BOOK), ("ticket", ToolName.CREATE_TICKET)):
            if word in message:
                action_id = uuid4()
                self.actions[action_id] = CONFIRM_CANARY
                turn = ConfirmationResponse(
                    trace_id=trace,
                    action_id=action_id,
                    tool=tool,
                    summary="TEST-ONLY summary",
                    expires_at=WHEN + timedelta(minutes=10),
                    confirm_token=CONFIRM_CANARY,
                )
                return MessageResponse(turn=turn, handoff=None).model_dump_json().encode()
        if "reply" in message:
            reply = ReplyResponse(trace_id=trace, text=self.reply_text)
            return MessageResponse(turn=reply, handoff=None).model_dump_json().encode()
        reason, priority, intent = HandoffReason.GUARD_ERROR, Priority.URGENT, None
        if "person" in message:
            reason, priority = HandoffReason.CUSTOMER_ASKED, Priority.NORMAL
        if "routed" in message:
            reason, priority, intent = HandoffReason.ROUTED, Priority.NORMAL, Intent.HUMAN_REQUEST
        if "red flag" in message:
            reason = HandoffReason.SAFETY
        handoff = HandoffResponse(trace_id=trace, reason=reason, priority=priority, intent=intent)
        queued = HandoffQueued(id=uuid4(), queued=True, follow_up=False)
        if "unqueued" in message:
            queued = HandoffQueued(id=None, queued=False, follow_up=False)
        return MessageResponse(turn=handoff, handoff=queued).model_dump_json().encode()
