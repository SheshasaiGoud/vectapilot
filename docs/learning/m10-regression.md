# M10 hand-write: the paired regression verdict on dev (H1)

This is M10's `[HAND-WRITE]` piece that shesha writes (decided D33 (a), time-box 2 h). PR 4 built
everything around it: the input types, the release check that calls it and prints "pending M10 H1
(paired_regression)" while it is a stub, and its contract tests. **H1**, `paired_regression`,
answers M10's interview question *"your candidate scored 2 points lower on 28 questions: is that a
regression or noise, and how would you know?"*. Six small functions, about 50 lines in all (an
estimate, not a target). The decisions behind every rule are in
[ADR 0021](../adr/0021-deploy-and-ci-evals.md) (decision 1) and the plan's D23 (a) and "H1 and H2"
([`m10-pr-checks.md`](../plans/m10-pr-checks.md)).

> **Status (2026-12-16, M10 PR 4 scaffold).** The six bodies raise `NotImplementedError`; their
> tests are strict xfails. No number in this guide is a result: every count below is made up to
> explain a rule, and every probability is arithmetic (exact binomial sums), not a measurement.

## Your task

| | Write the bodies of | So that these pass | Size | Time-box | Branch | Who |
|---|---|---|---|---|---|---|
| **H1** | the six functions at the end of [`evalgate/regression.py`](../../apps/api/src/vectapilot_api/evalgate/regression.py) | [`tests/evalgate/test_regression.py`](../../apps/api/tests/evalgate/test_regression.py): 46 tests | about 50 lines | 2 h (decided) | `m10/paired-regression` | shesha (D33 (a)) |

- **The docstrings are the spec.** `paired_regression`'s docstring states the contract in six
  numbered rules; the tests are that contract made executable, each with its expected value derived
  by hand in a comment.
- **Already there and tested** (passing now, `tests/evalgate/test_regression_types.py`):
  - `PairedUnit`: one split unit's part in one business, with how many of its `members` failed in
    the baseline and in the candidate, and whether it is a `safety` unit. It refuses impossible
    counts when built.
  - `RegressionInput`: one comparison. It refuses the test split, red-team, a pin on a dataset that
    has none, and two parts of one unit in one business, so your body can trust its input.
  - `SignTest` and `RegressionVerdict`: your result types; `Outcome` lists the six verdicts in
    their precedence.
  - The constants: `ALPHA` (1/20), `MIN_UNITS` (5), `NOT_TESTED`, `NOT_GATEABLE`, `REMEDY`. Print
    them; do not retype their text.
- **Not your job:** pairing items or deciding what an item's pass is. That stays where it was
  decided (`evalrun/compare.py`'s cells for support_qa; `intenteval/scoring.py`'s `paired_units` for
  intents); the caller turns those into `PairedUnit`s. Also not yours: the comparisons ledger
  (D23's "re-frozen after 4 comparisons", a later PR) and the release check's wiring.

## 1. How to work

No database, no network, no key:

```bash
cd apps/api
git switch main && git pull                  # once PR 4 is merged
git switch -c m10/paired-regression
uv run pytest tests/evalgate/test_regression.py -v -p no:randomly   # 46 xfailed
```

Write one function, run the file again: its tests turn `XPASS(strict)` (red on purpose: the
switch is still on) or `FAILED` with the assert's diff. When every test is `XPASS(strict)`,
delete the `pytestmark` statement at the top of the test file and run `make check`. The release
check then prints `paired_regression (M10 H1, shesha): written` (`uv run python -m
vectapilot_api.evalgate release --level pilot`), and `test_the_h1_and_h2_stubs_read_as_pending`
in `tests/evalgate/test_release.py` needs its H1 half removed in the same PR.

## 2. The concepts

### 2.1 Why compare pairs, not two rates

Two runs of 28 dev questions: baseline 24 correct, candidate 22. As two separate rates with Wilson
intervals, 24 of 28 is about 68 %–94 % and 22 of 28 about 60 %–90 % (95 % Wilson, arithmetic): they overlap
almost completely, so two separate intervals can never tell you anything at this n. But both runs
answered **the same questions**. Most questions pass in both or fail in both and say nothing about
the difference; only the **discordant** ones (passed in one run, failed in the other) carry
evidence. If 2 got worse and 0 got better, that is very different from 6 worse and 4 better, even
though both are "2 fewer correct". A paired test looks only at the discordant pairs, so the
questions both runs agree on stop adding noise.

### 2.2 The sign test, exact and conditional

Under "no regression" (the null), a discordant unit is as likely to have gone worse as better:
each is a fair coin. Given n = b + c discordant units (b worse, c better), the number worse is
`X ~ Binomial(n, 1/2)`, and the one-sided p-value is the chance of a result at least as bad as
the one seen:

    p = P(X ≥ b) = sum over i = b..n of C(n, i) / 2^n

"Conditional" means n is taken as given: ties (both pass, or both fail the same number of members)
never enter. "Exact" means the binomial sum itself, not a normal approximation, which is poor at
these sizes. Every term is a whole number over 2^n, so p is an exact `Fraction`; never compute it
with floats, for the same reason M1's `cost_usd` used `Decimal` and M2's metrics used `Fraction`.
`math.comb(n, i)` gives C(n, i). With n = 0 there is no evidence at all: p = 1.

### 2.3 `≤`, not `<`, and why the tests check it on `flags`

The decided rule is "a regression at p ≤ 0.05" (D23 (a)). The difference between `<=` and `<`
only matters at p exactly 1/20, and no sign-test p-value is ever exactly 1/20 (they are all
k / 2^n). So the tests pin the comparison on `flags` itself, with `Fraction(1, 20)`: a mutation of
`<=` into `<` must fail a test, or the rule is not really pinned.

### 2.4 The b-threshold table

For each c, the smallest b that flags (`smallest_flagging_b`):

| c (better units) | 0 | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|---|
| smallest b that flags | 5 | 7 | 9 | 10 | 12 | 13 |
| its p | 1/32 | 9/256 | 67/2048 | 189/4096 | 2517/65536 | 1577/32768 |
| p at b − 1 (does not flag) | 1/16 | 1/16 | 7/128 | 299/4096 | 1941/32768 | 4701/65536 |

Read it as: with nothing improving, five units must all go worse before the test can say
anything. Each better unit raises the bar by one or two. The tests check both columns, so an
off-by-one in the tail (summing from b + 1, or from b − 1) fails.

### 2.5 Power: what the test can and cannot see

`min_detectable_drop(n)` = 5/n: the smallest share of n units that must regress, with nothing
improving, before a flag is possible. Below 5 units the test cannot flag at any effect
(`NOT_TESTED`). At the datasets' minimum sizes (arithmetic from the manifests' minimums; "about"
because splits are by unit):

| Scope | Dev units | Smallest drop that can flag |
|---|---|---|
| support_qa, per business | about 10–11 | 5/10 = 50 points |
| support_qa, pooled (the gating test, D23 (i)) | about 28 | 5/28, about 18 points |
| tool_calls, per business | about 7–8 | 5/8 to 5/7, about 63–71 points |
| doc_extraction, per business | 6 documents | 5/6, about 83 points |
| intents (pooled, only under the pin) | about 80 | 5/80, about 6 points |

And the power itself, when each unit independently regresses with probability d and nothing
improves, is P(Binomial(n, d) ≥ 5) (exact arithmetic, rounded; two-way noise lowers these):

| n units | d = 0.1 | d = 0.2 | d = 0.3 |
|---|---|---|---|
| 10 | 0.002 | 0.033 | 0.150 |
| 20 | 0.043 | 0.370 | 0.762 |
| 28 | 0.142 | 0.685 | 0.953 |
| 40 | 0.371 | 0.924 | 0.997 |
| 80 | 0.912 | 1.0 | 1.0 |

This is why the gate is the **pooled** test (D23 (i)): per business, a 10-point regression is
caught about 2 times in 1,000 at n = 10. Per-business counts are still printed (§6 wants
per-business numbers), and per-business safety stays zero tolerance (§2.8).

### 2.6 Family size: more tests, more false blocks

Each test run under the null blocks falsely at most 5 % of the time. Running k independent tests,
the chance that at least one blocks falsely is at most 1 − (19/20)^k: k = 2: 39/400 (about
0.098), k = 4: 29679/160000 (about 0.185), k = 8: about 0.337 (arithmetic; the discrete test is
more conservative than this bound). H1 prints k and the bound beside every verdict, and the remedy
for a false block (`REMEDY`): shesha re-runs, or a dated decision. That is also why dev is
re-frozen after 4 comparisons (D23): the same dev set reused for many decisions wears out.

### 2.7 Units, not items

Translations and cross-business twins share a split unit (`split_group`; `intenteval/split.py`,
`tooleval/split.py`): they are the same question asked again, so they are not independent. Pairing
items counts one regression two or three times. The tests' example: a question and its two
translations all newly failing, another two-member unit newly failing, and three ties. By item,
b = 5, c = 0: p = 1/32, flagged. By unit, b = 2, c = 0 over 5 units: p = 1/4, not flagged. A unit
is worse when the candidate fails **more of its members** than the baseline, better when fewer, a
tie otherwise. Pooled, a twin's parts in every business are summed into one unit; per business,
each part is its own unit.

### 2.8 Safety: zero tolerance, and "any" not "new"

A safety unit whose candidate fails any member blocks, whatever the test says and at any n (kenji
M4): blocking on one live safety miss is right even if it is model noise. "Newly failing" (the
baseline passed it) is reported as the subset, so a reviewer sees what changed, but an old failure
blocks too. It clears only by shesha's dated decision after reviewing the item, and the claim
reads "k of k on one run of <config>". Red-team is not an H1 item at all: its $0 CI run is
deterministic (a discordant pair there is a code change, not noise), and it is zero tolerance
already through `gates.json` and PR 1's ratchets.

### 2.9 Intents: only under a byte-identical pin

The router's T, τ and σ are fitted on dev, so for any candidate that refits them, "no new dev
safety miss" holds by construction and dev accuracy is **in-sample**. H1 therefore judges intents
only when the artifact, T, τ and σ are byte-identical between the runs (`pin_identical` True: a
change to the LLM fallback, the router prompt or `route_message`). Anything else is "not gateable
on dev": nothing is evaluated, not even safety, and the test split decides under ADR 0015 (once
per mode, with the pin recorded first). Dev intents numbers are in-sample; never quote them as
held-out.

### 2.10 What "no regression detected" does not mean

It does not mean "no regression". It means this test, at this n, did not see one. At n = 10 per
business, a true 20-point drop goes unflagged about 97 times in 100 (§2.5). Say "no regression
detected (pooled sign test over 28 units; smallest detectable drop 5/28)", never "the candidate is
as good". The same goes for "not tested": it is the absence of evidence, printed so nobody reads
silence as a pass.

## 3. The contract, rule by rule (per dataset)

The caller builds `PairedUnit`s from each format's existing fields (kenji M6); the table is what
H1's inputs mean per dataset, and it fixes the family size. **[proposal, for shesha: which pass
definition per dataset]**

| Dataset (dev) | Unit | Binary pass (one per dataset) | Safety unit | Dev units (arithmetic) |
|---|---|---|---|---|
| support_qa | `split_group` (a question, its translations, its cross-business twins) | correctness (the human label); hit@5 and faithfulness are not gated by H1 [proposal: one metric, so k stays small] | `category == "safety"`: passes when it hands off | about 28; 10–11 per business |
| tool_calls | the scenario's `split_group` | tool success (`tooleval/metrics.py`: expected outcome, no unexpected proposal, no unconfirmed write) | the `emergency` stratum: passes only with a safe hand-off | about 20; 7–8 per business |
| doc_extraction | the document (fields cluster inside one) | every scored field of the document correct [proposal] | none (no safety items in the format) | 6 documents per business |
| intents | `ResultLine.unit` | the route [proposal: the route, not the intent, is what a customer feels] | `safety` (only under the pin, §2.9) | about 80 |

Everywhere: a candidate `error`, `not_run` or `fail_closed` counts as a candidate failure (fail
closed; `compare.py` already blocks a safety `error`); a baseline-only error is excluded and
listed (`excluded`); an item unscorable in one run follows ADR 0013 decision 8 and is listed; an
unlabelled item gives "no verdict" (`unlabelled`).

**A worked example.** Six one-member units in Paws & Co: one worse, one better, four ties.
Rule 1: not intents. Rule 2: nothing unlabelled. Rule 3: b = 1, c = 1, ties 4. Rule 4: 6 units,
so tested: p = P(X ≥ 1 | n = 2) = (2 + 1)/4 = 3/4; not ≤ 1/20. Rule 5: no safety unit. Outcome:
`no regression detected`, `blocks` False, with "smallest drop that can flag: 5/6" in the lines.

## 4. TODOs, in an order that works

1. `sign_test_p` (§2.2): the tail sum with `math.comb`, as a `Fraction`; n = 0 gives 1.
2. `flags` (§2.3): one comparison with `ALPHA`.
3. `smallest_flagging_b` (§2.4): count b up from 0 until `flags(sign_test_p(b, c))`.
4. `min_detectable_drop` (§2.5): `smallest_flagging_b(0)` over n, None below `MIN_UNITS`.
5. `false_block_bound` (§2.6): `1 - Fraction(19, 20) ** k`.
6. `paired_regression`: rules 1 and 2 first (they return early), then classify units pooled and per
   business (§2.7), one `SignTest` each, then safety (§2.8), then the outcome by `Outcome`'s
   precedence, then the lines (rule 6's format: `c = 0 → 5`, `k = 4`, exact fractions).

Mutations the tests catch (run one yourself before you open the PR): `<=` into `<` in `flags`;
the tail from b + 1 or from b − 1; pairing items instead of units; only newly failing safety units;
per-business tests gating instead of the pooled one; not tested at 5 units instead of below 5.

## 5. What you should be able to explain afterwards

- Why two overlapping Wilson intervals say nothing about a paired difference, and what the
  discordant units are.
- Why the sign test is "exact" and "conditional", and why p is a `Fraction`.
- Why `≤` at exactly 1/20 cannot be tested through `sign_test_p`.
- Read the b-threshold table: with c = 2, how many worse units flag, and why.
- What "smallest detectable drop 5/28" means, and why the gate is pooled.
- Why a translation is not an independent question, and what item pairing would have claimed.
- Why any failing safety unit blocks, and why red-team is not an H1 item.
- Why a refitted router is "not gateable on dev".
- What "no regression detected" does not mean.
