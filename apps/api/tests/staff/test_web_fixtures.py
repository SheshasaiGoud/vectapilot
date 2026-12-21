"""The staff dashboard's fixtures against the API's own models (M8 PR 5's fixture guard; S9, S18).

`apps/web/fixtures/staff/*.json` are the bodies the dashboard's unit and browser tests are built
on. Each case names the class its body validates against (`model`); this guard validates every
case in JSON mode, as the API sends it, so a dashboard test can never rest on a shape the API
cannot produce, and a change to a staff model that the dashboard has not followed fails here.
It mirrors PR 4's widget guard (`apps/api/tests/widget/test_web_fixtures.py`).

**Where it runs.** In the required `api` job, next to PR 4's widget guard (shesha, 2026-11-30:
moved here from `apps/web/scripts/` once PR 3 and its follow-up merged), with the API's own
virtualenv; the fixtures are read from `apps/web/` by a fixed path from this file.

- **Response models** (`staff.router.StaffMe`, `staff.models`, `staff.review`): a strict
  `model_validate_json` on the body (the dashboard's parser needs JSON `true`, never `"yes"`), at
  a status the route declares for it.
- **The rules the server derives** (`staff.handoffs`): every queue item's `system`,
  `urgent_notice`, `takes_label` and `takes_reply` equal what `is_system`, `urgent_notice`,
  `takes_label` and `takes_reply` compute from its priority, reason and origin, so a fixture can
  never show an urgent or unscreened item as plain "system", a label control the API would
  refuse, or a reply box on a row the widget never polls. A page's items are in the API's order
  (`queue_rank`: urgent, unscreened below urgent, high, normal; then `group_position`, ledger N5;
  then `created_at`, then `id`); its `urgent_open` is at least its own unresolved urgent items and
  its `unscreened_open` at least its own unresolved unscreened items below urgent; an item's
  `group_size` is null exactly on a resolved item and never below its `group_position` (both null,
  and position 0 in the cursor, exactly on a page whose `order` is `arrival`); the burst
  numbers (`urgent_groups`, `urgent_recent`) are at most `urgent_open`, and `urgent_groups` is at
  least 1 while one is open; a cursor has the form the route gives. Its
  `ahead_marks` (M9 PR 6b) are what one snapshot gives: rank 0 then rank 1, distinct ids,
  exactly `urgent_open` of rank 0 and `unscreened_open` of rank 1 (up to `AHEAD_MAX`), none for
  a resolved item on the page, and, while not cut, every unresolved item of rank 0 or 1 on the
  page among them with its own `count` and rank, in the page's order. `AHEAD_MAX` in `types.ts`
  is the API's.
- **Decisions** (`staff.review`): a value exactly with `corrected`; a field's current decision is
  never `withdrawn` (a withdrawn field shows none).
- **Metrics** (`staff.metrics`, M9 PR 6; D20 (a), O15): no key anywhere names cost, a price, a
  model, an alias or a catalog, and the counts agree as one report gives them: each list's k adds
  up to its own n (`turns`, or `answer_turns` for outcomes), hand-offs by reason to the hand-off
  kind, abstain reasons to at most the answers not answered (a `dont_know` may carry no reason);
  the latency cells are `all`, `answered`, then one per kind, each kind cell's n its kind's count,
  and their timeouts add up to `timeouts`; the window is the one its name says (24 h, 7 days, or
  whole retention days from 1 to 90); the turn rows read hold at least the served turns' own; and
  `lower_bound` is exactly an incomplete (or malformed) trace or a stored drop, the owner CLI's
  rule (a turn without its row is shown beside it, never in it); every `kind_source` code is one
  of `opsreport.traffic.KindSource` (PR 3's `turn` included), and the turns whose kind is read
  from anything but the row are exactly `turns_without_row` (`traffic._turn` reads the row
  whenever there is one). The same check runs on the route's own output for synthetic row
  sets (`test_the_metrics_guard_holds_on_the_routes_output`), so no rule is stricter than the
  report.
- **Error bodies**, mirrored here because the API builds them as plain JSON: `TypedError` is
  exactly `{detail, error}` with a code on `ROUTE_CODES`' list for that route and status, each
  code named in the module that raises it; `ClosedValidation` is `auth.http`'s closed 422.
- **`none`**: a 204 with no body, or a body the dashboard must survive and the API never sends:
  it must *not* validate against the route's success model.
- **Routes**: each file's `route` is a registered staff route, and each case's status is one it
  declares.
- **What the dashboard sends** (noah's PR 5 review), `fixtures/staff/requests/`: every resolve and
  decision body in `bodies.json` validates strictly against `ResolveRequest` / `DecisionRequest`
  and fits the response fixture it is sent from (a label exactly where `takes_label`, a reply only
  where `takes_reply`, `seen_count` its `count`); every label and decision value has a body; and
  every row of `texts.json` is accepted or refused by the API's own rules (`DecisionRequest` and
  `decision_refusal`; `ResolveRequest`) exactly as it says. The unit tests drive the controller and
  `core/validate.ts` with the same files, so dashboard → fixture → API is one chain.
- **The dashboard's vocabularies** (zara's and noah's PR 5 reviews): each `export const X = [...]
  as const` list in `src/staff/api/types.ts` equals the values of the enum the API's model field
  uses (the metrics page's `METRICS_WINDOWS` included, M9 PR 6; `HANDOFF_REASONS` is
  `QueueItem.reason`'s `HandoffReason`, m9/reason-pin: `core/words.ts` is typed by it, so a new
  reason cannot show as "Reason code: x" unnoticed), `METRICS_KIND_SOURCES` is
  `opsreport.traffic.KindSource` itself, in its order (a `Literal` the response's codes are not
  typed with, so nothing else pinned it: PR 3 added `turn` and the page fell back to a code), and
  `REPLY_MAX` / `VALUE_MAX` in
  `src/staff/core/validate.ts` equal the request models' `max_length`. A new priority, status or
  action state would otherwise blank a page behind "could not be loaded", and a renamed label
  would make every resolve a 422. `UNSCREENED_REASONS` there equals
  `staff.handoffs.UNSCREENED_REASONS` (the dashboard's page-1 unseen rule takes the items of rank
  0 or 1 by it), and `QUEUE_CURSOR` in `src/staff/api/routes.ts` is
  `staff.handoffs.CURSOR_PATTERN` itself (a page with a next cursor of another form is
  unreadable), with `QUEUE_CURSOR_MAX` its `CURSOR_MAX` (N5: a `v3` cursor can be longer than an
  id). Ledger N5's UI: `QUEUE_ORDERS` is `QueuePageResponse.order`'s enum, `URGENT_RECENT_LINE`
  the API's burst threshold and `URGENT_RECENT_MINUTES` its window in minutes, and the queue
  route's codes include `group_of`'s 404 `handoff_not_found`.

The red proofs (`test_the_guard_refuses_*`) run the same check on broken copies of real cases.
"""

import copy
import enum
import inspect
import json
import re
import types
import typing
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Final

import pytest
from annotated_types import MaxLen
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError

from tests.auth.fakes import BUSINESS as METRICS_BUSINESS
from tests.staff.test_metrics import NOW as METRICS_NOW
from tests.staff.test_metrics import metrics_row_sets
from tests.widget.test_web_fixtures import RateLimited
from vectapilot_api.auth import dependencies as auth_dependencies
from vectapilot_api.auth.dependencies import POLL_HEADER
from vectapilot_api.guards import types as guard_types
from vectapilot_api.guards.limits import RATE_LIMITED, RATE_LIMITED_DETAIL
from vectapilot_api.intents.policy import Priority
from vectapilot_api.kb.errors import INVALID_REQUEST
from vectapilot_api.opsreport import traffic as ops_traffic
from vectapilot_api.opsreport.rows import ReportWindow
from vectapilot_api.staff import extractions as staff_extractions
from vectapilot_api.staff import handoffs as staff_handoffs
from vectapilot_api.staff import metrics as staff_metrics
from vectapilot_api.staff import queue as staff_queue
from vectapilot_api.staff import review as staff_review
from vectapilot_api.staff import router as staff_router
from vectapilot_api.staff.extractions import Decision, DecisionRefusal
from vectapilot_api.staff.handoffs import Refusal, StaffLabel
from vectapilot_api.staff.metrics import (
    DropCount,
    MetricsWindow,
    StaffMetricsResponse,
    summarize,
)
from vectapilot_api.staff.models import (
    ActionItem,
    HandoffDetailResponse,
    QueueItem,
    QueuePageResponse,
    ResolveRequest,
)
from vectapilot_api.staff.review import (
    DecisionRequest,
    DecisionResponse,
    ExtractionDetailResponse,
    ReviewField,
    ReviewItem,
    ReviewPageResponse,
)
from vectapilot_api.staff.router import StaffMe
from vectapilot_api.trace.rows import RETENTION_DAYS

WEB_DIR: Final = Path(__file__).resolve().parents[3] / "web"
FIXTURES: Final = WEB_DIR / "fixtures" / "staff"
REQUESTS: Final = FIXTURES / "requests"
TYPES_TS: Final = WEB_DIR / "src" / "staff" / "api" / "types.ts"
VALIDATE_TS: Final = WEB_DIR / "src" / "staff" / "core" / "validate.ts"
ROUTES_TS: Final = WEB_DIR / "src" / "staff" / "api" / "routes.ts"

# The fixtures this guard was written against (2026-11-30): a glob that finds fewer is a moved
# folder or a deleted file, never a silent pass.
MIN_FILES: Final = 11
MIN_CASES: Final = 108


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TypedError(_Closed):
    """`kb.errors.kb_error_handler`'s body: a fixed text and a code, nothing else."""

    detail: StrictStr = Field(min_length=1)
    error: StrictStr = Field(pattern=r"^[a-z][a-z_]*$")


class Problem(_Closed):
    loc: list[StrictStr]
    type: StrictStr


class ClosedValidation(_Closed):
    """`auth.http`'s closed 422: locations and error types, never the input."""

    detail: StrictStr
    error: StrictStr
    problems: list[Problem] = Field(min_length=1)


# ── Error codes per route and status ──────────────────────────────────────────────────────────

NAMED: Final[list[tuple[ModuleType, str]]] = []
"""Each listed code and the module that raises it by name (`test_every_listed_code_is_raised`)."""


def _raised_in(module: ModuleType, *codes: str) -> frozenset[str]:
    NAMED.extend((module, code) for code in codes)
    return frozenset(codes)


def _codes(*members: Refusal | DecisionRefusal) -> frozenset[str]:
    """Codes imported from the refusal enums (never retyped)."""
    return frozenset(member.value for member in members)


_HEADER: Final = _raised_in(auth_dependencies, "business_header_refused")
_UNAUTHORIZED: Final = _raised_in(auth_dependencies, "unauthorized")
_SESSION_STORE: Final = _raised_in(auth_dependencies, "session_store_unavailable")
_ROLE: Final = _raised_in(auth_dependencies, "role_refused")
_CROSS_SITE: Final = _raised_in(auth_dependencies, "cross_site_refused")
_JSON_ONLY: Final = _raised_in(auth_dependencies, "json_only")
_LOGIN_LIMITS: Final = _raised_in(guard_types, "limits_unavailable")  # M10 PR 9: DecidedBy
_QUEUE_STORE: Final = _raised_in(staff_queue, "handoff_store_unavailable")
_REVIEW_STORE: Final = _raised_in(staff_review, "extraction_store_unavailable")
_QUEUE_CURSOR: Final = _raised_in(staff_queue, "invalid_cursor")
_REVIEW_CURSOR: Final = _raised_in(staff_review, "invalid_cursor")
_METRICS_WINDOW: Final = _raised_in(staff_metrics, "window_too_large")
_METRICS_STORE: Final = _raised_in(
    staff_metrics,
    "metrics_timeout",
    "metrics_store_unavailable",
    "metrics_unavailable",
    "metrics_busy",
)

_READ: Final[dict[int, frozenset[str]]] = {
    400: _HEADER,
    401: _UNAUTHORIZED,
    403: _ROLE,
    503: _SESSION_STORE,
}
"""Every route behind `require_staff`: the header refusal, the one 401, the role, S14's 503."""
_WRITE: Final[dict[int, frozenset[str]]] = {**_READ, 403: _ROLE | _CROSS_SITE, 415: _JSON_ONLY}
"""Plus S5's CSRF dependency on every non-GET route."""


def _merge(*maps: Mapping[int, frozenset[str]]) -> dict[int, frozenset[str]]:
    merged: dict[int, frozenset[str]] = {}
    for one in maps:
        for status_code, codes in one.items():
            merged[status_code] = merged.get(status_code, frozenset()) | codes
    return merged


_HANDOFF: Final = "/v1/staff/handoffs/{}"
_EXTRACTION: Final = "/v1/staff/extractions/{}"
ROUTE_CODES: Final[dict[tuple[str, str], dict[int, frozenset[str]]]] = {
    ("POST", "/v1/staff/login"): {
        400: _HEADER,
        401: _UNAUTHORIZED,
        403: _CROSS_SITE,
        415: _JSON_ONLY,
        503: _SESSION_STORE | _LOGIN_LIMITS,
    },
    ("POST", "/v1/staff/logout"): _WRITE,
    ("GET", "/v1/staff/me"): _READ,
    # Ledger N5: `?group_of=<id>` for an unknown, expired or another business's id is the one 404.
    ("GET", "/v1/staff/handoffs"): _merge(
        _READ, {404: _codes(Refusal.NOT_FOUND), 422: _QUEUE_CURSOR, 503: _QUEUE_STORE}
    ),
    ("GET", _HANDOFF): _merge(_READ, {404: _codes(Refusal.NOT_FOUND), 503: _QUEUE_STORE}),
    ("POST", f"{_HANDOFF}/claim"): _merge(
        _WRITE,
        {
            404: _codes(Refusal.NOT_FOUND),
            409: _codes(Refusal.ALREADY_CLAIMED),
            503: _QUEUE_STORE,
        },
    ),
    ("POST", f"{_HANDOFF}/resolve"): _merge(
        _WRITE,
        {
            404: _codes(Refusal.NOT_FOUND),
            409: _codes(Refusal.NOT_CLAIMED, Refusal.CHANGED),
            422: _codes(Refusal.LABEL_REQUIRED, Refusal.LABEL_REFUSED, Refusal.REPLY_NOT_SHOWN),
            503: _QUEUE_STORE,
        },
    ),
    ("GET", "/v1/staff/extractions"): _merge(_READ, {422: _REVIEW_CURSOR, 503: _REVIEW_STORE}),
    ("GET", _EXTRACTION): _merge(
        _READ, {404: _codes(DecisionRefusal.EXTRACTION_NOT_FOUND), 503: _REVIEW_STORE}
    ),
    ("POST", f"{_EXTRACTION}/fields/{{}}/decisions"): _merge(
        _WRITE,
        {
            404: _codes(DecisionRefusal.EXTRACTION_NOT_FOUND, DecisionRefusal.FIELD_NOT_FOUND),
            409: _codes(
                DecisionRefusal.NOT_IN_REVIEW,
                DecisionRefusal.NOTHING_TO_WITHDRAW,
                DecisionRefusal.CHANGED,
            ),
            422: _codes(DecisionRefusal.CORRECTION_UNCHANGED),
            503: _REVIEW_STORE,
        },
    ),
    ("GET", "/v1/staff/metrics"): _merge(_READ, {422: _METRICS_WINDOW, 503: _METRICS_STORE}),
}
"""The typed-error codes each staff route the dashboard calls can send at each status. A
fixture's code must be on its own route's list: the dashboard branches on exact codes (a 409
`handoff_changed` reloads, a 409 `not_claimed` does not), so a borrowed code must fail here."""


# ── The checks ───────────────────────────────────────────────────────────────────────────────


def _body(case: Mapping[str, Any]) -> str:
    return json.dumps(case["body"])


def _check_typed(case: Mapping[str, Any], method: str, path: str) -> None:
    body = TypedError.model_validate_json(_body(case), strict=True)
    allowed = ROUTE_CODES.get((method, path), {}).get(case["status"], frozenset())
    assert body.error in allowed, (
        f"{method} {path} never answers {case['status']} {body.error!r}: {sorted(allowed)}"
    )


def _check_closed_422(case: Mapping[str, Any], method: str, path: str) -> None:
    body = ClosedValidation.model_validate_json(_body(case), strict=True)
    assert (body.detail, body.error) == (INVALID_REQUEST, "invalid_request")


def _derived(item: QueueItem) -> None:
    """The four fields the server derives (module docstring), from `staff.handoffs` itself."""
    assert item.system == staff_handoffs.is_system(item.reason), f"{item.reason}: system"
    assert item.urgent_notice == staff_handoffs.urgent_notice(item.priority, item.reason), (
        f"a {item.priority} {item.reason} item's urgent_notice"
    )
    assert item.takes_label == staff_handoffs.takes_label(item.origin, item.reason), "takes_label"
    assert item.takes_reply == staff_handoffs.takes_reply(item.priority, item.reason), "takes_reply"


def _check_page(case: Mapping[str, Any], method: str, path: str) -> None:
    page = QueuePageResponse.model_validate_json(_body(case), strict=True)
    for item in page.items:
        _derived(item)
    urgent = sum(
        1
        for item in page.items
        if item.priority is Priority.URGENT and item.status.value != "resolved"
    )
    assert page.urgent_open >= urgent, "urgent_open counts at least this page's urgent items"
    unscreened = sum(
        1
        for item in page.items
        if staff_handoffs.queue_rank(item.priority, item.reason) == staff_handoffs.UNSCREENED_RANK
        and item.status.value != "resolved"
    )
    assert page.unscreened_open >= unscreened, (
        "unscreened_open counts at least this page's unscreened items below urgent"
    )
    arrival = page.order is staff_handoffs.QueueOrder.ARRIVAL
    for item in page.items:
        if arrival:
            assert (item.group_position, item.group_size) == (None, None), "arrival: no group"
            continue
        assert item.group_position is not None, "a fair page's item has its group_position"
        resolved = item.status.value == "resolved"
        assert (item.group_size is None) is resolved, "group_size is null on a resolved item only"
        assert item.group_size is None or item.group_position <= item.group_size, "in its group"
    assert page.urgent_groups <= page.urgent_open, "urgent_groups: at most one per urgent item"
    assert page.urgent_recent <= page.urgent_open, "urgent_recent: urgent items, recent ones"
    assert (page.urgent_groups >= 1) is (page.urgent_open >= 1), "a group per open urgent item set"
    order = [
        (
            staff_handoffs.queue_rank(item.priority, item.reason),
            0 if arrival else item.group_position,
            item.created_at,
            item.id,
        )
        for item in page.items
    ]
    assert order == sorted(order), "the page is in queue_rank, group_position, created_at, id order"
    if page.next_cursor is not None:
        assert re.fullmatch(staff_handoffs.CURSOR_PATTERN, page.next_cursor), "queue cursor form"
        cursor = staff_handoffs.QueueCursor.parse(page.next_cursor)
        assert (cursor.position == 0) is arrival, "an arrival page's cursor carries position 0"
    _check_marks(page)


def _check_marks(page: QueuePageResponse) -> None:
    """The marks one snapshot gives beside this page (module docstring)."""
    marks = page.ahead_marks
    ranks = [mark.rank for mark in marks]
    assert ranks == sorted(ranks), "the marks are in the queue's order: rank 0, then rank 1"
    assert len({mark.id for mark in marks}) == len(marks), "one mark per hand-off"
    resolved = {item.id for item in page.items if item.status.value == "resolved"}
    assert not resolved & {mark.id for mark in marks}, "a resolved item has no mark"
    urgent = min(staff_handoffs.AHEAD_MAX, page.urgent_open)
    unscreened = min(staff_handoffs.AHEAD_MAX - urgent, page.unscreened_open)
    assert ranks.count(staff_handoffs.URGENT_RANK) == urgent, "a mark per urgent_open"
    assert ranks.count(staff_handoffs.UNSCREENED_RANK) == unscreened, "a mark per unscreened_open"
    if len(marks) == staff_handoffs.AHEAD_MAX:
        return  # cut: the page may show items past the last mark
    ahead = [
        (item.id, item.count, staff_handoffs.queue_rank(item.priority, item.reason))
        for item in page.items
        if item.status.value != "resolved"
        and staff_handoffs.queue_rank(item.priority, item.reason) <= staff_handoffs.UNSCREENED_RANK
    ]
    shown = {item_id for item_id, _, _ in ahead}
    keyed = [(mark.id, mark.count, mark.rank) for mark in marks if mark.id in shown]
    assert keyed == ahead, "each page item of rank 0 or 1 is marked, with its count, in order"


def _check_item(case: Mapping[str, Any], method: str, path: str) -> None:
    _derived(QueueItem.model_validate_json(_body(case), strict=True))


def _check_detail(case: Mapping[str, Any], method: str, path: str) -> None:
    detail = HandoffDetailResponse.model_validate_json(_body(case), strict=True)
    _derived(detail)
    assert (detail.reply is None) == (detail.replied_at is None), "replied_at exactly with reply"
    if detail.status.value != "resolved":
        assert detail.staff_label is None and detail.resolved_by is None, "only resolved rows"


def _check_review_page(case: Mapping[str, Any], method: str, path: str) -> None:
    page = ReviewPageResponse.model_validate_json(_body(case), strict=True)
    for item in page.items:
        assert item.decided <= item.in_review <= item.fields, "counts nest"
        assert (item.status.value == "complete") == (item.in_review == 0), "complete: no review"
    if page.next_cursor is not None:
        assert re.fullmatch(staff_extractions.CURSOR_PATTERN, page.next_cursor), "review cursor"
        staff_extractions.ReviewCursor.parse(page.next_cursor)


def _check_extraction(case: Mapping[str, Any], method: str, path: str) -> None:
    detail = ExtractionDetailResponse.model_validate_json(_body(case), strict=True)
    for field in detail.fields:
        current = field.decision
        if current is None:
            continue
        assert current.decision is not Decision.WITHDRAWN, "a withdrawn field shows no decision"
        assert (current.value is not None) == (current.decision is Decision.CORRECTED), (
            "a value exactly with `corrected`"
        )
        assert field.decisions >= 1, "a current decision is one of the field's decisions"


def _check_decision(case: Mapping[str, Any], method: str, path: str) -> None:
    stored = DecisionResponse.model_validate_json(_body(case), strict=True)
    assert (stored.value is not None) == (stored.decision is Decision.CORRECTED), (
        "a value exactly with `corrected`"
    )


METRICS_FORBIDDEN: Final = ("cost", "usd", "price", "model", "alias", "catalog")
"""No key of the metrics body holds one of these (D20 (a), question 11)."""
METRICS_WINDOWS: Final[dict[str, timedelta]] = {"24h": timedelta(hours=24), "7d": timedelta(days=7)}


def _all_keys(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _all_keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from _all_keys(item)


def _sums_to(values: Iterable[Any], k: int, n: int, what: str) -> None:
    listed = list(values)
    assert all(value.n == n for value in listed), f"{what}: every n is {n}"
    assert sum(value.k for value in listed) == k, f"{what}: the k add up to {k}"


def _check_metrics(case: Mapping[str, Any], method: str, path: str) -> None:
    """The metrics body as one report gives it (module docstring)."""
    for key in _all_keys(case["body"]):
        assert not any(part in key.lower() for part in METRICS_FORBIDDEN), f"key {key!r}"
    body = StaffMetricsResponse.model_validate_json(_body(case), strict=True)
    length = body.until - body.since
    if body.window.value in METRICS_WINDOWS:
        assert length == METRICS_WINDOWS[body.window.value], f"a {body.window.value} window"
    else:
        low, high = RETENTION_DAYS
        assert length.seconds == 0 and length.microseconds == 0, "whole retention days"
        assert low <= length.days <= high, "retention is 1 to 90 days"
    turns = body.turns
    kinds = {count.code: count.k for count in body.turns_by_kind}
    _sums_to(body.turns_by_kind, turns, turns, "turns_by_kind")
    _sums_to(body.kind_source, turns, turns, "kind_source")
    sources = literal_values(ops_traffic.KindSource)
    assert all(c.code in sources for c in body.kind_source), "kind_source: the report's sources"
    from_trace = sum(c.k for c in body.kind_source if c.code != "row")
    assert from_trace == body.turns_without_row.k, (
        "kind_source: a turn's kind is read from elsewhere exactly when its row is missing"
    )
    _sums_to(body.handoffs_by_reason, kinds.get("handoff", 0), turns, "handoffs_by_reason")
    assert body.answer_turns == kinds.get("answer", 0), "answer_turns is the answer kind's count"
    _sums_to(body.answer_outcomes, body.answer_turns, body.answer_turns, "answer_outcomes")
    answered = {c.code: c.k for c in body.answer_outcomes}.get("answered", 0)
    assert all(c.n == body.answer_turns for c in body.abstain_reasons), "abstain: every n"
    assert sum(c.k for c in body.abstain_reasons) <= body.answer_turns - answered, (
        "abstain: at most the answers not answered"
    )
    assert body.timeouts.n == turns and body.turns_without_row.n == turns, "of the turns served"
    assert body.sessions <= turns, "a session has at least one turn"
    rows = body.rows_without_trace
    assert rows.n - rows.k >= turns - body.turns_without_row.k, "each served turn's row is read"
    assert body.lower_bound == (
        body.complete_traces.k < body.complete_traces.n or body.stored_drops
    ), "lower_bound exactly where the owner CLI's report calls the counts one"
    cells = [cell.kind for cell in body.latency]
    if turns == 0:
        assert cells == [], "no turn, no latency cell"
        return
    expected = ["all", *(["answered"] if answered else [])]
    assert cells[: len(expected)] == expected, "all, then answered, then the kinds"
    kind_cells = {cell.kind: cell for cell in body.latency[len(expected) :]}
    assert {kind: cell.n for kind, cell in kind_cells.items()} == kinds, "a cell per kind, its n"
    assert body.latency[0].n == turns and body.latency[0].timeouts == body.timeouts.k
    if answered:
        assert body.latency[1].n == answered, "answered turns are the answered outcome's"
    assert sum(cell.timeouts for cell in kind_cells.values()) == body.timeouts.k, "timeouts"


def _model(cls: type[BaseModel]) -> Callable[[Mapping[str, Any], str, str], None]:
    def check(case: Mapping[str, Any], method: str, path: str) -> None:
        cls.model_validate_json(_body(case), strict=True)

    return check


def _check_limited(case: Mapping[str, Any], method: str, path: str) -> None:
    """`guards.limits.limited_response`'s 429 (M10 PR 9: staff login's client window), with the
    widget guard's model and a matching `Retry-After`; a staff route never sends guidance."""
    body = RateLimited.model_validate_json(_body(case), strict=True)
    assert (body.detail, body.error) == (RATE_LIMITED_DETAIL, RATE_LIMITED)
    assert case.get("headers", {}).get("Retry-After") == str(body.retry_after_seconds)
    assert body.guidance == [], "a staff route's 429 carries no guidance"
    assert (method, path) in LIMITED_ROUTES, f"{method} {path} never answers 429"


LIMITED_ROUTES: Final = frozenset({("POST", "/v1/staff/login")})
"""The staff routes with a window (M10 PR 9: login's per-client one, D19 (b))."""
ERROR_STATUSES: Final = frozenset({400, 401, 403, 404, 409, 415, 422, 503})
CHECKS: Final[dict[str, tuple[Callable[[Mapping[str, Any], str, str], None], frozenset[int]]]] = {
    "StaffMe": (_model(StaffMe), frozenset({200})),
    "QueuePageResponse": (_check_page, frozenset({200})),
    "HandoffDetailResponse": (_check_detail, frozenset({200})),
    "QueueItem": (_check_item, frozenset({200})),
    "ReviewPageResponse": (_check_review_page, frozenset({200})),
    "ExtractionDetailResponse": (_check_extraction, frozenset({200})),
    "DecisionResponse": (_check_decision, frozenset({201})),
    "StaffMetricsResponse": (_check_metrics, frozenset({200})),
    "TypedError": (_check_typed, ERROR_STATUSES),
    "ClosedValidation": (_check_closed_422, frozenset({422})),
    "RateLimited": (_check_limited, frozenset({429})),
}


def _placeholders(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path)


def staff_routes() -> dict[tuple[str, str], APIRoute]:
    """Every staff route the API registers, keyed by method and path (placeholders unnamed)."""
    found: dict[tuple[str, str], APIRoute] = {}
    for module in (staff_router, staff_queue, staff_review, staff_metrics):
        for route in module.router.routes:
            assert isinstance(route, APIRoute)
            for method in route.methods or ():
                found[(method, _placeholders(route.path))] = route
    return found


def declared_statuses(route: APIRoute) -> frozenset[int]:
    return frozenset({route.status_code or 200, *(int(code) for code in route.responses)})


def check_case(route_line: str, case: Mapping[str, Any]) -> None:
    """One case: its route and status, then its body (module docstring). Raises on a mismatch."""
    method, path = route_line.split(" ", 1)
    path = _placeholders(path)
    route = staff_routes().get((method, path))
    assert route is not None, f"{route_line} is not a staff route"
    assert (method, path) in ROUTE_CODES, f"{route_line} is not one the dashboard calls"
    name = case["model"]
    if name == "none":
        body = case["body"]
        if body is None:
            assert case["status"] == 204 and route.status_code == 204, "only a 204 has no body"
            return
        success = route.response_model
        assert isinstance(success, type) and issubclass(success, BaseModel)
        try:
            success.model_validate_json(json.dumps(body))
        except ValidationError:
            return
        raise AssertionError(f"a `none` case is a valid {success.__name__}")
    assert name in CHECKS, f"unknown model {name!r}"
    check, statuses = CHECKS[name]
    assert case["status"] in statuses, f"{name} is never a {case['status']}"
    assert case["status"] in declared_statuses(route), (
        f"{route_line} never answers {case['status']}"
    )
    if name not in ("TypedError", "ClosedValidation", "RateLimited"):  # error bodies
        assert route.response_model is not None and route.response_model.__name__ == name, (
            f"{route_line} answers {getattr(route.response_model, '__name__', None)}, not {name}"
        )
    check(case, method, path)


def fixture_files() -> list[Path]:
    return sorted(FIXTURES.glob("*.json"))


def all_cases() -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path in fixture_files():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        for name, case in loaded["cases"].items():
            yield f"{path.stem}:{name}", loaded["route"], case


CASES: Final = list(all_cases())


def test_the_fixtures_are_there_and_synthetic() -> None:
    files = fixture_files()
    assert len(files) >= MIN_FILES, f"{FIXTURES} holds {len(files)} fixture files"
    assert len(CASES) >= MIN_CASES, f"{len(CASES)} cases"
    for path in files:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        assert loaded["synthetic"] is True, path.name


def test_every_route_the_dashboard_calls_has_a_fixture() -> None:
    covered = {
        (line.split(" ", 1)[0], _placeholders(line.split(" ", 1)[1])) for _, line, _ in CASES
    }
    assert covered == set(ROUTE_CODES), sorted(set(ROUTE_CODES) ^ covered)


@pytest.mark.parametrize(("route_line", "case"), [c[1:] for c in CASES], ids=[c[0] for c in CASES])
def test_every_fixture_matches_the_api(route_line: str, case: dict[str, Any]) -> None:
    check_case(route_line, case)


def _case(case_id: str) -> tuple[str, dict[str, Any]]:
    for found_id, route_line, case in CASES:
        if found_id == case_id:
            return route_line, copy.deepcopy(case)
    raise LookupError(case_id)


def _set(key: str, value: object) -> Callable[[dict[str, Any]], None]:
    return lambda body: body.__setitem__(key, value)


def _drop(key: str) -> Callable[[dict[str, Any]], None]:
    return lambda body: body.pop(key)


def _first_item(key: str, value: object) -> Callable[[dict[str, Any]], None]:
    return lambda body: body["items"][0].__setitem__(key, value)


def _field(index: int, key: str, value: object) -> Callable[[dict[str, Any]], None]:
    return lambda body: body["fields"][index].__setitem__(key, value)


def _cell(index: int, key: str, value: object) -> Callable[[dict[str, Any]], None]:
    return lambda body: body["latency"][index].__setitem__(key, value)


def _listed(name: str, index: int, key: str, value: object) -> Callable[[dict[str, Any]], None]:
    return lambda body: body[name][index].__setitem__(key, value)


def _mark_resolved(body: dict[str, Any]) -> None:
    """A mark for the page's resolved item, with the count raised to match (sofia's PR 6b
    review): every other check still holds, so only the resolved-item check can refuse it."""
    resolved = body["items"][2]
    assert resolved["status"] == "resolved"
    body["ahead_marks"].append({"id": resolved["id"], "count": resolved["count"], "rank": 1})
    body["unscreened_open"] += 1


def _one_network(first: int, second: int) -> Callable[[dict[str, Any]], None]:
    """Ledger N5: first-page's normal items `first` and `second` (in that age order) from one
    network: the first its group's 1st, the second its 2nd, both of a group of 2."""

    def change(body: dict[str, Any]) -> None:
        items = body["items"]
        items[first].update(group_position=1, group_size=2)
        items[second].update(group_position=2, group_size=2)

    return change


def _second_before_a_first(body: dict[str, Any]) -> None:
    """Ledger N5: the oldest normal item as its network's 2nd, still shown before another
    network's 1st: the order the API never gives (each network's first before any second)."""
    body["items"][2].update(group_position=2, group_size=2)


BROKEN: Final[list[tuple[str, str, Callable[[dict[str, Any]], None]]]] = [
    (
        "urgent guard_error shown as plain system",
        "queue:first-page",
        _first_item("urgent_notice", None),
    ),
    ("urgent item without system", "queue:first-page", _first_item("system", False)),
    ("a label control on a system row", "queue:first-page", _first_item("takes_label", True)),
    ("a reply box on an urgent row", "queue:first-page", _first_item("takes_reply", True)),
    ("system as text", "queue:first-page", _first_item("system", "yes")),
    ("an unknown priority", "queue:first-page", _first_item("priority", "critical")),
    ("urgent_open below the page's urgent items", "queue:first-page", _set("urgent_open", 0)),
    ("a page without urgent_open", "queue:first-page", _drop("urgent_open")),
    # Ledger N5: the group fields and the burst numbers.
    ("a page without urgent_groups", "queue:first-page", _drop("urgent_groups")),
    ("a page without urgent_recent", "queue:first-page", _drop("urgent_recent")),
    ("urgent_groups above urgent_open", "queue:first-page", _set("urgent_groups", 2)),
    ("no group while urgent is open", "queue:first-page", _set("urgent_groups", 0)),
    ("urgent_recent above urgent_open", "queue:first-page", _set("urgent_recent", 2)),
    (
        "an item without group_position",
        "queue:first-page",
        lambda b: b["items"][0].pop("group_position"),
    ),
    ("an item without group_size", "queue:first-page", lambda b: b["items"][0].pop("group_size")),
    ("a group position of 0", "queue:first-page", _first_item("group_position", 0)),
    # N5's cost redesign: the order flag, and an arrival page without groups.
    ("a page without order", "queue:first-page", _drop("order")),
    ("an unknown order", "queue:first-page", _set("order", "network")),
    ("a fair page without positions", "queue:first-page", _first_item("group_position", None)),
    ("an arrival page with a position", "queue:arrival-page", _first_item("group_position", 1)),
    ("an arrival page with a size", "queue:arrival-page", _first_item("group_size", 1)),
    (
        "an arrival page out of arrival order",
        "queue:arrival-page",
        lambda b: b["items"].reverse(),
    ),
    (
        "an arrival page with a fair cursor",
        "queue:arrival-page",
        lambda b: b.update(next_cursor=b["next_cursor"].replace("v3.3.0.", "v3.3.1.")),
    ),
    (
        "a fair page with an arrival cursor",
        "queue:first-page",
        lambda b: b.update(next_cursor=b["next_cursor"].replace("v3.3.1.", "v3.3.0.")),
    ),
    ("an open item without a group size", "queue:first-page", _first_item("group_size", None)),
    ("a position past its group", "queue:first-page", _first_item("group_position", 2)),
    (
        "a resolved item with a group size",
        "queue:resolved",
        lambda b: b["items"][2].update(group_size=1),
    ),
    ("an item with the network key", "queue:first-page", _first_item("client_group", "0" * 16)),
    ("a network's second before another's first", "queue:first-page", _second_before_a_first),
    (
        "a v2 next cursor",
        "queue:first-page",
        _set("next_cursor", "v2.3.1795520520000000.a1000000000040008000000000000005"),
    ),
    ("a cursor of another form", "queue:first-page", _set("next_cursor", "page-2")),
    (
        "a retired PR 3 cursor",
        "queue:first-page",
        _set("next_cursor", "3.1795520520000000.a1000000000040008000000000000005"),
    ),
    ("a page without unscreened_open", "queue:first-page", _drop("unscreened_open")),
    (
        "unscreened_open below the page's unscreened items",
        "queue:unscreened-raised",
        _set("unscreened_open", 1),
    ),
    ("a negative unscreened_open", "queue:empty", _set("unscreened_open", -1)),
    (
        "an unscreened item sorted after a normal one",
        "queue:unscreened-raised",
        lambda body: body["items"].append(body["items"].pop(2)),
    ),
    (
        "an older urgent item after a newer one",
        "queue:urgent-only",
        lambda body: body["items"].insert(0, body["items"].pop(1)),
    ),
    ("message text in a queue item", "queue:first-page", _first_item("message_masked", "hi")),
    ("a page without ahead_marks", "queue:first-page", _drop("ahead_marks")),
    (
        "a page's unscreened item without its mark",
        "queue:first-page",
        lambda body: body["ahead_marks"].pop(1),
    ),
    (
        "a mark with another count than its item",
        "queue:first-page",
        lambda body: body["ahead_marks"][0].__setitem__("count", 2),
    ),
    (
        "a mark of rank 2",
        "queue:first-page",
        lambda body: body["ahead_marks"][1].__setitem__("rank", 2),
    ),
    (
        "marks out of the queue's order",
        "queue:z5-before",
        lambda body: body["ahead_marks"].insert(0, body["ahead_marks"].pop(2)),
    ),
    (
        "two marks of one hand-off",
        "queue:z5-before",
        lambda body: body["ahead_marks"].__setitem__(1, dict(body["ahead_marks"][0])),
    ),
    (
        "a mark more than the counts",
        "queue:z5-after",
        lambda body: body["ahead_marks"].append(
            {"id": "a1000000-0000-4000-8000-00000000000b", "count": 1, "rank": 1}
        ),
    ),
    (
        "a page item's marks in another order",
        "queue:urgent-only",
        lambda body: body["ahead_marks"].insert(0, body["ahead_marks"].pop(1)),
    ),
    ("a mark of a resolved item on the page", "queue:resolved", _mark_resolved),
    (
        "text in a mark",
        "queue:z5-after",
        lambda body: body["ahead_marks"][2].__setitem__("reason", "guard_error"),
    ),
    ("detail without trace_id", "handoff-detail:urgent-open", _drop("trace_id")),
    (
        "detail: a reply without replied_at",
        "handoff-detail:decision-resolved",
        _set("replied_at", None),
    ),
    (
        "detail: an action's raw arguments",
        "handoff-detail:decision-open",
        lambda body: body["actions"][0].__setitem__("arguments", {"slot_id": "SL-1"}),
    ),
    (
        "detail: an action's token hash",
        "handoff-detail:decision-open",
        lambda body: body["actions"][0].__setitem__("confirm_token_sha256", "0" * 64),
    ),
    ("detail: an unknown label", "handoff-detail:decision-resolved", _set("staff_label", "maybe")),
    ("claim: an unknown status", "claim:claimed", _set("status", "taken")),
    ("me: an unknown role", "me:reviewer", _set("role", "owner")),
    ("me with a token", "me:reviewer", _set("token", "sunrise-clinic.x")),
    ("review page: decided above in review", "extractions:needs-review", _first_item("decided", 9)),
    (
        "review cursor of the queue's form",
        "extractions:needs-review",
        _set("next_cursor", "v2.3.1795520520000000.a1000000000040008000000000000005"),
    ),
    ("field: an unknown level", "extraction-detail:needs-review", _field(0, "level", "certain")),
    (
        "field: withdrawn as current",
        "extraction-detail:decided",
        _field(
            0,
            "decision",
            {
                "decision": "withdrawn",
                "value": None,
                "decided_by": "5b0e1c3a-7d2f-4e8a-9c61-0f3b2a4d5e6f",
                "decided_at": "2026-11-24T12:00:10Z",
            },
        ),
    ),
    (
        "field: confirmed with a value",
        "extraction-detail:decided",
        lambda body: body["fields"][0]["decision"].__setitem__("value", "x"),
    ),
    ("field: page as text", "extraction-detail:needs-review", _field(0, "page", "1")),
    ("decision: corrected without a value", "decisions:corrected", _set("value", None)),
    ("decision: an unknown decision", "decisions:confirmed", _set("decision", "accepted")),
    ("typed error with an extra key", "resolve:changed", _set("retry_after_seconds", 1)),
    ("resolve 409 with claim's code", "resolve:changed", _set("error", "already_claimed")),
    ("claim 409 with resolve's code", "claim:already-claimed", _set("error", "handoff_changed")),
    ("decision 422 with the queue's code", "decisions:unchanged", _set("error", "reply_not_shown")),
    ("a word, not a code", "queue:invalid-cursor", _set("error", "Invalid Cursor")),
    ("group_of's 404 with a borrowed code", "queue:group-not-found", _set("error", "not_claimed")),
    ("closed 422 echoing the input", "resolve:invalid", _set("input", "my reply")),
    ("metrics: a cost key", "metrics:data", _set("cost_usd", "0.01")),
    ("metrics: the models that answered", "metrics:data", _set("models_answered", ["m-1"])),
    ("metrics: a catalog version in a cell", "metrics:data", _cell(0, "catalog_version", "c1")),
    ("metrics: a median below n = 20", "metrics:data", _cell(3, "median_ms", 90.0)),
    ("metrics: a p95 below n = 20", "metrics:retention", _cell(0, "p95_ms", 120.0)),
    ("metrics: a cell without its n", "metrics:data", lambda body: body["latency"][0].pop("n")),
    ("metrics: k above n", "metrics:data", lambda body: body["timeouts"].__setitem__("k", 50)),
    (
        "metrics: a rate beside k and n",
        "metrics:data",
        _set("timeouts", {"k": 1, "n": 42, "rate": 0.02}),
    ),
    ("metrics: kinds that do not add up", "metrics:data", _listed("turns_by_kind", 0, "k", 29)),
    ("metrics: a kind's n not the turns", "metrics:data", _listed("turns_by_kind", 0, "n", 30)),
    ("metrics: hand-offs over the kind", "metrics:data", _listed("handoffs_by_reason", 0, "k", 3)),
    ("metrics: outcomes over the answers", "metrics:data", _listed("answer_outcomes", 0, "k", 25)),
    ("metrics: abstentions over the rest", "metrics:data", _listed("abstain_reasons", 0, "k", 4)),
    ("metrics: a kind cell with another n", "metrics:data", _cell(2, "n", 29)),
    ("metrics: timeouts that do not add up", "metrics:data", _cell(5, "timeouts", 0)),
    (
        "metrics: text as a code",
        "metrics:data",
        _listed("turns_by_kind", 0, "code", "Answer turns"),
    ),
    (
        "metrics: a kind source the report never gives",
        "metrics:data",
        _listed("kind_source", 0, "code", "widget_turns"),
    ),
    (
        "metrics: rows missing beyond the kind sources",
        "metrics:lower-bound",
        _set("turns_without_row", {"k": 2, "n": 64}),
    ),
    (
        "metrics: a trace source beyond the rows missing",
        "metrics:data",
        _set(
            "kind_source",
            [{"code": "agent_turn", "k": 2, "n": 42}, {"code": "row", "k": 40, "n": 42}],
        ),
    ),
    ("metrics: a window it does not offer", "metrics:data", _set("window", "30d")),
    ("metrics: 24h over seven days", "metrics:data", _set("since", "2026-12-01T12:00:00Z")),
    ("metrics: retention past 90 days", "metrics:retention", _set("since", "2026-08-01T12:00:00Z")),
    ("metrics: not synthetic", "metrics:data", _set("synthetic", False)),
    ("metrics: a count as text", "metrics:data", _set("turns", "42")),
    ("metrics: lower bound off beside a drop", "metrics:lower-bound", _set("lower_bound", False)),
    ("metrics: lower bound on with nothing lost", "metrics:retention", _set("lower_bound", True)),
    ("metrics: lower bound for a row-less turn", "metrics:data", _set("lower_bound", True)),
    (
        "metrics: a malformed trace counted complete",
        "metrics:data",
        _set("malformed_traces", 1),
    ),
    ("metrics: a drop listed, none stored", "metrics:data", _set("stored_drops", True)),
    (
        "metrics: a drop without its unit",
        "metrics:lower-bound",
        _listed("drops", 0, "unit", "bytes"),
    ),
    (
        "metrics: turn rows fewer than the turns'",
        "metrics:data",
        _set("rows_without_trace", {"k": 0, "n": 40}),
    ),
    (
        "metrics: a 422 with the queue's code",
        "metrics:window-too-large",
        _set("error", "invalid_cursor"),
    ),
    (
        "metrics: a 503 with the review's code",
        "metrics:timeout",
        _set("error", "extraction_store_unavailable"),
    ),
]


def _resolved_unscreened(body: dict[str, Any]) -> None:
    """A resolved high `guard_error` beside the open one: the count takes only unresolved items."""
    item = copy.deepcopy(body["items"][1])
    item.update(
        id="a1000000-0000-4000-8000-000000000009",
        reason="guard_error",
        urgent_notice=staff_handoffs.GUARD_ERROR_NOTICE,
        ui_language="en",
        status="resolved",
        created_at="2026-11-24T11:46:00Z",
        resolved_at="2026-11-24T11:55:00Z",
        expires_at="2026-12-24T11:46:00Z",
        group_size=None,  # N5: a resolved item has no group size
    )
    body["items"].insert(2, item)


def _fewer_abstain_reasons(body: dict[str, Any]) -> None:
    """A `dont_know` whose `rag_answer` carried no reason: the reasons add up to less than the
    answers not answered (noah's review: the report emits a reason only when there is one)."""
    body["abstain_reasons"] = [c for c in body["abstain_reasons"] if c["code"] != "model_dont_know"]


ACCEPTED: Final[list[tuple[str, str, Callable[[dict[str, Any]], None]]]] = [
    ("a resolved unscreened item beside the count", "queue:resolved", _resolved_unscreened),
    # N5: two normal items from one network, the younger one last (2nd of its group).
    ("one network's two normal items", "queue:first-page", _one_network(2, 4)),
    ("a burst of urgent items", "queue:z5-before", _set("urgent_recent", 2)),
    ("two urgent items from one network", "queue:z5-before", _set("urgent_groups", 1)),
    ("metrics: abstain reasons short of the rest", "metrics:data", _fewer_abstain_reasons),
    ("metrics: a 429 beside the turns", "metrics:data", _set("rate_limited_turns", 3)),
]
"""Variants of real cases the guard must still accept (its checks are not stricter than the API)."""


@pytest.mark.parametrize(
    ("case_id", "changes"),
    [(case_id, changes) for _, case_id, changes in ACCEPTED],
    ids=[label for label, _, _ in ACCEPTED],
)
def test_the_guard_accepts_a_valid_variant(
    case_id: str, changes: Callable[[dict[str, Any]], None]
) -> None:
    route_line, case = _case(case_id)
    changes(case["body"])
    check_case(route_line, case)


def _status(value: int) -> Callable[[dict[str, Any]], None]:
    return lambda case: case.__setitem__("status", value)


def _valid_none(case: dict[str, Any]) -> None:
    case["model"] = "none"


def _other_model(case: dict[str, Any]) -> None:
    case["model"] = "QueueItem"


CASE_BROKEN: Final[list[tuple[str, str, Callable[[dict[str, Any]], None]]]] = [
    ("a decision at 200", "decisions:confirmed", _status(200)),
    ("a valid body labelled none", "queue:first-page", _valid_none),
    ("a status the route never declares", "claim:already-claimed", _status(410)),
    ("a model the route never answers", "handoff-detail:urgent-open", _other_model),
    ("a 401 at the login route as 404", "login:unauthorized", _status(404)),
    ("metrics at 201", "metrics:data", _status(201)),
    ("metrics' cap refusal as a 409", "metrics:window-too-large", _status(409)),
]


@pytest.mark.parametrize(
    ("case_id", "breaks"),
    [(case_id, breaks) for _, case_id, breaks in BROKEN],
    ids=[label for label, _, _ in BROKEN],
)
def test_the_guard_refuses_a_broken_body(
    case_id: str, breaks: Callable[[dict[str, Any]], None]
) -> None:
    route_line, case = _case(case_id)
    check_case(route_line, copy.deepcopy(case))  # the real case passes
    breaks(case["body"])
    with pytest.raises((AssertionError, ValidationError, ValueError)):
        check_case(route_line, case)


@pytest.mark.parametrize(
    ("breaks", "key"),
    [
        (_set("cost_usd", "0.01"), "cost_usd"),
        (_set("models_answered", ["m-1"]), "models_answered"),
        (_cell(0, "catalog_version", "c1"), "catalog_version"),
        (_listed("turns_by_kind", 0, "price_tier", "x"), "price_tier"),
        (_set("alias", "small"), "alias"),
    ],
    ids=["cost", "model", "catalog in a cell", "price in a list", "alias"],
)
def test_the_metrics_guard_names_a_forbidden_key_itself(
    breaks: Callable[[dict[str, Any]], None], key: str
) -> None:
    """The guard's own key check refuses these, not only the model's `extra="forbid"` (mutation
    G03): a future field named `models_answered` would pass the model and must still be refused."""
    route_line, case = _case("metrics:data")
    breaks(case["body"])
    with pytest.raises(AssertionError, match=f"key '{key}'"):
        check_case(route_line, case)


def test_the_metrics_guard_holds_on_the_routes_output() -> None:
    """noah's review: every rule of `_check_metrics` holds on what the route really builds, for
    row sets that reach each field (planted, empty, timeouts over 5 %, 429s, rows without a trace,
    drops, an answer without a reason, the `error` and `unknown` kinds, an incomplete and a
    malformed trace, PR 3's `turn` span as a kind source and a bound-expired turn). Synthetic
    rows: no number is a measurement."""
    window = ReportWindow(since=METRICS_NOW - timedelta(hours=24), until=METRICS_NOW)
    sets = metrics_row_sets()
    assert len(sets) >= 7
    seen: set[str] = set()
    sources: set[str] = set()
    for name, rows in sets.items():
        body = summarize(rows, METRICS_BUSINESS, window, MetricsWindow.DAY)
        as_json = json.loads(body.model_dump_json())
        _check_metrics({"body": as_json}, "GET", "/v1/staff/metrics")
        seen.update(c["code"] for c in as_json["turns_by_kind"])
        sources.update(c["code"] for c in as_json["kind_source"])
        if body.answer_turns > sum(c.k for c in body.abstain_reasons) + sum(
            c.k for c in body.answer_outcomes if c.code == "answered"
        ):
            seen.add(f"{name}: abstain short")
    assert {"answer", "handoff", "reply", "error", "unknown"} <= seen
    assert sources == set(literal_values(ops_traffic.KindSource)), "every kind source reached"
    assert any(entry.endswith("abstain short") for entry in seen)


@pytest.mark.parametrize(
    ("case_id", "breaks"),
    [(case_id, breaks) for _, case_id, breaks in CASE_BROKEN],
    ids=[label for label, _, _ in CASE_BROKEN],
)
def test_the_guard_refuses_a_broken_case(
    case_id: str, breaks: Callable[[dict[str, Any]], None]
) -> None:
    route_line, case = _case(case_id)
    check_case(route_line, copy.deepcopy(case))
    breaks(case)
    with pytest.raises((AssertionError, ValidationError)):
        check_case(route_line, case)


def test_every_listed_code_is_raised_by_its_module() -> None:
    """`ROUTE_CODES` cannot drift from the source: each code is quoted where it is raised."""
    assert NAMED
    for module, code in NAMED:
        assert f'"{code}"' in inspect.getsource(module), f"{module.__name__} never names {code!r}"


def test_every_listed_route_answers_that_status() -> None:
    routes = staff_routes()
    for (method, path), statuses in ROUTE_CODES.items():
        route = routes.get((method, path))
        assert route is not None, f"{method} {path} is not a staff route"
        for status_code in statuses:
            assert status_code in declared_statuses(route), (
                f"{method} {path} never answers {status_code}"
            )


def test_the_guard_refuses_an_unknown_route() -> None:
    _, case = _case("claim:claimed")
    with pytest.raises(AssertionError):
        check_case("POST /v1/staff/handoffs/{}/take", case)


# ── What the dashboard sends (noah's PR 5 review) ────────────────────────────────────────────

BODIES: Final = json.loads((REQUESTS / "bodies.json").read_text(encoding="utf-8"))
TEXTS: Final = json.loads((REQUESTS / "texts.json").read_text(encoding="utf-8"))
REQUEST_MODELS: Final[dict[str, type[BaseModel]]] = {
    "ResolveRequest": ResolveRequest,
    "DecisionRequest": DecisionRequest,
}


def _response_case(file: str, name: str) -> dict[str, Any]:
    route_line, case = _case(f"{file}:{name}")
    check_case(route_line, case)
    body = case["body"]
    assert isinstance(body, dict)
    return body


def check_resolve_body(detail_case: str, body: Mapping[str, Any]) -> None:
    """A resolve body validates and fits the hand-off it is sent from (module docstring)."""
    ResolveRequest.model_validate_json(json.dumps(body), strict=True)
    detail = _response_case("handoff-detail", detail_case)
    assert body["seen_count"] == detail["count"], "seen_count is the count shown"
    assert ("label" in body) == detail["takes_label"], "a label exactly where takes_label"
    assert "reply" not in body or detail["takes_reply"], "a reply only where takes_reply"
    assert detail["status"] == "claimed", "only a claimed hand-off is resolved"


def check_decision_body(extraction_case: str, field: str, body: Mapping[str, Any]) -> None:
    """A decision body validates and fits the field it is sent for (module docstring)."""
    request = DecisionRequest.model_validate_json(json.dumps(body), strict=True)
    detail = _response_case("extraction-detail", extraction_case)
    fields = {entry["field"]: entry for entry in detail["fields"]}
    assert field in fields, f"the extraction has no field {field!r}"
    state = SimpleNamespace(
        status=fields[field]["status"],
        stored_value=fields[field]["value"],
        latest=(fields[field]["decision"] or {}).get("decision"),
    )
    assert staff_extractions.decision_refusal(state, request.decision, request.value) is (
        DecisionRefusal.CHANGED
    ), "a body the server would refuse for this field (CHANGED is decision_refusal's no-refusal)"


@pytest.mark.parametrize(
    ("case_id", "case"),
    list(BODIES["resolve"]["cases"].items()),
    ids=list(BODIES["resolve"]["cases"]),
)
def test_every_resolve_body_matches_the_api(case_id: str, case: dict[str, Any]) -> None:
    assert BODIES["resolve"]["model"] == "ResolveRequest"
    check_resolve_body(case["detail"], case["body"])


@pytest.mark.parametrize(
    ("case_id", "case"),
    list(BODIES["decide"]["cases"].items()),
    ids=list(BODIES["decide"]["cases"]),
)
def test_every_decision_body_matches_the_api(case_id: str, case: dict[str, Any]) -> None:
    assert BODIES["decide"]["model"] == "DecisionRequest"
    check_decision_body(case["extraction"], case["field"], case["body"])


def test_the_request_fixtures_cover_every_value() -> None:
    labels = {case["body"].get("label") for case in BODIES["resolve"]["cases"].values()}
    assert {label.value for label in StaffLabel} <= labels, "a body per label value"
    assert {case["body"]["seen_count"] for case in BODIES["resolve"]["cases"].values()} >= {1, 2}
    decisions = {case["body"]["decision"] for case in BODIES["decide"]["cases"].values()}
    assert decisions == {decision.value for decision in Decision}, "a body per decision"
    assert BODIES["synthetic"] is True and TEXTS["synthetic"] is True
    assert (
        BODIES["resolve"]["route"].split(" ", 1)[0],
        _placeholders(BODIES["resolve"]["route"].split(" ", 1)[1]),
    ) in ROUTE_CODES
    assert (
        BODIES["decide"]["route"].split(" ", 1)[0],
        _placeholders(BODIES["decide"]["route"].split(" ", 1)[1]),
    ) in ROUTE_CODES


def server_accepts_correction(value: str, stored: str | None) -> bool:
    """`DecisionRequest`'s rules, then `decision_refusal`'s `correction_unchanged`."""
    try:
        request = DecisionRequest.model_validate({"decision": "corrected", "value": value})
    except ValidationError:
        return False
    state = SimpleNamespace(status="review", stored_value=stored, latest=None)
    refusal = staff_extractions.decision_refusal(state, request.decision, request.value)
    return refusal is not DecisionRefusal.CORRECTION_UNCHANGED


def server_accepts_reply(reply: str) -> bool:
    try:
        ResolveRequest.model_validate({"seen_count": 1, "reply": reply})
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize(
    "row", TEXTS["corrections"], ids=[row["why"] for row in TEXTS["corrections"]]
)
def test_every_correction_row_is_the_api_answer(row: dict[str, Any]) -> None:
    assert server_accepts_correction(row["value"], row["stored"]) is row["accepted"]


@pytest.mark.parametrize("row", TEXTS["replies"], ids=[row["why"] for row in TEXTS["replies"]])
def test_every_reply_row_is_the_api_answer(row: dict[str, Any]) -> None:
    assert server_accepts_reply(row["reply"]) is row["accepted"]


def test_the_text_rows_cover_both_answers() -> None:
    for rows in (TEXTS["corrections"], TEXTS["replies"]):
        assert {row["accepted"] for row in rows} == {True, False}


BODY_BROKEN: Final[list[tuple[str, str, Callable[[dict[str, Any]], None]]]] = [
    ("a label value the API does not know", "needed", _set("label", "not-needed")),
    (
        "seen_count renamed",
        "needed",
        lambda body: body.__setitem__("seen_version", body.pop("seen_count")),
    ),
    (
        "label sent as staff_label",
        "needed",
        lambda body: body.__setitem__("staff_label", body.pop("label")),
    ),
    ("seen_count 0", "needed", _set("seen_count", 0)),
    ("seen_count as text", "needed", _set("seen_count", "1")),
    ("seen_count not the count shown", "needed", _set("seen_count", 2)),
    ("a label on a row without takes_label", "button-reply", _set("label", "needed")),
    ("no label on a row with takes_label", "needed", _drop("label")),
    ("a reply on a row without takes_reply", "urgent-system", _set("reply", "We will call.")),
    ("an empty reply", "needed-with-reply", _set("reply", "")),
    ("a reply over REPLY_MAX", "needed-with-reply", _set("reply", "x" * 2_001)),
]


@pytest.mark.parametrize(
    ("case_id", "breaks"),
    [(case_id, breaks) for _, case_id, breaks in BODY_BROKEN],
    ids=[label for label, _, _ in BODY_BROKEN],
)
def test_the_guard_refuses_a_broken_resolve_body(
    case_id: str, breaks: Callable[[dict[str, Any]], None]
) -> None:
    case = copy.deepcopy(BODIES["resolve"]["cases"][case_id])
    check_resolve_body(case["detail"], case["body"])
    breaks(case["body"])
    with pytest.raises((AssertionError, ValidationError, KeyError)):
        check_resolve_body(case["detail"], case["body"])


DECISION_BROKEN: Final[list[tuple[str, str, Callable[[dict[str, Any]], None]]]] = [
    ("a decision value the API does not know", "confirmed", _set("decision", "accepted")),
    ("a value with confirmed", "confirmed", _set("value", "Asha Rao")),
    ("corrected without a value", "corrected", _drop("value")),
    ("a correction equal to the stored value", "corrected", _set("value", "AB1")),
    ("a correction with a line break", "corrected", _set("value", "AB\n123")),
    ("confirmed on a field not in review", "rejected", _set("decision", "confirmed")),
]


@pytest.mark.parametrize(
    ("case_id", "breaks"),
    [(case_id, breaks) for _, case_id, breaks in DECISION_BROKEN],
    ids=[label for label, _, _ in DECISION_BROKEN],
)
def test_the_guard_refuses_a_broken_decision_body(
    case_id: str, breaks: Callable[[dict[str, Any]], None]
) -> None:
    case = copy.deepcopy(BODIES["decide"]["cases"][case_id])
    check_decision_body(case["extraction"], case["field"], case["body"])
    breaks(case["body"])
    field = "date_of_birth" if case_id == "rejected" else case["field"]
    with pytest.raises((AssertionError, ValidationError)):
        check_decision_body(case["extraction"], field, case["body"])


def test_the_guard_refuses_a_text_row_with_the_wrong_answer() -> None:
    assert server_accepts_correction("AB\u00ad123", "AB1") is False
    assert server_accepts_correction("AB123", "AB1") is True
    assert server_accepts_reply("x" * 2_001) is False


# ── The dashboard's vocabularies (zara's and noah's PR 5 reviews) ────────────────────────────


def _unwrap(annotation: Any) -> Any:
    """`X | None` → `X`."""
    if isinstance(annotation, types.UnionType) or typing.get_origin(annotation) is typing.Union:
        found = [arg for arg in typing.get_args(annotation) if arg is not type(None)]
        assert len(found) == 1, annotation
        return found[0]
    return annotation


def literal_values(alias: object) -> list[str]:
    """A `Literal[...]` alias's values, in their order (the API's own, never retyped)."""
    assert typing.get_origin(alias) is typing.Literal, alias
    return [str(value) for value in typing.get_args(alias)]


def enum_values(model: type[BaseModel], field: str) -> list[str]:
    """The values of the enum or `Literal` `model.field` is typed with (the API's own, never
    retyped)."""
    annotation = _unwrap(model.model_fields[field].annotation)
    if typing.get_origin(annotation) is typing.Literal:
        return literal_values(annotation)
    assert isinstance(annotation, type) and issubclass(annotation, enum.Enum), annotation
    return [str(member.value) for member in annotation]


def max_length(model: type[BaseModel], field: str) -> int:
    found = [
        item.max_length for item in model.model_fields[field].metadata if isinstance(item, MaxLen)
    ]
    assert len(found) == 1, f"{model.__name__}.{field} has no single max_length"
    return found[0]


VOCABULARIES: Final[dict[str, tuple[type[BaseModel], str]]] = {
    "PRIORITIES": (QueueItem, "priority"),
    "HANDOFF_REASONS": (QueueItem, "reason"),
    "HANDOFF_STATUSES": (QueueItem, "status"),
    "ORIGINS": (QueueItem, "origin"),
    "LABELS": (ResolveRequest, "label"),
    "ROLES": (StaffMe, "role"),
    "ACTION_STATES": (ActionItem, "state"),
    "DOCUMENT_STATUSES": (ReviewItem, "status"),
    "DECISIONS": (DecisionRequest, "decision"),
    "FIELD_STATUSES": (ReviewField, "status"),
    "LEVELS": (ReviewField, "level"),
    "METRICS_WINDOWS": (StaffMetricsResponse, "window"),
    "METRICS_DROP_UNITS": (DropCount, "unit"),
    "QUEUE_ORDERS": (QueuePageResponse, "order"),  # ledger N5's cost redesign
}
"""Each list in `types.ts` and the API model field whose enum it must equal."""
LITERALS: Final[dict[str, object]] = {
    "METRICS_KIND_SOURCES": ops_traffic.KindSource,
}
"""Each list in `types.ts` that must be an API `Literal` alias itself, values and order: the
response's codes are plain `str` (`CodeCount.code`), so no model field carries these."""
LIMITS: Final[dict[str, tuple[type[BaseModel], str]]] = {
    "REPLY_MAX": (ResolveRequest, "reply"),
    "VALUE_MAX": (DecisionRequest, "value"),
}
"""Each limit in `validate.ts` and the request field whose `max_length` it must equal."""


def ts_list(source: str, name: str) -> list[str]:
    found = re.search(rf"export const {name} = \[([^\]]*)\] as const;", source)
    assert found is not None, f"types.ts has no `export const {name} = [...] as const`"
    return re.findall(r'"([^"]*)"', found.group(1))


def ts_int(source: str, name: str) -> int:
    found = re.search(rf"export const {name} = ([0-9_]+);", source)
    assert found is not None, f"no `export const {name} = <number>;`"
    return int(found.group(1).replace("_", ""))


def check_vocabularies(types_source: str, validate_source: str) -> None:
    for name, (model, field) in VOCABULARIES.items():
        assert sorted(ts_list(types_source, name)) == sorted(enum_values(model, field)), (
            f"types.ts {name} != {model.__name__}.{field}"
        )
    for name, alias in LITERALS.items():
        assert ts_list(types_source, name) == literal_values(alias), f"types.ts {name} != {alias}"
    for name, (model, field) in LIMITS.items():
        assert ts_int(validate_source, name) == max_length(model, field), (
            f"validate.ts {name} != {model.__name__}.{field}'s max_length"
        )


def test_the_dashboard_vocabularies_are_the_api_enums() -> None:
    check_vocabularies(
        TYPES_TS.read_text(encoding="utf-8"), VALIDATE_TS.read_text(encoding="utf-8")
    )
    assert max_length(ResolveRequest, "reply") == staff_handoffs.REPLY_MAX
    assert max_length(DecisionRequest, "value") == staff_extractions.VALUE_MAX


VOCABULARY_BROKEN: Final[list[tuple[str, str, str, str]]] = [
    ("a renamed label", "types", '"not_needed"', '"not-needed"'),
    ("an extra label", "types", '"unsure"]', '"unsure", "partly"]'),
    ("a missing priority", "types", '"urgent", ', ""),
    ("a missing handoff reason", "types", '  "budget",\n', ""),
    (
        "an extra handoff reason",
        "types",
        '"not_covered_language",\n] as const',
        '"not_covered_language",\n  "new_reason",\n] as const',
    ),
    ("a renamed handoff reason", "types", '"step_cap"', '"step_limit"'),
    ("an extra handoff status", "types", '"resolved"]', '"resolved", "closed"]'),
    ("a renamed origin", "types", '"button"', '"press"'),
    ("an extra role", "types", '"admin"]', '"admin", "owner"]'),
    ("a missing action state", "types", '"failed"]', "]"),
    ("a renamed document status", "types", '"complete"]', '"done"]'),
    ("a missing decision", "types", '"withdrawn"]', "]"),
    ("an extra field status", "types", '"absent"]', '"absent", "skipped"]'),
    ("a renamed level", "types", '"medium"', '"mid"'),
    ("a missing metrics window", "types", '"7d", ', ""),
    ("an extra metrics window", "types", '"retention"]', '"retention", "30d"]'),
    ("a missing drop unit", "types", '"records", "unknown"]', '"records"]'),
    ("an extra drop unit", "types", '"records", "unknown"]', '"records", "unknown", "bytes"]'),
    ("a missing kind source", "types", '"row", "turn", ', '"row", '),
    ("an extra kind source", "types", '"agent_turn", "none"]', '"agent_turn", "none", "cache"]'),
    ("kind sources out of order", "types", '"row", "turn", ', '"turn", "row", '),
    ("an extra queue order", "types", '"fair", "arrival"]', '"fair", "arrival", "network"]'),
    ("a missing queue order", "types", '"fair", "arrival"]', '"fair"]'),
    ("REPLY_MAX lowered", "validate", "REPLY_MAX = 2_000", "REPLY_MAX = 1_000"),
    ("VALUE_MAX raised", "validate", "VALUE_MAX = 200", "VALUE_MAX = 255"),
]


@pytest.mark.parametrize(
    ("which", "old", "new"),
    [row[1:] for row in VOCABULARY_BROKEN],
    ids=[row[0] for row in VOCABULARY_BROKEN],
)
def test_the_guard_refuses_a_drifted_vocabulary(which: str, old: str, new: str) -> None:
    types_source = TYPES_TS.read_text(encoding="utf-8")
    validate_source = VALIDATE_TS.read_text(encoding="utf-8")
    check_vocabularies(types_source, validate_source)
    if which == "types":
        assert types_source.count(old) == 1, old
        types_source = types_source.replace(old, new)
    else:
        assert validate_source.count(old) == 1, old
        validate_source = validate_source.replace(old, new)
    with pytest.raises(AssertionError):
        check_vocabularies(types_source, validate_source)


# ── The queue's rank-1 reasons and cursor (the m8/staff-unscreened follow-up) ────────────────


def ts_regex(source: str, name: str) -> str:
    found = re.search(rf"^const {name} = /(.*)/;$", source, re.MULTILINE)
    assert found is not None, f"routes.ts has no `const {name} = /.../;`"
    return found.group(1)


def check_queue_rules(types_source: str, routes_source: str) -> None:
    """The reasons the dashboard reads as rank 1 below urgent, and the cursor it accepts from a
    page, are the API's own (module docstring)."""
    assert sorted(ts_list(types_source, "UNSCREENED_REASONS")) == sorted(
        reason.value for reason in staff_handoffs.UNSCREENED_REASONS
    ), "types.ts UNSCREENED_REASONS != staff.handoffs.UNSCREENED_REASONS"
    assert ts_regex(routes_source, "QUEUE_CURSOR") == staff_handoffs.CURSOR_PATTERN, (
        "routes.ts QUEUE_CURSOR != staff.handoffs.CURSOR_PATTERN"
    )
    assert ts_int(routes_source, "QUEUE_CURSOR_MAX") == staff_handoffs.CURSOR_MAX, (
        "routes.ts QUEUE_CURSOR_MAX != staff.handoffs.CURSOR_MAX"
    )
    assert ts_int(types_source, "AHEAD_MAX") == staff_handoffs.AHEAD_MAX, (
        "types.ts AHEAD_MAX != staff.handoffs.AHEAD_MAX"
    )
    # Ledger N5: the burst line's threshold and window, as the dashboard says them.
    assert ts_int(types_source, "URGENT_RECENT_LINE") == staff_handoffs.URGENT_RECENT_LINE, (
        "types.ts URGENT_RECENT_LINE != staff.handoffs.URGENT_RECENT_LINE"
    )
    assert (
        ts_int(types_source, "URGENT_RECENT_MINUTES") * 60 == staff_handoffs.URGENT_RECENT_SECONDS
    ), "types.ts URGENT_RECENT_MINUTES != staff.handoffs.URGENT_RECENT_SECONDS in minutes"
    assert max_length(QueuePageResponse, "ahead_marks") == staff_handoffs.AHEAD_MAX


def test_the_queue_rules_are_the_api_s() -> None:
    check_queue_rules(TYPES_TS.read_text(encoding="utf-8"), ROUTES_TS.read_text(encoding="utf-8"))


QUEUE_RULES_BROKEN: Final[list[tuple[str, str, str, str]]] = [
    ("a missing unscreened reason", "types", '"not_covered_language"]', "]"),
    ("an extra unscreened reason", "types", '"guard_error", ', '"guard_error", "budget", '),
    ("AHEAD_MAX raised", "limit", "AHEAD_MAX = 100;", "AHEAD_MAX = 101;"),
    ("the burst line from 5", "limit", "URGENT_RECENT_LINE = 10;", "URGENT_RECENT_LINE = 5;"),
    (
        "the burst window in 15 minutes",
        "limit",
        "URGENT_RECENT_MINUTES = 10;",
        "URGENT_RECENT_MINUTES = 15;",
    ),
    (
        "the retired cursor form",
        "routes",
        r"/^v3\.[0-3]\.(?:0|[1-9][0-9]{0,9})\.[0-9]{1,17}\.[0-9a-f]{32}$/",
        r"/^v2\.[0-3]\.[0-9]{1,17}\.[0-9a-f]{32}$/",
    ),
    (
        "a cursor pattern not anchored at its end",
        "routes",
        r"[0-9]{0,9})\.[0-9]{1,17}\.[0-9a-f]{32}$/",
        r"[0-9]{0,9})\.[0-9]{1,17}\.[0-9a-f]{32}/",
    ),
    (
        "a position with a leading zero",
        "routes",
        r"\.(?:0|[1-9][0-9]{0,9})\.",
        r"\.[0-9]{1,10}\.",
    ),
    (
        "the cursor cut at an id's length",
        "routes",
        "QUEUE_CURSOR_MAX = 66;",
        "QUEUE_CURSOR_MAX = 64;",
    ),
]


@pytest.mark.parametrize(
    ("which", "old", "new"),
    [row[1:] for row in QUEUE_RULES_BROKEN],
    ids=[row[0] for row in QUEUE_RULES_BROKEN],
)
def test_the_guard_refuses_drifted_queue_rules(which: str, old: str, new: str) -> None:
    types_source = TYPES_TS.read_text(encoding="utf-8")
    routes_source = ROUTES_TS.read_text(encoding="utf-8")
    check_queue_rules(types_source, routes_source)
    if which == "types":
        start = types_source.index("export const UNSCREENED_REASONS")
        line_end = types_source.index("\n", start)
        line = types_source[start:line_end]
        assert line.count(old) == 1, old
        types_source = types_source[:start] + line.replace(old, new) + types_source[line_end:]
    elif which == "limit":
        assert types_source.count(old) == 1, old
        types_source = types_source.replace(old, new)
    else:
        assert routes_source.count(old) == 1, old
        routes_source = routes_source.replace(old, new)
    with pytest.raises(AssertionError):
        check_queue_rules(types_source, routes_source)


CLIENT_TS: Final = WEB_DIR / "src" / "staff" / "api" / "client.ts"


def test_the_dashboards_poll_marker_is_the_one_the_api_reads() -> None:
    # M10 PR 9 (shesha 2026-12-16): the header the dashboard's polls send must be the one
    # `require_staff` reads (HTTP header names are case-insensitive), or every poll would renew.
    match = re.search(r'export const POLL_HEADER = "([^"]+)";', CLIENT_TS.read_text("utf-8"))
    assert match is not None
    assert match.group(1).lower() == POLL_HEADER
