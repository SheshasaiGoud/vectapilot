# M9 hand-write: the p95's interval, resampling sessions (H2)

This is M9's second `[HAND-WRITE]` piece. Under D16 (a) **Claude writes it at shesha's request**
(M4–M7's pattern), in a later round; this PR 4 round builds its scaffold only: the type, the
constants, the stub, its contract tests and this guide. shesha's part is the review and the
explain-back. It answers *"how sure are you of that p95?"*, for latency measured per turn when
turns come in conversations. The decisions are D7 and D8 and the plan's "H2"
([`m9-pr-checks.md`](../plans/m9-pr-checks.md)); the bootstrap itself is M2's
(`evalrun/intervals.py`, [`m2-metrics.md`](m2-metrics.md) §2.6) and the p95 is M1's H3
(`measure/latency.py`, [`m1-gateway.md`](m1-gateway.md) §6).

> **Status (2026-12-07, M9 PR 4 scaffold).** The body raises `NotImplementedError`; its tests are
> strict xfails. While it is a stub, each latency cell of at least 20 turns says "interval: pending
> H2"; cells below 20 turns have no p95 and so no interval either way. No number here is a result.

## The task

| | Write the body of | So that these pass | Size | Branch | Who |
|---|---|---|---|---|---|
| **H2** | `session_latency_interval` in [`opsreport/interval.py`](../../apps/api/src/vectapilot_api/opsreport/interval.py) | [`tests/opsreport/test_session_interval.py`](../../apps/api/tests/opsreport/test_session_interval.py): 9 tests, 15 cases | about 25 lines | `m9/latency-interval` | Claude at shesha's request (D16 (a)) |

- **Already there and tested:** `LatencyInterval` (checks itself when built; `degenerate` is a
  property), `P95_MIN_TURNS` (20), `BOOTSTRAP_RESAMPLES` (2000, as the eval harness) and
  `BOOTSTRAP_SEED` (fixed before any run, never a flag).
- **Where it is called:** `opsreport/latency.py` groups each cell's turns by session (sessions in
  id order) and calls it once per cell of at least 20 turns, **in the CLI only** (D8: the metrics
  page shows no interval, sofia 2). A `None` becomes "below n = 20", a zero-width result
  "degenerate", a `NotImplementedError` "pending H2" for every cell.
- **The switch** is the test module's one `pytestmark`, as for H1.

## 1. The concepts

### 1.1 Why resample sessions, not turns

A percentile bootstrap pretends the sample is the population: it draws new samples of the same
size **with replacement** from the units observed, computes the statistic on each, and reads the
spread of those values. It is only honest when the units it draws are independent. Turns are not:
the turns of one conversation share a session, a router state, a cache and a network path, so one
slow session gives several slow turns. Resampling turns would treat those as independent evidence
and give an interval that is **too narrow**. Resampling whole sessions keeps each conversation's
turns together, so the interval sees as many independent units as there really are (D8 (a)).

### 1.2 Why the statistic is a `Fraction`

`bootstrap_interval` (M2) is generic: the statistic must return a `Fraction`, so the ends are exact
values and two runs agree to the last digit. A p95 in milliseconds is a float; `Fraction(x)` of a
float is exact (every float is a binary fraction), so converting loses nothing, and converting an
end back with `float()` returns the very float it came from.

### 1.3 Why it undercovers, and what "degenerate" means

At small n a percentile bootstrap covers less than its nominal 95 %, and it can never reach past
the values it observed. With one session, every resample is that session again, so every resampled
p95 is the same value: a zero-width "interval" that says nothing about uncertainty. The report
calls it degenerate instead of printing it as a 95 % interval (M2's rule), and its header says the
interval undercovers at small n.

### 1.4 Why p95 only at 20 turns

H3's rule (ADR 0007): below 20 samples the inclusive p95 is mostly the maximum, so it is not
reported; neither is its interval. Inside a resample the rule does not apply (each resample's p95
is a bootstrap replicate, never reported on its own), so the statistic uses `min_n=2`.

## 2. The contract (from the docstring)

1. Input: one cell's turns grouped by session, in the caller's order.
2. Fewer than `min_n` turns (or none): `None`, before any resampling.
3. The point value: `latency_summary` over all turns with `min_n`.
4. The interval: `bootstrap_interval` over the **sessions**, statistic = the pooled resample's
   inclusive p95 (`min_n=2`) as an exact `Fraction`; `seed`, `resamples`, `confidence` and `draw`
   passed through; ends returned as floats.
5. The result names sessions, turns, resamples, seed and confidence.
6. Errors: plain `ValueError`, no value in the message (an empty session, a bad latency, `min_n`
   below 2, a bad seed, resample count or confidence), checked before resampling.
7. Deterministic; the input is never modified.

**Reading the tests.** Most tests script `draw`: each resample takes **one draw per session**, as
index `int(draw * sessions)`. So `test_it_resamples_sessions_not_turns` gives two sessions of ten
turns and six draws for three resamples: a function that resampled turns would ask for sixty.

## 3. What shesha should be able to explain afterwards

- Why resampling turns instead of sessions would make the interval too narrow.
- Why a one-session cell gives a degenerate interval, and why the report does not print it as one.
- Why the seed is fixed before any run and is not a command-line flag.

**Quiz** (answers in the M9 study PDF):
1. A cell has 40 turns from 2 sessions. How many independent units does the bootstrap see, and what
   does that say about the interval's width?
2. Why can the bootstrap's upper end never exceed the slowest turn observed?
3. Why does the metrics page (PR 6) show no interval at all?
