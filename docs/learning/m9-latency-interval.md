# M9 hand-write: the p95's interval, resampling sessions (H2)

This is M9's second `[HAND-WRITE]` piece. Under D16 (a) **Claude writes it at shesha's request**
(M4–M7's pattern): PR 4 built its scaffold (the type, the constants, the stub, its contract tests
and this guide), and the body was written on `m9/latency-interval` on 2026-12-08. shesha's part is
the review and the explain-back. It answers *"how sure are you of that p95?"*, for latency
measured per turn when turns come in conversations. The decisions are D7 and D8 and the plan's "H2"
([`m9-pr-checks.md`](../plans/m9-pr-checks.md)); the bootstrap itself is M2's
(`evalrun/intervals.py`, [`m2-metrics.md`](m2-metrics.md) §2.6) and the p95 is M1's H3
(`measure/latency.py`, [`m1-gateway.md`](m1-gateway.md) §6).

> **Status (2026-12-08): written by Claude at shesha's request (D16 (a)), on `m9/latency-interval`,
> for shesha's review and explain-back.** The strict-xfail switch is gone and the contract tests
> pass, with tests added for what the scaffold left open (§4). The CLI's report now shows each
> cell's interval beside its p95 ("low to high"), "degenerate (zero width)" for a zero-width one,
> and "none (n < 20)" below 20 turns, with "(at least: > 5 % timed out)" after it when the p95
> says so; its header says the interval is a nominal 95 % one that undercovers at small n, where
> n is the cell's **sessions**, not its turns. Reviewed by kenji-ml and noah-evals and
> mutation-checked (36 changes) the same day; the findings are applied or listed in §5. Every
> number in this guide and its tests is a synthetic test value, never a result.

## The task

| | Write the body of | So that these pass | Size | Branch | Who |
|---|---|---|---|---|---|
| **H2** | `session_latency_interval` in [`opsreport/interval.py`](../../apps/api/src/vectapilot_api/opsreport/interval.py) | [`tests/opsreport/test_session_interval.py`](../../apps/api/tests/opsreport/test_session_interval.py): the scaffold's 9 tests (15 cases) and 12 added with H2 (25 cases), 40 cases in all | about 35 lines | `m9/latency-interval` | Claude at shesha's request (D16 (a)), written 2026-12-08 |

- **Already there and tested:** `LatencyInterval` (checks itself when built; `degenerate` is a
  property), `P95_MIN_TURNS` (20), `BOOTSTRAP_RESAMPLES` (2000, as the eval harness) and
  `BOOTSTRAP_SEED` (fixed before any run, never a flag).
- **Where it is called:** `opsreport/latency.py` groups each cell's turns by session (sessions in
  id order) and calls it once per cell of at least 20 turns, **in the CLI only** (D8: the metrics
  page shows no interval, sofia 2). A `None` becomes "none (n < 20)", a zero-width result
  "degenerate (zero width)", a `NotImplementedError` "pending H2" for every cell (the stub's
  seam, now reached only by stand-ins in tests).
- **The switch** was the test module's one `pytestmark`, as for H1; it is removed.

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

**Here n is the number of sessions, not turns** (kenji-ml, 2026-12-08). The bootstrap draws
sessions, so a cell of 40 turns from 2 sessions has 2 independent units. With k sessions there are
at most C(2k − 1, k) distinct resample compositions: 3 at k = 2, 10 at k = 3, 35 at k = 4. So a
few-session interval is close to the range of the sessions' own p95s, not a confidence interval.
kenji's synthetic coverage simulation (his model, not a measurement: lognormal session and turn
effects, B = 400, 200 replications per row) found the nominal 95 % covered the true p95 in 74 of
200 cells of 2 × 10, 143 of 200 of 5 × 8 and 177 of 200 of 60 × 4: coverage grows with sessions
and stays below 95 % even at 60. The table's n column already shows "x turns, y sessions"; read
the second.

Two smaller points. **Every cell uses the same seed,** so cells with the same session count get
the same index sequence and their intervals are correlated (for example "all" and "channel: web"
when every session is web): each interval is valid on its own, but two cells agreeing is not
independent evidence. **A censored cell** (more than 5 % timed out) records each timed-out turn at
the bound, so every resampled p95 is a lower bound too; the report then says "at least" after the
interval as after the p95.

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
   below 2 or not an int, a bad seed, resample count or confidence), checked before resampling.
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

## 4. What was written (2026-12-08)

The body has no percentile and no resampling code of its own; it reuses M2's
`bootstrap_interval` and M1's H3 `latency_summary`, in this order:

1. **Checks first, whatever the turn count** (contract 6): `min_n` below 2 or not an int
   (noah-evals: `min_n="3"` used to raise a `TypeError` from the comparison, against "plain
   `ValueError`s"; a bool needs no own check, since `True` and `False` are ints below 2), a seed
   that is not an int (a bool is refused), the resample count and confidence (by calling
   `evalrun.intervals.percentile_ranks`, the very check `bootstrap_interval` runs), and a session
   with no turns. So a bad call raises even when the cell is below 20 turns, and never draws.
2. **Copies** each session into a tuple (contract 7): nothing the caller passed is sorted or
   replaced.
3. **None** for no sessions, then `latency_summary` over every turn with `min_n` (it also refuses a
   negative, NaN or infinite latency without naming it); its `p95_ms` of `None` means below
   `min_n` turns, so `None` (contract 2). Otherwise that p95 is the point value (contract 3).
4. **The statistic** pools one resample's sessions and returns
   `Fraction(latency_summary(pooled, min_n=2).p95_ms)`. A resample always holds at least 2 turns
   (one session of n >= 2 turns, or at least 2 sessions of at least 1), so its p95 is never `None`;
   the code still raises a plain `ValueError` there instead of asserting. That line cannot be
   reached, so no test can pin it (mutation M33, below; §5 Q6).
5. **`bootstrap_interval`** over the tuples (the items are sessions) with `seed`, `resamples`,
   `confidence` and `draw` passed through; the ends go back to floats with `float()`, exactly.

**Added tests** (marked "added with H2" in the test module): resampling sessions and resampling
turns give different intervals for the same data (two sessions of ten equal turns: sessions give
100 to 300 ms, turns a zero-width 300 to 300, synthetic values); the caller's session order
decides what an index names; `draw` is passed through and the seed is then only recorded; without
`draw` the seed decides; both ends are one resample's float to the last bit (0.6399999999999999,
not 0.64); a resample of fewer than `min_n` turns still has a p95; equal sessions are degenerate;
tuples and lists give the same result and neither is modified; bad input raises below `min_n`
turns too; a bad option never draws. After the review and mutation pass: `min_n=2` is allowed,
`min_n` of `"3"`, `2.5` or `True` is a plain `ValueError`, and an empty session or a NaN at 20 turns
or more never draws. The report and CLI tests now also run H2 itself (a computed cell, a
degenerate one-session cell, the bootstrap header and the "undercovers" label), and a censored
cell's interval says "at least" as its p95 does.

**Mutation check** (by hand, each change reverted): resampling turns, dropping `draw` or
`confidence`, `min_n < 1`, no seed check, no early rank check, no empty-session check, the point
with a fixed `min_n`, the statistic with `min_n` instead of 2, a statistic or an end rounded to
15 digits, sorting the input in place, a wrong turn count or a wrong recorded seed, no `None` for
no sessions: each makes at least one test fail. A second pass (noah-evals, 36 mutants: 33 on
the body, 3 on `latency.py`'s `_IntervalState`) killed 34. Of the two survivors, M02 (`min_n <= 2`
refused 2 itself) is now killed by `test_min_n_of_two_is_allowed`; M33 (the unreachable guard in
step 4 returning 0 instead of raising) cannot change behaviour. The pass also showed the
empty-session check was pinned only below 20 turns (M24), which a draw-counting test now covers.

## 5. Open questions (decided by shesha, 2026-12-09)

**Decided 2026-12-09, each as proposed:** 1 the seam stays until H1 lands, then both go in one
small PR; 2 bad input raises below 20 turns too; 3 no report text for now; 4 a note now, a cap
decided in M10 with real numbers (moved to M11 as a work cap, ADR 0021 D29); 5 no session floor yet, k decided after the first live run;
6 the guard stays; 7 `min_n` must be an int; 8 the header keeps "confidence 19/20"; 9 this note
only. The questions as asked:


1. **The "pending H2" seam.** `opsreport/latency.py` still turns a `NotImplementedError` into
   "pending H2" (and the CLI prints a line for it), now reached only by the stand-in in
   `tests/opsreport/fixtures.py`. Proposal: keep it until H1 lands, then remove both seams in one
   small PR (it changes the JSON's `status` values). Keep, or remove now?
2. **Errors below 20 turns.** The checks run before the "no p95" answer, so a cell of 3 turns with
   a negative latency raises instead of returning `None`. The contract allows both readings; this
   is the stricter one (a bad call never hides behind "not enough turns yet"). Agree?
3. **The p95 can in principle sit outside its interval** (a percentile bootstrap does not
   guarantee it contains the point value). No example was found: kenji-ml's probe of up to 300
   random synthetic cells and noah-evals' of 3,009 (B = 400) found none, and none could be built by
   hand. The report prints both without comment. Proposal: no text for now. Agree?
4. **Run time for large cells.** Timed with the uncommitted H2 body on 191908b, synthetic sessions
   of 5 turns each, B = 2000, one run each on a single machine that was also running another
   worktree's full test suite (not a benchmark): 500 turns 0.17 s, 5,000 turns 1.66 s, 20,000 turns
   6.77 s, roughly linear (noah-evals' own run, same config: 500 turns 0.21 s, 5,000 turns
   1.8 s). A turn sits in about seven cells, so a window near the reader's 50,000 row cap could
   spend minutes here; the read's time limits do not cover this step. Fine for the pilot's
   traffic; worth a cap or a note before M11?
5. **A session floor for the interval** (kenji-ml). Only turns gate it today (20, H3's rule for
   the p95), so a cell of 20 turns from 2 sessions prints an interval that is just the two
   sessions' own p95s. Option: a new status, for example `few_sessions`, printed as "none (< k
   sessions)". The header now says n means sessions; whether to add a floor, and its k, is yours.
6. **The unreachable guard** in the statistic (mutation M33). Keep it as a loud check in case the
   `min_n >= 2` floor ever changes (the proposal), or drop it and its comment?
7. **`min_n` must be an int** (noah-evals). The contract said only "below 2"; `min_n="3"` raised a
   `TypeError`, against its "plain `ValueError`s", so it now names "or not an int" (so `2.5` is
   refused too, as a float seed already was). Agree with that reading?
8. **The header's "confidence 19/20"** stays as is: it is the machine-readable input, beside the
   label that now says "nominal 95 %" (kenji-ml suggested printing "nominal 95 %" there instead).
9. **Censoring the cell does not show.** The "at least" marker follows the cell's p95 (more than
   5 % of its turns timed out). A resample can draw a session with timed-out turns several times,
   so its own share can pass 5 % while the cell's does not; the high end can then be a lower bound
   with no marker. Proposal: this note only (the report would need a count per resample to say
   it). Agree, or should the marker follow any timed-out turn in the cell?
