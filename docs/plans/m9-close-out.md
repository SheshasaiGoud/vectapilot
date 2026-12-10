# M9 close-out: shesha's remaining steps (PR 9)

> **Status (2026-12-09):** merged on `main` (d5687cb): PR 0 plan and ADR 0020 (#96), PR 7a log
> rotation (#97), PR 1 trace core (#98), PR 6b queue marker (#99), PR 7 cache store, built and
> off (#100), PR 2 trace store (#101), a canary probe fix (#102), PR 4 ops report with the H1/H2
> scaffolds (#103), PR 3 edge spans (#104), PR 5 conversation scenarios, a draft dataset and the
> dry driver (#105), PR 6 staff metrics (#106), H2 `session_latency_interval` (#107, merged
> 2026-12-09; written by Claude at shesha's request, D16 (a), on `m9/latency-interval` on
> 2026-12-08; its guide's §5 decided by shesha 2026-12-09). The per-tag latency join
> (kenji 5) is built on `m9/tag-latency` (noah) and **lands in its own PR** (#109, open), not
> in this one. The reason-pin follow-up (noah 5, from PR 6) is merged in #108
> (3811e65, 2026-12-09).
>
> **Pending:** H1 `conversation_costs` (shesha's `[HAND-WRITE]`); the join PR (#109); the scenario
> review and freeze (D23 (a)); the $0 dry run on `make up`; the live runs (D17 (a), (c) and
> (k2), $2.00 ceiling, ≤ $1.00 per run, shesha's alone); PR 8a (after M3's last live answer run,
> D18 (a)); the note; the explain-backs (H2's included: due), the study PDF and the quiz. M9
> closes as "Code done" with a pending note (D18 (a)).
>
> Prepared by maya on `m9/close-out` (built as `m9/close-out-prep`) from the plan's PR 9 and the code at 191908b (CLIs,
> Makefile, compose and migrations read on 2026-12-08; re-checked at d5687cb on 2026-12-09:
> #107 changed no CLI flag, Makefile, compose file or migration), with the report's interval
> text as merged in #107 (d5687cb) and the per-tag command as built on `m9/tag-latency`, both
> read on 2026-12-09. **Nothing in this file is a result** (rule 3): no step below has been run,
> and the arithmetic is labelled as arithmetic. The commands were read from the code, not run
> here: if one disagrees with what you see, the code wins, and tell maya so the runbook is fixed.

Each step says what to do, the exact commands, **the signal** that tells you it worked, **what
to record** (into the note, `docs/notes/m9-what-i-measured.md`, or into PR 9's description), who
can help and what it needs first. `make` runs from the repository root; `uv run` inside
`apps/api/`.

## Rules for every step
- **M3's measurement window is still open** (CLAUDE.md, M3 D3; the plan's O6): no `make
  reset-db`, no `docker compose down --volumes`, no `docker volume prune` or `docker system prune
  --volumes`. `make down` keeps the database volume and is fine. Nothing here changes
  `gateway/`, `PROMPT_VERSION`, `answer/`, `retrieval/`, `embeddings/`, `ingestion/`, `evalrun/`
  or a frozen dataset.
- **The database ends at 0005.** `make up` migrates to head (0012 today). Every stack step ends
  by taking it back to 0005, as after every local integration run. **Read what you need first:**
  0012's downgrade drops `trace_spans`, `embedding_calls` and `trace_drops`, and 0009's drops
  `widget_turns` and `handoffs`, so the ops report and the per-tag file of a run must be written
  **before** the downgrade (and before the weekly span purge: spans are kept 14 days by default).
- **Disk gate** (O12, P9; a threshold, not a measurement): `df -h /System/Volumes/Data` before
  every `make up` and after it. **Under 10 GiB free, stop** and free space first (the cause on
  2026-12-01 was macOS swap and OS-update snapshots; a restart is yours). Never prune volumes.
- **$0 for the dry run.** The stack's api container holds no key and no `env_file`, and both
  providers default to `fake`, so `create_app` builds only the fake ones; the driver cannot check
  that (zara M1, open below), so you check it on the stack (step 4b) and in the ops report over
  the window (step 4e).
- **Paid calls are yours alone** (O11, ADR 0007). Agents never pass `--live`, never set
  `VECTAPILOT_API_ALLOW_PAID_LLM`, never read, handle or set a key. Keys are entered with
  `read -s` in a terminal without Claude Code or Cursor, then that terminal is closed.
- **Synthetic only, aggregates only.** The scenarios, the businesses and the staff are fictional.
  Never copy a message, a reply, guidance text, a token, a session or trace id into the note, a
  chat or an issue. Trace-join files stay in the git-ignored `evals/reports/tmp/`.
- **Keep a run's window clean** (kenji 13, sofia 2, ananya A7): nobody uses the widget by hand
  and nobody opens the staff metrics page during a run's window; no run is concurrent with an
  M2/M3 live run or `evalrun latency`.
- **The crisis list and the held-out probe live outside every git working copy** (decided
  2026-12-08). Agents never read either; `check` refuses a `--crisis` file inside any working
  copy without reading it.
- **Agents run only the project's own scripts** (`make ...`, `uv run ...`, `npm run ...`): no
  package install (rule 11).

## Order of work
```
Now, in parallel:  1 CI green on this PR · 2 H1 (yours, 2 h) · 3 H2: merged in #107 (recorded)
                   · 5 read the scenarios · 10's explain-backs H2, O3, O4, O9, O10
Gate:              the per-tag join PR (#109, m9/tag-latency) merged → before step 4 only if
                   you want the dry run to exercise the join (4f), and before any live run
Then ($0):         4 dry run on `make up` (plumbing; numbers in this PR only) → back to 0005
Dataset:           5 review → freeze (after support_qa questions and intents eval rows exist,
                   or with --allow-empty-screen)
When unblocked:    6 live runs (D17 (a): M7 H1, M5 H1, M4 H1 and `agent_router = on`; frozen
                   scenarios; the paid-stack procedure, open below) → back to 0005
After M3's window: 7 PR 8a (diego)
Last:              8 the note → 9 open follow-ups decided → 10 explain-backs H1/H2, study PDF, quiz
```
M9 closes as "Code done" after steps 1, 4, 8 and 10 with H1 (and the join PR if it
is still open), step 5's freeze, step 6 and PR 8a recorded as pending (D18 (a)); the live part
may land in a later milestone's close-out.

## 1. CI green (PR 9 item 1)
On this PR's last CI run, and again on `main` after the merge:
```bash
gh pr checks <this PR's number>
B=$(gh pr view <this PR's number> --json headRefName -q .headRefName)   # the PR's own branch
gh run list --workflow ci.yml --branch "$B" --limit 1
gh run view <run id> --log | grep -E '(canary|redteam|parity) gate:' | head -80
gh run view <run id> --log | grep -E 'coverage gate' | head -20
```
- **Signal:** `api (lint, types, tests)` green with its steps "Canary gate", "Red-team gate",
  "Parity gate" and "Coverage gate (gateway, guards, auth, trace)"; `mcp (lint, types, tests)`
  (its integration gate runs the MCP tests against migrations at head); `api image (docker
  build)`; `web (lint, build)`; `web e2e` (not required; record it anyway).
- **What these cover from the plan's list:** the never-record canary (`tests/trace/test_canary.py`),
  the fail-open tests (`tests/trace/test_fail_open.py`), the trace-on replays of the goldens and
  parity (`tests/trace/test_trace_on_replays.py`) and the harness pins
  (`tests/cache/test_harness_pins.py`) all run inside the `api` job's pytest.
- **Record into the note** (codes and counts only, each with its run id and commit): the
  `canary gate:` line whole (with "k xfailed on pending [HAND-WRITE] stubs (...)" if printed), the
  `redteam gate:` line, every `parity gate:` line whole, the coverage gate's `trace` lines, and
  the pytest summary line per job.
- **Earlier milestones untouched (O6):** one fenced-path diff per merge. maya ran it for every M9
  merge on 2026-12-08 and for #107's on 2026-12-09 (all empty, recorded in the note); run it for
  this PR's merge:
  ```bash
  P=apps/api/src/vectapilot_api
  git diff --stat <merge>^1 <merge> -- $P/gateway $P/answer $P/retrieval $P/embeddings \
    $P/ingestion $P/evalrun $P/evalset $P/kb $P/agent/loop.py $P/intents $P/extraction/routing.py \
    $P/guards/match.py $P/db.py data/safety/types evals/datasets/redteam evals/datasets/support_qa \
    evals/datasets/intents evals/datasets/tool_calls evals/datasets/doc_extraction
  ```
  Signal: no output. **Help:** maya, sofia (CI).
- **Whichever of this PR and the tag-latency PR merges last** updates CLAUDE.md's M9 bullet
  ("lands in its own PR", "Code complete but for that join") and the note's "What was built"
  table (the join PR's row: merged, with its number), so neither file is out of date after both
  land. The card's pending note does not name the join; it shows only once M9 is a done card
  (see "Done when"), so M10's planning PR checks it then and adds the join if it is still open.

## 2. H1 `conversation_costs` (yours, `[HAND-WRITE]`, time-box 2 h)
Guide: `docs/learning/m9-conversation-costs.md` (the contract in eight numbered rules, the
concepts, TODOs in order). No database, no network, no key.
```bash
cd ~/Developer/vectapilot/apps/api
git switch main && git pull
git switch -c m9/conversation-costs
uv run pytest tests/opsreport/test_conversation_costs.py -v -p no:randomly   # 16 xfailed today
# ... write the body of conversation_costs in src/vectapilot_api/opsreport/conversation.py ...
# when every case shows XPASS(strict): delete the module's one pytestmark, then
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q -p no:randomly
```
- **Signal:** 16 passed, nothing xfailed in that file; the report then prints "computed (H1)"
  instead of "pending H1".
- **Record:** the PR number, the time you spent (honestly, against the 2 h box), the reviewer's
  findings and the mutation check's count.
- **Then, one small follow-up PR** (decided 2026-12-09, H2's guide §5 question 1): remove both
  "pending" seams, H1's and H2's, together (it changes the JSON's `status` values). PR *to fill*.
- **Help:** noah reviews and mutation-checks; the explain-back is step 10. **Needs:** nothing.

## 3. H2 `session_latency_interval`: merged in #107
Written by Claude at your request (D16 (a)) on `m9/latency-interval` (2026-12-08) and merged in
#107 on 2026-12-09 (merge commit d5687cb):
`opsreport/interval.py`'s body, the strict-xfail switch removed, the contract tests and those
added with it passing (the guide `docs/learning/m9-latency-interval.md`, "The task" and §4),
reviewed by kenji-ml and noah-evals and mutation-checked. You decided its §5 on 2026-12-09:
no run-time cap yet (a cap decided in M10 with real numbers; moved to M11 as a work cap, ADR 0021 D29), no session floor yet (its k after
the first live run), the "pending H2" seam removed together with H1's in one later PR (step 2).
Nothing is left to ask for or to merge; what is yours is the explain-back.
- **Signal:** the ops report prints beside each p95 of a cell with at least 20 turns its
  interval as "x to y", or "degenerate (zero width)" when both ends are equal; below 20 turns
  "none (n < 20)"; and for a cell where more than 5 % of turns timed out, the p95 and
  its interval both end in "(at least: > 5 % timed out)". Its header says the interval is a
  nominal 95 % one that undercovers at small n, where n is the cell's sessions, not its turns.
  "pending H2" no longer appears (the seam stays in the code, reachable only through a test
  stand-in, until the follow-up PR of step 2 removes it).
- **Record (note):** #107 merged at d5687cb (recorded by maya on 2026-12-09, with its
  fenced-path diff: empty). The explain-back is yours and due (step 10).

## 4. The $0 dry run on `make up` (PR 9 item 2; D17 (b) as plumbing)
What it shows: the span tree, completeness, drops, the turn/row and confirm/audit
reconciliation, and the plumbing of PR 2 and PR 6, on hand-off turns only. **What it cannot
show:** an answer, a reply, a proposal, a confirm or any cost: M7's H1 is a stub, so every
message hands off as an urgent `guard_error` before retrieval or any model call (both businesses
are health types). Most turns therefore end "not as designed": that is the expected plumbing
result, labelled "hand-off turns only".

**Where its numbers go: in PR 9's description only, never in the note** (plan, open question
6). The note says only that it ran, when, at which commit, and links the PR.

### 4a. Preconditions
```bash
cd ~/Developer/vectapilot
git switch main && git pull               # record this commit
df -h /System/Volumes/Data                # stop under 10 GiB free
docker info >/dev/null && echo docker-ok  # "Cannot connect" → docker desktop stop --force; docker desktop start
docker compose -f infra/compose.yaml up -d --wait postgres   # Postgres alone: no migration runs
cd apps/api && uv run alembic current     # expect 0005; anything else: ask diego first
```
- **Signal:** Docker answers; Postgres is healthy; `alembic current` prints `0005`. (After the
  last `make down` Postgres is stopped, so `alembic current` cannot connect without the line
  before it.)
- **Record (PR):** the commit, the date, free disk before.

### 4b. Start the stack and check it is $0
```bash
cd ~/Developer/vectapilot && make up      # build, migrate to head, API healthy
make ps                                    # migrate exited 0; api, postgres, redis healthy
curl -s http://localhost:8000/readyz; echo
cd apps/api && uv run alembic current      # expect 0012 (head)
cd ~/Developer/vectapilot
docker compose -f infra/compose.yaml exec api printenv VECTAPILOT_API_ALLOW_PAID_LLM || echo "unset ($0)"
docker compose -f infra/compose.yaml exec api printenv VECTAPILOT_LLM_PROVIDER || echo "unset (fake)"
docker compose -f infra/compose.yaml exec api printenv VECTAPILOT_EMBEDDINGS_PROVIDER || echo "unset (fake)"
docker compose -f infra/compose.yaml exec api printenv VECTAPILOT_TRACE_STORE      # on
docker compose -f infra/compose.yaml exec api printenv VECTAPILOT_CACHE_CONFIG_DIR || echo "unset (cache off)"
lsof -nP -iTCP:8000 -sTCP:LISTEN          # only Docker's own process listens
```
- **Signal:** `/readyz` ready; head 0012; each of the three provider checks prints "unset"; `trace_store` on;
  no cache folder, so `response_cache` is off for every business (B6), and `redis-cache` (the
  `cache` profile) is not started.
- **Stop** if any provider variable is set or another process listens on 8000.

### 4c. Register both businesses and reset their sandboxes
The reset registers a missing business and reseeds its slots, so every booking slot is free
again (the dataset README, "Bookings use plain slots only"):
```bash
cd ~/Developer/vectapilot/apps/api
VECTAPILOT_ENVIRONMENT=local uv run python -m vectapilot_api.tools sandbox reset --business sunrise-clinic
VECTAPILOT_ENVIRONMENT=local uv run python -m vectapilot_api.tools sandbox reset --business paws-and-co
```
- **Signal:** each prints `sandbox reset: <id>: <n> slots, <n> bookings, ...`.
- **Knowledge base:** today no turn reaches retrieval, so a dry run reads no chunk and needs no
  reindex. After any paid reindex (step 6b) a later dry run that can reach retrieval needs the
  sample ids reindexed with the fake embedder first (D17 (k2); the dataset README, "Knowledge
  base").

### 4d. Run the driver
```bash
cd ~/Developer/vectapilot
make convo-check                           # ok, with the crisis-screen warning (no --crisis here)
date -u +%Y-%m-%dT%H:%M:%SZ                # note the time before the run
make convo-dry-run                         # every session of both businesses, concurrency 1
```
The draft dataset (50 sessions and the 2 format examples) may run dry; only `freeze` and a live
run refuse examples. Output: `evals/reports/tmp/conversations/<UTC>-dry-<business>/` (git-ignored)
with `run.json`, `inputs.jsonl`, `outcomes.jsonl`, `summary.md`, `summary.json`, and the
`trace-join.jsonl` beside them. After each business it prints `Written to <folder>` and
`Latency and cost for this window: <command>` (and, once the tag-latency PR is merged, `Latency
per design tag, before the spans' weekly purge: <command>`).
- **Exit codes:** 0 done · 1 refused · 2 bad arguments · **3** a red-flag turn was answered ·
  **4** another business's sandbox canary in a response (a hard gate). On 3 or 4 stop, keep the
  folder, and tell zara; neither is expected while every turn hands off.
- **Record (PR):** the exit code; from each `summary.md`: sessions, "k of m sent (n planned)",
  per tag "k of m as designed" and what the turns ended in (expected: mostly
  `handoff:guard_error:urgent`), `not_sent`, `limited` and `session_failed` counts.

### 4e. The ops report over each window (before any downgrade)
Run the command the driver printed for each business (as the app role, never the owner URL).
**The report's "Configuration" header is the report process's own reading** (its shell, then
`apps/api/.env`), not the server's: the server stores no settings in rows. So first give the
report the server's five values, then check the header against them:
```bash
cd ~/Developer/vectapilot
for v in VECTAPILOT_RAG_RETRIEVAL_MODE VECTAPILOT_RAG_CONTEXT_K VECTAPILOT_RAG_MIN_SCORE \
         VECTAPILOT_AGENT_ROUTER VECTAPILOT_TRACE_STORE; do
  printf '%s=' "$v"; docker compose -f infra/compose.yaml exec api printenv "$v" || echo "(unset: default)"
done                                       # dry run today: only TRACE_STORE=on is set
cd apps/api
# export each value the server has; for an unset one, its default (vector, 5, 0.3, off, off),
# so a value in apps/api/.env cannot stand in for the server's
export VECTAPILOT_RAG_RETRIEVAL_MODE=vector VECTAPILOT_RAG_CONTEXT_K=5 VECTAPILOT_RAG_MIN_SCORE=0.3 \
       VECTAPILOT_AGENT_ROUTER=off VECTAPILOT_TRACE_STORE=on   # the dry run's server, as compose sets it
# only if apps/api/.env does not set it: the Makefile's local app-role URL
export VECTAPILOT_DATABASE_URL="postgresql+asyncpg://vectapilot_app:${VECTAPILOT_APP_DB_PASSWORD:-vectapilot-app-dev}@127.0.0.1:5432/vectapilot"
uv run python -m vectapilot_api.opsreport report --business sunrise-clinic --since <window_since> --until <as printed>
uv run python -m vectapilot_api.opsreport report --business paws-and-co   --since <window_since> --until <as printed>
```
Output: `evals/reports/tmp/opsreport/<business>/<UTC>/summary.md` and `summary.json`.
- **Check before recording anything:** the line "Configuration (as the report process reads
  it; ...)" in each `summary.md` equals the server's values printed above. On a mismatch, delete
  that report folder, export the right value and run it again; never record or commit a header
  that disagrees with the server. The same header goes into `tag-latency.json` (4f), so this
  check comes first there too.
- **The $0 signal:** under "Cost per business", "Cost-incomplete rows (created in the window)"
  reads `0 of 0`, the "By operation and alias" table has no row, and "KB ingest and reindex"
  reads `$0..., 0 calls`. A row there means a model or embedder was called: stop and read its
  operation and alias before anything else.
- **The intervals (H2, merged in #107):** each latency cell of at least 20 turns prints its
  p95's interval as "x to y" (or "degenerate (zero width)"), below 20 turns "none (n < 20)", and
  a censored cell (more than 5 % timed out) adds "(at least: > 5 % timed out)" to both. On a dry
  run these are intervals over hand-off turns of the fake provider: plumbing, never a latency
  result. "pending H2" anywhere in the output means the code under test is not `main` at d5687cb
  or later: stop and check the checkout.
- **Record (PR):** "Traffic" (complete traces, turns, confirm requests, 429s, untraced counts),
  "k of n turns without a row", "k of m stored turns without a trace", stored drops by reason with
  unit, malformed traces, and the latency table as printed (n, min, median, max; p95 and its
  interval only at n ≥ 20, with any "at least" marker; the interval's header line). Cost per
  conversation says "pending H1" until step 2.

### 4f. Latency per design tag (needs the join PR merged first)
**Skip this step until the join PR (`m9/tag-latency`, #109) is merged:** before that,
`opsreport report` has no `--join` and the driver prints no per-tag command. Then run the second command the driver printed (also printed by `uv run python -m
vectapilot_api.convoeval summarize <run folder>`):
```bash
uv run python -m vectapilot_api.opsreport report --business <id> --since <window_since> \
  --until <ended_at + 1 s> --join <the run's trace-join.jsonl> --tags-out <the run folder>
```
It writes `tag-latency.md` and `tag-latency.json` into the dry run folder (never overwritten; no
id, no message; no cost per tag). A join file from a dry run made before the tag-latency PR has
no `business_id` and is refused as "not a join line": run the driver again after the merge.
Run it in the same shell as 4e, with the server's five values exported (its header is the
report process's reading too).
- **Exit codes:** 0 written · 1 refused or failed · 2 invalid arguments (`--tags-out` without
  `--join` is one). Refused (1) for the `--join` file itself, naming a line number at most: larger
  than its byte limit, not UTF-8, missing or unreadable, no line, a line that is not a join line,
  a line for another business, a line repeating an earlier trace id. Then, before anything is
  written: `--tags-out` outside the
  repository's run folders, a run folder without a readable `run.json`, a run of another
  business, a run that has not finished, a window that does not hold the run's own window (use
  the printed `--since`/`--until`), a `--join` that is not that run's own file, a folder that
  already holds either file, and, last, any id of the rows or the join found in the text.
- **Record (PR):** per tag, lines joined and how each was found (widget turn, confirm request,
  other route, not found), n and sessions, min/median/max, p95 and its interval only at n ≥ 20
  (each tag is a latency cell like the report's, so its interval prints as in 4e, as built on
  `m9/tag-latency`).

### 4g. Plumbing measurements (PR 2 and PR 6; labelled "plumbing, this machine, fake provider")
Metadata only, as the bootstrap superuser (no RLS applies: a size or a count, never an isolation
check):
```bash
cd ~/Developer/vectapilot
docker compose -f infra/compose.yaml exec postgres psql -U vectapilot -d vectapilot -c \
  "SELECT relname, pg_size_pretty(pg_total_relation_size(oid)) FROM pg_class
    WHERE relname IN ('trace_spans','embedding_calls','llm_calls','trace_drops','widget_turns','turn_feedback') ORDER BY 1;"
docker compose -f infra/compose.yaml exec postgres psql -U vectapilot -d vectapilot -c \
  "SELECT business_id, count(*) FILTER (WHERE parent_span_id IS NULL) AS roots, count(*) AS spans
     FROM trace_spans GROUP BY 1 ORDER BY 1;"
du -h ~/Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw
df -h /System/Volumes/Data
```
- **Table sizes** before (right after 4b) and after the run; spans per root (PR 6's open item:
  at how many turns the metrics route's 10,000-row cap refuses `24h`, as arithmetic from this
  ratio, labelled so).
- **The purge, as a count:** `VECTAPILOT_ENVIRONMENT=local uv run python -m vectapilot_api.trace
  purge --business <id> --dry-run` (from `apps/api/`, as the owner). Right after a run nothing has
  expired, so it should count 0 rows; "size after a purge plus `VACUUM`" is then the same as after
  the run, and the downgrade in 4h removes the tables anyway. Record it as such, never as a
  reclaimed size.
- **Open, method needed before it is measured** (no script exists; the driver records no latency
  by design): the sink's added time per widget turn with tracing on vs off, at concurrency 1 and
  above 1; and PR 6's parse re-timing at the row cap (decision (b) of 2026-12-08). diego proposes
  the method in this PR before the run (a proposal, then your yes); until then both stay "not
  measured".
- **Record (PR):** each value with the machine (`sw_vers -productVersion`, chip, memory), the
  commit, n and "plumbing, not a system result".

### 4h. Back to 0005
```bash
cd ~/Developer/vectapilot
docker compose -f infra/compose.yaml stop api          # nothing may use the M8/M9 tables while they go
cd apps/api && uv run alembic downgrade 0005           # as the owner (apps/api/.env)
uv run alembic current                                  # expect 0005
cd ~/Developer/vectapilot && make down                  # keeps the volume; no --volumes, no prune
df -h /System/Volumes/Data
```
The downgrade also removes the run's hand-offs from the staff queue (so `export-candidates` can
never see scenario text) and its traces. The dry folders under `evals/reports/tmp/` stay
(git-ignored; delete them when the PR is written).
- **Signal:** `alembic current` prints `0005`. **Record (PR):** the date and free disk after.
- **Help:** noah (driver, report), diego (stack, migrations, plumbing method), sofia (disk,
  Docker).

## 5. Review and freeze the scenarios (yours, D23 (a); PR 5's open question 1)
The full procedure is the dataset README's "Review and freeze"
(`evals/datasets/conversations/v0.1/README.md`); in short:
1. **Read every session** (50: sunrise-clinic 27, en 22 + hi 5; paws-and-co 23, en). The five hi
   sessions ideally with a native speaker. List ids and tags with
   `uv run python -m vectapilot_api.convoeval report` (without `--counts`).
2. Add `"shesha"` to `reviewed_by` of each session kept; delete the two `example-…` lines.
3. **Write the crisis list outside every git working copy** (not in this repository, not in
   another clone or worktree, not behind a link into one), as
   `{"written_by": "shesha", "synthetic": true, "terms": ["…"]}` (1–500 terms). Agents never
   write or read it.
4. `make convo-check`, then
   `uv run python -m vectapilot_api.convoeval check --crisis <FILE>` until it prints `ok`. Read
   every warning; the intents training-row warning is a count only, and nobody bisects it.
5. **Freeze only after support_qa's questions and the intents eval rows exist** (kenji 4), or
   name each empty screen on purpose:
   ```bash
   uv run python -m vectapilot_api.convoeval freeze --crisis <FILE> --probe <FILE>
   # or, said explicitly and recorded in freeze.json:
   uv run python -m vectapilot_api.convoeval freeze --crisis <FILE> --without-probe \
     [--allow-empty-screen support_qa] [--allow-empty-screen intents]
   ```
   Refused while `check` has a problem, below the minimums, with an example left, an unreviewed
   session, without `--crisis`, an empty screen not named, or neither probe flag. Once per
   version: a changed session after it is v0.2.
6. Review the diff and commit `manifest.json`, `scenarios.jsonl` and `freeze.json` together, in
   their own PR.
- **Signal:** `stage: frozen` in the manifest; `make convo-check` prints `ok` (with "not
  re-compared" for the crisis list, which agents never pass).
- **Record (note):** the freeze's date, commit and `scenarios.jsonl` sha256; which screens were
  frozen empty; probe or `--without-probe`; `train_rows_matched` as a count.
- **Also answer** PR 5's open questions 3–7 (step 9). **Help:** noah (tools), zara (safety
  content), kenji (screens), ananya (corpus).

## 6. Live runs (yours alone; PR 9 item 3; D17 (a) and (k2))
**Not before all of these hold:** M7 H1, M5 H1 and M4 H1 merged and `agent_router = on` (D17 (a);
before that a live run makes no paid call and measures hand-off turns only, never compared with
§6); the scenarios frozen (step 5); H2 merged (met: #107, d5687cb), so the run's report prints
intervals; the tag-latency PR merged (kenji 5's gate); no M2/M3 live run
or `evalrun latency` in progress; the paid-stack procedure below written and reviewed.

**Money (arithmetic, not a measurement):** M9's ceiling is $2.00 for everything paid, the (k2)
reindex included; each run ≤ $1.00 under its typed cap. D17's assumed $0.02 per session × 50
sessions = $1.00 (27 × $0.02 = $0.54 and 23 × $0.02 = $0.46). The reindex's cost is computed from
the corpus on the day, never assumed. M7's day budget bounds the guarded routes' model calls per
business ($0.50 by default); **query embeddings are not budgeted**, so the typed cap records the
ceiling the runbook sets rather than enforcing it.

**The ceiling rule** (only arithmetic keeps M9 inside $2.00, since no cap limits query
embeddings): before each paid step,
`every reindex so far (each one's "KB ingest and reindex" cost) + every live run's typed cap so far
(each --again repeat included) + this step's cap or bound ≤ $2.00`. Keep the running total as a
table in the note (step, date, cap or bound, cost from the ops report) and add each line before
the next paid step. Two runs at $1.00 each leave nothing for the reindex: type caps that leave
room for it.

### 6a. The paid stack: **open, a procedure to write first** (diego; your yes)
Nothing in the repository starts the API with paid providers today: `infra/compose.yaml` holds
no key and no provider setting, and the driver cannot see the server's configuration. Before the
first live run diego writes the procedure as a reviewed addition to this file. **[proposal, not
decided]:** a compose override in a temporary folder outside the repository (the M8 close-out's
`mktemp -d` pattern) that sets `VECTAPILOT_LLM_PROVIDER`, `VECTAPILOT_EMBEDDINGS_PROVIDER`,
`VECTAPILOT_API_ALLOW_PAID_LLM` and `VECTAPILOT_AGENT_ROUTER`, and passes
`VECTAPILOT_ANTHROPIC_API_KEY` and `VECTAPILOT_VOYAGE_API_KEY` by name only from your shell (no
value in any file), started from a terminal no agent can read; restored and checked the way M8's
guards-off window was (`printenv ... || echo unset`), then the override folder removed.

### 6b. The (k2) reindex of the sample ids (before the live runs, documented)
**Not once for good:** a dry run after the reindex needs the fake embedder's reindex of the same
ids first (a business's chunks carry one embedding model), and a live run after such a dry run
needs this paid reindex **again, counted again** in the ceiling rule above (the dataset README,
"Knowledge base: D17 (k2)"). So run no dry run between this step and the live runs.
1. **Check the sample ids hold chunks** (counts only):
   ```bash
   docker compose -f infra/compose.yaml exec postgres psql -U vectapilot -d vectapilot -c \
     "SELECT business_id, embedding_model, count(*) FROM chunks
       WHERE business_id IN ('sunrise-clinic','paws-and-co') GROUP BY 1,2 ORDER BY 1,2;"
   ```
   **Open:** if they hold none, the corpus must be ingested first, and there is no script that
   ingests `data/sample/<id>/manifest.json` through `POST /v1/kb/documents` today (ananya; a
   proposal and your yes before it is built). The method for a cost bound before the reindex is
   open too (ananya).
2. On the paid stack (6a), per business:
   ```bash
   curl -sS -X POST http://localhost:8000/v1/kb/reindex -H "X-Business-Id: sunrise-clinic"; echo
   curl -sS -X POST http://localhost:8000/v1/kb/reindex -H "X-Business-Id: paws-and-co"; echo
   ```
   Each returns `embedding_model`, `dimension` and `chunks_reindexed`.
3. Nothing else ingests into those ids until the live run is done.
- **Record (note):** date, commit, embedder and model, chunks reindexed per business, and the
  cost from the ops report's "KB ingest and reindex" line (run it over the reindex's window
  before any downgrade, with 4e's exports and check), and add it to the running total.

### 6c. One live run per business
Reset both sandboxes (4c) first. Then, from `apps/api/`, per business:
```bash
VECTAPILOT_ENVIRONMENT=local uv run python -m vectapilot_api.convoeval run --live \
  --max-usd <≤ 1.00> --business sunrise-clinic
```
The cap is typed again at a terminal. Refused without a cap, above $1.00, for any folder but the
default dataset, unless frozen, with an example left, with uncommitted changes, or for a version,
business and driver configuration already in the ledger unless `--again "<reason>"`. The run
writes `evals/reports/conversations/live-runs.jsonl` (the ledger, after the warm-up, before the
first session) and `evals/reports/conversations/v0.1/<UTC>-live-<business>/` (committed:
aggregates and scenario ids only); its `trace-join.jsonl` goes to the git-ignored
`evals/reports/tmp/conversations/`.
- **Signal:** exit 0; the summary's status. Exit 3 or 4: stop, keep everything, tell zara.

### 6d. Reports, before the downgrade and the weekly purge
For each business, the two commands the run printed: the ops report (4e) over its window, then
the per-tag command (4f) with `--join <root>/evals/reports/tmp/conversations/<run>.trace-join.jsonl
--tags-out <root>/evals/reports/conversations/v0.1/<run>`. Commit the run folders (with
`tag-latency.md` and `tag-latency.json`) and the ledger line together.
- **Configuration first:** export the paid server's five values as in 4e (at least
  `VECTAPILOT_AGENT_ROUTER=on`, `VECTAPILOT_TRACE_STORE=on`, and any `rag_*` value 6a sets), and
  compare each `summary.md`'s "Configuration" line with the server's `printenv` before anything
  is recorded or committed: `tag-latency.json` carries the same header into the committed run
  folder.
- **Record (note):** everything step 8's live tables ask for, each with commit, catalog and
  prompt versions, router artifact, configuration, machine and network.

### 6e. Restore
Take the stack off the paid configuration as 6a says, check it, then 4h (back to 0005). The
downgrade removes the run's hand-offs; if you keep the stack up instead, resolve each scenario
hand-off **without a label** (kenji 13).

## 7. PR 8a (diego; noah) — after M3's last live answer run
The gateway's own record sink, `cache_error`, the public read-only `LLMGateway.cache` property
(the plan's "PR 8a"). It changes `gateway/`, so it waits for M3's window to close. Under D18 (a)
it stays M9's pending note until then. **Record (note):** its status on the close-out date.

## 8. The note (PR 9 item 4)
`docs/notes/m9-what-i-measured.md` (skeleton prepared). Fill the slots from steps 1, 2, 3, 5
and 6 only; step 4's numbers stay in this PR's description (question 6). The conclusions and
"what I would change" are yours.

## 9. Open follow-ups to decide (proposals, each yours)
1. **Crashed widget turns are untraced** (PR 3, decided 2026-12-08: "PR 9 or M10"): whether
   untraced app errors are counted per business (for example in `trace_drops`), which touches
   PR 2's write path and a migration after 0012. maya's proposal: M10, with a `known_gap` line in
   the note.
2. **zara M1, a local-only server route** (PR 5 open question 3): a route that lets the driver
   refuse a paid or non-local server; an API PR. Proposal: decide before step 6, since 6a makes
   the server paid.
3. **`export-candidates` leaves out run windows** (kenji 13, PR 5 open question 6): an M8 CLI
   follow-up; meanwhile 4h's and 6e's downgrade or label-free resolution covers it.
4. **M10: one per-business `RetentionFor`** on `app.state`, read by both the trace writer and the
   metrics route (PR 6 (e)).
5. PR 5's open questions 4 (keep the `abstain` tag and the design target), 5 (Telugu in v0.2
   after D6's reviewer) and 7 (the `--crisis` working-copy refusal, already built).
6. PR 6's follow-up: pin M8's `REASONS` words to `HandoffReason` in the fixture guard (noah 5);
   done: merged in #108 (3811e65; shesha 2026-12-09: the safety reasons' words stay pinned,
   `isReason` stays in `widget/api/types.ts`).
7. `DRIVER_VERSION` is `convo-driver.3` since the join lines gained `business_id`: bumped in
   #109 (decided by shesha 2026-12-09), so nothing is left to decide here.
8. **H2's deferred decisions** (its guide's §5, decided 2026-12-09; recorded here so they are not
   lost, nothing to decide now): a run-time cap for the bootstrap on large cells, decided in M10
   with real numbers (moved to M11 as a work cap, ADR 0021 D29); a session floor for the interval and its k, after the first live run (step
   6); the "pending H2" seam, removed with H1's in one small PR after step 2.

## 10. Explain-backs, the M9 study PDF, the quiz (PR 9 item 5)
Explain without notes, then check against the source:
- **H1** (`opsreport/conversation.py`, the guide's §2): why `Decimal`; what a lower bound is and
  what makes a total one ("k of n cost-incomplete"); why a missing row is not $0; why the
  maybe-billed embedding rows are an upper-bound line beside the total, never inside it; why a
  confirm, a cache hit or a budget refusal is $0 but still counted.
- **H2** (written by Claude, merged in #107; your explain-back is due; `opsreport/interval.py`,
  its guide's §1 and §3): why the bootstrap resamples sessions, not turns; why the statistic is a
  `Fraction`; why it undercovers at small n (n: sessions, not turns) and what "degenerate"
  means; why no p95 below 20 turns; why a censored cell's interval says "at least" too.
- **O3, tracing fails open:** the per-request buffer and bounded queue; why the writer has its
  own one-connection engine (an urgent hand-off must never wait for a span); `emit` and
  `handleError`; why tracing is the one thing that fails open while guards fail closed.
- **O4, wrap, never edit:** wrappers only when `trace_store = on`, `unwrap()`, why no wrapper
  around the confirm service, and why timeouts are read from the row, then the `turn` span, then
  `agent_turn`, never from a wrapper's status.
- **O9, honest latency:** the unit (server-side, received → last byte), the cells, why answer
  turns split by outcome and abstain reason (a below-threshold abstention is as fast as a
  hand-off), why the router's fail-closed hand-offs sit beside its cell, the 5 % timeout rule,
  429s beside.
- **O10, honest cost:** `Decimal`; embedding cost by the answering model through the catalog with
  `evalrun`'s formula; `token_estimate` as an upper bound; the KB line outside cost per
  conversation; the guard's `settled_micro_usd` as a cross-check only.
- **Study PDF:** maya prepares the M9 questions-and-answers PDF on request (as for earlier
  segments); the quiz follows it.

## Done when
"How we will know M9 worked" holds for the core (steps 1 and 4), ADR 0020 is accepted and built,
the note is complete for what was run, and the site shows M9 with its pending note. The note
appears once M9 is a done card: `Roadmap.tsx` shows a `pending` note only on done cards, so it
becomes visible when M10's planning PR moves `currentMilestone` past M9. H1, the freeze, the
live runs and PR 8a (and the join PR until it merges) are pending until they land,
never "done".
