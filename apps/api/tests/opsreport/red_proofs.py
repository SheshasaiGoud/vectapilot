"""The reader's red-proof cases, without a database (M9 PR 4; diego 4 of the merge-gate round).

`test_reader_db.py` (d) removes business clauses from `opsreport.reader`'s statements and runs them
on the owner's connection; the canary suite's reader proof removes all of them. The cases and the
text surgery live here, in a module without the integration mark, so `test_reader.py` pins them
against `reader.STATEMENTS` in every run, the database's or not.
"""

import re
from typing import Final

from vectapilot_api.opsreport import reader
from vectapilot_api.opsreport.reader import WINDOW_ROOTS

FIELDS: Final = {
    "SPANS": "spans",
    "LLM_CALLS": "llm_calls",
    "EMBEDDING_CALLS": "embedding_calls",
    "TURNS": "turns",
    "CONFIRM_AUDITS": "confirm_audits",
    "CONFIRMED_TRACES": "confirmed_traces",
    "DROPS": "drops",
}
"""Each statement's name in `reader`, and the `ReportRows` field it fills."""
TABLES: Final = {
    "spans": "trace_spans",
    "llm_calls": "llm_calls",
    "embedding_calls": "embedding_calls",
    "turns": "widget_turns",
    "confirm_audits": "tool_audit",
    "confirmed_traces": "pending_actions",
    "drops": "trace_drops",
}
"""Each `ReportRows` field → its table (the name `collect_traffic`'s refusal starts with)."""

CLAUSE: Final = re.compile(r"business_id = :business_id\s+AND\s+")
"""A statement's business clause, with the `AND` that follows it (every clause is first in its
WHERE: `test_reader.py` pins that)."""
ROOTS_MARK: Final = "<the window's roots>"
OUTER_CLAUSES: Final = {
    "SPANS": 1,
    "LLM_CALLS": 2,
    "EMBEDDING_CALLS": 2,
    "TURNS": 2,
    "CONFIRM_AUDITS": 1,
    "CONFIRMED_TRACES": 1,
    "DROPS": 1,
}
"""Business clauses outside `WINDOW_ROOTS`, per statement: one per arm. A change fails the pin."""
ROOTS_SUBQUERIES: Final = {name: 0 if name == "DROPS" else 1 for name in OUTER_CLAUSES}


def statement_text(name: str) -> str:
    statement = getattr(reader, name)
    assert isinstance(statement.text, str)
    return statement.text


def without_clause(sql: str, which: int | None) -> str:
    """`sql` without its `which`-th business clause outside `WINDOW_ROOTS`, or without every one,
    the subquery's included (`None`)."""
    if which is None:
        return CLAUSE.sub("", sql)
    masked = sql.replace(WINDOW_ROOTS, ROOTS_MARK)
    found = list(CLAUSE.finditer(masked))[which]
    return (masked[: found.start()] + masked[found.end() :]).replace(ROOTS_MARK, WINDOW_ROOTS)


RED_CASES: Final = [
    *((name, which) for name, count in OUTER_CLAUSES.items() for which in range(count)),
    *((name, None) for name in OUTER_CLAUSES if name != "DROPS"),  # DROPS has one clause only
]
"""16: each outer clause alone (10), and every clause of a statement at once (6)."""


def red_case_id(name: str, which: int | None) -> str:
    return f"{name}-{'every' if which is None else f'clause {which}'}"
