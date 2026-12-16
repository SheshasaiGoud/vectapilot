"""M10 PR 9 (ADR 0021 D7 (a)): one surface per app. Unit: no database, no Redis.

- **The route inventory per surface, naming W2** (ADR 0016, leo): only the widget surface mounts
  `POST /v1/widget/messages` (the one session route that can serialize a confirm token) and the
  widget confirm route; the staff surface mounts no `/v1/agent*` route and no `/v1/widget/*`
  route. Read from the apps' own routes, so a route added later is checked the day it is added.
- **The other surface's routes are a 404**, before any dependency runs: no session lookup, no
  Redis call, no business transaction.
- **`/v1/agent/actions/{id}/confirm` stays refused by `HEADER_ENVIRONMENTS`** on a deployed
  widget app (400 before any business work), as before the split.
- **Unset means both, and only in local, test and ci**: a deployed `create_app` refuses it with
  fixed text naming the setting (`config.SURFACE_REQUIRED`, written out here).
- **Each surface's own origin, cookie and `connect-src`**: the widget page's `connect-src` names
  the widget app's `public_origin`; the dashboard's is `'self'` on the staff app, whose origin
  serves no widget route; only the staff app can set the `__Host-` staff cookie, and the widget
  app sets no cookie at all.

`tests/actions/test_write_boundary.py` (W1, W2 in the source tree) is unchanged and still runs.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tests.auth.fakes import TOKEN as LINK
from tests.auth.fakes import ScriptedDatabase
from tests.auth.test_route_inventory import HEADER_ROUTES, PAGE_ROUTES, keys, served_routes
from tests.conftest import make_settings
from tests.deployed import create_deployed_app, deployed_settings
from tests.staff.test_routes import used_link
from tests.ui.helpers import write_ui
from tests.widget.helpers import widget_settings
from tests.widget.served import NEW_SESSION_ID, SAME_ORIGIN, inserted, serve
from vectapilot_api.business import HEADER_ENVIRONMENTS, REFUSED_ENVIRONMENT
from vectapilot_api.main import create_app
from vectapilot_api.surfaces import surface_routers

Key = tuple[str, str]

W2_WIDGET_ROUTES: Final[frozenset[Key]] = frozenset(
    {("POST", "/v1/widget/messages"), ("POST", "/v1/widget/actions/{action_id}/confirm")}
)
"""W2 on the widget side: the message route (it carries the confirm token) and widget confirm."""
PROBES: Final[frozenset[Key]] = frozenset({("GET", "/healthz"), ("GET", "/readyz")})
ASSETS: Final[frozenset[Key]] = frozenset(
    {("GET", "/_next/static/{asset:path}"), ("GET", "/icon.svg")}
)
WIDGET_SESSION_ROUTES: Final[frozenset[Key]] = frozenset(
    {
        ("GET", "/v1/widget/{business_id}/config"),
        ("POST", "/v1/widget/sessions"),
        ("DELETE", "/v1/widget/session"),
        ("POST", "/v1/widget/messages"),
        ("POST", "/v1/widget/handoffs"),
        ("GET", "/v1/widget/handoffs/{handoff_id}"),
        ("POST", "/v1/widget/actions/{action_id}/confirm"),
        ("POST", "/v1/widget/feedback"),
    }
)
STAFF_SESSION_ROUTES: Final[frozenset[Key]] = frozenset(
    {
        ("POST", "/v1/staff/login"),
        ("POST", "/v1/staff/logout"),
        ("GET", "/v1/staff/me"),
        ("GET", "/v1/staff/handoffs"),
        ("GET", "/v1/staff/handoffs/{handoff_id}"),
        ("POST", "/v1/staff/handoffs/{handoff_id}/claim"),
        ("POST", "/v1/staff/handoffs/{handoff_id}/resolve"),
        ("GET", "/v1/staff/extractions"),
        ("GET", "/v1/staff/extractions/{extraction_id}"),
        ("POST", "/v1/staff/extractions/{extraction_id}/fields/{field}/decisions"),
        ("POST", "/v1/staff/extractions"),
        ("GET", "/v1/staff/metrics"),
    }
)
WIDGET_INVENTORY: Final = (
    PROBES | HEADER_ROUTES | WIDGET_SESSION_ROUTES | {("GET", "/widget/{business_id}")} | ASSETS
)
STAFF_INVENTORY: Final = (
    PROBES | STAFF_SESSION_ROUTES | {("GET", "/staff/"), ("GET", "/staff/{page}")} | ASSETS
)
ACTION: Final = "0f0e0d0c-0b0a-4908-8706-050403020100"
WIDGET_ORIGIN: Final = "https://widget.vectapilot.example"
STAFF_ORIGIN: Final = "https://staff.vectapilot.example"


def inventory(app: FastAPI) -> set[Key]:
    return {key for route in served_routes(app) for key in keys(route)}


@pytest.fixture(scope="module")
def surfaces() -> dict[str | None, FastAPI]:
    return {
        surface: create_app(make_settings(surface=surface)) for surface in ("widget", "staff", None)
    }


# ── The inventory per surface (W2) ───────────────────────────────────────────────────────────


def test_each_surface_mounts_exactly_its_routes_and_both_is_their_union(
    surfaces: dict[str | None, FastAPI],
) -> None:
    assert inventory(surfaces["widget"]) == WIDGET_INVENTORY
    assert inventory(surfaces["staff"]) == STAFF_INVENTORY
    assert inventory(surfaces[None]) == WIDGET_INVENTORY | STAFF_INVENTORY
    # The page and asset routes are the inventory test's own five, split between the surfaces.
    assert (WIDGET_INVENTORY | STAFF_INVENTORY) & PAGE_ROUTES == PAGE_ROUTES


@pytest.mark.parametrize(("surface", "mounted"), [("widget", True), ("staff", False), (None, True)])
def test_only_the_widget_surface_mounts_w2s_message_and_confirm_routes(
    surfaces: dict[str | None, FastAPI], surface: str | None, mounted: bool
) -> None:
    found = inventory(surfaces[surface])

    assert (found >= W2_WIDGET_ROUTES) is mounted
    assert bool(found & W2_WIDGET_ROUTES) is mounted  # all of them, or none


def test_the_staff_surface_mounts_no_agent_and_no_widget_route(
    surfaces: dict[str | None, FastAPI],
) -> None:
    paths = {path for _, path in inventory(surfaces["staff"])}

    assert not {path for path in paths if path.startswith(("/v1/agent", "/v1/widget/", "/widget/"))}
    assert not {key for key in HEADER_ROUTES if key[1] in paths}  # no header route at all
    assert ("POST", "/v1/staff/login") in inventory(surfaces["staff"])  # the positive control


def test_the_widget_surface_mounts_no_staff_route(surfaces: dict[str | None, FastAPI]) -> None:
    paths = {path for _, path in inventory(surfaces["widget"])}

    assert not {path for path in paths if path.startswith(("/v1/staff", "/staff"))}
    assert ("POST", "/v1/widget/messages") in inventory(surfaces["widget"])


def test_none_mounts_the_routers_in_the_order_m8_and_m9_included_them() -> None:
    both = list(surface_routers(None))
    widget = list(surface_routers("widget"))
    staff = list(surface_routers("staff"))

    assert both[0] is widget[0] is staff[0]  # the probes first
    assert both[-1] is widget[-1] is staff[-1]  # the assets last
    assert [r for r in both if r in widget] == widget and [r for r in both if r in staff] == staff
    assert len(both) == len(set(map(id, widget)) | set(map(id, staff)))


# ── The other surface's routes are a 404 ─────────────────────────────────────────────────────

WIDGET_SIDE: Final = [
    ("POST", "/v1/widget/messages"),
    ("POST", f"/v1/widget/actions/{ACTION}/confirm"),
    ("POST", "/v1/widget/sessions"),
    ("GET", "/v1/widget/paws-and-co/config"),
    ("POST", "/v1/agent"),
    ("POST", f"/v1/agent/actions/{ACTION}/confirm"),
    ("POST", "/v1/answer"),
    ("GET", "/widget/paws-and-co"),
]
STAFF_SIDE: Final = [
    ("POST", "/v1/staff/login"),
    ("GET", "/v1/staff/me"),
    ("GET", "/v1/staff/handoffs"),
    ("GET", "/staff/"),
    ("GET", "/staff/login"),
]


@pytest.fixture
def clients(surfaces: dict[str | None, FastAPI]) -> Iterator[dict[str | None, TestClient]]:
    opened: dict[str | None, TestClient] = {}
    for surface, app in surfaces.items():
        opened[surface] = TestClient(app, base_url="https://testserver").__enter__()
        app.state.database = ScriptedDatabase()  # any statement fails; none may run
    try:
        yield opened
    finally:
        for client in opened.values():
            client.__exit__(None, None, None)


@pytest.mark.parametrize(("method", "path"), WIDGET_SIDE, ids=" ".join)
def test_a_widget_route_or_page_is_a_404_on_the_staff_surface(
    clients: dict[str | None, TestClient], method: str, path: str
) -> None:
    response = clients["staff"].request(
        method, path, headers={**SAME_ORIGIN, "authorization": "Bearer x", "X-Business-Id": "a-b"}
    )

    assert (response.status_code, response.json()) == (404, {"detail": "Not Found"})
    assert clients["staff"].app.state.database.opened == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(("method", "path"), STAFF_SIDE, ids=" ".join)
def test_a_staff_route_or_page_is_a_404_on_the_widget_surface(
    clients: dict[str | None, TestClient], method: str, path: str
) -> None:
    response = clients["widget"].request(method, path, headers=SAME_ORIGIN)

    assert (response.status_code, response.json()) == (404, {"detail": "Not Found"})
    assert clients["widget"].app.state.database.opened == []  # type: ignore[attr-defined]


def test_the_probes_answer_on_every_surface(clients: dict[str | None, TestClient]) -> None:
    for client in clients.values():
        assert client.get("/healthz").status_code == 200


# ── The header seam stays refused on a deployed widget app (leo m4) ──────────────────────────


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_on_a_deployed_widget_app_the_agent_confirm_route_is_mounted_and_refused(
    environment: str,
) -> None:
    assert environment not in HEADER_ENVIRONMENTS
    app = create_deployed_app(deployed_settings(environment, surface="widget"))
    with TestClient(app, base_url="https://testserver") as client:
        app.state.database = ScriptedDatabase()
        response = client.post(
            f"/v1/agent/actions/{ACTION}/confirm",
            json={"customer_ref": "cust-001", "confirm_token": "x" * 43},
            headers={"X-Business-Id": "paws-and-co"},
        )

    assert (response.status_code, response.json()) == (400, {"detail": REFUSED_ENVIRONMENT})
    assert app.state.database.opened == []


# ── Unset: both surfaces, local, test and ci only ────────────────────────────────────────────

SURFACE_REFUSAL: Final = (
    "surface (VECTAPILOT_SURFACE) must be 'widget' or 'staff' outside local, test and ci (D7 (a)):"
    " each surface is its own app on its own origin"
)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_a_deployed_app_without_a_surface_does_not_start(environment: str) -> None:
    with pytest.raises(ValidationError) as refused:
        create_deployed_app(deployed_settings(environment, surface=None))

    errors = refused.value.errors(include_input=False)
    assert [(error["loc"], error["msg"]) for error in errors] == [(("surface",), SURFACE_REFUSAL)]


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("surface", ["widget", "staff"])
def test_a_deployed_app_with_a_surface_starts(environment: str, surface: str) -> None:
    app = create_deployed_app(deployed_settings(environment, surface=surface))

    assert inventory(app) == (WIDGET_INVENTORY if surface == "widget" else STAFF_INVENTORY)


@pytest.mark.parametrize("environment", ["local", "test", "ci"])
def test_without_customers_unset_mounts_both_surfaces(environment: str) -> None:
    app = create_app(make_settings(environment=environment, surface=None))

    assert inventory(app) == WIDGET_INVENTORY | STAFF_INVENTORY


def test_settings_accept_only_the_two_surfaces() -> None:
    with pytest.raises(ValidationError) as refused:
        make_settings(surface="admin")

    assert refused.value.errors(include_input=False)[0]["loc"] == ("surface",)


# ── Each surface's origin, cookie and connect-src ────────────────────────────────────────────


def page_app(tmp_path: Path, surface: str, origin: str) -> FastAPI:
    return create_app(
        widget_settings(surface=surface, public_origin=origin, ui_dir=write_ui(tmp_path / "ui"))
    )


def test_the_widget_page_connects_only_to_the_widget_apps_own_origin(tmp_path: Path) -> None:
    with TestClient(page_app(tmp_path, "widget", WIDGET_ORIGIN)) as client:
        page = client.get("/widget/paws-and-co")
        staff = client.get("/staff/")

    assert page.status_code == 200
    assert f"connect-src {WIDGET_ORIGIN}/v1/widget/;" in page.headers["content-security-policy"]
    assert staff.status_code == 404


def test_the_dashboard_connects_only_to_self_on_the_staff_app(tmp_path: Path) -> None:
    with TestClient(page_app(tmp_path, "staff", STAFF_ORIGIN)) as client:
        page = client.get("/staff/")
        widget = client.get("/widget/paws-and-co")
        icon = client.get("/icon.svg")  # the build's assets are on both surfaces

    assert page.status_code == 200
    policy = page.headers["content-security-policy"]
    assert "connect-src 'self';" in policy and "frame-ancestors 'none'" in policy
    assert widget.status_code == 404 and icon.status_code == 200


def test_only_the_staff_surface_sets_the_host_staff_cookie_and_widget_sets_none() -> None:
    staff_settings = widget_settings(
        surface="staff", public_origin="https://api.vectapilot.example"
    )
    with serve(staff_settings) as served:
        link = served.script([used_link()], [inserted(NEW_SESSION_ID)])
        login = served.client.post("/v1/staff/login", json={"token": LINK}, headers=SAME_ORIGIN)
    with serve(widget_settings(surface="widget")) as served:
        served.script([inserted(NEW_SESSION_ID)])
        session = served.client.post(
            "/v1/widget/sessions",
            json={"business_id": "paws-and-co", "ui_language": "en"},
            headers=SAME_ORIGIN,
        )

    assert link.opened == ["paws-and-co"]
    assert login.status_code == 204
    [cookie] = login.headers.get_list("set-cookie")
    assert cookie.startswith("__Host-vp_staff=") and "domain" not in cookie.lower()
    assert session.status_code == 201 and "set-cookie" not in session.headers
