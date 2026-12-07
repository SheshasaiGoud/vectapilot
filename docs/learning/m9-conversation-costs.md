# M9 hand-write: cost per conversation (H1)

This is M9's `[HAND-WRITE]` piece that shesha writes (decided D16 (a), time-box 2 h). PR 4 built
everything around it: the rows the report reads, the turns it finds in the stored traces, the
summaries it prints from your results (mean, median, max, the share under §6's $0.02 with a Wilson
interval, the answered-session subset) and the business-level lines (cost by operation and alias,
the KB line, the router). **H1**, `conversation_costs`, is the one function that turns a window's
requests and cost rows into one `ConversationCost` per session. It answers M9's interview question
*"what does one conversation cost, and how sure are you of that number?"*. About 40 lines (an
estimate, not a target). The decisions behind every rule are in
[ADR 0020](../adr/0020-observability-and-cost.md) (decision 6) and the plan's D5, O10 and "H1"
([`m9-pr-checks.md`](../plans/m9-pr-checks.md)).

> **Status (2026-12-07, M9 PR 4 scaffold).** The body raises `NotImplementedError`; its tests are
> strict xfails. While it is a stub, the report prints "cost per conversation: pending H1" and
> every other section as usual. No number in this guide is a result: every amount below is made
> up to explain a rule.

## Your task

| | Write the body of | So that these pass | Size | Time-box | Branch | Who |
|---|---|---|---|---|---|---|
| **H1** | `conversation_costs` in [`opsreport/conversation.py`](../../apps/api/src/vectapilot_api/opsreport/conversation.py) (the last function) | [`tests/opsreport/test_conversation_costs.py`](../../apps/api/tests/opsreport/test_conversation_costs.py): 13 tests | about 40 lines | 2 h (decided) | `m9/conversation-costs` | shesha (D16) |

- **The docstring is the spec.** It states the contract in eight numbered rules; the tests are that
  contract made executable, with headings named after the rules. Each test writes its expected
  result by hand, in a comment, before calling your function.
- **Already there and tested** (passing now, in the same file, above your function):
  - `SessionRequest`: one request a session made: `session_id`, `trace_id`, `kind` (`turn` or
    `confirm`), `handoff_reason` (a hand-off turn's reason, else None) and `trace_complete`.
  - `ConversationCost`: your result. `total_usd` and `is_lower_bound` are properties, so you never
    compute them. It **checks itself when built**: a float amount, a negative count, more
    cost-incomplete rows than rows, an upper bound with no priced maybe-billed row all raise
    `ValueError` the moment you build one, which is a quick way to find a slip.
  - The cost rows: `LlmCallRow` and `EmbeddingCallRow` in
    [`opsreport/rows.py`](../../apps/api/src/vectapilot_api/opsreport/rows.py) (the columns of
    `llm_calls` and `embedding_calls` the report reads, as PR 2's migration 0012 names them). An
    embedding row also has two properties built for you from its stored columns: `maybe_billed`
    and `billable_attempts` (§2.4).
  - `evalrun.budget.embedding_usd(tokens, price_per_mtok)`: the one formula M2, M3 and M9 use to
    price embedding tokens. Import it; do not write the formula again (O10: "M9 and M2/M3 costs
    agree").
- **Not your job:** finding the turns (`opsreport/traffic.py`), building your input
  (`cost.session_requests`), the summaries over your results (`cost.py`), the business-level
  lines, and anything about latency (that is H2). Do not reuse `cost.py`'s private helpers
  (`_bound`, `_totals`): writing that logic once yourself, per session, is the exercise.
- **The rows come in no fixed order** (PR 4's review round, diego 7): the reader has no
  `ORDER BY`, and its two `UNION ALL` arms return the rows created in the window first. Your
  result must not depend on the order rows arrive in: exact `Decimal` sums make that true for
  money, and rule 1 already asks for results in session-id order, not arrival order.

## 1. How to work

No database, no network, no key:

```bash
cd apps/api
git switch main && git pull                  # once PR 4 is merged
git switch -c m9/conversation-costs
uv run pytest tests/opsreport/test_conversation_costs.py -v -p no:randomly   # 13 xfailed
```

**Reading the output (strict xfail, as in M1–M7).**

| Your code | pytest shows |
|---|---|
| still raises `NotImplementedError` | `xfailed`: expected, not a failure |
| runs, but gets a value wrong or raises something else | `FAILED`, with the assert diff |
| runs and the test passes | `XPASS(strict)`: reported as a failure **on purpose**; that is your signal |

**One switch.** The module has one `pytestmark`. When every case shows `XPASS(strict)`, delete
that statement and run the full check:

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q -p no:randomly
```

Nothing else changes when H1 lands: the report's own tests never call the real function (they use
a stand-in, `tests/opsreport/fixtures.pending_costs`, and canned results), so
`uv run pytest tests/opsreport -q` stays green. To see your function in the report, run the CLI on
a fixture-loaded local stack (PR 5's dry driver) once PR 2's tables exist.

**Rules.** Do not edit a test to make it pass; change the code. If you think a test is wrong, say
so in your PR. `mypy` (strict) and `ruff` apply as everywhere.

## 2. The concepts

### 2.1 Why `Decimal`, again

M1's H1 priced one call in `Decimal` because a float cannot hold most decimal fractions exactly:
`0.1 + 0.2` is `0.30000000000000004` as floats. A conversation sums many small amounts, and the
§6 target ($0.02) is compared against that sum, so the error would sit exactly where the decision
is made. Every amount you read is already a `Decimal` (the reader refuses a float). Keep it one:
start sums from `Decimal(0)`, never from `0.0`, and never call `float()` on money.

### 2.2 A lower bound: what you know is at least this much

A row with `cost_complete = False` holds the part of a call's cost the gateway could price (M1:
an unknown inference geo, a missing price). The true cost is that **or more**. Summed with complete
rows, it makes the session's total a **lower bound**: "at least $X". The report prints it as
"k of n cost-incomplete" next to the total and never counts such a session as "under $0.02"
(you cannot know it is under).

### 2.3 Why a missing row is not $0

A session's trace can lose spans or records before it is stored (`spans_dropped` and
`records_dropped` on its root, PR 1). A lost record might have been an `llm_call`. If you just sum
the rows you have, that session looks cheaper than it was, with no sign anything is missing. So
each request carries `trace_complete`, and you count the incomplete ones (`incomplete_traces`):
that alone makes `is_lower_bound` true. The same idea at the business level is what the trace
writer lost (`trace_drops`, PR 2): the report marks every total a lower bound when a stored drop
overlaps the window, beside your results (not your job).

### 2.4 An upper bound: beside the total, never inside it

*(Amended 2026-12-07 with PR 2's review, noah F1: the line is over "maybe billed" rows, not over
every row without reported tokens.)*

Some embedding calls may have cost more than their stored `cost_usd` says. Two cases, both decided
from closed columns of the row (`EmbeddingCallRow.maybe_billed`, the gateway's own rule):
- **Retried** (`retries > 0`): the provider reported tokens for the attempt that answered, and that
  is in `cost_usd`; the attempts before it may have been billed too.
- **No response after an attempt that may have been billed** (`reported_tokens` None and an outcome
  such as `deadline_exceeded`, `cancelled` or `transient_exhausted`): the stored cost is $0 while
  the real bill is unknown.

A call refused outright (`auth_failed`, `invalid_request`, one attempt) was not billed: it is not
maybe billed, it is complete at $0, and it adds nothing here.

For a maybe-billed row what we do know is the most it could have cost beyond `cost_usd`:
`token_estimate` is an upper bound on one attempt's tokens (UTF-8 bytes plus 8 per text, ananya
B4), and `billable_attempts` is how many attempts that applies to (every attempt when nothing was
reported, else the retried ones). So
`embedding_usd(row.billable_attempts * row.token_estimate, row.usd_per_million_tokens)` is its
bound. Adding that to the total would overstate it; leaving it out silently would hide it. So it
goes on its own line: "+ up to $X, k rows". A maybe-billed row with no stored price gets no bound at
all, and is counted as unpriced. Its stored `cost_usd` still goes into the total, like any row's.

### 2.5 $0 is still a request

A confirm request makes no model call; a turn the budget refused (`handoff_reason == "budget"`)
makes none either; a response-cache hit is an `llm_call` row at $0. Each is counted, never
dropped: a conversation of three refused turns costs $0, and the report must be able to say "3
refusals" next to that $0, or an over-refusing stack would look cheap (kenji 5).

## 3. The contract, rule by rule (a worked example)

Three sessions, five requests (the last test, `test_a_window_of_three_sessions`):

| Request | Session | Kind | Hand-off reason | Trace complete |
|---|---|---|---|---|
| t1 | S1 | turn | | yes |
| t2 | S1 | confirm | | yes |
| t3 | S2 | turn | budget | yes |
| t4 | S3 | turn | | **no** |
| t5 | S3 | turn | | yes |

Rows: LLM `t1 $0.012`, `t4 $0.004 (cost-incomplete)`, `t5 $0 (cache hit)`, `no trace $0.5`;
embedding `t1 $0.000002`, `t5 no response after 1 attempt that timed out (maybe billed, so
cost-incomplete), 2000 tokens estimated, $0.06 per million`, `no trace $0.003 (kb-reindex)`.

- **Rules 1 and 2:** three results, S1, S2, S3 in id order. The two rows without a trace belong to
  no session (the KB line and the by-operation table count them, not you).
- **Rule 3:** S1's total is `0.012 + 0.000002 = 0.012002`, exactly.
- **Rule 4:** S3 has 3 rows, 2 cost-incomplete (t4's LLM row and t5's maybe-billed embedding
  row), 1 cache hit.
- **Rule 5:** S3's maybe-billed row: `1 attempt x 2000 x 0.06 / 1,000,000 = 0.00012` on the
  upper-bound line, and its stored $0 in the total.
- **Rule 6:** t4 lost records: S3's `incomplete_traces` is 1.
- **Rule 7:** S1 has 1 turn and 1 confirm; S2 has 1 turn and 1 refusal at $0.
- **Rule 8:** if two requests shared a trace id, you would raise `ValueError` before anything else.

## 4. TODOs, in an order that works

1. Check rule 8 first (a set of trace ids), so nothing is computed from a bad input.
2. Map each trace id to its request (and so to its session).
3. Walk the LLM rows, then the embedding rows; skip a row whose trace is None or unknown; add each
   to its session's sums and counts.
4. Count each session's requests by kind, refusals and incomplete traces.
5. Build one `ConversationCost` per session, sorted by `session_id`, and return them as a tuple.

## 5. What you should be able to explain afterwards

- Why a session total over a cost-incomplete row is a lower bound, and why such a session never
  counts as "under $0.02".
- Why a trace that lost records makes the total a lower bound even when every row it has is
  complete.
- Why the maybe-billed embedding rows are an upper-bound line beside the total and not part of
  it, why a retried call that reported its tokens is still on that line, and why a refused call is
  not.
- Why the report also gives cost over sessions with an answered turn, and the hand-off share,
  beside cost per conversation (D5 add-on).

**Quiz** (answers in the M9 study PDF):
1. A session has two LLM rows, $0.010 complete and $0.004 cost-incomplete, and no other rows. What
   does the report print for it, and is it "under $0.02"?
2. Every turn of a window hands off before any model call. Cost per conversation is $0 for every
   session. What else in the report stops anyone from reading that as "cheap"?
3. Why does H1 import `evalrun.budget.embedding_usd` instead of writing
   `tokens * price / 1_000_000` itself?
