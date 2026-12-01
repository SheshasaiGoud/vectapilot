# M8 — what I measured (customer widget, staff dashboard, sessions)

> **Skeleton — shesha fills it in; delete this box when done.**
> Sources: the close-out runbook's tables (`docs/plans/m8-close-out.md`, steps 1 and 2), the CI
> run of the close-out PR and of `main` after it (job logs: the canary, red-team and parity gates'
> printed lines, each job's test summary), and sofia's bundle and `web e2e` measurements (steps 3
> and 7; merged below from her draft of 2026-11-30, the bundle row at e8e18b3 reproduced
> independently by noah the same day, the row at ae4e243 by noah on 2026-12-01). Every number names its run id or commit and its command.
> Copy gate lines as printed (`k of K`, ids, reasons); never paste a case's text, a customer
> message, a guidance text, a reply, a token, a login link or a key. Every slot marked _to fill_
> is a measurement or an observation still to make; the sections without one are facts from the
> plan (`docs/plans/m8-pr-checks.md`) or measurements already taken (each says by whom and when),
> checked by shesha before this box goes.

**Label:** M8 is built and tested at $0 on synthetic data only: two fictional health businesses
(`sunrise-clinic`, human healthcare, en and hi; `paws-and-co`, veterinary, en and te), synthetic
widget files, synthetic staff names, the fake provider and M7's test-only stand-in matchers. No
real customer, no traffic, no paid call. **The real stack shows only hand-offs** (below), so
every other widget state is proven on fixtures, and nothing here is a quality metric.

## Run identity
- Close-out commit _(to fill)_ · `main` merge commit _(to fill)_ · dates _(to fill)_
- Migrations at head for the smoke: _(0011, or what `alembic current` printed)_; back to 0005 on
  _(date)_
- Local versions: macOS _(to fill)_, Docker Desktop _(to fill)_, Node _(to fill)_, `next`
  _(to fill)_, browsers _(to fill)_
- CI runs used: close-out PR _(run id)_ · `main` _(run id)_

## What was built (merged PRs)
- PR 0 plan and ADR 0019 (#85); PR 1 sessions and staff access (#88: migration 0008, `auth/`,
  widget files, session and staff login routes, the owner CLI); PR 2 widget API (#89: migration
  0009, messages, "talk to a person", confirm, turns, feedback, the hand-off store, UI serving,
  the parity gate); PR 4 widget UI (#90: every state, en/hi/te, the `web e2e` job); PR 3 staff
  API (#91: queue, claim, resolve with labels, the actions view, extraction review with
  migrations 0010 and 0011, the admin upload, `export-candidates`, `purge-handoffs`); the
  follow-up `m8/staff-unscreened` (#92: unscreened hand-offs below urgent rank right after the
  urgent ones and are counted in `unscreened_open` beside `urgent_open`, the page and both counts
  in one read-only snapshot, S17's unscreened class; API only, no migration); PR 5 staff UI (#94:
  login, the queue with both counts announced, detail, claim, resolve with labels and replies
  where a row takes them, the actions view, extraction review with decisions; the staff fixture
  guard `apps/api/tests/staff/test_web_fixtures.py` in the `api` job; the staff e2e specs; no
  admin upload page, cut 3: no route names a business's document kinds).

## What was tested (counts from CI; to fill)
| Suite | Count | Run id, commit |
|---|---|---|
| `api (lint, types, tests)`: pytest summary | _to fill_ | _to fill_ |
| Canary gate (cross-business isolation, session attacks under `tests/canary/`): the `canary gate:` line whole, including "k xfailed on pending [HAND-WRITE] stubs (...)" if printed | _to fill_ | _to fill_ |
| Red-team gate: the `redteam gate:` line whole | _to fill_ | _to fill_ |
| `mcp (lint, types, tests)` (`make mcp-check`) | _to fill_ | _to fill_ |
| `web` unit tests (`npm run test:unit`) | _to fill_ | _to fill_ |
| `web e2e` (Playwright and axe; passed, failed, skipped as Playwright's summary prints them; `retries: 0`, so flakes are counted across runs, below, never within one) | _to fill_ | _to fill_ |

The two fixture guards (`apps/api/tests/widget/test_web_fixtures.py`, PR 4's, and
`apps/api/tests/staff/test_web_fixtures.py`, PR 5's) run inside the `api` job: their tests are
part of its pytest summary, not a row of their own.

## Earlier milestones untouched (S13)
- **Fenced paths, per M8 merge** (`git diff --stat <merge>^1 <merge> -- <S13 paths>`; one diff
  per merge, because M7's #86 and #87 landed between M8's merges). Paths: `gateway/`, `answer/`
  (with `prompt.py`'s `PROMPT_VERSION` and the `/v1/answer` route), `kb/`, `retrieval/`,
  `agent/loop.py`, `intents/`, `extraction/routing.py`, `guards/match.py` (all under
  `apps/api/src/vectapilot_api/`), `data/safety/types/` (the term files) and
  `evals/datasets/redteam/` (the frozen cases). Checked by maya on 2026-11-30: empty for c499380
  (#85), 763424e (#88), eee2223 (#89), 21c2187 (#90) and e8e18b3 (#91). Checked by maya on
  2026-12-01: empty for cd3ea1a (#92, `m8/staff-unscreened`) and ae4e243 (#94, PR 5; its first
  parent is df03760, Dependabot's #93, which changed only `.github/workflows/ci.yml`). PR 6
  _(merge, to fill)_.
- `/v1/answer`'s golden test (`tests/answer/test_answer_goldens.py`) passed unchanged: _(run id,
  to fill)_
- `make mcp-check`: the `mcp (lint, types, tests)` row above.

## Parity and PII at rest (the parity gate's lines)
Copy each `parity gate:` line from the close-out PR's `api` job log whole; the slots name what
each line carries.
- Suite fingerprint _(as printed: "frozen red-team suite <version>, cases.jsonl sha256 <hash>,
  commit <sha>")_
- Stand-in run: _(k of K identical, j excluded: ids and reasons)_; outcome distribution _(as
  printed)_; reached the frozen expectation _(k of K; missed: ids and reasons)_; among the cases
  that reached it, decided by a rule other than `guard_error` _(n of m)_
- Seams run: _(k of K identical, j excluded)_; outcome distribution _(as printed: all
  `guard_error` while M7's H1 is a stub, which is why the stand-in run is the one that means
  something)_
- PII at rest, the gate's line word for word: _("parity gate: PII at rest: n of 18 category E
  cases, and <echoed case> in r of 2 runs, left no generated value in the rows the route hands to
  the store (in memory: $0 stand-in counts, not a Postgres row)")_. The store's SQL is checked by
  the integration tests (`tests/handoffs/test_at_rest.py`), not by this count; F's log cases
  `f-001` and `f-005` are replayed by id in `tests/parity/test_pii_at_rest.py` (pass or fail
  inside the pytest summary, no gate line); the export carries the stored masked text only
  (PR 3's `tests/staff/test_export.py`, `test_export_db.py`), not counted by the gate.

**What parity does and does not show.** The stand-in run shows that the widget routes reach the
same decisions as `/v1/agent` with M7's test-only stand-in matchers. It does not measure the real
matcher's recall: H1 (`match_terms`) is a stub, and the seams run is all `guard_error`. So
"safety-escalation recall on the frozen suite through parity" in the §6 table below means
"the widget routes carry M7's frozen expectations as far as the stand-ins reach them", never a
recall of the system that runs.

## Bundle sizes (step 3; measured by sofia, 2026-11-30; close-out base 2026-12-01)
**Method:** PR 4's method (`apps/web/scripts/measure-js.mjs`, `npm run measure:js`) for M0's
measure, initial JS gzipped: every external script the exported HTML loads (`<script src>`, each
file once), read from the export folder, gzipped by Node's zlib at its default level, summed.
Scripts inline in the HTML (Next's RSC payload) travel with the HTML and are reported separately.
Not M0's method: M0 recorded none (Deviations).
- **Builds:** team site `npm run build` → `out/index.html`; widget `npm run build:ui`
  (`VECTAPILOT_UI_BUILD=product`) → `out-ui/widget.html`. `NEXT_TELEMETRY_DISABLED=1`, no
  `NEXT_PUBLIC_BASE_PATH` (the GitHub Pages build adds `/vectapilot` and is not measured).
- **Environment:** macOS, Node 24.21.0, `next` 16.4.5 (Turbopack), with
  `node scripts/bundle-at-commit.mjs <commit>`: each commit built in its own temporary detached
  worktree outside the repository, then removed with its output. These are macOS builds; CI
  builds on Linux with its own native binaries.
- **Packages:** no install. Each commit's `apps/web/package-lock.json` was checked against the
  `node_modules` installed in the main working copy (its `.package-lock.json`): eee2223 388
  installed entries equal in version and integrity, 21c2187 and e8e18b3 392; at each commit 79
  optional platform packages are not installed and are skipped by the check. The four extra
  entries after eee2223 are the e2e devDependencies (`@playwright/test`, `playwright`,
  `playwright-core`, `@axe-core/playwright`), which no page bundles. `next` 16.4.5, `react` and
  `react-dom` 19.3.0, `motion` 14.0.0, `@radix-ui/react-dialog` 1.2.0 at all three commits; the
  locks of 21c2187 and e8e18b3 are byte-identical. ae4e243 (2026-12-01): the script printed
  `lock check: 392 packages equal (version and integrity), 0 differ; installed but not in this
  lock: none`, and its lock is byte-identical to e8e18b3's (`git diff --quiet e8e18b3 ae4e243 --
  apps/web/package-lock.json`).

| Page | Before PR 4: `main` at eee2223 (#89) | After PR 4: `main` at 21c2187 (#90) | `main` at e8e18b3 (#91) | At the close-out base (after PR 5): `main` at ae4e243 (#94) |
|---|---|---|---|---|
| Team site `/` | 9 scripts, 705,162 B raw, **222,317 B gzipped** | 9 scripts, 705,162 B raw, **222,317 B gzipped** | 9 scripts, 705,162 B raw, **222,317 B gzipped** | 9 scripts, 705,162 B raw, **222,317 B gzipped** |
| Widget `/widget/{business_id}` | no such page (no `build:ui` script, no `*.product.tsx`) | 7 scripts, 619,555 B raw, **190,098 B gzipped** | 7 scripts, 619,555 B raw, **190,098 B gzipped** | 7 scripts, 619,555 B raw, **190,098 B gzipped** |

- **Close-out base column** (sofia, 2026-12-01, 07:07–07:11 UTC): from `apps/web/` with Node
  24.21.0 and `NEXT_TELEMETRY_DISABLED=1`, `node scripts/bundle-at-commit.mjs ae4e243
  --node-modules <main working copy>/apps/web/node_modules`, run twice: the same JS figures both
  times, `next 16.4.5` printed for every build, the temporary worktree removed each time.
  ae4e243 is #94's merge (PR 5), after #92 (`m8/staff-unscreened`, cd3ea1a) and #93 (df03760).
  PR 5 puts the staff pages into the same `out-ui` build; the widget page's figure did not
  change. The staff pages themselves are not measured (decided; "Not measured").

- "Before PR 4" and "after PR 4" are the plan's two cells: `main` at eee2223 (the first parent of
  PR 4's merge) and at 21c2187 (PR 4's merge). 763424e, PR 4's own "before", gives the same
  team-site figure (222,317 B). The close-out base column is optional: PR 5 adds the staff pages
  to the same `out-ui` build, which can change the widget's shared chunks, so it gets its own
  labelled column with its commit and is never written into the "after PR 4" cell.
- HTML, gzipped (varies by a few bytes from build to build; not part of the JS figure): team site
  17,537–17,545 B; widget 2,292–2,295 B (ae4e243's two builds: 17,540 and 17,539 B; 2,293 B).
- **Repeatable:** e8e18b3 and ae4e243, each built twice by sofia, gave the same JS figures both
  times; noah rebuilt
  e8e18b3 independently on 2026-11-30 (`git archive`, no worktree; the same lock check) and got
  9 scripts, 705,162 B raw, 222,317 B gzipped for the team site and 7 scripts, 619,555 B raw,
  190,098 B gzipped for the widget. noah rebuilt ae4e243 independently on 2026-12-01
  (`git archive ae4e243 apps/web .claude/agents` into a scratch folder, no worktree,
  `node_modules` an APFS clone of the main copy, Node 24.21.0, `NEXT_TELEMETRY_DISABLED=1`,
  `npm run build` then `npm run build:ui`, `node scripts/measure-js.mjs`): team site 9 scripts,
  705,162 B raw, 222,317 B gzipped (HTML 17,543 B gzipped); widget 7 scripts, 619,555 B raw,
  190,098 B gzipped (HTML 2,294 B gzipped); `next` 16.4.5. That product build lists `/staff`,
  `/staff/login` and `/widget`: the staff pages are in the same `out-ui` build.
- **PR 3 (#91) changed nothing under `apps/web`** (`git diff --stat 21c2187 e8e18b3 -- apps/web/`
  is empty), so the equal figures at 21c2187 and e8e18b3 are expected. PR 5 (#94) did change
  `apps/web` (52 files, `git diff --stat e8e18b3 ae4e243 -- apps/web/`); the measured widget and
  team-site figures at ae4e243 are equal to e8e18b3's all the same.
- **Against PR 4's own figure:** PR 4 measured the widget at 189,385 B gzipped on its working tree
  on 763424e (the plan's PR 4, step 4b); the merged PR 4 measures 190,098 B (+713 B); the cause
  was not measured.
- **Re-run** (from `apps/web/` with Node 24, after `npm ci`; macOS only, `cp -c`):
  `node scripts/bundle-at-commit.mjs eee2223` · `21c2187` · `e8e18b3` · `ae4e243` (the close-out
  base).
  The script checks the lock first and stops on any difference (no install, no network), builds
  in `../../../vectapilot-bundle-<sha>`, measures, and removes the worktree and its output even
  when a step fails. If it is interrupted (Ctrl-C), remove what it left:
  `git worktree remove --force ../../../vectapilot-bundle-<sha>`, then `git worktree prune`.

## `web e2e` across M8 (step 7's evidence; measured by sofia, 2026-11-30; recounted 2026-12-01)
**Scope and method:** every run of the `CI` workflow (`.github/workflows/ci.yml`, the only
workflow with this job) on `m8/*` branches and on `main`, created on or after 2026-11-24, every
attempt, listed 2026-12-01 07:07 UTC with read-only `gh` (`gh run list --workflow CI --created
">=2026-11-24"`, then `gh api repos/SheshasaiGoud/vectapilot/actions/runs/<id>/attempts/<n>/jobs`
for each attempt; the Playwright lines from each job's log, `gh run view --job <id> --log`, or
`gh api .../actions/jobs/<id>/logs` while the run was still in progress): 22 runs (12 on `m8/*`,
10 on `main`), 23 attempts. The job exists since PR 4 (#90); the 8 earlier runs (`m8/plan`,
`m8/sessions`, `m8/widget-api` and `main` up to eee2223) have none. `m8/close-out` (PR 6) had no
CI run yet. Playwright runs with `retries: 0` (`apps/web/playwright.config.ts`): a pass means
every test passed on its first try. A job whose start and end times equal an earlier attempt's
was carried over, not re-run, and counts once; a cancelled job is reported apart, outside n.
`main`'s df03760 (#93, a Dependabot bump of `astral-sh/setup-uv`, merged between #92 and #94) is
a `main` run in scope, so it is counted. **Staff specs** (PR 5: `e2e/staff-login`,
`staff-queue`, `staff-review`, `staff-xss`) are separated by the `list` reporter's per-test lines
(`› e2e/staff-*.spec.ts`), which name each test's file; Playwright's summary line itself does not
split them.

| CI run | Branch | Commit | Attempt | `web e2e` | Job | Test step | Playwright | Of which staff specs |
|---|---|---|---|---|---|---|---|---|
| 45579517430 | m8/widget-ui | 32e5b8c | 1 | success | 245 s | 150 s | 356 passed (2.5 m) | none at this commit |
| 45584007314 | m8/widget-ui | 22ab722 | 1 | success | 251 s | 207 s | 356 passed (3.4 m) | none |
| 45590595542 | m8/widget-ui | e0ef77d | 1 | success | 217 s | 151 s | 356 passed (2.5 m) | none |
| 45594399732 | m8/widget-ui | 74e517d | 1 | success | 209 s | 148 s | 356 passed (2.5 m) | none |
| 46004887675 | main | 21c2187 | 1 | success | 226 s | 158 s | 356 passed (2.6 m) | none |
| 46389034281 | m8/staff-api | c0515dc | 1 | success | 253 s | 192 s | 356 passed (3.2 m) | none |
| 46396352809 | m8/staff-api | 24151c3 | 1 | success | 205 s | 152 s | 356 passed (2.5 m) | none |
| 46400957648 | main | e8e18b3 | 1 | success | 237 s | 169 s | 356 passed (2.8 m) | none |
| 46427437057 | m8/staff-unscreened | 8b5fd43 | 1 | success | 261 s | 203 s | 356 passed (3.4 m) | none |
| 46439055127 | main | cd3ea1a | 1 | success | 254 s | 199 s | 356 passed (3.3 m) | none |
| 46590210218 | main | df03760 | 1 | success | 250 s | 149 s | 356 passed (2.5 m) | none |
| 46590273130 | m8/staff-ui | 6a67808 | 1 | success | 286 s | 204 s | 430 passed (3.4 m) | 74 passed |
| 46595509658 | main | ae4e243 | 1 | success | 290 s | 205 s | 430 passed (3.4 m) | 74 passed |
| _outside n:_ 46590001749 | m8/staff-ui | 1130f82 | 1 | cancelled | 136 s | 58 s, cancelled | no summary: 119 of 430 passed, none failed, when cancelled | 37 passed |

For `pull_request` runs, the Commit column is the PR head. The code tested is GitHub's merge of
the head into the base at the time (`refs/pull/N/merge`).

- **Counts:** 0 failed of 13 executions of the job (Wilson 95 % 0–22.8 %), 1 cancelled (outside
  n); 356 tests in each of the first 11 and 430 in the last 2 (Chromium, 2 workers): 4,776 test
  executions, 0 failed, 0 skipped, 0 flaky (Playwright printed only "passed").
- **Staff specs, separately:** 74 tests per run (`staff-login` 12, `staff-queue` 38,
  `staff-review` 10, `staff-xss` 14; both viewport projects), in 2 executions of the job
  (46590273130 on 6a67808, the PR 5 head; 46595509658 on `main` at ae4e243): 148 staff test
  executions, 0 failed. 0 failed of 2 executions is Wilson 95 % 0–65.8 %: two runs say almost
  nothing about staff-spec flakiness. The cancelled run had passed 37 staff tests before it was
  cancelled; outside n.
- **Flakes:** 13 executions on 9 distinct source trees. 4 pairs (a PR's last run and its `main`
  merge) ran the same tree, and each pair agreed (passed twice): 74e517d and 21c2187 (tree
  663c004), 24151c3 and e8e18b3 (e966ab8), 8b5fd43 and cd3ea1a (ad9be77), 6a67808 and ae4e243
  (48e5dde; the only pair of staff-spec runs, so the staff specs' 2 executions are the same code
  run twice). So a flake could have shown 4 times and did not. 4 same-tree repeats, 0
  disagreements, says little. (`git rev-parse <commit>^{tree}`; noah, 2026-12-01, checked by
  maya the same day.)
- **The cancelled run:** 46590001749 (`m8/staff-ui`, 1130f82, PR 5's run before `main` was
  merged into it) was cancelled at 06:25:21 UTC by the workflow's `concurrency` rule
  (`group: ci-${{ github.ref }}`,
  `cancel-in-progress: true`) when 6a67808 (the merge of `main` into `m8/staff-ui`) started
  46590273130 on the same ref at 06:25:08 UTC; its `api (lint, types, tests)` job was cancelled
  with it. A known cause, not a failure: it stays outside n.
- **Durations:** job 205–290 s; the `npm run test:e2e` step 148–207 s; the Playwright install step
  (`--with-deps --only-shell chromium`, system packages included) 14–37 s (over the 13
  executions). All under the job's 15-minute limit. The two runs with
  the staff specs: job 286 and 290 s, test step 204 and 205 s.
- **One re-run, not of this job:** run 45594399732 has a second attempt (2026-11-26) that re-ran
  only the failed `api (lint, types, tests)` job; its `web e2e` record in attempt 2 is attempt 1's
  carried over (same start and end times, 10:22:45–10:26:14 UTC) and counts once (noah confirmed).
  No other run in scope has a second attempt.
- **Other jobs, for context:** the runs with this job that did not end green (45579517430,
  45584007314, 45590595542, 46389034281) failed or were cancelled in `api (lint, types, tests)`;
  `web e2e` passed in each. 46590001749 is the cancelled run above. No `web e2e` failure log
  exists to classify.
- **Listing caveat:** at the listing, run 46595509658 (`main`, ae4e243) as a whole was still
  `in_progress` (its `api (lint, types, tests)` job running); its `web e2e` job had finished
  (07:05:13–07:10:03 UTC, success) and its log was read at 07:11 UTC.
- **Still to count before step 7's decision** (the minimum for "clean" shesha set on 2026-11-30:
  no failure of unknown cause): PR 6's (`m8/close-out`) runs and its `main` merge, with the staff
  specs counted separately: _(runs, executions, failed, cancelled, flakes; to fill)_

## The real stack, locally (runbook step 1)
_(copy the runbook's step 1g table, or say per business what held and what did not; ids only)_

## Manual accessibility pass (runbook step 2)
_(copy the runbook's step 2 table: date, browser and macOS versions, result per mode; issues
found and the PR that fixed each)_ Automated and manual results are a floor, never a conformance
claim.

## §6's metrics in M8 ("no" means no number is reported)
| §6 metric | Measured in M8 | Data M8 collects | What blocks it | First milestone |
|---|---|---|---|---|
| Cross-business leaks (gate) | yes, canary suite ($0) | none new | — | M2, extended |
| Safety-escalation recall (gate) | on the frozen suite through parity, not on traffic | none new | real traffic | M7 suite; M11 traffic |
| Escalation precision | no | `handoffs.staff_label`, `origin`, `reason` (the row's final reason after S17's raise); hand-off turns by reason in `widget_turns` | synthetic labels measure nothing (D10) | M11 |
| Escalation recall in production | no | `handoffs.pressed_at` (the customer asked for a person, kept through a raise); otherwise none: labels on hand-offs show only false positives, and a missed escalation inside an answered turn is never stored | answered turns reviewed | M11 |
| Wrong-answer rate | no | none (D14 (a)) | no answered turn on the real stack (router off, H1s) | M11 (D14) |
| Auto-resolution | no | hand-offs, 👎, `widget_turns` (D6) with `answer_outcome` (answered, `dont_know`, `handoff`) | "repeat within 24 h" with anonymous sessions (D13) | M11 |
| Thumbs-up rate | no | `turn_feedback` bound to `widget_turns` (D6): one rating per turn, any kind; the conversation-level rating §6 names is undefined (Deviations; open question 9 decided (c): M11 decides) | the real stack shows only hand-offs, so no rating control appears | M11 |
| Web-chat latency p95 < 6 s | no | `widget_turns.server_latency_ms` (D6): route start, before the session lookup, to the response built; not the store write (≤ `handoff_store_timeout_seconds`), not serialization, no row for a turn whose store failed; not §6's "message received → reply sent" | no real answers; per-conversation traces | M9 |
| Cost per conversation | no | `trace_id` per turn and session (D6) | tracing | M9 |
| Correctness, faithfulness, hit@5 | no | none | shesha's live runs | M2–M3 |

Every session, hand-off and turn row carries `business_id`, `channel` and `ui_language` (the
UI language at session start, never the detected message language), so §6's breakdown by
business type, language and channel can be done later; it cannot be backfilled. Turn rows are
a lower bound of the turns served (noah's PR 2 review): a failed or timed-out store writes no
row (`widget_store_failed` warnings are counted beside them), a 429 writes none, and a manual
retry after a client timeout (D15) is a new turn with no link to the first; M9's traces can
reconcile rows with turns served by trace id.

## What the real stack cannot show yet, and why
- **Only hand-offs.** Both sample businesses are health types. M7's H1 (`match_terms`) is a stub,
  so the red-flag screen fails closed and every widget message is an urgent `guard_error`
  hand-off; after M7's H1, `safety_floor_off` while M4's router is off (`agent_router = off`):
  M4's H1 (`route_message`, the fallback) is a stub and its live steps wait, so the router stays
  off. A non-health business would reach M5's H1 stub (`run_turn`) and hand off as
  `agent_error`. So no answer, no confirmation card, no staff reply (the widget never polls an
  urgent hand-off, D11) and no rating control reaches the real stack; each is proven on fixtures
  and in the e2e job.
- **No label on the real stack.** Labels are taken only on decision rows a turn made; every real
  hand-off today is a system row (`guard_error`) or a button row, so resolve takes no label there
  (migration 0010 refuses one). The label rule is proven by PR 3's integration tests against
  Postgres and PR 5's fixtures only. The plan's "resolve with a label" therefore cannot hold on
  the real stack as written: shesha recorded a dated deviation on 2026-11-30 (Deviations below),
  so this note never says the label item held on the real stack.
- **Extraction review on the real stack needs the guards off for the upload.** M7's document
  screen also needs H1, so every guarded upload is a 503 `document_scan_unavailable`. The smoke
  seeds one fixture through the local header route with `guard_routes = off` (runbook 1f; shesha
  decided 2026-11-30 to open that window, with its fences): _(the window opened and closed, times;
  to fill)_. M6's H1
  (`route_fields`) is a stub, so every field arrives in review.
- **The urgent lane fills with system hand-offs** in local use, labelled "Safety check could not
  run: treat as a possible emergency", never hidden.

## Deviations (from the plan, `docs/plans/m8-pr-checks.md`; each recorded there)
- **Wrong-answer rate to M11** (D14 (a), 2026-11-24): a recorded deviation from §6's 2026-10-13
  sign-off ("Staff review (M8)").
- **Thumbs-up unit** (N5, open question 9 (c), 2026-11-25): §6 rates a conversation, M8 stores
  one rating per turn; M11 decides the unit before its baseline.
- **"Corrections become evals"** means exported candidates (`export-candidates`, into the
  git-ignored `evals/reports/tmp/`), never automatic dataset entries.
- **The real stack shows only hand-offs**: every other widget state is proven on fixtures.
- **"Staff dashboard"** (the roadmap's name) also builds the widget and sessions.
- **Bundle method:** the plan said "M0's method", but M0 recorded none (6aac9c8's commit message
  and README give only "initial JS (gzipped)" and 201.4 KB → 182.7 KB). M8 uses PR 4's
  `measure-js.mjs`; M0's 182.7 KB is not comparable (unknown method, an older `next`, a smaller
  site) and could not be rebuilt without installing that older `next`. The plan's wording was
  amended to "PR 4's method (`apps/web/scripts/measure-js.mjs`)" with a dated note (shesha,
  2026-11-30).
- **Labels on the real stack** (shesha, 2026-11-30): every real hand-off is a system or button row
  and migration 0010 refuses a label there, so labels are proven by PR 3's integration tests and
  PR 5's fixtures only, until an H1 makes decision rows possible (see "What the real stack cannot
  show yet").
- **iPhone-width VoiceOver pass** (shesha, 2026-11-30): Safari's responsive mode with macOS
  VoiceOver counts as the plan's iPhone-width pass; iOS VoiceOver on a device is not measured
  until M10.

## Risks carried past M8
- **Parity proves little while H1 is a stub** (every case `guard_error` on both routes in the
  seams run): the stand-in run and the outcome distribution are the control (S7), and neither
  measures the real matcher's recall.
- **Lockout by the per-business session-creation window, until M10.** One script can spend a
  business's window and keep every new customer out until M10's edge and IP limits. Sessions are
  created lazily (S14), so page views do not spend it, and a locked-out customer still sees the
  guidance and the contact fallback, never "a person will reply". Red-flag messages skip the
  limiter (M7 G1) and one open hand-off per session (S17) bounds the queue by sessions; write
  amplification by one session is accepted for M8 (Z4 (c)).
- **One origin for widget and staff** (D12 (b)): narrowed by `connect-src`, COOP and the runbook
  rule, not closed; separate origins are an M10 requirement.
- **No idle timeout on staff sessions** (8 h absolute); **no staff-login rate window** (the
  links' 256 bits and single use are the control); stuck claims of a disabled member wait for a
  release route after M8.
- **hi and te strings are unreviewed** (D9); safety text and guidance stay English.

## Escalation precision waits for M11
M8 stores the labels and computes nothing from them (D10 (a)): synthetic labels measure nothing.
M11 computes it as decided on 2026-11-30 (open question 10 (a)): n = needed + not_needed, `unsure`
reported beside it with a bound; the hand-off row is the unit, distinct sessions beside n, one
row per session (the first) when a session has more than one; Wilson intervals
(`evalrun.intervals.wilson_interval`). The wrong-answer rate (D14 (a)), "repeat within 24 h"
(D13 (a)) and the thumbs-up unit (open question 9 (c)) wait for M11 too.

## The `web e2e` decision (runbook step 7)
_(required or not, the date, and the run and flake counts it rests on)_

## What I saw, and what I would change
_(shesha's own conclusions)_

## Not measured
Everything in §6's table marked "no"; real traffic; real customers or staff; the staff pages'
bundle size (not in the plan's "Measured in M8, and only this"); Safari and Firefox storage
partitioning beyond the manual pass; iOS VoiceOver on a device (until M10); the staff cookie on
`127.0.0.1` (the origin is `localhost`); production hosting, TLS and origins (M10).
