"""H1 — cost per conversation (`[HAND-WRITE]`, D16 (a): shesha writes `conversation_costs`, time-box
2 h; guide `docs/learning/m9-conversation-costs.md`).

A conversation is one widget session (D5 (a)). The types below are team code, built and tested in
PR 4 (tests/opsreport/test_conversation_types.py); the last function is shesha's. While it is a
stub, the report prints "cost per conversation: pending H1" and every other section as usual
(`report.build_report`), and its contract tests (tests/opsreport/test_conversation_costs.py) are
strict xfails.

What M1's H1 (`cost_usd`) taught for one call, this does for a conversation: why `Decimal`, what a
lower bound and an upper bound are, and why a missing row is not $0.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal
from uuid import UUID

from vectapilot_api.opsreport.rows import EmbeddingCallRow, LlmCallRow

RequestKind = Literal["turn", "confirm"]


@dataclass(frozen=True, slots=True)
class SessionRequest:
    """One request a session made in the window: a widget turn or a widget confirm request.

    Built by the team from the stored traces (`report.session_requests`). `trace_id` joins the cost
    rows; `handoff_reason` is the turn's hand-off reason (None for anything but a hand-off);
    `trace_complete` is False when the trace lost spans or records before it was stored."""

    session_id: UUID
    trace_id: str
    kind: RequestKind
    handoff_reason: str | None
    trace_complete: bool

    def __post_init__(self) -> None:
        if self.kind == "confirm" and self.handoff_reason is not None:
            raise ValueError("a confirm request has no hand-off reason")


@dataclass(frozen=True, slots=True)
class ConversationCost:
    """One session's cost (H1's result). Checks itself when built: an impossible value raises
    `ValueError` the moment it is made (the M6 pattern), naming the rule, never a value."""

    session_id: UUID
    turns: int
    """The session's widget turns in the window."""
    confirms: int
    """Its widget confirm requests: counted, at $0 of model money (leo 8)."""
    llm_usd: Decimal
    """The `Decimal` sum of its `llm_calls.cost_usd`."""
    embedding_usd: Decimal
    """The `Decimal` sum of its `embedding_calls.cost_usd`."""
    cost_rows: int
    """Its cost rows, LLM and embedding: the n of "k of n cost-incomplete"."""
    cost_incomplete: int
    """Its rows with `cost_complete` False: the k."""
    incomplete_traces: int
    """Its requests whose trace lost spans or records: a lost record may have been a cost row."""
    cache_hits: int
    """Its LLM rows that were response-cache hits ($0, counted)."""
    refusals: int
    """Its turns the budget refused (hand-off reason `budget`: no model call, $0, counted)."""
    maybe_billed_rows: int
    """Its embedding rows that may have been billed more than they report
    (`EmbeddingCallRow.maybe_billed`): on the upper-bound line, never in the total."""
    upper_bound_usd: Decimal
    """`embedding_usd(billable_attempts x token_estimate, usd_per_million_tokens)` summed over
    those rows that have a price."""
    unpriced_rows: int
    """Those rows with no stored price: no bound can be given for them."""

    @property
    def total_usd(self) -> Decimal:
        """LLM plus embedding: §6's "< $0.02" counts embeddings (question 3)."""
        return self.llm_usd + self.embedding_usd

    @property
    def is_lower_bound(self) -> bool:
        """The total may be short: a cost-incomplete row, or a trace that lost records."""
        return self.cost_incomplete > 0 or self.incomplete_traces > 0

    def __post_init__(self) -> None:
        for name in ("llm_usd", "embedding_usd", "upper_bound_usd"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be a finite Decimal >= 0 (never a float)")
        counts = (
            "turns",
            "confirms",
            "cost_rows",
            "cost_incomplete",
            "incomplete_traces",
            "cache_hits",
            "refusals",
            "maybe_billed_rows",
            "unpriced_rows",
        )
        for name in counts:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be an int >= 0")
        if self.turns + self.confirms < 1:
            raise ValueError("a conversation has at least one request")
        if self.refusals > self.turns:
            raise ValueError("refusals are turns: at most turns")
        if self.incomplete_traces > self.turns + self.confirms:
            raise ValueError("incomplete_traces are requests: at most turns + confirms")
        for name in ("cost_incomplete", "cache_hits", "maybe_billed_rows"):
            if getattr(self, name) > self.cost_rows:
                raise ValueError(f"{name} counts rows: at most cost_rows")
        if self.unpriced_rows > self.maybe_billed_rows:
            raise ValueError("unpriced_rows are maybe-billed rows: at most maybe_billed_rows")
        if self.maybe_billed_rows == self.unpriced_rows and self.upper_bound_usd != 0:
            raise ValueError("an upper bound needs at least one priced maybe-billed row")


def conversation_costs(
    requests: Sequence[SessionRequest],
    llm_calls: Sequence[LlmCallRow],
    embedding_calls: Sequence[EmbeddingCallRow],
) -> tuple[ConversationCost, ...]:
    """One `ConversationCost` per session in `requests`. Pure: no I/O, no logging, no clock.

    The contract (`docs/plans/m9-pr-checks.md`, "H1"; O10; guide §2):
    1. **One result per session**, for every session that has a request, in ascending
       `session_id` order (`UUID` ordering). A session with requests but no cost rows still gets
       one (its cost is $0, and whether that $0 is the whole truth is rule 6's question).
    2. **A cost row belongs to the session whose request has its `trace_id`.** A row whose
       `trace_id` is None or names no request belongs to no session and is skipped here (the
       report's KB line and its by-operation table count it).
    3. **Money is `Decimal`, summed exactly.** `llm_usd` sums the session's LLM rows' `cost_usd`,
       `embedding_usd` its embedding rows' `cost_usd`; never a float, never rounded.
    4. **k of n.** `cost_rows` counts the session's LLM and embedding rows; `cost_incomplete` those
       with `cost_complete` False; `cache_hits` its LLM rows with `cache_hit` True.
    5. **The upper-bound line, beside the total, never inside it** (O10 as amended by PR 2's
       review, noah F1). An embedding row with `maybe_billed` True (retried, or no response after
       an attempt that may have been billed: the property reads the stored columns) counts in
       `maybe_billed_rows`. If it has a `usd_per_million_tokens`, its bound
       `embedding_usd(row.billable_attempts * row.token_estimate, row.usd_per_million_tokens)`
       (`evalrun.budget.embedding_usd`, the formula M2 and M3 use) is added to `upper_bound_usd`;
       without a price it counts in `unpriced_rows`. A row that is not maybe billed adds nothing
       here, whether or not it reported tokens. Its stored `cost_usd` is summed as rule 3 says,
       like any row.
    6. **A missing row is not $0.** `incomplete_traces` counts the session's requests whose
       `trace_complete` is False (`is_lower_bound` then holds).
    7. **$0 requests are counted, not dropped.** `turns` and `confirms` count the session's
       requests by kind; `refusals` counts its turns with `handoff_reason == "budget"`.
    8. **Errors.** Two requests with the same `trace_id`: `ValueError` (one trace is one request),
       raised before anything is computed. The message names the rule, never an id or amount.
    """
    # TODO(H1, shesha): implement the contract above. Its tests are
    # tests/opsreport/test_conversation_costs.py, behind one switch (its `pytestmark`): when every
    # case shows XPASS(strict), delete it.
    raise NotImplementedError("H1: conversation_costs is shesha's (m9-conversation-costs.md)")
