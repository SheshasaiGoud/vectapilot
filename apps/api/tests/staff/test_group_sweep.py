"""Ledger N5 (Q-N5-1 (a), I1): the queue's network key is never sent, logged, traced, exported,
counted or written to `owner_audit`. A sweep over the code and the API, without a database:

- **By name**: only the modules that derive, store, order or blank the key name it
  (`client_group`, `ClientGroup`, `CLIENT_GROUP_PATTERN`, `GROUP_DOMAIN`, `group_network`,
  `network_key`: the hasher's method has a name nothing else uses, so every call form counts,
  `get_client_hasher(request).network_key(` and `self._hasher.network_key(` too; zara S5); a new
  reader fails here until it is reviewed and listed.
- **By shape**: no response model in the OpenAPI document has the field, no record type a page,
  a mark or a stored hand-off is read into has it, no export statement selects it, and the queue's
  statements read it inside and select it out never (`tests/staff/test_handoffs.py`).
- **By value**: a row the database returned with a key (as `QUEUE` never does, red proof of the
  model's closed shape) still gives a page without it. A name sweep cannot see a key copied out
  under another name (`dataclasses.asdict(handoff)` into a log's `extra`, a span built from
  `handoff_params`), so the widget's successful red-flag request is also checked by value: its
  log records and spans hold neither the key nor the peer's address
  (`tests/widget/test_group_key.py`), and the log canary runs the widget routes once from an IP
  peer (`tests/guards/test_log_canary.py`).

The widget's side (a failure logged by class name only, the key in no record and no repr) is in
`tests/widget/test_group_key.py`.
"""

import dataclasses
import re
import typing
from pathlib import Path
from typing import Any, Final

from tests.auth.fakes import staff_row
from tests.conftest import make_settings
from tests.staff.rows import burst_row, mark_row, page_item_row, unscreened_row, urgent_row
from tests.staff.test_queue import COOKIE, QUEUE_PATH
from tests.widget.served import serve
from vectapilot_api.handoffs import store as handoff_store
from vectapilot_api.main import create_app
from vectapilot_api.staff import export, handoffs

SOURCE: Final = Path(handoffs.__file__).resolve().parents[1]
KEY: Final = "0123456789abcdef"
NAMES: Final = re.compile(
    r"client_group|ClientGroup|CLIENT_GROUP|GROUP_DOMAIN|group_network|network_key"
)
ALLOWED: Final = {
    "guards/clients.py": "derives it (`ClientHasher.network_key`)",
    "widget/messages.py": "computes it after the guarded response, NULL on any failure",
    "handoffs/store.py": "inserts it once (S17's raise never names it)",
    "staff/handoffs.py": "orders and counts by it inside SQL, selects it out never",
    "staff/purge.py": "blanks it with the text at expiry",
}
"""Every module that may name the key, and why. `retention/purge.py` and `rowcount/counts.py` use
`staff.purge`'s lists without naming it."""


def test_only_the_listed_modules_name_the_key() -> None:
    naming = {
        str(path.relative_to(SOURCE))
        for path in SOURCE.rglob("*.py")
        if NAMES.search(path.read_text(encoding="utf-8"))
    }
    assert naming == set(ALLOWED)


def test_no_response_model_has_the_key() -> None:
    document = create_app(make_settings()).openapi()
    schemas = document["components"]["schemas"]

    assert "/v1/staff/handoffs" in document["paths"]  # positive control: the staff queue is in
    assert "QueuePageItem" in schemas and "group_position" in schemas["QueuePageItem"]["properties"]
    assert "client_group" not in str(document)
    assert KEY not in str(document)


def test_no_record_a_page_or_mark_is_read_into_has_the_key() -> None:
    for record in (
        handoffs.QueueRow,
        handoffs.PageRow,
        handoffs.QueuePage,
        handoffs.AheadMark,
        handoffs.DetailRow,
        handoff_store.StoredHandoff,
        handoff_store.HandoffState,
    ):
        names = {field.name for field in dataclasses.fields(record)}
        hints = " ".join(str(hint) for hint in typing.get_type_hints(record).values())
        assert "client_group" not in names and "ClientGroup" not in hints, record
    # Positive control: the one record that carries it is the one the store writes from.
    assert "ClientGroup" in str(typing.get_type_hints(handoff_store.NewHandoff)["client_group"])


def outer_selects(statement: str) -> list[str]:
    """The select lists a statement returns rows from: its last top-level SELECT's (and, for
    `QUEUE`, both branches of its final UNION ALL), each up to its FROM."""
    branches = statement.rsplit(" sizes AS MATERIALIZED (", 1)[-1].split(" UNION ALL ")
    return [(" " + branch).rsplit(" SELECT ", 1)[-1].split(" FROM ", 1)[0] for branch in branches]


def test_no_export_statement_selects_the_key() -> None:
    for statement in export.STATEMENTS:
        assert "client_group" not in statement.text
    # N5's cost redesign: the queue's statements read the key inside and never select it out.
    selected = {
        name: outer_selects(getattr(handoffs, name).text)
        for name in ("QUEUE", "ARRIVAL_QUEUE", "ARRIVAL_MARKS")
    }
    assert len(selected["QUEUE"]) == 2  # positive control: the page's rows and the marks'
    assert [select[:11] for select in selected["QUEUE"]] == ["0 AS part, ", "1, m.queue_"]
    assert selected["ARRIVAL_QUEUE"] == [handoffs.ITEM_NAMES]
    assert selected["ARRIVAL_MARKS"] == ["id, count AS handoff_count, priority, reason"]
    for name, selects in selected.items():
        for select in selects:
            assert "client_group" not in select and "*" not in select, name


def test_a_row_holding_a_key_still_gives_a_page_without_it() -> None:
    with serve() as served:
        served.script(
            [staff_row()],
            [page_item_row(client_group=KEY), mark_row(client_group=KEY)],
            [urgent_row()],
            [unscreened_row()],
            [burst_row(1, 1)],
        )
        response = served.client.get(QUEUE_PATH, headers=COOKIE)

    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert len(body["items"]) == 1 and len(body["ahead_marks"]) == 1  # positive control
    assert KEY not in response.text and "client_group" not in response.text
