"""Which routes one API process mounts (M10 PR 9; ADR 0021 D7 (a), ADR 0019).

Under D7 (a) the widget and the staff dashboard are **two apps from one image**, each on its own
origin (two default hostnames under D1 (a); `ondigitalocean.app` is on the Public Suffix List, so
they are different sites). `Settings.surface` picks the routes:

- **`widget`**: the customer widget's session, message, hand-off, confirm and feedback routes
  (`/v1/widget/*`) and its page (`/widget/{business_id}`); also the seven `X-Business-Id` header
  routes (`/v1/answer`, `/v1/kb/*`, `/v1/agent`, its confirm route, `/v1/extractions`), the local,
  test and ci seam that `business.HEADER_ENVIRONMENTS` refuses on every other environment (400
  before any business work), so on a deployed widget app they are mounted and refused, as before.
- **`staff`**: the dashboard's routes (`/v1/staff/*`) and pages (`/staff/`, `/staff/{page}`). No
  `/v1/agent*` route and no `/v1/widget/*` route: nothing on the staff app can reach the confirm
  service or serialize a confirm token (ADR 0016 W2), whatever the dependency tree says.
- **Both** (`surface` unset): every router above, in one process on one origin: `make up`, the
  tests and CI (`config.BOTH_SURFACES_ENVIRONMENTS`, D12 (b)'s single origin kept as a local
  seam). A deployed `create_app` refuses it (`Settings.require_deployed_settings`).

Every surface mounts the probes (`/healthz`, `/readyz`) and the UI build's static assets. A route
of the other surface is simply not mounted: the router's own 404, before any dependency runs.

Only the routes differ: `create_app` builds the same services for every surface [proposal: the
lifespan is unchanged, so this PR leaves `main.py`'s wiring alone]; a service no mounted route
reads is never reached from a request.
"""

from collections.abc import Sequence
from typing import Final

from fastapi import APIRouter, FastAPI

from vectapilot_api.actions.router import router as actions_router
from vectapilot_api.agent.router import router as agent_router
from vectapilot_api.answer.router import router as answer_router
from vectapilot_api.config import Surface
from vectapilot_api.extraction.router import router as extraction_router
from vectapilot_api.health import router as health_router
from vectapilot_api.kb.router import router as kb_router
from vectapilot_api.retrieval.router import router as search_router
from vectapilot_api.staff.metrics import router as staff_metrics_router
from vectapilot_api.staff.queue import router as staff_queue_router
from vectapilot_api.staff.review import router as staff_review_router
from vectapilot_api.staff.router import router as staff_router
from vectapilot_api.ui.pages import asset_router
from vectapilot_api.ui.pages import staff_router as staff_pages_router
from vectapilot_api.ui.pages import widget_router as widget_pages_router
from vectapilot_api.widget.confirm import router as widget_confirm_router
from vectapilot_api.widget.feedback import router as widget_feedback_router
from vectapilot_api.widget.messages import router as widget_messages_router
from vectapilot_api.widget.router import router as widget_router

HEADER_ROUTERS: Final[tuple[APIRouter, ...]] = (
    kb_router,
    search_router,
    answer_router,
    actions_router,
    agent_router,
    extraction_router,
)
"""The seven `X-Business-Id` routes (local, test and ci only: `business.HEADER_ENVIRONMENTS`)."""
WIDGET_ROUTERS: Final[tuple[APIRouter, ...]] = (
    # M8 PR 1 (ADR 0019): the widget's session routes. Identity from the session only (S1),
    # `no-store` on every response (S9, `auth.http.SessionRoute`).
    widget_router,
    # M8 PR 2 (S6): messages and hand-offs, on the same guard and service objects as `/v1/agent`.
    widget_messages_router,
    # M8 PR 2b (S6): confirm, on the confirm route's own service and limits; feedback.
    widget_confirm_router,
    widget_feedback_router,
)
STAFF_ROUTERS: Final[tuple[APIRouter, ...]] = (
    staff_router,
    # M8 PR 3 (D7 (a)): the hand-off queue; no staff route reaches the confirm service (W2).
    staff_queue_router,
    # M8 PR 3b: extraction review and the admin upload (guarded only).
    staff_review_router,
    # M9 PR 6: the admin metrics, PR 4's reader without cost.
    staff_metrics_router,
)


def surface_routers(surface: Surface | None) -> Sequence[APIRouter]:
    """The routers `surface` mounts, in the order they are included (module docstring); None
    mounts both surfaces, in the order `create_app` included them before M10 PR 9."""
    widget = surface in (None, "widget")
    staff = surface in (None, "staff")
    routers: list[APIRouter] = [health_router]
    if widget:
        routers += [*HEADER_ROUTERS, *WIDGET_ROUTERS]
    if staff:
        routers += STAFF_ROUTERS
    # M8 PR 2b (D2 (a), S9, S13): the product pages from `ui_dir`, their headers on them only.
    if widget:
        routers.append(widget_pages_router)
    if staff:
        routers.append(staff_pages_router)
    routers.append(asset_router)
    return routers


def include_surface(app: FastAPI, surface: Surface | None) -> None:
    """Include `surface`'s routers in `app` (`create_app`)."""
    for router in surface_routers(surface):
        app.include_router(router)
