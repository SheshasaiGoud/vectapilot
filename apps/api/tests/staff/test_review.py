"""Extraction review's routes and the admin upload without a database or Redis (M8 PR 3, part 3b;
S1, S5, S6, S9, S14, P2, ADR 0017 E7): `GET /v1/staff/extractions`, `GET .../{id}`, `POST
.../{id}/fields/{field}/decisions` and `POST /v1/staff/extractions` on the real app with
`ScriptedDatabase` (the staff lookup is the first statement, then the route's). The upload runs on
stand-ins for the guard, the service and the store (each records what it was given). Against
Postgres (isolation, the latest decision, expiry): `tests/canary/test_staff_review_routes.py`."""

import asyncio
import hashlib
import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

import httpx2
import pytest
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from tests.auth.fakes import BUSINESS, STAFF_ID, TOKEN, staff_row
from tests.extraction.helpers import EXTRACTION_DIR
from tests.extraction.served import RecordingStore
from tests.staff.rows import (
    CREATED,
    DECISION_ID,
    EXTRACTION_ID,
    decision_row,
    extraction_row,
    field_row,
    review_row,
)
from tests.widget.helpers import widget_settings
from tests.widget.served import NO_STORE, SAME_ORIGIN, Served, serve
from vectapilot_api.auth.cookies import STAFF_COOKIE
from vectapilot_api.auth.dependencies import CROSS_SITE_REFUSED, JSON_ONLY, PDF_ONLY
from vectapilot_api.auth.http import UNKNOWN_KEY
from vectapilot_api.extraction.config import KindConfig
from vectapilot_api.extraction.router import (
    get_extraction_guard,
    get_extraction_service,
    get_extraction_store,
)
from vectapilot_api.extraction.routing import DocumentStatus, FieldStatus, Level, Reason
from vectapilot_api.extraction.service import ExtractionOutcome, FieldResult
from vectapilot_api.guards.document import DocumentFlag, DocumentScanFailed, FlagCode
from vectapilot_api.retrieval.router import TRACE_HEADER
from vectapilot_api.staff.extractions import (
    DECIDE,
    DECISION_STATE,
    EXTRACTION,
    FIELDS,
    REVIEW_LIST,
    ReviewCursor,
)
from vectapilot_api.staff.queue import STORE_FAILED
from vectapilot_api.staff.review import REVIEW_ROLES, get_staff_review
from vectapilot_api.staff.router import ROUTE_ROLES

LIST_PATH: Final = "/v1/staff/extractions"
DETAIL_PATH: Final = f"{LIST_PATH}/{EXTRACTION_ID}"
DECIDE_PATH: Final = f"{DETAIL_PATH}/fields/pet_name/decisions"
UPLOAD_PATH: Final = LIST_PATH
COOKIE: Final = {"cookie": f"{STAFF_COOKIE}={TOKEN}"}
WRITE: Final = {**SAME_ORIGIN, **COOKIE}
PDF: Final = {"content-type": "application/pdf"}
UPLOAD: Final = {**WRITE, **PDF}
KIND: Final = "vaccination_record"
"""A kind `paws-and-co` (the business of `TOKEN`) enables (`data/extraction/businesses`)."""
DOCUMENT: Final = b"%PDF-1.4 synthetic stand-in bytes"
MARKER: Final = "zqxmarker"
ITEM_KEYS: Final = {
    "id",
    "kind",
    "template_version",
    "status",
    "failure",
    "pages",
    "created_at",
    "expires_at",
    "fields",
    "in_review",
    "decided",
}
DETAIL_KEYS: Final = {
    "id",
    "kind",
    "template_version",
    "prompt_version",
    "rules_version",
    "status",
    "failure",
    "pages",
    "image_pages",
    "created_at",
    "expires_at",
    "fields",
}
FIELD_KEYS: Final = {
    "field",
    "status",
    "level",
    "reasons",
    "value",
    "span",
    "page",
    "decisions",
    "decision",
}


@pytest.fixture
def served() -> Iterator[Served]:
    with serve() as served:
        yield served


def statements(served: Served) -> list[str]:
    return [statement for statement, _ in served.app.state.database.connection.executed]


def test_the_routes_roles_are_p2s() -> None:
    assert {key: ROUTE_ROLES[key] for key in REVIEW_ROLES} == REVIEW_ROLES
    assert [
        key for key, role in REVIEW_ROLES.items() if role is not None and role.value == "admin"
    ] == [("POST", UPLOAD_PATH)]


# ── GET /v1/staff/extractions ────────────────────────────────────────────────────────────────


def test_the_list_is_one_page_of_extractions_without_text(served: Served) -> None:
    database = served.script([staff_row()], [review_row(), review_row(id=UUID(int=2))])

    response = served.client.get(LIST_PATH, headers=COOKIE)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    body = response.json()
    assert body["next_cursor"] is None
    assert [set(item) for item in body["items"]] == [ITEM_KEYS] * 2
    assert (body["items"][0]["in_review"], body["items"][0]["decided"]) == (1, 0)
    assert database.opened == [BUSINESS, BUSINESS]  # the lookup, then the list: the token's
    (statement, params) = database.connection.executed[1]
    assert statement == REVIEW_LIST.text
    assert (params["business_id"], params["status"], params["limit"]) == (
        BUSINESS,
        "needs_review",
        51,
    )


def test_a_full_page_gives_the_next_cursor_and_the_filter_reaches_the_query(
    served: Served,
) -> None:
    rows = [review_row(id=UUID(int=n), status="complete", in_review=0) for n in (1, 2, 3)]
    database = served.script([staff_row()], rows)
    after = ReviewCursor(CREATED, UUID(int=9)).encode()

    response = served.client.get(
        LIST_PATH, params={"status": "complete", "limit": 2, "cursor": after}, headers=COOKIE
    )

    assert response.status_code == 200, response.text
    assert response.json()["next_cursor"] == ReviewCursor(CREATED, UUID(int=2)).encode()
    params = database.connection.executed[1][1]
    assert (params["status"], params["limit"], params["after_id"]) == ("complete", 3, UUID(int=9))


@pytest.mark.parametrize(
    "params",
    [
        {"status": MARKER},
        {"status": "open"},
        {"limit": 0},
        {"limit": 101},
        {"cursor": MARKER},
        {"cursor": f"{'9' * 18}.{EXTRACTION_ID.hex}"},
    ],
    ids=["status", "a hand-off status", "limit 0", "limit 101", "cursor", "cursor too long"],
)
def test_a_bad_filter_is_a_422_that_echoes_nothing_and_reads_nothing(
    served: Served, params: dict[str, Any]
) -> None:
    database = served.script([staff_row()])

    response = served.client.get(LIST_PATH, params=params, headers=COOKIE)

    assert response.status_code == 422
    assert response.headers["cache-control"] == NO_STORE
    assert MARKER not in response.text and "9" * 18 not in response.text
    assert len(statements(served)) == 1 and len(database.opened) == 1


def test_every_cursor_of_the_queries_form_parses() -> None:
    # 17 digits of microseconds stay inside `datetime` (year 9999 needs 18), so the route's own
    # `invalid_cursor` answer is defence in depth: the query's pattern refuses the rest first.
    assert ReviewCursor.parse(f"{'9' * 17}.{EXTRACTION_ID.hex}").created_at.year > 5000


# ── GET /v1/staff/extractions/{id} ───────────────────────────────────────────────────────────


def test_the_detail_sends_values_and_spans_as_text_with_each_fields_decision(
    served: Served,
) -> None:
    hostile = "<img src=x onerror=alert(1)>"
    decided = field_row(
        field="vaccine",
        value=hostile,
        span="javascript:alert(1)",
        decision="corrected",
        decided_value="Rabies",
        decided_by=STAFF_ID,
        decided_at=CREATED,
        decisions=3,
    )
    database = served.script([staff_row()], [extraction_row()], [field_row(), decided])

    response = served.client.get(DETAIL_PATH, headers=COOKIE)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    assert response.headers["content-type"] == "application/json"  # data, never markup (S9)
    body = response.json()
    assert set(body) == DETAIL_KEYS
    assert [set(f) for f in body["fields"]] == [FIELD_KEYS] * 2
    first, second = body["fields"]
    assert (first["value"], first["span"], first["decision"]) == ("Bella", "Pet name: Bella", None)
    assert first["decisions"] == 0
    assert (second["value"], second["span"]) == (hostile, "javascript:alert(1)")  # as text
    assert second["decisions"] == 3
    assert second["decision"] == {
        "decision": "corrected",
        "value": "Rabies",
        "decided_by": str(STAFF_ID),
        "decided_at": CREATED.isoformat().replace("+00:00", "Z"),
    }
    assert "file_sha256" not in response.text
    params = {"business_id": BUSINESS, "extraction_id": EXTRACTION_ID}
    assert database.connection.executed[1:] == [(EXTRACTION.text, params), (FIELDS.text, params)]


def test_an_unknown_other_business_or_expired_extraction_is_the_one_404(served: Served) -> None:
    served.script([staff_row()], [])

    response = served.client.get(DETAIL_PATH, headers=COOKIE)

    assert (response.status_code, response.json()["error"]) == (404, "extraction_not_found")
    assert response.headers["cache-control"] == NO_STORE
    assert statements(served)[1:] == [EXTRACTION.text]  # no fields read


def test_an_extraction_id_that_is_not_a_uuid_is_a_422_that_echoes_nothing(served: Served) -> None:
    served.script([staff_row()])
    response = served.client.get(f"{LIST_PATH}/{MARKER}", headers=COOKIE)
    assert response.status_code == 422 and MARKER not in response.text


# ── POST .../fields/{field}/decisions ────────────────────────────────────────────────────────


def decide(served: Served, body: object, path: str = DECIDE_PATH) -> httpx2.Response:
    return served.client.post(path, json=body, headers=WRITE)


@pytest.mark.parametrize(
    ("body", "value"),
    [
        ({"decision": "corrected", "value": "Bela"}, "Bela"),
        ({"decision": "confirmed"}, None),
        ({"decision": "rejected", "value": None}, None),
        ({"decision": "withdrawn"}, None),
        ({"decision": "corrected", "value": "క్ష‌మ బెల్లా‍"}, "క్ష‌మ బెల్లా‍"),
    ],
    ids=["corrected", "confirmed", "rejected", "withdrawn", "Telugu with joiners"],
)
def test_a_decision_is_one_insert_and_answers_201_with_the_stored_row(
    served: Served, body: dict[str, Any], value: str | None
) -> None:
    stored = decision_row(decision=body["decision"], value=value)
    database = served.script([staff_row()], [stored])

    response = decide(served, body)

    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == NO_STORE
    assert response.json() == {
        "id": str(DECISION_ID),
        "extraction_id": str(EXTRACTION_ID),
        "field": "pet_name",
        "decision": body["decision"],
        "value": value,
        "decided_by": str(STAFF_ID),
        "decided_at": stored.decided_at.isoformat().replace("+00:00", "Z"),
    }
    statement, params = database.connection.executed[1]
    assert statement == DECIDE.text
    assert params == {
        "business_id": BUSINESS,
        "extraction_id": EXTRACTION_ID,
        "field": "pet_name",
        "staff_id": STAFF_ID,  # the session's member, never the body's
        "decision": body["decision"],
        "value": value,
    }


def state_of(status: str | None, stored: str | None = "Bella", latest: str | None = None) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(id=EXTRACTION_ID, status=status, stored_value=stored, latest=latest)


CORRECTED_BODY: Final = {"decision": "corrected", "value": MARKER}


@pytest.mark.parametrize(
    ("body", "state", "status", "error"),
    [
        (CORRECTED_BODY, [], 404, "extraction_not_found"),
        (CORRECTED_BODY, [state_of(None)], 404, "field_not_found"),
        ({"decision": "confirmed"}, [state_of("accepted")], 409, "field_not_in_review"),
        (CORRECTED_BODY, [state_of("accepted", stored=MARKER)], 422, "correction_unchanged"),
        ({"decision": "withdrawn"}, [state_of("review")], 409, "nothing_to_withdraw"),
        (CORRECTED_BODY, [state_of("review")], 409, "extraction_changed"),
    ],
    ids=[
        "no extraction",
        "no field",
        "confirm a field not in review",
        "a correction to the stored value",
        "nothing to withdraw",
        "changed",
    ],
)
def test_a_decision_that_inserted_nothing_is_a_typed_refusal(
    served: Served, body: dict[str, str], state: list[Any], status: int, error: str
) -> None:
    served.script([staff_row()], [], state)

    response = decide(served, body)

    assert (response.status_code, response.json()["error"]) == (status, error)
    assert response.headers["cache-control"] == NO_STORE
    assert MARKER not in response.text
    assert statements(served)[1:] == [DECIDE.text, DECISION_STATE.text]


@pytest.mark.parametrize(
    "body",
    [
        {"decision": "corrected"},
        {"decision": "confirmed", "value": MARKER},
        {"decision": "rejected", "value": MARKER},
        {"decision": MARKER},
        {"decision": "corrected", "value": ""},
        {"decision": "corrected", "value": "   "},
        {"decision": "corrected", "value": f" {MARKER}"},
        {"decision": "corrected", "value": f"{MARKER}\n2"},
        {"decision": "corrected", "value": f"{MARKER}\t2"},
        {"decision": "corrected", "value": f"{MARKER}\x00"},
        {"decision": "corrected", "value": MARKER + chr(0x202E)},
        {"decision": "corrected", "value": MARKER + chr(0x2028)},
        {"decision": "corrected", "value": "x" * 201},
        {"decision": "corrected", "value": {"text": MARKER}},
        {"decision": "corrected", "value": "Bela", "business_id": "sunrise-clinic"},
        {"decision": "corrected", "value": "Bela", "decided_by": str(STAFF_ID)},
        {"decision": "corrected", "value": "Bela", MARKER: MARKER},
    ],
    ids=[
        "a correction without a value",
        "a value on confirmed",
        "a value on rejected",
        "an unknown decision",
        "empty",
        "blank",
        "space around it",
        "a line break",
        "a tab",
        "NUL",
        "a bidi override",
        "a line separator",
        "over the bound",
        "not text",
        "business_id",
        "decided_by",
        "anything else",
    ],
)
def test_a_body_out_of_form_is_a_422_that_echoes_nothing_and_writes_nothing(
    served: Served, body: dict[str, Any]
) -> None:
    served.script([staff_row()])

    response = decide(served, body)

    assert response.status_code == 422
    assert response.headers["cache-control"] == NO_STORE
    assert MARKER not in response.text and "xxxx" not in response.text
    assert "sunrise-clinic" not in response.text and str(STAFF_ID) not in response.text
    assert len(statements(served)) == 1  # the lookup only


@pytest.mark.parametrize("separator", [chr(0x2028), chr(0x2029)], ids=["line", "paragraph"])
def test_a_corrected_value_has_no_line_or_paragraph_separator_inside(separator: str) -> None:
    # Mutation probe R07: inside the value only Zl/Zp refuse it (the strip already refuses one
    # at an end).
    from pydantic import ValidationError

    from vectapilot_api.staff.extractions import Decision
    from vectapilot_api.staff.review import DecisionRequest

    with pytest.raises(ValidationError):
        DecisionRequest(decision=Decision.CORRECTED, value=f"Be{separator}la")


def test_an_unknown_key_is_reported_as_an_unknown_key(served: Served) -> None:
    served.script([staff_row()])
    response = decide(served, {"decision": "confirmed", MARKER: 1})
    assert response.json()["problems"] == [
        {"loc": ["body", UNKNOWN_KEY], "type": "extra_forbidden"}
    ]


@pytest.mark.parametrize("name", ["X", "Pet_Name", "a", "pet-name", "p" * 41, MARKER + ".x"])
def test_a_field_name_out_of_form_is_a_422_that_echoes_nothing(served: Served, name: str) -> None:
    served.script([staff_row()])

    response = decide(served, {"decision": "confirmed"}, f"{DETAIL_PATH}/fields/{name}/decisions")

    assert response.status_code in (404, 422)  # `.` may end the path segment: never a lookup
    assert MARKER not in response.text and "Pet_Name" not in response.text
    assert len(statements(served)) <= 1


# ── S5 on the decision; the one 401; the header; S14 ─────────────────────────────────────────


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no Origin"),
        pytest.param({"origin": "https://evil.example"}, id="another site"),
        pytest.param({**SAME_ORIGIN, "sec-fetch-site": "cross-site"}, id="a cross-site fetch"),
    ],
)
def test_csrf_another_origin_on_a_decision_is_a_403_before_the_lookup(
    served: Served, headers: dict[str, str]
) -> None:
    response = served.client.post(
        DECIDE_PATH, json={"decision": "confirmed"}, headers={**headers, **COOKIE}
    )

    assert response.status_code == 403
    assert response.json() == {"detail": CROSS_SITE_REFUSED, "error": "cross_site_refused"}
    assert served.app.state.database.opened == []


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        (b'{"decision": "confirmed"}', "text/plain"),
        (b"decision=confirmed", "application/x-www-form-urlencoded"),
    ],
    ids=["text/plain", "a form"],
)
def test_csrf_a_simple_request_body_on_a_decision_is_a_415(
    served: Served, content: bytes, content_type: str
) -> None:
    response = served.client.post(
        DECIDE_PATH, content=content, headers={**WRITE, "content-type": content_type}
    )

    assert response.status_code == 415
    assert response.json() == {"detail": JSON_ONLY, "error": "json_only"}
    assert served.app.state.database.opened == []


ROUTES: Final = [
    ("GET", LIST_PATH, {}),
    ("GET", DETAIL_PATH, {}),
    ("POST", DECIDE_PATH, {"json": {"decision": "confirmed"}}),
    ("POST", UPLOAD_PATH, {"content": DOCUMENT, "params": {"kind": KIND}}),
]


@pytest.mark.parametrize(("method", "path", "kwargs"), ROUTES)
def test_without_a_cookie_every_route_is_the_one_401(
    served: Served, method: str, path: str, kwargs: dict[str, Any]
) -> None:
    pdf = PDF if (method, path) == ("POST", UPLOAD_PATH) else {}
    response = served.client.request(method, path, headers={**SAME_ORIGIN, **pdf}, **kwargs)

    assert response.json() == {"detail": "authentication required", "error": "unauthorized"}
    assert response.headers["cache-control"] == NO_STORE
    assert served.app.state.database.opened == []


@pytest.mark.parametrize(("method", "path", "kwargs"), ROUTES)
def test_the_business_header_is_a_400_first(
    served: Served, method: str, path: str, kwargs: dict[str, Any]
) -> None:
    response = served.client.request(
        method, path, headers={**UPLOAD, "X-Business-Id": BUSINESS}, **kwargs
    )

    assert response.status_code == 400
    assert response.json()["error"] == "business_header_refused"
    assert served.app.state.database.opened == []


@pytest.mark.parametrize(("method", "path", "kwargs"), ROUTES[:3])
def test_a_store_call_that_cannot_run_is_the_typed_503_and_logs_the_class_only(
    served: Served,
    caplog: pytest.LogCaptureFixture,
    method: str,
    path: str,
    kwargs: dict[str, Any],
) -> None:
    served.script([staff_row()], OperationalError("SELECT", {}, OSError(MARKER)))
    with caplog.at_level(logging.WARNING, logger="vectapilot_api.staff"):
        response = served.client.request(method, path, headers=WRITE, **kwargs)

    assert response.status_code == 503
    assert response.json()["error"] == "extraction_store_unavailable"
    assert response.headers["cache-control"] == NO_STORE
    assert MARKER not in response.text
    [record] = [r for r in caplog.records if r.name == "vectapilot_api.staff"]
    assert (record.getMessage(), record.__dict__["reason"]) == (STORE_FAILED, "OperationalError")
    assert MARKER not in json.dumps(record.__dict__, default=str)


class HangingReview:
    """A `StaffReview` whose every call waits forever (a database that never answers)."""

    async def _hang(self, *args: object, **kwargs: object) -> Any:
        await asyncio.Event().wait()

    page = detail = decide = _hang


@pytest.mark.parametrize(("method", "path", "kwargs"), ROUTES[:3])
def test_a_hung_store_call_ends_at_the_store_bound(
    method: str, path: str, kwargs: dict[str, Any]
) -> None:
    with serve(widget_settings(handoff_store_timeout_seconds=0.05)) as served:
        served.app.dependency_overrides[get_staff_review] = HangingReview
        served.script([staff_row()])
        response = served.client.request(method, path, headers=WRITE, **kwargs)

    assert response.status_code == 503
    assert response.json()["error"] == "extraction_store_unavailable"


@pytest.mark.parametrize("role", ["reviewer", "admin"])
def test_a_reviewer_and_an_admin_may_review(served: Served, role: str) -> None:
    served.script([staff_row(role=role)], [])
    assert served.client.get(LIST_PATH, headers=COOKIE).status_code == 200


# ── POST /v1/staff/extractions (admin; cut 3) ────────────────────────────────────────────────


@dataclass
class StandInScreen:
    flags: tuple[DocumentFlag, ...] = ()
    fail: bool = False
    """Raise `DocumentScanFailed` (G3: the screen could not run)."""
    scanned: list[bytes] = field(default_factory=list)
    finished: int = 0

    async def scan(self, data: bytes, *, reader: object) -> tuple[DocumentFlag, ...]:
        self.scanned.append(data)
        if self.fail:
            raise DocumentScanFailed
        return self.flags

    def finish(self) -> None:
        self.finished += 1


@dataclass
class StandInGuard:
    """The route's `ExtractionGuard`: admits with `screen`, or answers `refusal`."""

    screen: StandInScreen = field(default_factory=StandInScreen)
    refusal: JSONResponse | None = None
    admitted: list[tuple[str, str]] = field(default_factory=list)

    async def admit(self, business_id: str, *, trace_id: str) -> JSONResponse | StandInScreen:
        self.admitted.append((business_id, trace_id))
        return self.refusal if self.refusal is not None else self.screen


@dataclass
class StandInService:
    """The extraction service: one field in review, the document's own hash."""

    calls: list[tuple[str, str, bytes]] = field(default_factory=list)

    async def extract(
        self, kind: KindConfig, data: bytes, *, business_id: str, trace_id: str
    ) -> ExtractionOutcome:
        self.calls.append((kind.kind, business_id, data))
        return ExtractionOutcome(
            business_id=business_id,
            kind=kind.kind,
            template_version=kind.template.version,
            status=DocumentStatus.NEEDS_REVIEW,
            fields=(
                FieldResult(
                    field="pet_name",
                    status=FieldStatus.REVIEW,
                    level=Level.MEDIUM,
                    reasons=frozenset({Reason.ALWAYS_REVIEW}),
                    value="Bella",
                    span="Pet name: Bella",
                    page=1,
                ),
            ),
            sha256=hashlib.sha256(data).hexdigest(),
            pages=1,
            image_pages=(),
        )


@dataclass
class Upload:
    served: Served
    guard: StandInGuard
    service: StandInService
    store: RecordingStore


@pytest.fixture
def upload() -> Iterator[Upload]:
    settings = widget_settings(extraction_config_dir=EXTRACTION_DIR)
    with serve(settings) as served:
        guard, service, store = StandInGuard(), StandInService(), RecordingStore()
        overrides = served.app.dependency_overrides
        overrides[get_extraction_guard] = lambda: guard
        overrides[get_extraction_service] = lambda: service
        overrides[get_extraction_store] = lambda: store
        yield Upload(served, guard, service, store)


def post_upload(
    upload: Upload, *, kind: str = KIND, headers: dict[str, str] | None = None
) -> httpx2.Response:
    return upload.served.client.post(
        UPLOAD_PATH, content=DOCUMENT, params={"kind": kind}, headers=headers or UPLOAD
    )


def test_an_admins_upload_is_guarded_extracted_and_stored_for_the_sessions_business(
    upload: Upload,
) -> None:
    upload.guard.screen.flags = (
        DocumentFlag(code=FlagCode.INJECTION_PHRASE, page=1, urgent=False),
    )
    upload.served.script([staff_row(role="admin")])

    response = post_upload(upload)

    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == NO_STORE
    trace = response.headers[TRACE_HEADER]
    body = response.json()
    assert (body["kind"], body["status"]) == (KIND, "needs_review")
    assert body["document_flags"] == [{"code": "injection:phrase", "page": 1, "urgent": False}]
    assert body["fields"][0]["value"] == "Bella"  # untrusted document text, as text
    assert upload.guard.admitted == [(BUSINESS, trace)]  # the session's business, before the read
    assert upload.service.calls == [(KIND, BUSINESS, DOCUMENT)]
    assert upload.guard.screen.scanned == [DOCUMENT] and upload.guard.screen.finished == 1
    [saved] = upload.store.saved
    assert (saved.business_id, saved.trace_id) == (BUSINESS, trace)
    assert saved.file_sha256 == hashlib.sha256(DOCUMENT).hexdigest()


def test_a_reviewer_may_not_upload(upload: Upload) -> None:
    database = upload.served.script([staff_row(role="reviewer")])

    response = post_upload(upload)

    assert (response.status_code, response.json()["error"]) == (403, "role_refused")
    assert len(database.connection.executed) == 1
    assert (upload.guard.admitted, upload.service.calls, upload.store.saved) == ([], [], [])


def test_with_guards_off_the_upload_fails_closed_before_the_body_is_read(upload: Upload) -> None:
    # S6's rule, carried: no unguarded branch. The plain route's `guard_routes = off` path is
    # never taken here.
    upload.served.app.dependency_overrides[get_extraction_guard] = lambda: None
    upload.served.script([staff_row(role="admin")])

    response = post_upload(upload)

    assert (response.status_code, response.json()["error"]) == (503, "document_scan_unavailable")
    assert response.headers["cache-control"] == NO_STORE
    assert (upload.service.calls, upload.store.saved) == ([], [])


def test_a_kind_the_business_does_not_have_is_the_one_404_before_the_guard(
    upload: Upload,
) -> None:
    upload.served.script([staff_row(role="admin")])

    response = post_upload(upload, kind="referral_letter")  # sunrise-clinic's, not paws-and-co's

    assert (response.status_code, response.json()["error"]) == (404, "kind_not_found")
    assert (upload.guard.admitted, upload.service.calls) == ([], [])


def test_a_full_window_answers_the_guards_429_and_reads_nothing(upload: Upload) -> None:
    upload.guard.refusal = JSONResponse({"error": "rate_limited"}, status_code=429)
    upload.served.script([staff_row(role="admin")])

    response = post_upload(upload)

    assert response.status_code == 429
    assert response.headers["cache-control"] == NO_STORE
    assert TRACE_HEADER in response.headers
    assert (upload.service.calls, upload.store.saved) == ([], [])
    assert upload.guard.screen.finished == 0  # the guard wrote its own record


def test_a_screen_that_cannot_run_is_the_typed_503_and_stores_nothing(upload: Upload) -> None:
    # ananya's PR 3 review: the third way to a 503 on this route; a later wrapper that saved
    # before scanning, or skipped `finish()`, turns this red.
    upload.guard.screen.fail = True
    upload.served.script([staff_row(role="admin")])

    response = post_upload(upload)

    assert (response.status_code, response.json()["error"]) == (503, "document_scan_unavailable")
    assert response.headers["cache-control"] == NO_STORE
    assert TRACE_HEADER in response.headers
    assert upload.guard.screen.scanned == [DOCUMENT]  # the positive control: it did try
    assert upload.store.saved == []
    assert upload.guard.screen.finished == 1


def test_a_store_failure_still_writes_the_guard_record_once(upload: Upload) -> None:
    upload.store.error = OperationalError("INSERT", {}, OSError(MARKER))
    upload.served.script([staff_row(role="admin")])

    response = post_upload(upload)

    assert (response.status_code, response.json()["error"]) == (503, "database_unavailable")
    assert MARKER not in response.text
    assert upload.guard.screen.finished == 1


@pytest.mark.parametrize(
    ("headers", "status", "error"),
    [
        ({**COOKIE, **PDF}, 403, "cross_site_refused"),
        ({**WRITE, "content-type": "application/json"}, 415, "pdf_only"),
        ({**WRITE, "content-type": "text/plain"}, 415, "pdf_only"),
        (WRITE, 415, "pdf_only"),
    ],
    ids=["no Origin", "JSON", "text/plain", "no content type"],
)
def test_csrf_on_the_upload_is_checked_before_the_lookup(
    upload: Upload, headers: dict[str, str], status: int, error: str
) -> None:
    response = post_upload(upload, headers=headers)

    assert (response.status_code, response.json()["error"]) == (status, error)
    if status == 415:
        assert response.json()["detail"] == PDF_ONLY
    assert upload.served.app.state.database.opened == []
    assert (upload.guard.admitted, upload.service.calls) == ([], [])


def test_the_upload_takes_no_other_query_field(upload: Upload) -> None:
    upload.served.script([staff_row(role="admin")])
    response = upload.served.client.post(
        UPLOAD_PATH,
        content=DOCUMENT,
        params={"kind": KIND, "business_id": "sunrise-clinic"},
        headers=UPLOAD,
    )
    assert response.status_code == 422 and "sunrise-clinic" not in response.text
    assert upload.service.calls == []
