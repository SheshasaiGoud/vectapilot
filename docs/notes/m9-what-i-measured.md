# M9 — what I measured (observability and cost)

> **Skeleton — shesha fills it in; delete this box when done.**
> Sources: the close-out runbook (`docs/plans/m9-close-out.md`), the CI run of the close-out PR
> and of `main` after it, the live run folders under `evals/reports/conversations/v0.1/` with
> their `tag-latency.md`, and the ops report's `summary.md` per live window. Every number names
> its commit, its command, the dataset version and freeze sha256, and the configuration.
> **The $0 dry run's numbers are not in this note** (plan, open question 6: "in the PR only,
> never in the note"): this note says only that it ran and links the PR. Copy gate lines as
> printed (`k of K`, ids, reasons); never paste a message, a reply, guidance text, a token, a
> session, trace or span id, or a key. Every `—` marked *not measured yet* is a slot still to
> fill or to keep as "not measured" with its reason; sections without one are facts from the
> plan (`docs/plans/m9-pr-checks.md`) or checks already made (each says by whom and when).

**Label:** M9 is built and tested at $0 on synthetic data only: two fictional health businesses
(`sunrise-clinic`, human healthcare; `paws-and-co`, veterinary), an agent-drafted scenario set
(reviewed by shesha — *to confirm after runbook step 5*), the fake provider and embedder for every $0 step. **Server-side latency
only** (D6 (a)); the client side waits for M11. Until M7 H1, M5 H1, M4 H1 and `agent_router =
on` exist, every message hands off before any model call, so any run before then measures
hand-off turns only and is never compared with §6.

## Run identity
- Close-out commit — *not measured yet* · `main` merge commit — *not measured yet* · dates — *not
  measured yet*
- Local versions: macOS —, Docker Desktop —, Python (uv) —, machine (chip, memory) — *not
  measured yet*
- CI runs used: close-out PR — · `main` — *not measured yet*

## What was built
Merged on `main`:
- PR 0 plan and ADR 0020 (#96); PR 7a compose log rotation (#97); PR 1 trace core and root
  middleware (#98); PR 6b the staff queue's unscreened marker (#99); PR 7 the response-cache
  store and `redis-cache` under a compose profile, built and off (#100); PR 2 the trace store:
  migration 0012, the sink, the writer on its own engine, the owner purge (#101); a canary probe
  fix (#102); PR 4 the owner ops report CLI with the H1/H2 scaffolds (#103); PR 3 edge spans by
  wrapping (#104); PR 5 the conversation scenarios v0.1 (draft) and the dry driver (#105); PR 6
  the `admin` staff metrics route and page (#106); H2 `session_latency_interval`, written by
  Claude at shesha's request (D16 (a)) (#107, d5687cb, 2026-12-09).

**Status of the rest** (on 2026-12-09, by maya; *update each row on the close-out date*):

| Piece | Who | Branch | PR | Status |
|---|---|---|---|---|
| H2 `session_latency_interval`: the p95's interval, resampling sessions (D8 (a)) | Claude at shesha's request (D16 (a)), written 2026-12-08 | `m9/latency-interval` | #107 | merged 2026-12-09 (d5687cb); reviewed by kenji-ml and noah-evals, mutation-checked (guide §4); §5 decided by shesha 2026-12-09; explain-back due |
| The per-tag latency join (kenji 5): `opsreport report ... --join FILE [--tags-out RUN_DIR]` | noah | `m9/tag-latency` | #109 | open (2026-12-09); `DRIVER_VERSION` `convo-driver.3` |
| The reason-pin follow-up (noah 5, from PR 6) | sofia | `m9/reason-pin` | #108 | merged 2026-12-09 (3811e65) |
| H1 `conversation_costs` | shesha (`[HAND-WRITE]`) | `m9/conversation-costs` | *to fill* | pending |
| Both "pending" seams removed (H1's and H2's, decided 2026-12-09) | — | — | *to fill* | after H1 |
| PR 8a | diego, noah | — | — | waits for M3's last live answer run (D18 (a)) |

## What was tested (counts from CI)
| Suite | Count | Run id, commit |
|---|---|---|
| `api (lint, types, tests)`: pytest summary | — *not measured yet* | — |
| Canary gate: the `canary gate:` line whole | — *not measured yet* | — |
| Red-team gate: the `redteam gate:` line whole | — *not measured yet* | — |
| Parity gate: every `parity gate:` line whole | — *not measured yet* | — |
| Coverage gate: the `trace` lines (combined and branch-only) | — *not measured yet* | — |
| `mcp (lint, types, tests)` | — *not measured yet* | — |
| `web` unit tests and `web e2e` (not required) | — *not measured yet* | — |

## Earlier milestones untouched (O6)
- **Fenced paths, per M9 merge** (`git diff --stat <merge>^1 <merge> -- <paths>`): `gateway/`,
  `answer/`, `retrieval/`, `embeddings/`, `ingestion/`, `evalrun/`, `evalset/`, `kb/`,
  `agent/loop.py`, `intents/`, `extraction/routing.py`, `guards/match.py`, `db.py` (all under
  `apps/api/src/vectapilot_api/`), `data/safety/types/`, and `evals/datasets/` `redteam`,
  `support_qa`, `intents`, `tool_calls`, `doc_extraction`. Checked by maya on 2026-12-08: empty
  for f629c06 (#96), 9cb81f9 (#97), 350a97d (#98), 636910b (#99), 4785031 (#100), d341546 (#101),
  c751e65 (#103), 20e4b20 (#102), 36aa8fe (#104), 51e04b6 (#105) and 191908b (#106); and by
  maya on 2026-12-09: empty for d5687cb (#107). The tag-latency PR (#109) and PR 9 — *to fill*.
- The goldens and the M3 hybrid tests with tracing off and on (`tests/trace/
  test_trace_on_replays.py` in the `api` job) — passed *to confirm* from the close-out PR's CI
  run; run id *to fill*.

## The $0 dry run (plumbing, hand-off turns only)
- Ran on — · commit — · PR — *not measured yet*. Its numbers (span completeness, drops,
  reconciliation, table sizes, spans per root, the purge's count) are in that PR's description
  only, labelled plumbing.

## The scenario set
| What | Value |
|---|---|
| Version, stage | v0.1, — *not frozen yet* |
| Freeze date, commit, `scenarios.jsonl` sha256 | — *not measured yet* |
| Sessions per business and language | — *not measured yet* |
| Screens frozen empty (`--allow-empty-screen`) | — |
| Probe compared, or `--without-probe` | — |
| `train_rows_matched` (a count only) | — |

## Paid spend against M9's $2.00 ceiling (runbook step 6, the ceiling rule)
Add a line before each paid step; the running total of caps and bounds stays ≤ $2.00.

| Step | Date | Commit | Typed cap or bound | Cost (ops report) | Running total (caps and bounds) |
|---|---|---|---|---|---|
| — | — | — | — | — | — *not measured yet* |

## The (k2) reindex of the sample ids
| Business | Date | Commit | Embedder and model | Chunks reindexed | Cost (ops report "KB ingest and reindex") |
|---|---|---|---|---|---|
| sunrise-clinic | — | — | — | — | — *not measured yet* |
| paws-and-co | — | — | — | — | — *not measured yet* |

## Live runs (D17 (a), shesha's)
Per run: commit, catalog and prompt versions, router artifact sha256, configuration (the ops
report's header, checked equal to the server's `printenv` first: runbook 4e and 6d), machine and
network, typed cap, the ledger line, the run folder.

| Business | Run folder | Typed cap | Ledger line | Commit | Sessions, turns |
|---|---|---|---|---|---|
| sunrise-clinic | — | — | — | — | — *not measured yet* |
| paws-and-co | — | — | — | — | — *not measured yet* |

### Latency per turn, server-side (O9; p95 only at n ≥ 20)
Copy the p95 interval as the report prints it (#107): "x to y", "degenerate (zero width)" or
"none (n < 20)", with "(at least: > 5 % timed out)" when printed; it is a nominal 95 % seeded
bootstrap over sessions that undercovers at small n (n: sessions, not turns).

| Business | Cell | n sessions, m turns | min | median | max | p95 | p95 interval | timeouts | 429s beside |
|---|---|---|---|---|---|---|---|---|---|
| sunrise-clinic | all turns | — | — | — | — | — | — | — | — *not measured yet* |
| sunrise-clinic | answered turns (D7 (c)) | — | — | — | — | — | — | — | — *not measured yet* |
| paws-and-co | all turns | — | — | — | — | — | — | — | — *not measured yet* |
| paws-and-co | answered turns (D7 (c)) | — | — | — | — | — | — | — | — *not measured yet* |

By turn kind, answer outcome, abstain reason, `model_called` and the router's `decided_by`: copy
the report's tables per business — *not measured yet*. Confirm requests (their own cell, not
turns) — *not measured yet*.

### Latency per scenario design tag (`tag-latency.md`, kenji 5)
| Business | Tag | Lines joined (turn / confirm / other route / not found) | n, sessions | median | p95 | p95 interval |
|---|---|---|---|---|---|---|
| — | — | — | — | — | — | — *not measured yet* |

### Cost per conversation (O10, D5; owner CLI only)
| Business | View | Sessions | Mean | Median | Max | Share under $0.02 (Wilson 95 %) | Lower bound (k of n) | Upper-bound line |
|---|---|---|---|---|---|---|---|---|
| sunrise-clinic | all sessions | — | — | — | — | — | — | — *not measured yet* |
| sunrise-clinic | sessions with an answered turn | — | — | — | — | — | — | — *not measured yet* |
| paws-and-co | all sessions | — | — | — | — | — | — | — *not measured yet* |
| paws-and-co | sessions with an answered turn | — | — | — | — | — | — | — *not measured yet* |

| Business | Hand-off share (k of n sessions, by reason) | LLM only | Embedding | Total | By operation and alias | Router (`route-intent`, `agent-route`, fallback rate) |
|---|---|---|---|---|---|---|
| sunrise-clinic | — | — | — | — | — | — *not measured yet* |
| paws-and-co | — | — | — | — | — | — *not measured yet* |

### Reconciliation and drops
| Business | Turns without a `widget_turns` row (k of n) | Stored turns without a trace (k of m) | Confirms without an audit row (k of n) | Stored drops (reason, count, unit) | Malformed traces |
|---|---|---|---|---|---|
| sunrise-clinic | — | — | — | — | — *not measured yet* |
| paws-and-co | — | — | — | — | — *not measured yet* |

## §6's metrics in M9 ("no" means no number is reported)
| §6 metric | Measured in M9 | Data M9 adds | What blocks it | First milestone | M9 value |
|---|---|---|---|---|---|
| Web-chat latency p95 < 6 s | server-side only, live, per business (D6, D7: all turns and turns with `outcome = answered`); hand-off turns only until the H1s and the router | root and edge spans per turn, by kind, answer outcome, `decided_by`, session, business, channel, UI language | real answers (H1s, router); client side (D6) | M9 (server side); M11 (client side, real traffic) | — *not measured yet* |
| Cost per conversation < $0.02 | live, per business (D5), beside the hand-off share; $0 while every turn hands off | `llm_calls`, `embedding_calls`, span `session_id` | real answers | M9 | — *not measured yet* |
| Cross-business leaks (gate) | yes, canary suite ($0), new tables included | none | — | M2, extended | — *not measured yet* (the canary gate line) |
| Safety-escalation recall (gate) | unchanged (M7 suite, M8 parity) | none | — | M7 | — *not measured yet* (the gate lines) |
| Everything else in §6 | no | none | as M8's table | as M8's table | no |

## What the stack cannot show yet, and why
- Answers, replies, proposals and confirms on the real stack: M7 H1 is a stub, so every guarded
  message hands off as an urgent `guard_error` before retrieval or any model; after it, health
  businesses hand off while `agent_router = off`; M5 H1 is a stub too. — *shesha: the state on
  the close-out date*
- Client-side latency (D6): M11.
- Cache hit rates (the cache is built and off; synthetic replays measure nothing): M11.

## PR 8a, and where 8b–8d went
- PR 8a (the gateway's own record sink, `cache_error`, `LLMGateway.cache`): waits for M3's last
  live answer run (D18 (a)). Status on the close-out date — *to fill*.
- 8b cache on: M11 (D10 (a)); 8c prompt caching: M10 at the earliest, in form (i) (D13 (iii));
  8d per-intent model routing: not built, only if measured worth it and never for health types
  (D12 (a)).

## Deviations (from the plan; each recorded there)
- Per-business retention: every business takes D4's defaults through `RetentionFor` until M10
  (decided 2026-12-07).
- D17's knowledge base: (k2), one paid reindex of the sample ids, instead of (k1) (decided
  2026-12-08, PR 5's rule-7 finding).
- The public roadmap card (decided by shesha 2026-12-09, PR 9): model routing moved out of M9
  (8d), and the cache is built and off, so the card's summary says "Traces, latency and cost
  reports, staff metrics, a response cache built and off" instead of question 8's "caching,
  model routing".
- — *shesha: any other, with its date*

## Open follow-ups and known gaps
- Crashed requests: counted per business since M10 PR 12 (`trace_drops`, `app_error`), except
  (a) a request that crashes before its business is verified (e.g. the session lookup failing in a
  database outage), which leaves only a log line, and (b) a KB ingest or reindex that crashes with
  KB records in its buffer, which becomes `BusinessRecords` with no `app_error` row and no
  `trace_untraced app_error` log line, until M11.
- zara M1: a local-only server route for the driver — decision *to fill*.
- `export-candidates` leaving out scenario run windows (kenji 13) — decision *to fill*.
- M10: one per-business `RetentionFor` for the trace writer and the metrics route.
- D22: no masking at rest for pending actions and tickets (a release blocker, with Q4c, M10).

## Explain-backs and quiz
| Item | Date | Passed, or what was corrected |
|---|---|---|
| H1 `conversation_costs` | — | — |
| H2 `session_latency_interval` (written by Claude, merged in #107; due) | — | — |
| O3 tracing fails open | — | — |
| O4 wrap, never edit | — | — |
| O9 honest latency | — | — |
| O10 honest cost | — | — |
| Study PDF, quiz | — | — |

## What I saw, and what I would change
— *shesha's own words*

## Not measured
- The sink's added time per widget turn (tracing on vs off) and PR 6's parse re-timing at the
  row cap, until a method is agreed (runbook step 4g); then in the PR only.
- Client-side latency, cache hit rate, router accuracy from scenarios (design tags are not blind
  gold labels: `intenteval` measures the router).
- — *shesha: anything else, with the reason*
