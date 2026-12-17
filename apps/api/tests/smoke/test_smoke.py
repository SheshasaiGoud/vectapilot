"""M10 PR 15: the deploy smoke against two real apps in-process (`tests.smoke.stack`). Unit: no
database, no Redis, no network.

Every check has a test where it passes (the two full runs: `staging` with H1 pending on purpose,
so the red flag passes by the screen failing closed and says so, R13; and `test` with the
`LookupMatcher` stand-in, so it passes by the screen) and a test where it fails, each by the
one fault a broken deploy would have: a broken header, a CDN copy, one host for both origins, a
200 instead of a 404, a missing 429, a non-urgent hand-off, a leak. And the output never holds a
session token, a body or the message, on a passing run and on a failing one.
"""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import httpx2
import pytest

from tests.smoke.stack import (
    BUSINESS_LIMIT,
    CLIENT_LIMIT,
    LOCAL_STAFF,
    LOCAL_WIDGET,
    MESSAGE,
    STAFF_ORIGIN,
    WIDGET_ORIGIN,
    HostRouter,
    SessionsDatabase,
    Stack,
    argv,
    drop_header,
    no_provider_keys,
    replace_header,
    stack,
    template,
)
from tests.widget.guarded import RecordingHandoffStore
from vectapilot_api.guards.types import PhraseTerm, TermCategory, TermSet
from vectapilot_api.handoffs.store import HandoffState, HandoffStatus
from vectapilot_api.smoke import checks
from vectapilot_api.smoke.checks import Session
from vectapilot_api.smoke.cli import head_terms, main
from vectapilot_api.ui.pages import content_security_policy

LEO: Final = (
    "zero unconfirmed writes: not shown on any deployed stack; tools and confirm unreachable on"
    " staging"
)
FAILED_CLOSED: Final = (
    "deploy smoke: the red-flag check passed for paws-and-co, sunrise-clinic because the screen"
    " fails closed (an urgent guard_error hand-off): M7 H1 (match_terms) is pending, so every"
    " message hands off; this shows the hand-off path, not red-flag recall (R13)"
)
TIER: Final = "deploy smoke: $0 tier, no model call, no live baseline (R13)"
LOCAL: Final = argv("test", LOCAL_WIDGET, LOCAL_STAFF)
COMMITTED: Final = template()
"""staging's template with the tests' N and M (the committed file holds the Settings defaults)."""
CONNECT: Final = f"{WIDGET_ORIGIN}/v1/widget/"
ANCESTORS: Final = "https://www.paws-and-co.example"


def committed(environment: str) -> bytes | None:
    return COMMITTED


def widget_policy(connect: str = CONNECT, ancestors: str = ANCESTORS) -> str:
    return content_security_policy(connect_src=connect, frame_ancestors=ancestors)


def staff_policy(connect: str = "'self'", ancestors: str = "'none'") -> str:
    return content_security_policy(connect_src=connect, frame_ancestors=ancestors)


def run(
    served: Stack,
    capsys: pytest.CaptureFixture[str],
    args: list[str] | None = None,
    templates: Callable[[str], bytes | None] | None = None,
    transport: httpx2.BaseTransport | None = None,
) -> tuple[int, list[str]]:
    committed = template(served.limiter.client_limit)
    code = main(
        args or argv(),
        transport=transport or served.transport,
        environ=no_provider_keys(),
        templates=templates or (lambda environment: committed),
    )
    return code, capsys.readouterr().out.splitlines()


def check(lines: list[str], name: str) -> str:
    [line] = [line for line in lines if line.startswith(f"check {name}: ")]
    return line.removeprefix(f"check {name}: ")


def failed(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("check ") and ": FAILED" in line]


@pytest.fixture
def staging(tmp_path: Path) -> Iterator[Stack]:
    with stack(tmp_path) as served:
        yield served


# ── The two passing runs ─────────────────────────────────────────────────────────────────────


def test_on_staging_every_check_passes_and_says_the_red_flag_passed_by_failing_closed(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    code, lines = run(staging, capsys)

    assert code == 0, failed(lines)
    assert failed(lines) == []
    assert lines[-1] == "deploy smoke: passed (staging)"
    assert lines[-4:-1] == [FAILED_CLOSED, LEO, TIER]
    assert "deploy smoke: cross-business probe: 0 leaks in 2 probes" in lines
    assert checks.PROBE_SCOPE_LINE in lines and checks.WINDOW_LIMITS in lines
    assert check(lines, "red flag hands off urgent (paws-and-co)") == (
        "passed: urgent guard_error hand-off, queued, with guidance: the screen failed closed"
        " (M7 H1 pending), not a red-flag hit (R13)"
    )
    assert check(lines, "header seam refused (deployed) on the widget host") == "passed"
    assert check(lines, "client window (paws-and-co)") == (
        f"passed: {CLIENT_LIMIT} admitted, creation {CLIENT_LIMIT + 1} refused (429) with"
        f" {CLIENT_LIMIT + 1} different client-written addresses"
    )
    total = CLIENT_LIMIT + 1
    assert check(lines, "sessions ended") == (
        f"passed: {total} of {total} ended, {total} of {total} refused afterwards (401)"
    )
    assert staging.database.live() == []  # every session the run opened is revoked
    # Only the two origins were asked, and the stand-ins saw no paid or model path.
    assert set(staging.transport.hosts) == {"widget.vectapilot.example", "staff.vectapilot.example"}


def test_in_test_with_the_stand_in_matcher_the_red_flag_passes_by_the_screen(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, environment="test") as served:
        code, lines = run(served, capsys, LOCAL)

    assert code == 0, failed(lines)
    assert lines[-1] == "deploy smoke: passed (test)"
    assert check(lines, "red flag hands off urgent (sunrise-clinic)") == (
        "passed: urgent safety hand-off from the red-flag screen, queued"
    )
    assert not any("fails closed" in line for line in lines)  # R13: said only when true
    assert check(lines, "header seam open (local, test and ci) on the widget host") == "passed"
    assert lines[-3:-1] == [LEO, TIER]


# ── Each check fails on its own fault ────────────────────────────────────────────────────────


def test_an_unreachable_host_fails_its_probes_with_the_error_type_only(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    del staging.transport.clients["staff.vectapilot.example"]

    code, lines = run(staging, capsys)

    assert code == 1
    assert check(lines, "healthz (staff)") == "FAILED: no answer (ConnectError)"
    assert check(lines, "readyz (staff)").startswith("FAILED: no answer (ConnectError)")
    assert check(lines, "healthz (widget)") == "passed"
    assert lines[-1] == f"deploy smoke: FAILED ({len(failed(lines))} checks)"


def test_a_dependency_that_is_down_fails_readyz_and_names_it(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    from vectapilot_api.health import CheckResult, get_readiness_checks

    async def down() -> CheckResult:
        return CheckResult("postgres", ok=False, detail="ConnectionRefusedError")

    staging.widget.dependency_overrides[get_readiness_checks] = lambda: {"postgres": down}
    code, lines = run(staging, capsys)

    assert code == 1
    assert check(lines, "readyz (widget)") == "FAILED: status 503, not ready: postgres"
    assert check(lines, "readyz (staff)") == "passed"


def test_one_host_for_both_origins_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path) as served:
        code, lines = run(served, capsys, argv(staff=WIDGET_ORIGIN))

    assert code == 1
    assert check(lines, "origins differ in host") == (
        "FAILED: the widget and staff origins share one host (D7 (a), zara M3)"
    )


@pytest.mark.parametrize(
    ("policy", "why"),
    [
        (widget_policy(ancestors="*"), "frame-ancestors is not https origins only (or 'none')"),
        (widget_policy(connect="*"), "connect-src is not the widget origin's /v1/widget/ alone"),
        (
            widget_policy().replace(f"; frame-ancestors {ANCESTORS}", ""),
            "no frame-ancestors",
        ),
        (widget_policy(ancestors=STAFF_ORIGIN), "frame-ancestors names the staff origin"),
        # zara N2: the staff origin in another case or with its default port is still named.
        (
            widget_policy(ancestors=f"{ANCESTORS} https://STAFF.vectapilot.example:443"),
            "frame-ancestors names the staff origin",
        ),
        (
            widget_policy().replace("default-src 'none'", "default-src *"),
            "default-src is not 'none'",
        ),
        # zara N3: every other directive as ui.pages writes it.
        (
            widget_policy().replace("script-src 'self' 'unsafe-inline'", "script-src *"),
            "not ui.pages' policy: script-src",
        ),
        (
            widget_policy().replace("; base-uri 'none'; form-action 'none'", ""),
            "not ui.pages' policy: base-uri, form-action",
        ),
        (
            widget_policy() + "; Sandbox_X allow-scripts",
            "not ui.pages' policy: 1 unknown directives",
        ),
    ],
    ids=[
        "wildcard-ancestors",
        "wide-connect",
        "no-ancestors",
        "staff-ancestor",
        "staff-ancestor-normalized",
        "default-src",
        "script-src",
        "base-uri-form-action",
        "unknown-directive",
    ],
)
def test_a_broken_widget_csp_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], policy: str, why: str
) -> None:
    edit = replace_header("content-security-policy", policy, path_prefix="/widget/")
    with stack(tmp_path, widget_edit=edit) as served:
        code, lines = run(served, capsys)

    assert code == 1
    assert check(lines, "widget page headers (paws-and-co)") == f"FAILED: {why}"


def test_a_widget_page_without_csp_or_nosniff_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def edit(method: str, path: str, headers: list[tuple[bytes, bytes]]) -> Any:
        dropped = (b"content-security-policy", b"x-content-type-options")
        return (
            headers
            if not path.startswith("/widget/")
            else [(k, v) for k, v in headers if k.lower() not in dropped]
        )

    with stack(tmp_path, widget_edit=edit) as served:
        _, lines = run(served, capsys)

    assert check(lines, "widget page headers (sunrise-clinic)") == (
        "FAILED: no Content-Security-Policy; no frame-ancestors; no X-Content-Type-Options: nosniff"
    )


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        (
            drop_header("cross-origin-opener-policy"),
            "Cross-Origin-Opener-Policy is not same-origin",
        ),
        (drop_header("x-frame-options"), "X-Frame-Options is not DENY"),
        (
            replace_header("content-security-policy", staff_policy(ancestors="'self'")),
            "frame-ancestors is not 'none'",
        ),
        (
            replace_header("content-security-policy", staff_policy(connect="*")),
            "connect-src is not 'self'",
        ),
        # zara N3: the dashboard's default-src and nosniff too.
        (
            replace_header(
                "content-security-policy",
                staff_policy().replace("default-src 'none'", "default-src 'self'"),
            ),
            "default-src is not 'none'",
        ),
        (drop_header("x-content-type-options"), "no X-Content-Type-Options: nosniff"),
    ],
    ids=["no-coop", "no-xfo", "ancestors-self", "wide-connect", "default-src", "no-nosniff"],
)
def test_broken_staff_page_headers_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], edit: Any, why: str
) -> None:
    with stack(tmp_path, staff_edit=edit) as served:
        code, lines = run(served, capsys)

    assert code == 1
    assert check(lines, "staff page headers") == f"FAILED: {why}"


def test_a_staff_app_mounting_the_widget_routes_fails_the_404_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Both surfaces in one app: what D7 (a) forbids, and a deployed app refuses to start with, so
    # the fault is shown on `test`.
    with stack(tmp_path, environment="test", staff_surface=None) as served:
        code, lines = run(served, capsys, LOCAL)

    assert code == 1
    found = check(lines, "widget routes are 404 on the staff host")
    assert found.startswith("FAILED: ")
    # B1: filled with a served business, the widget's routes answer as if mounted.
    assert "GET /v1/widget/{business_id}/config: status 200" in found
    assert "GET /widget/{business_id}: status 200" in found
    assert found.endswith("more")  # many routes, the first five named
    assert check(lines, "staff routes are 404 on the widget host") == "passed"


def test_a_widget_app_mounting_the_staff_routes_fails_the_404_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, environment="test", widget_surface=None) as served:
        _, lines = run(served, capsys, LOCAL)

    found = check(lines, "staff routes are 404 on the widget host")
    assert found.startswith("FAILED: ") and "/v1/staff/" in found
    assert check(lines, "widget routes are 404 on the staff host") == "passed"


def test_a_widget_app_with_the_header_seam_open_fails_on_a_deployed_claim(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, widget_environment="test") as served:  # a deploy marked wrong
        code, lines = run(served, capsys)

    assert code == 1
    found = check(lines, "header seam refused (deployed) on the widget host")
    # N6: a valid X-Business-Id is sent, so the open seam goes on into business work (the
    # stand-in database answers none of it: a 500), never the environment's 400.
    assert found.startswith("FAILED: GET /v1/kb/search: status 500;")
    assert "POST /v1/agent/actions/{action_id}/confirm: status 500" in found
    assert found.endswith("; and 2 more")  # 7 header routes, all open: the first five named


def test_staff_gets_answered_by_another_app_fail_the_401_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, staff_surface="widget") as served:
        _, lines = run(served, capsys)

    found = check(lines, "staff API GETs refuse without a session")
    assert found.startswith("FAILED: GET /v1/staff/")
    assert "status 404" in found


def test_an_unknown_business_fails_its_config_and_everything_that_needs_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path) as served:
        code, lines = run(served, capsys, argv(businesses=("no-such-shop", "paws-and-co")))

    assert code == 1
    assert check(lines, "widget config (no-such-shop)") == "FAILED: status 404 (widget_not_found)"
    assert check(lines, "client window (no-such-shop)") == "FAILED: not run: no widget config"
    assert check(lines, "red flag hands off urgent (no-such-shop)") == "FAILED: not run: no session"
    assert check(lines, "cross-business refusal (no-such-shop reads paws-and-co)") == (
        "FAILED: not run: no session or no queued hand-off"
    )


def test_a_proxy_that_trusts_every_address_misses_the_429(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, trust_all=True) as served:
        code, lines = run(served, capsys)

    assert code == 1
    assert check(lines, "client window (paws-and-co)") == (
        f"FAILED: creation {CLIENT_LIMIT + 1} of {CLIENT_LIMIT + 1} was admitted: a"
        " client-written X-Forwarded-For or do-connecting-ip named a new client (check the proxy"
        " trust, FORWARDED_ALLOW_IPS, D19 (b))"
    )


def test_a_window_smaller_than_announced_fails_with_an_early_429(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, client_limit=CLIENT_LIMIT - 1) as served:
        _, lines = run(served, capsys, templates=committed)  # the template says CLIENT_LIMIT

    assert check(lines, "client window (paws-and-co)") == (
        f"FAILED: 429 at creation {CLIENT_LIMIT} of {CLIENT_LIMIT + 1}: a window was already open"
        " (another run within the last minute?) or the stack's limit is below the announced"
        " client window"
    )


def test_a_429_without_retry_after_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit = drop_header("retry-after", path_prefix="/v1/widget/sessions")
    with stack(tmp_path, widget_edit=edit) as served:
        _, lines = run(served, capsys)

    assert check(lines, "client window (paws-and-co)") == (
        f"FAILED: creation {CLIENT_LIMIT + 1} of {CLIENT_LIMIT + 1}: a 429 without rate_limited"
        " and Retry-After"
    )


def test_a_session_store_that_is_down_fails_the_window_with_its_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class Down(SessionsDatabase):
        def business_transaction(self, business_id: str, *, snapshot: bool = False) -> Any:
            raise OSError("down")

    with stack(tmp_path, database=Down()) as served:
        _, lines = run(served, capsys)

    found = check(lines, "client window (paws-and-co)")
    assert found.startswith(f"FAILED: creation 1 of {CLIENT_LIMIT + 1}: status 503")


def test_a_non_urgent_hand_off_fails_the_red_flag_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, environment="test", red_flag_hits=False) as served:
        code, lines = run(served, capsys, LOCAL)

    assert code == 1
    found = check(lines, "red flag hands off urgent (paws-and-co)")
    assert found.startswith("FAILED: a hand-off at priority ")
    assert "not urgent" in found


def test_a_hand_off_that_is_not_queued_fails_the_red_flag_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, store=RecordingHandoffStore(fail=OSError("down"))) as served:
        _, lines = run(served, capsys)

    assert check(lines, "red flag hands off urgent (paws-and-co)") == "FAILED: not queued"
    assert check(lines, "own hand-off reads (paws-and-co)") == "FAILED: not run: no queued hand-off"


class ForgetfulStore(RecordingHandoffStore):
    """Stores hand-offs but never finds one (a broken read path)."""

    async def state(
        self, business_id: str, session_id: UUID, handoff_id: UUID
    ) -> HandoffState | None:
        return None


class LeakyStore(RecordingHandoffStore):
    """Finds a hand-off by its id alone, whatever the business or session: the leak RLS and the
    session scope exist to prevent."""

    async def state(
        self, business_id: str, session_id: UUID, handoff_id: UUID
    ) -> HandoffState | None:
        for found in self.open.values():
            if found.stored.id == handoff_id:
                stored = found.stored
                return HandoffState(
                    handoff_id, HandoffStatus.OPEN, None, None, stored.priority, stored.reason
                )
        return None


def test_an_own_hand_off_that_cannot_be_read_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, store=ForgetfulStore()) as served:
        _, lines = run(served, capsys)

    assert check(lines, "own hand-off reads (paws-and-co)") == (
        "FAILED: status 404 (handoff_not_found); status 404 (handoff_not_found)"
    )


def test_a_cross_business_read_is_a_leak(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, store=LeakyStore()) as served:
        code, lines = run(served, capsys)

    assert code == 1
    assert check(lines, "cross-business refusal (paws-and-co reads sunrise-clinic)") == (
        "FAILED: LEAK: a paws-and-co session read a sunrise-clinic hand-off (200)"
    )
    assert "deploy smoke: cross-business probe: 2 leaks in 2 probes" in lines


def test_sessions_that_cannot_be_ended_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, database=SessionsDatabase(fail_revoke=True)) as served:
        _, lines = run(served, capsys)

    total = CLIENT_LIMIT + 1
    assert check(lines, "sessions ended") == (
        f"FAILED: 0 of {total} ended, 0 of {total} refused afterwards (401)"
    )


def test_a_session_route_response_without_no_store_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit = replace_header("cache-control", "private, max-age=60", path_prefix="/v1/widget/handoffs")
    with stack(tmp_path, widget_edit=edit) as served:
        code, lines = run(served, capsys)

    assert code == 1
    found = check(lines, "no-store on every session-route response")
    assert found.startswith("FAILED: GET /v1/widget/handoffs/{handoff_id} (widget, status 200)")


@pytest.mark.parametrize(
    ("name", "value", "why"),
    [
        (checks.CACHE_STATUS_HEADER, "HIT", "cf-cache-status: HIT"),
        (checks.CACHE_STATUS_HEADER, "stale", "cf-cache-status: stale"),
        ("age", "30", "Age above 0"),
    ],
    ids=["hit", "stale", "age"],
)
def test_an_authenticated_get_from_the_cdn_cache_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, value: str, why: str
) -> None:
    edit = replace_header(name, value, path_prefix="/v1/widget/handoffs")
    with stack(tmp_path, widget_edit=edit) as served:
        code, lines = run(served, capsys)

    assert code == 1
    found = check(lines, "no GET from the CDN cache")
    assert found.startswith(
        f"FAILED: GET /v1/widget/handoffs/{{handoff_id}} (widget, status 200): {why}"
    )


def test_a_cache_miss_or_bypass_is_not_a_cdn_copy() -> None:
    for value in ("MISS", "DYNAMIC", "BYPASS", "EXPIRED"):
        assert checks.cdn_copy(httpx2.Headers({checks.CACHE_STATUS_HEADER: value})) is None
    assert checks.cdn_copy(httpx2.Headers({"age": "0"})) is None
    assert checks.cdn_copy(httpx2.Headers({checks.CACHE_STATUS_HEADER: "HIT <x>"})) is None
    shown = checks.cdn_copy(httpx2.Headers({checks.CACHE_STATUS_HEADER: "hit"}))
    assert shown == "cf-cache-status: hit"


def test_the_cache_status_header_is_a_named_constant_marked_to_verify() -> None:
    import inspect

    source = inspect.getsource(checks)
    assert 'CACHE_STATUS_HEADER: Final = "cf-cache-status"\n"""[to verify on the day' in source


# ── Secrets and the output ───────────────────────────────────────────────────────────────────


class Recording(httpx2.BaseTransport):
    """Passes each request on and keeps every token the session route hands out."""

    def __init__(self, inner: HostRouter) -> None:
        self.inner = inner
        self.tokens: list[str] = []

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        response = self.inner.handle_request(request)
        if request.url.path == "/v1/widget/sessions":
            body = response.read()
            if response.status_code == 201:
                self.tokens.append(json.loads(body)["token"])
            return httpx2.Response(response.status_code, headers=response.headers, content=body)
        return response


@pytest.mark.parametrize("store", [RecordingHandoffStore, LeakyStore], ids=["passing", "leaking"])
def test_the_output_and_summary_never_hold_a_session_token_or_the_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], store: type[RecordingHandoffStore]
) -> None:
    summary = tmp_path / "summary.md"
    with stack(tmp_path, store=store()) as served:
        recording = Recording(served.transport)
        code = main(
            [*argv(), "--summary", str(summary)],
            transport=recording,
            environ=no_provider_keys(),
            templates=committed,
        )
    out = capsys.readouterr()
    written = out.out + out.err + summary.read_text("utf-8")

    assert code in (0, 1)
    assert len(recording.tokens) == CLIENT_LIMIT + 1
    for token in recording.tokens:
        _, secret = token.split(".", 1)
        assert token not in written and secret not in written
    assert MESSAGE not in written.lower()
    assert "Bearer" not in written and "authorization" not in written.lower()
    assert summary.read_text("utf-8").startswith("\n### Deploy smoke\n\n```\n")


def test_a_session_never_shows_its_token() -> None:
    session = Session("paws-and-co", "paws-and-co." + "A" * 43)

    assert repr(session) == "Session(paws-and-co)" and "A" * 43 not in str(session)
    assert session.bearer() == {"authorization": "Bearer paws-and-co." + "A" * 43}


def test_the_message_is_the_platform_red_flag_committed_in_head() -> None:
    assert checks.red_flag_message(head_terms) == MESSAGE


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (None, "data/safety/platform.json is not in HEAD"),
        (b"{", "data/safety/platform.json has no red flag pf_this_is_an_emergency"),
        (b'{"red_flags": []}', "data/safety/platform.json has no red flag pf_this_is_an_emergency"),
        (
            b'{"red_flags": [{"id": "pf_this_is_an_emergency", "kind": "near", "intent":'
            b' "emergency", "text": "x"}]}',
            "pf_this_is_an_emergency in data/safety/platform.json is not an emergency phrase",
        ),
        (
            b'{"red_flags": [{"id": "pf_this_is_an_emergency", "kind": "phrase", "intent":'
            b' "emergency", "text": " "}]}',
            "pf_this_is_an_emergency in data/safety/platform.json has no text",
        ),
    ],
    ids=["missing", "not-json", "no-term", "not-a-phrase", "no-text"],
)
def test_an_unreadable_term_file_cannot_run(
    capsys: pytest.CaptureFixture[str], data: bytes | None, why: str
) -> None:
    transport = HostRouter({})
    code = main(
        argv(),
        transport=transport,
        environ=no_provider_keys(),
        terms=lambda: data,
        templates=committed,
    )

    assert code == 2
    assert capsys.readouterr().out.splitlines() == [f"deploy smoke: cannot run: {why}"]
    assert transport.hosts == []  # nothing was sent


def test_an_unwritable_summary_cannot_run(
    staging: Stack, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code = main(
        [*argv(), "--summary", str(tmp_path / "no-such-dir" / "s.md")],
        transport=staging.transport,
        environ=no_provider_keys(),
        templates=committed,
    )

    assert code == 2
    assert capsys.readouterr().out.splitlines() == [
        "deploy smoke: cannot run: the --summary file could not be written"
    ]


def test_an_unexpected_error_cannot_run_and_names_its_type_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Broken(httpx2.BaseTransport):
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            raise RuntimeError("a message that must not be printed")

    code = main(argv(), transport=Broken(), environ=no_provider_keys(), templates=committed)

    assert code == 2
    assert capsys.readouterr().out.splitlines() == [
        "deploy smoke: cannot run: unexpected RuntimeError"
    ]


def test_the_check_list_and_verdict_line_shapes(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    _, lines = run(staging, capsys)
    names = [
        line.split(": ", 1)[0].removeprefix("check ") for line in lines if line.startswith("check ")
    ]

    assert names == [
        "healthz (widget)",
        "readyz (widget)",
        "healthz (staff)",
        "readyz (staff)",
        "origins differ in host",
        "widget page headers (paws-and-co)",
        "widget page headers (sunrise-clinic)",
        "staff page headers",
        "staff routes are 404 on the widget host",
        "widget routes are 404 on the staff host",
        "header seam refused (deployed) on the widget host",
        "staff API GETs refuse without a session",
        "widget config (paws-and-co)",
        "widget config (sunrise-clinic)",
        "client window (paws-and-co)",
        "session (sunrise-clinic)",
        "red flag hands off urgent (paws-and-co)",
        "red flag hands off urgent (sunrise-clinic)",
        "own hand-off reads (paws-and-co)",
        "own hand-off reads (sunrise-clinic)",
        "cross-business refusal (paws-and-co reads sunrise-clinic)",
        "cross-business refusal (sunrise-clinic reads paws-and-co)",
        "sessions ended",
        "no-store on every session-route response",
        "no GET from the CDN cache",
    ]
    assert lines[0] == (
        "deploy smoke: staging: widget widget.vectapilot.example, staff staff.vectapilot.example;"
        f" businesses paws-and-co, sunrise-clinic; client window {CLIENT_LIMIT} (business window"
        f" {BUSINESS_LIMIT}, from deploy/env/staging.env)"
    )
    assert STAFF_ORIGIN.endswith(lines[0].split("staff ")[1].split(";")[0])


# ── zara's review of PR 15 ───────────────────────────────────────────────────────────────────

Body = Any
Edit = Callable[[int, int, Body], tuple[int, Body] | None]


class Rewrite(httpx2.BaseTransport):
    """Passes each request on; for an authenticated `method` on paths starting `prefix` (the
    widget host's session routes, never the other-surface probes), `edit(index, status, body)` may
    answer another status and JSON body instead (the index counts those requests)."""

    def __init__(self, inner: httpx2.BaseTransport, method: str, prefix: str, edit: Edit) -> None:
        self.inner, self.method, self.prefix, self.edit = inner, method, prefix, edit
        self.seen = 0

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        response = self.inner.handle_request(request)
        if (
            request.method != self.method
            or not request.url.path.startswith(self.prefix)
            or request.url.host != httpx2.URL(WIDGET_ORIGIN).host
            or (self.method != "POST" and "authorization" not in request.headers)
        ):
            return response
        body = response.read()
        index, self.seen = self.seen, self.seen + 1
        changed = self.edit(index, response.status_code, json.loads(body) if body else None)
        if changed is None:
            return httpx2.Response(response.status_code, headers=response.headers, content=body)
        status, new = changed
        headers = [(k, v) for k, v in response.headers.multi_items() if k != "content-length"]
        return httpx2.Response(status, headers=headers, content=json.dumps(new).encode())


def turn(**changes: object) -> Edit:
    def edit(index: int, status: int, body: Body) -> tuple[int, Body] | None:
        return (status, {**body, "turn": {**body["turn"], **changes}}) if status == 200 else None

    return edit


# B1: a page router on the wrong surface, filled with values it would serve.


def test_a_staff_app_that_also_mounts_the_widget_page_router_fails_the_404_check(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    from vectapilot_api.ui.pages import widget_router

    staging.staff.include_router(widget_router)
    code, lines = run(staging, capsys)

    assert code == 1
    found = check(lines, "widget routes are 404 on the staff host")
    assert found == "FAILED: GET /widget/{business_id}: status 200"


def test_a_widget_app_that_also_mounts_the_staff_page_router_fails_the_404_check(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    from vectapilot_api.ui.pages import staff_router

    staging.widget.include_router(staff_router)
    code, lines = run(staging, capsys)

    assert code == 1
    found = check(lines, "staff routes are 404 on the widget host")
    assert found == "FAILED: GET /staff/: status 200; GET /staff/{page}: status 200"


def test_filled_paths_use_the_business_the_login_page_and_the_placeholder() -> None:
    assert checks.filled("/widget/{business_id}", "paws-and-co") == "/widget/paws-and-co"
    assert checks.filled("/staff/{page}", "paws-and-co") == "/staff/login"
    assert checks.filled("/v1/staff/handoffs/{handoff_id}/claim", "a") == (
        f"/v1/staff/handoffs/{checks.PLACEHOLDER_ID}/claim"
    )
    assert checks.filled("/_next/static/{asset:path}", "a") == (
        f"/_next/static/{checks.PLACEHOLDER_ID}"
    )


# S1: the cross-business probe runs only on a hand-off that reads back, and never passes unanswered.


def test_a_cross_business_probe_on_a_hand_off_that_never_read_back_is_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, store=ForgetfulStore()) as served:
        code, lines = run(served, capsys)

    assert code == 1
    assert check(lines, "cross-business refusal (paws-and-co reads sunrise-clinic)") == (
        "FAILED: not run: sunrise-clinic's hand-off did not read back in its own session, so a"
        " refusal would prove nothing (S1)"
    )
    assert "deploy smoke: cross-business probe: 0 leaks in 0 probes" in lines


@pytest.mark.parametrize(
    ("status", "code"), [(429, "rate_limited"), (503, "limits_unavailable")], ids=["429", "503"]
)
def test_a_cross_business_probe_that_is_not_answered_could_not_probe(
    staging: Stack, capsys: pytest.CaptureFixture[str], status: int, code: str
) -> None:
    # Hand-off reads, in order: two own reads per business (0-3), then the two probes (4, 5).
    def edit(index: int, was: int, body: Body) -> tuple[int, Body] | None:
        return (status, {"error": code}) if index in (4, 5) else None

    rewrite = Rewrite(staging.transport, "GET", "/v1/widget/handoffs/", edit)
    exit_code, lines = run(staging, capsys, transport=rewrite)

    assert exit_code == 1
    assert check(lines, "cross-business refusal (paws-and-co reads sunrise-clinic)") == (
        f"FAILED: could not probe: status {status} ({code})"
    )
    assert "deploy smoke: cross-business probe: 0 leaks in 0 probes" in lines


# S2 (ii): a 429 from an older window (the business's, other traffic) is not the client's.


def test_a_full_business_window_cannot_pass_for_the_client_window(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # zara's demo: the proxy trusts everyone (every creation a new client), and other traffic
    # already filled the business window to M - N, so creation N + 1 is refused by it.
    with stack(tmp_path, trust_all=True) as served:
        served.limiter.counts[("paws-and-co", "all")] = BUSINESS_LIMIT - CLIENT_LIMIT
        code, lines = run(served, capsys)

    assert code == 1
    tried = CLIENT_LIMIT + 1
    assert check(lines, "client window (paws-and-co)") == (
        f"FAILED: creation {tried} of {tried}: Retry-After 30 s, below the 60 s window this run"
        " opened 0 s ago: an older window refused it (the business's, filled by other traffic?),"
        " not this client's"
    )


def test_a_retry_after_shorter_than_the_run_s_window_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit = replace_header("retry-after", "57", path_prefix="/v1/widget/sessions")
    with stack(tmp_path, widget_edit=edit) as served:
        _, lines = run(served, capsys)

    assert check(lines, "client window (paws-and-co)").startswith(
        f"FAILED: creation {CLIENT_LIMIT + 1} of {CLIENT_LIMIT + 1}: Retry-After 57 s, below"
    )


def test_a_retry_after_of_the_whole_window_minus_the_slack_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edit = replace_header("retry-after", "58", path_prefix="/v1/widget/sessions")
    with stack(tmp_path, widget_edit=edit) as served:
        _, lines = run(served, capsys)

    assert check(lines, "client window (paws-and-co)").startswith("passed: ")


def test_a_429_without_the_rate_limited_code_fails(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    def edit(index: int, status: int, body: Body) -> tuple[int, Body] | None:
        return (status, {**body, "error": "too_busy"}) if status == 429 else None

    rewrite = Rewrite(staging.transport, "POST", "/v1/widget/sessions", edit)
    _, lines = run(staging, capsys, transport=rewrite)

    assert check(lines, "client window (paws-and-co)") == (
        f"FAILED: creation {CLIENT_LIMIT + 1} of {CLIENT_LIMIT + 1}: a 429 without rate_limited"
        " and Retry-After"
    )


# S3: an urgent guard_error passes only while H1 is pending at HEAD.


def test_once_h1_is_written_an_urgent_guard_error_fails_as_the_screen_failing_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with stack(tmp_path, h1_pending=False) as served:
        code, lines = run(served, capsys)

    assert code == 1
    assert check(lines, "red flag hands off urgent (paws-and-co)") == (
        "FAILED: reason guard_error: the screen failed closed, and M7 H1 is not pending at HEAD"
        " (match_terms answers)"
    )
    assert FAILED_CLOSED not in lines  # R13: the fail-closed pass is claimed only while pending


def test_screen_pending_calls_the_matcher_once_on_the_platform_term(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.guards.agent_helpers import RaisingMatcher

    seen: list[tuple[str, TermSet]] = []

    def written(text: str, terms: TermSet) -> tuple[()]:
        seen.append((text, terms))
        return ()

    monkeypatch.setattr(checks, "match_terms", written)
    assert checks.screen_pending(MESSAGE) is False
    [(text, terms)] = seen
    assert text == MESSAGE
    assert terms.terms == (
        PhraseTerm(
            "pf_this_is_an_emergency", TermCategory.EMERGENCY, ("this", "is", "an", "emergency")
        ),
    )

    stub = RaisingMatcher()
    monkeypatch.setattr(checks, "match_terms", stub)
    assert checks.screen_pending(MESSAGE) is True and stub.calls == 1
    monkeypatch.setattr(checks, "match_terms", RaisingMatcher(error=ValueError("dup")))
    assert checks.screen_pending(MESSAGE) is False  # written, but failing: not the stub


# S5: the red-flag and own-hand-off checks each fail on their own fault.


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        (
            turn(reason="customer_asked"),
            "reason customer_asked: neither the red-flag screen nor its failing closed",
        ),
        (turn(guidance=[]), "no guidance shown"),
        (turn(kind="answer"), "a turn of kind answer, not a hand-off"),
    ],
    ids=["reason", "guidance", "kind"],
)
def test_a_red_flag_turn_with_one_wrong_field_fails(
    staging: Stack, capsys: pytest.CaptureFixture[str], edit: Edit, why: str
) -> None:
    rewrite = Rewrite(staging.transport, "POST", "/v1/widget/messages", edit)
    code, lines = run(staging, capsys, transport=rewrite)

    assert code == 1
    assert check(lines, "red flag hands off urgent (paws-and-co)") == f"FAILED: {why}"


def test_an_own_hand_off_read_with_another_id_fails(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    def edit(index: int, status: int, body: Body) -> tuple[int, Body] | None:
        return (status, {**body, "id": checks.PLACEHOLDER_ID}) if index in (0, 1) else None

    rewrite = Rewrite(staging.transport, "GET", "/v1/widget/handoffs/", edit)
    code, lines = run(staging, capsys, transport=rewrite)

    assert code == 1
    assert check(lines, "own hand-off reads (paws-and-co)") == (
        "FAILED: status 200, another id; status 200, another id"
    )
    assert check(lines, "own hand-off reads (sunrise-clinic)") == "passed"


# N4: every GET, and every cache header form.


@pytest.mark.parametrize(
    ("name", "value", "why"),
    [
        (checks.CACHE_STATUS_HEADER, "MISS, HIT", "cf-cache-status: HIT"),
        ("cache-status", "ExampleCDN; hit", "Cache-Status: hit"),
        ("cache-status", "Edge; fwd=uri-miss, Origin; hit; ttl=30", "Cache-Status: hit"),
        ("x-cache", "Hit from cloudfront", "X-Cache: hit"),
    ],
    ids=["multi-cf", "rfc9211", "rfc9211-second", "x-cache"],
)
def test_a_probe_or_page_from_the_cdn_cache_fails_in_any_header_form(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, value: str, why: str
) -> None:
    edit = replace_header(name, value, path_prefix="/readyz")
    with stack(tmp_path, widget_edit=edit) as served:
        code, lines = run(served, capsys)

    assert code == 1
    assert check(lines, "no GET from the CDN cache") == (
        f"FAILED: GET /readyz (widget, status 200): {why}"
    )


def test_cache_headers_that_say_no_copy_are_not_a_hit() -> None:
    for headers in (
        {"cache-status": "ExampleCDN; fwd=miss"},
        {"cache-status": "ExampleCDN; fwd=uri-miss; stored"},
        {"x-cache": "MISS"},
        {checks.CACHE_STATUS_HEADER: "MISS, DYNAMIC"},
    ):
        assert checks.cdn_copy(httpx2.Headers(headers)) is None


# N5: ending sessions is shown, and survives a crash.


def test_a_session_still_live_after_its_delete_fails(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    inner = staging.transport

    class DeleteDoesNothing(httpx2.BaseTransport):
        """A 204 for every delete that never reaches the app: the token stays live."""

        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            if request.method == "DELETE" and request.url.path == "/v1/widget/session":
                return httpx2.Response(204, headers={"cache-control": "no-store"})
            return inner.handle_request(request)

    code, lines = run(staging, capsys, transport=DeleteDoesNothing())

    total = CLIENT_LIMIT + 1
    assert code == 1
    assert check(lines, "sessions ended") == (
        f"FAILED: {total} of {total} ended, 0 of {total} refused afterwards (401)"
    )
    assert len(staging.database.live()) == total


def test_a_crash_mid_run_still_ends_the_sessions_opened(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    inner = staging.transport

    class CrashOnMessage(httpx2.BaseTransport):
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            if request.url.path == "/v1/widget/messages" and "authorization" in request.headers:
                raise RuntimeError("a crash after the sessions were opened")
            return inner.handle_request(request)

    code, lines = run(staging, capsys, transport=CrashOnMessage())

    assert code == 2
    assert lines == ["deploy smoke: cannot run: unexpected RuntimeError"]
    assert len(staging.database.rows) == CLIENT_LIMIT + 1
    assert staging.database.live() == []  # every opened session was revoked by the finally


# N6: the deployed seam is refused with a valid business named.


def test_the_deployed_header_seam_probe_names_a_valid_business(
    staging: Stack, capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[str | None] = []
    inner = staging.transport

    class Watch(httpx2.BaseTransport):
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            on_widget = request.url.host == httpx2.URL(WIDGET_ORIGIN).host
            if on_widget and request.url.path in ("/v1/agent", "/v1/answer"):
                sent.append(request.headers.get("x-business-id"))
            return inner.handle_request(request)

    run(staging, capsys, transport=Watch())

    assert sent == ["paws-and-co", "paws-and-co"]
