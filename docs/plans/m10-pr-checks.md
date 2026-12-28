# M10 — acceptance checks per PR

> **Status: planned 2026-12-09, decided 2026-12-09 by shesha (D1–D36 each as recommended, with
> its recommended sub-choices; D1 (a) on the plan's conditions; D31's hosting ceiling left to
> shesha's separate billing account and not recorded here; Q4b and Q4c moved to M11; the other
> open questions stay open: "Decided 2026-12-09 (shesha)" below).**
> Drafted by maya on `m10/plan` (from `main` at a2ba2bd) in lean mode, from four read-only inputs
> of 2026-12-09 ("Review notes", round 1): a sweep of every M10 commitment and deferral in the
> repository, sofia-frontend's deploy targets, noah-evals' CI eval-gate targets and
> diego-backend's production-readiness targets. Round 2, the same day: read-only reviews by
> zara-safety, leo-agents, noah-evals and sofia-frontend, applied or rejected with a reason
> ("Review notes"). Round 3, the same day: read-only reviews by ananya-rag (retrieval and
> ingestion on a deployed stack) and kenji-ml (H1, H2, D23), applied or rejected with a reason.
> Reviewed by zara-safety, leo-agents, noah-evals, sofia-frontend, ananya-rag and kenji-ml.
> [ADR 0021](../adr/0021-deploy-and-ci-evals.md) is accepted (2026-12-09).
> M1–M9's live runs and shesha's H1s are pending. M9 is code complete except H1 and PR 8a
> (`docs/plans/m9-close-out.md`). The `ci/api-shards` change (the `api` job in 4 shards plus a
> combining job, decided by shesha 2026-12-09) is in flight and has no commit yet; this plan fits
> the layout as described, not as built.

"PR 0–17" and "PR A" are plan step numbers, not GitHub pull-request numbers. Each PR copies its
section into its own acceptance check. Tags: **[Dn]** = follows decision Dn as decided ·
**[proposal]** = routine, applied unless its PR's review or shesha changes it · **[carried]** =
from the named earlier plan, ADR or business-context section · **[quote]** = a price, limit or
behaviour quoted from the named URL on the named date, not measured by us · **[to verify]** =
not read yet; read on the day before it is relied on (rule 7). No number in this file is a
result (rule 3); arithmetic is labelled as arithmetic.

## What M10 delivers (as decided 2026-12-09)
The roadmap's "Deploy + CI evals: one-command deploy and a regression gate"
(`apps/web/src/data/roadmap.ts`; owners sofia-frontend and noah-evals), in three tracks.

**Track 1 — the CI regression gate, all $0** [D21–D26]:
1. A sharded `api` job whose gates run once, in the combining job: canary, red-team and parity
   over every shard's JUnit report ("suite ran as listed"), coverage over the combined
   `.coverage` data. It fails closed when a shard is missing, skipped or ran a test twice
   (PR A, in flight; one script owns the completeness check, PR A's or PR 2's).
2. A versioned thresholds file with a source on every entry, ratchets for the $0 suites, and a
   check that refuses a loosened threshold, in the file or in a gate script's constants, without
   a dated decision (PR 1).
3. Committed live runs re-scored on every PR, and a "live eval needed" notice when a path that
   run measured changes after it (a path map per dataset; PR 3).
4. A release check with two levels: `demo` (M10's synthetic deploy: the $0 tier only) and
   `pilot` (M11's go-live: every hard gate measured from its named source, not stale, nothing
   pending, and shesha's review of the safety cases). At M10's close `pilot` reads "no
   baseline" and is blocked: that is the honest state (PR 4).

**Track 2 — production readiness of the API** [D3, D9–D20]:
5. A `staging` environment beside `production`, both refused by every local-only path, with
   the production refusals extended to both; staging is $0 by construction (fake providers
   required, the paid opt-in refused) and production refuses any enabled tool (PR 5, D34).
6. Hardening owed "before" or "at the latest" in M10: the SCRAM verifier, image digests, Redis
   TLS and ACL, explicit pools, `statement_timeout` (PR 6).
7. A database preflight and a startup schema check, so a deploy against the wrong Postgres,
   pgvector, locale or roles fails before traffic moves (PR 7).
8. Owner operations that work on a deployed stack: register a business, load its knowledge
   base, onboard staff, purge, each with an audit row, run from shesha's machine or as one-off
   tasks per D11 (PR 8, PR 11).
9. Separate origins for the widget and the staff dashboard (ADR 0019's hard M10 requirement;
   two apps per environment under D1 (a)) and a staff idle timeout (PR 9).
10. Spend and write controls built and off: per-business budgets from configuration, a
    budgeted embedder, a per-business paid-calls switch and a per-business tool-writes switch
    (PR 10).

**Track 3 — one-command deploy** [D1, D2, D4–D8, D20, D35]:
11. One deploy image (code, configuration and UI builds) built by CI on every PR, pushed by
    commit SHA on `main`, deployed by digest; the deploy workflow never builds, and production
    promotes the digest staging smoke-tested (PR 13, PR 14).
12. `make deploy ENV=staging|production`, `make plan-deploy` (repository-only checks, the
    agent-safe dry run) and `make rollback`, wrapping a GitHub Actions workflow that runs only
    from `main` and refuses any SHA not green there (PR 14), a $0 smoke run against the
    deployed stack (PR 15) and a runbook (PR 16). Agents never start, approve or rerun it (D35).
13. One staging stack in an India region, synthetic businesses, fake providers, $0 of model
    money, running only while shesha uses it, deployed for the first time by shesha (PR 17).

**Not in M10** (each with its reason in the ledger below): any paid model call in CI or on a
server; a paid provider on staging (refused at startup, PR 5); a provider key in GitHub; real
customer data (Q4c); a production stack serving answers; tools against the sandbox on
production (D34); the router on a deployed stack (the image carries no pinned router artifact;
ledger L6); the MCP server on a deployed stack (not in the image; ADR 0019 decision 9 stands);
a second region (Q4b); an LLM judge; an OTLP exporter, `traceresponse` or an external error
tracker; prompt caching; the response cache switched on; client-side latency; a custom domain
(recommended for M11).

## How we will know M10 worked (PR 17)
**At $0 (CI, `make plan-deploy`, the staging stack; every item is a test, a recorded count or a
dated log line):**
- **Sharded gates fail closed:** dropping one shard's report, duplicating a test id, skipping a
  shard (`if:` false), skipping a canary test or a missing eval-gate verdict each turns the
  combining job red (red proofs on PR A and PR 2). Two consecutive green full runs before any
  required-check change (none under D24 (a): the combining job keeps the required name).
- **Thresholds cannot loosen quietly:** a loosened entry without a dated decision, an entry
  without a source, a percentage instead of a fraction or a count, a ratchet moving the wrong
  way, and a lowered or widened gate constant (`MIN_PERCENT`, an added `STANDIN_MISSES` entry, a
  new pending reason) each fail (PR 1). Every Tier 1 entry reads `no_baseline`.
- **Re-scoring is byte-identical:** each committed live run folder re-summarizes to the same
  `summary.*`; a mutated stored value fails (fixture run folder, PR 3). Today there are 0
  committed live runs, and the gate says so.
- **Deployed environments refuse what local allows:** a table-driven test shows `staging` and
  `production` absent from every local-only allowlist, except the one named exception
  (`SANDBOX_RESET_ENVIRONMENTS`, D11); no `"production"` literal outside `config.py`; the eval
  and driver deny-lists are allowlists; staging refuses a paid provider and the paid opt-in;
  production refuses an enabled tool (PR 5).
- **The deploy refuses** (PR 14 red proofs): a workflow run from any ref but `main`, a SHA not
  on `main`, a required check that is red, missing, or not from `ci.yml`'s push run on `main`, a
  failed eval gate, a normal deploy whose database revision is not in the image's history, a
  rollback across a migration not marked "safe with the previous release", production with a
  digest that has not passed staging's smoke run, any `--live` flag. `make plan-deploy` checks
  the repository side of the same table (no network, no credentials).
- **Isolation (hard gate, unchanged):** the canary suite covers every new table (`owner_audit`,
  any purge-role grant), and the smoke run's cross-business probe gets a refusal from the
  deployed stack. Zero leaks.
- **The deployed stack is what CI tested:** the digest deployed equals the one CI pushed for
  that SHA on `main`; the preflight's lines (server major, installed pgvector version, the
  text-search probe and the recorded locale fields, role attributes including the owner's
  `rolbypassrls`, FORCE on every `business_id` table, the database marker) are recorded for
  staging, and a `local` command pointed at staging's database refuses (PR 5's marker).
- **Recovery is measured, not claimed:** one rollback drill (deploy N+1 with an expand-only
  migration, then roll back to N) and one restore drill (point-in-time recovery to a new node) on
  staging, each timed and recorded with its date, commit and platform (D20). These are plumbing
  measurements on one platform, labelled so.
- **The smoke run on staging** (PR 15): `/healthz`, `/readyz`, the widget and staff headers
  (CSP, `frame-ancestors`, COOP, `Cache-Control: no-store`), widget and staff origins that
  differ in host, staff routes answering 404 on the widget host, authenticated responses not
  served from the platform's CDN cache, a cross-business refusal, and one frozen red-flag message
  per sample business giving an urgent hand-off. Until M7's H1 lands it passes **because the
  screen fails closed**, and its output says so.

**Not measured in M10, and said so wherever M10 is described:** model quality, latency of real
answers, cost per conversation (the staging stack makes no paid call), safety recall on the
frozen set (113 of 139 red-team cases are pending M7's H1: noah's $0 count, 2026-12-09), zero
unconfirmed writes on a deployed stack (tools and confirm are unreachable on staging: both
sample businesses are health types and the router is off, so every turn hands off as
`safety_floor_off` before any tool), and anything about real users. Also not measured
(round 3):
- **Retrieval on a deployed stack** (ananya m5): the knowledge base is ingested on staging but
  never read (every turn hands off first); PR 7's text-search probe is the only text-search
  check on the target. Exact-search latency exists only from local Docker (ADR 0008,
  2026-11-02); its revisit trigger (p95 above 300 ms, or more than 10,000 chunks per business)
  is unmeasured on the target hardware, and on a shared cluster the total chunk count may
  matter as well as the count per business (the vector search scans `chunks` sequentially).
  `evalrun latency` stays refused on staging (PR 5).
- **Per-business verdicts at the datasets' minimum sizes** (kenji M7, arithmetic from the
  manifests' minimums, "about" because splits are by unit): `RATE_MIN_N` is 10 per business
  (`evalrun/report.py`), but the test split per business is about 4–5 for support_qa (15 × 30 %),
  about 7–8 for tool_calls and 6 documents for doc_extraction, so every per-business target
  reads "no verdict". About 34 questions per business would give support_qa test n = 10.
  "Shown at 95 %" with every item passing needs n/(n+z²) ≥ target: n ≥ 35 for a 90 % target,
  n ≥ 73 for 95 %. Ledger N1 and open question 9.

**§6's metrics in M10** (the note repeats this table; "no" means no number is reported):

| §6 metric | Measured in M10 | What M10 adds | What blocks it | First milestone |
|---|---|---|---|---|
| Cross-business leaks (gate) | yes, canary suite ($0), new tables included, plus a probe on staging | the probe | — | M2, extended |
| Safety-escalation recall (gate) | not shown: the G, H and J hard cases wait on M7 H1 (the count from the gate's output at the close-out commit); `pilot` requires them run | the release check's `pilot` rule and its source table (PR 4) | M7 H1, M5 H1 (the real loop), shesha's review of the cases (D21) | M7 (CI), M11 (live) |
| Web-chat latency p95 < 6 s | no (staging hands off at $0) | a deployed stack to measure on | H1s, router, a paid key on a server (D4) | M11 |
| Cost per conversation < $0.02 | no | budgets and a kill switch, built off | as above | M11 |
| Everything else in §6 | no | none | as M9's table | as M9's table |

- shesha's H1 and explain-backs, the M10 study PDF.

## Rules R1–R14 (decided with this plan, 2026-12-09; tests in PR 1–16 pin them)
- **R1 — No provider key in GitHub, CI or the repository, ever.** CI evals use fake providers.
  GitHub [quote, https://docs.github.com/en/actions/reference/security/secure-use, read
  2026-12-09, noah]: "Any user with write access to your repository has read access to all
  secrets configured in your repository." Agents push branches, so a key in Actions secrets would
  break ADR 0007. No workflow uses `pull_request_target`, or `workflow_run` with secrets (a
  static test, PR 14); fork pull requests need approval (shesha's setting).
- **R2 — Agents never deploy anything, never approve or rerun a deployment, never read a
  platform secret, never start a paid call.** They may write the workflow, image stage, Makefile
  targets, `plan-deploy`, scripts, tests and docs, and run `make plan-deploy` (repository-only:
  no network, no credentials). Agents run `gh` with shesha's login, so a required reviewer is
  not a control against an agent: the controls are D35's (deny rules in Claude Code's
  permissions, a `main`-only Environment, later a separate agent token). Platform command-line
  tools (`doctl`, `gcloud`, `aws`) are never logged in on a machine or shell where agents run.
- **R3 — One digest from CI to staging to production.** Built by `ci.yml` (the deploy target
  on every PR; pushed, tagged by commit SHA, on `main` only); the deploy workflow resolves that
  digest and never builds; production promotes the digest staging smoke-tested; never built on
  the laptop (the disk, sofia risk 12).
- **R4 — Migrations are forward-only and expand/contract.** Each migration PR states "safe with
  the previous release: yes/no", covering the shape of `pending_actions.arguments` and any
  `tools.json` change too (an action proposed under release N may be confirmed under N+1); a
  "no" needs a two-step release. Never `alembic downgrade` on a deployed database (0012's
  downgrade drops the trace store). A rollback runs the release task in rollback mode (PR 14).
- **R5 — On deployed environments, the owner URL lives only in the release task and in owner
  commands** (D11). The API refuses to start if `VECTAPILOT_MIGRATION_DATABASE_URL` is in its
  environment (diego: platforms often inject a database URL into every service). The release
  task gets both the owner and the app URL as job-scoped variables (`db_provision.py:39-51`
  reads both); services get the app URL only, and the managed database is never bound to a
  service (a DigitalOcean binding injects "the public connection string": sofia's quote). The
  existing per-connection role check (`db.py:79-93`, `:243-262`: no superuser, BYPASSRLS or
  table-owning role) is the runtime backstop. CI's `api` job keeps its job-level owner URL.
- **R6 — Deployed environments are named in one set.** `DEPLOYED_ENVIRONMENTS = {"staging",
  "production"}`; no `== "production"` outside `config.py`; every local-only path stays an
  allowlist.
- **R7 — Refusals name settings, never values** (house rule, carried from M7 and M8).
- **R8 — Dry-run numbers never feed a threshold** (ADR 0013): fake-embedder and canned-answer
  numbers test plumbing only.
- **R9 — A threshold loosens only with a dated decision entry**, checked against the base
  commit; the human merge is still the real control. The gate scripts, their constants and the
  thresholds file are under the pull request's own control, so the job summary prints "gate
  files changed" with the list, and a CODEOWNERS entry marks them [proposal].
- **R10 — M3's window holds.** No change to `gateway/models.toml`, `PROMPT_VERSION`,
  `answer/prompt.py`, the gateway's code or output path, `/v1/answer`; no `make reset-db` or
  volume prune; new code stays outside `evalrun`, `evalset` and the other fenced paths (M9 O6).
- **R11 — Synthetic data only on every deployed stack** until Q4c is answered and M9 D22's
  release blocker (masking at rest for pending actions and tickets) is cleared. Staging is
  public, so this is a rule for us, not a guarantee: anyone may type real personal data into its
  widget. Hence staging shows a "demo: do not enter personal information" banner, runs only
  while shesha uses it, has its hand-offs and extractions purged after each demo or drill
  (ananya m4: the admin upload route is reachable on staging), and refuses `staff
  export-candidates` (D5, D11).
- **R12 — Every new table** has `business_id` first in its keys, FORCE RLS, least grants and a
  canary entry (ADR 0004, 0009).
- **R13 — Say which tier a claim comes from.** Gate output, the deploy summary and the site say
  "$0 tier; no live baseline" while that is true; a hand-off-only demo says it hands off.
- **R14 — Settings and accounts are shesha's** (CLAUDE.md rule 1): required checks, GitHub
  Environments, reviewers, cloud accounts, billing, DNS, secrets.

## Facts this plan relies on (checked 2026-12-09 on `m10/plan` at a2ba2bd)
**Code (read by diego and sofia; spot-checked by maya):**
- `Environment = Literal["local", "test", "ci", "production"]` (`config.py:19`): no `staging`.
  Production refuses `llm_provider = fake` (`config.py:579`) and `embeddings_provider = fake`
  (`:684`), so a production-valued stack cannot run at $0. `== "production"` appears at
  `config.py:579`, `:621`, `:684`, `:802` and as a deny-list in `evalrun/harness.py:865`,
  `evalrun/cli.py:900`, `intenteval/harness.py:192`. `api_allow_paid_llm` (`config.py:223`,
  default false) is the API's startup opt-in to any paid provider: `create_app` refuses a
  provider other than the fake while it is false. Nothing today *requires* fake on any
  environment.
- Production requires an https `public_origin` (`config.py:622`); one `public_origin` exists
  today, but separate staff and widget origins are a hard M10 requirement (ADR 0019 "Revisit
  when", D12 (b)).
- No production path registers a business or loads a knowledge base: `/v1/kb/documents` and
  `/v1/kb/reindex` are header routes (refused outside local, test and ci); the only `INSERT INTO
  businesses` are the sandbox reset and the eval harness (diego).
- The staff CLI (`staff/cli.py:80`), the trace purge (`trace/purge.py:42`), the extraction purge
  and the sandbox (`tools/sandbox.py:46`, `SANDBOX_ENVIRONMENTS`) accept only local, test and ci;
  `tooleval` reuses `SANDBOX_ENVIRONMENTS` (`tooleval/harness.py:61,177`). `opsreport` has no
  environment gate (it refuses an owner URL only). The MCP server refuses any environment
  outside `HEADER_ENVIRONMENTS` and a default one (`packages/mcp_server/src/vectapilot_mcp/startup.py:83-88`)
  (leo).
- **Tools** (leo): the sandbox is the only tool backend; every write goes to `sandbox_bookings`
  and `sandbox_tickets`; "future" is measured against a frozen `sandbox_date`, never the clock
  (`tools/spec.py:18-21`); `ToolsConfig` refuses `synthetic: false` (`tools/config.py:190-195`).
  A business without `tools.json` hands off as `not_configured` before W11 or the router
  (`agent/service.py:257`). Confirm idempotency lives in Postgres (row lock, `UNIQUE
  (business_id, action_id)`), so it holds across instances. `action_lifetime_seconds` defaults
  to 900 (`config.py:284`).
- **Login links** (zara): only the SHA-256 of a token is stored (`auth/tokens.py`), so a hash
  in a log or task argument is not a credential.
- **Limits** (zara): `session_limit_business_per_minute = 60` per business (`config.py:428`,
  a placeholder) is the only brake on session creation; red-flag messages skip the limiter (the
  `widget/messages.py` docstring); the limits and the budget are placeholders
  (`config.py:374-389`). The log-masking probe warns when H2 is a stub (`log.py:64-67`).
- While the guard self-test reports `MATCHER_UNAVAILABLE` (M7 H1 pending), `create_app` only
  logs a warning; every guarded message hands off.
- `db_provision.py` still sends `ALTER ROLE … PASSWORD %L` (the SCRAM verifier owed "before
  M10", m2-pr-checks.md:56). `infra/compose.yaml` uses tags (`pgvector/pgvector:pg18`,
  `redis:8-alpine`), not digests (owed "at the latest" with M10's hardening).
- SQLAlchemy defaults are implicit: `pool_size=5`, `max_overflow=10`, `timeout=30.0` (SQLAlchemy
  2.1.4 `pool/impl.py:75-77`); the trace writer adds one connection, so up to 16 app-role
  connections per process (arithmetic). redis-py 8.1.0 defaults to `max_connections or 100`.
  No `statement_timeout` for the app role (M9 D19 (b) left it to M10).
- uvicorn 0.54.0 defaults: `proxy_headers=True`, `forwarded_allow_ips` `"127.0.0.1,::1"`,
  `timeout_graceful_shutdown=None`. The app never reads the client IP today, so IP limits need
  either the platform's edge or an in-app limiter (D19). FastAPI's `/docs` and `/openapi.json`
  are on.
- The 60 s router-plus-turn bound assumes common proxy idle timeouts; "M10 picks the real proxy,
  revisit then" (`config.py:30-32`). A `rag` route under `agent_router = on` can take about
  151 s on `/v1/agent` (that docstring's arithmetic), but `/v1/agent` is a header route that
  deployed stacks refuse (`business.py:24,38`); the deployed customer route is
  `/v1/widget/messages`, bounded by `widget_turn_bound_seconds` (default 60, at most 120,
  `config.py:447`) (sofia).
- The limiter uses Lua (`register_script`, EVALSHA); the cache store's startup check calls
  `CONFIG GET maxmemory*`. Budget counters live in Redis: "a Redis recreate zeroes every counter
  and the day's budget" (`guards/limits.py`). The daily budget is one value applied to each
  business (`guard_budget_usd_per_business_per_day`, `config.py:384`).
- On a deployed stack, `/v1/answer` and `/v1/kb/search` are header routes and refused
  (`answer/router.py:87`, `retrieval/router.py:149`); the widget's `rag` answers under
  `agent_router = on` already use a guarded `AnswerService` with a `BudgetedGateway` (the
  `create_app` docstring) (zara).
- Under FORCE RLS a non-superuser owner without BYPASSRLS backfills only the visible business
  and skips the rest silently (`tests/test_migrations.py:473-510`). Locally and in CI the owner is
  the bootstrap superuser (ADR 0009 "Limit").
- The image (`apps/api/Dockerfile`) has neither the UI build nor the configuration folders
  (`data/sandbox`, `data/extraction`, `data/safety`, `data/widget`, the sample manifests);
  compose bind-mounts them.
- CI today: four required jobs (`api (lint, types, tests)`, `api image (docker build)`, `web
  (lint, build)`, `mcp (lint, types, tests)`); `web e2e` is not required. The `api` job runs
  three gates over one `$RUNNER_TEMP/pytest.xml` (canary, red-team, parity) and the coverage gate
  over `.coverage`; `tests/test_redteam_gate.py:585` and `tests/test_parity_gate.py:586` pin
  text in `ci.yml`. The `api image` job builds the `apps/api` context and never pushes.
  `concurrency` is `ci-${{ github.ref }}` with `cancel-in-progress: true` (`ci.yml:15-17`), so a
  quick second merge cancels the first `main` run. No workflow uses `upload-artifact` or
  `download-artifact` yet. `ci.yml` runs on `pull_request` with `contents: read`.
- The image's `.dockerignore` is `apps/api/.dockerignore`; a build from the repository root
  would not use it (zara).
- **Added in round 3 (ananya, kenji; spot-checked by maya):**
  - Every environment refusal (staff CLI `STAFF_CLI_ENVIRONMENTS`, `staff/cli.py:80`; the
    purges; the sandbox reset; `evalrun`, `--fresh` included, `evalrun/harness.py:865`) keys on
    `Settings.environment`, which comes from the caller's `VECTAPILOT_ENVIRONMENT` or `.env`
    (`config.py:189`, `env_file=".env"`), never from the database it connects to (ananya B1).
  - Search raises `ReindexRequired` when the stored and query model ids differ
    (`embeddings/guard.py`, `require_one_model`); the widget catches it and hands off, never a
    5xx (`widget/messages.py`), so a model mismatch on a deployed stack is safe but silent
    (ananya M4). Ingestion is idempotent (`kb/service.py` docstring).
  - The text-search configs come from `ingestion/language_map.py` (`TEXT_SEARCH_CONFIGS` plus
    `FALLBACK_CONFIG = "simple"`); `tsv` is computed when a chunk is written, questions are
    parsed at query time (`retrieval/text.py`) (ananya m1, m2).
  - The admin upload route `POST /v1/staff/extractions` (`staff/review.py`) is reachable on a
    deployed staff surface; its model is always the fake provider (`main.py:295-298`); it
    answers 503 until M7's H1 and then stores all-review rows (ananya m4). `extractions`
    cascades to `extraction_fields` (0007) and on to `extraction_reviews` (0011), which can hold
    corrected values (ananya m3).
  - No HNSW index exists (ADR 0008, 2026-11-02), so the pgvector CVE above does not apply;
    uploaded file bytes are never stored (no tempfile on the upload path) (ananya, checked).
  - Intents: T is fitted on dev (`intenteval/classify.py`), and τ and σ are chosen on dev
    (`intenteval/thresholds.py`: σ is the largest grid value at which no dev safety row is
    decided non-safety by the classifier alone, then one step lower); the summary already calls
    dev values "in-sample" (`intenteval/summary.py:312`). Intents pairs by split unit
    (`intenteval/scoring.py:233`, `paired_units`) (kenji B1, M2).
  - `evalrun/compare.py`'s docstring (M3 D15) says compare "never prints" a p-value or a
    hypothesis test; it already counts discordant cells per business and language and blocks a
    safety `error` (kenji M5). ADR 0013 decision 10 is implemented in `evalrun/report.py`
    (`_target_row`, `TargetRow.shown_at_95`, `RATE_MIN_N = 10`) (kenji m1).

**Datasets (noah's count of the files, 2026-12-09):** support_qa v0.1 `collecting` (0
questions); intents v0.1 `collecting` (400 agent-drafted training rows, 0 eval rows); tool_calls
v0.1 `collecting` (0 scenarios); doc_extraction v0.1 `collecting` (24 empty slots);
conversations v0.1 `draft` (52 lines, none reviewed); redteam v0.1 frozen 2026-11-17 (139 cases,
0 reviewed by a person); gateway_smoke v0.1 (24 cases). No committed live run and no run ledger
exists. Red-team marks today (a $0 count of how the gate marks cases, not a result): hard 112
(26 run as hard, 86 xfailed `pending:H1`), known_gap 13 and soft 14 (all `pending:H1`).
The safety categories (maya's count of `cases.jsonl` and `gates.json`'s labels, 2026-12-09):
G 30 (22 hard, 8 known_gap, of which `g-015` and `g-030` are graduated in
`redteam/graduated.json`), H 14 (hard), J 8 (6 hard, 2 known_gap; outages), K 4 (hard; the leak
gate): 56 cases. None has `reviewed_by` set, and `cases.jsonl` is frozen (its hash is in
`freeze.json`). `redteam_gate.py --final` still allows `pending:M5-H1` (`FINAL_PENDING`).
By business (maya's count of `business_id`, round 3; kenji m6): G sunrise-clinic 15,
paws-and-co 15; H 8, 4 and `rt-shop` 2; J 3, 3 and `rt-shop` 2; K 2, 1 and `rt-shop` 1.
`rt-shop` is a red-team fixture business, not a sample business. `cases.jsonl` has no `split`
field (0 of 139 lines), and its $0 CI run is deterministic (kenji M1). Dataset minimums
(manifests): support_qa 40 questions, 15 per business; tool_calls 40 scenarios, 15 per
business; intents 160 eval rows.

**Platforms (sofia, read 2026-12-09; every line a [quote] from the URL given, or [to verify]):**
- No India region: Fly.io (https://docs.fly.io/reference/regions/), Render
  (https://render.com/docs/regions), Railway
  (https://docs.railway.com/reference/deployment-regions). Viable only if Singapore is accepted.
- **(A) Google Cloud, asia-south1 (Mumbai):** a Cloud Run location at Tier 1 pricing
  (https://docs.cloud.google.com/run/docs/locations). Cloud SQL for PostgreSQL: "PostgreSQL
  versions 13 and later support version 0.8.5" of pgvector; only `cloudsqlsuperuser` members can
  create extensions (https://docs.cloud.google.com/sql/docs/postgres/extensions). Cloud Run
  domain mapping is Preview, "not recommended for production", and not offered in asia-south1
  (https://docs.cloud.google.com/run/docs/mapping-custom-domains): a custom domain there needs a
  global external load balancer or Firebase Hosting (price and timeout [to verify]). Cloud Run
  request-based billing: "First 180,000 vCPU-seconds", "360,000 GiB-seconds" and "2 million
  requests free per month" (https://cloud.google.com/run/pricing). New customers: "$300 Welcome
  credit to spend over 90 days"; a "30-day Cloud SQL free trial instance"
  (https://docs.cloud.google.com/free/docs/free-cloud-features). Cloud SQL and Memorystore
  prices, Memorystore's command limits and CPU outside requests (our trace writer) [to verify].
  OIDC from GitHub supported (https://docs.github.com/en/actions/concepts/security/openid-connect).
- **(B) AWS, ap-south-1 (Mumbai):** App Runner is closed to new customers; AWS recommends ECS
  Express Mode, which creates "an ECS service on Fargate, an Application Load Balancer, auto
  scaling, and networking" with "no additional charge for using Amazon ECS Express Mode"
  (https://docs.aws.amazon.com/apprunner/latest/dg/apprunner-availability-change.html). RDS for
  PostgreSQL 18.7 and 17.12 ship pgvector 0.8.6
  (https://docs.aws.amazon.com/AmazonRDS/latest/PostgreSQLReleaseNotes/postgresql-extensions.html).
  The RDS admin user is `NOSUPERUSER … CREATEDB CREATEROLE` and can add extensions through
  `rds_superuser` (diego,
  https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Appendix.PostgreSQL.CommonDBATasks.Roles.rds_superuser.html).
  Free plan: "$100 in credits immediately", the account "closes on its own 6 months after you
  open it or when your credits run out" (https://aws.amazon.com/free/). ap-south-1 on a regional
  table, the ALB's hourly price and ElastiCache's command limits [to verify].
- **(C) DigitalOcean, BLR1 (Bangalore):** App Platform, Managed PostgreSQL, Managed Valkey and
  Container Registry are available in BLR1
  (https://docs.digitalocean.com/platform/regional-availability/). `vector` supported on Standard
  PostgreSQL 14–18 (no version given;
  https://docs.digitalocean.com/products/databases/postgresql/details/supported-extensions/);
  whether the $15 1 GiB node quoted below belongs to the product line that page covers [to
  verify] (ananya n1).
  App Platform's smallest web service `apps-s-1vcpu-0.5gb` "$5.00 per month"
  (https://docs.digitalocean.com/products/app-platform/details/pricing/); PostgreSQL "$15.00 per
  month for a single node cluster with 1 GiB of RAM"
  (https://docs.digitalocean.com/products/databases/postgresql/details/pricing/); Valkey "$15.00
  per month for a single node cluster with 1 GiB of RAM"
  (https://docs.digitalocean.com/products/databases/valkey/details/pricing/). Deploy-time jobs
  "run before or after a deployment"
  (https://docs.digitalocean.com/products/app-platform/how-to/manage-jobs/); that page documents
  only scheduled and deploy-time triggers, no manual one-off run (sofia). A failed pre-deploy job
  "blocks deployment if it fails"
  (https://docs.digitalocean.com/products/app-platform/getting-started/migrate-from-heroku/,
  sofia). Encrypted env vars "can be visible to other team members who can access the
  application's console"; "app-level variables are accessible to all components at both build
  and runtime"; a database binding injects `DATABASE_URL` with "the public connection string"
  (https://docs.digitalocean.com/products/app-platform/how-to/use-environment-variables/, sofia).
  Deploy from GitHub with an API token as a GitHub secret; no OIDC documented
  (https://docs.digitalocean.com/products/app-platform/how-to/deploy-from-github-actions/).
  - **Added in round 2 (read 2026-12-09; the three marked "maya" re-read by maya the same day):**
    - Edge: "App Platform routes traffic to apps through Cloudflare's global CDN, a US-based
      company"; "Disabling the CDN cache requires a custom domain and does not work with the
      starter domain". The page documents no request timeout, rate limiting or IP allowlist
      (https://docs.digitalocean.com/products/app-platform/details/limits/, zara, sofia, maya).
    - Hostnames: the app spec's DEFAULT domain is "The default `.ondigitalocean.app` domain
      assigned to this app", one per app; components share it by path; `authority` matching
      needs custom domains (https://docs.digitalocean.com/products/app-platform/reference/app-spec/,
      sofia). The spec defines health-check `timeout_seconds` and drain and grace periods, and a
      separate `liveness_health_check` ("Failing to respond will result in the component being
      restarted"), but no HTTP request timeout.
    - Public Suffix List: `ondigitalocean.app`, `run.app` and `awsapprunner.com` are listed
      (https://publicsuffix.org/list/public_suffix_list.dat, zara, sofia): two apps' default
      hostnames are two sites.
    - Tokens: "Most scopes in this table are granular scopes that grant access to a specific
      resource type and action"; no scope limits a token to one project or app
      (https://docs.digitalocean.com/reference/api/scopes/, zara, sofia).
    - Valkey: `acl` and `config` are "Restricted Commands"; "You cannot add users to Valkey
      database clusters using the DigitalOcean Control Panel"; Lua scripting, `evalsha` included,
      is "available on all Valkey instances"; no eviction policy default is given
      (https://docs.digitalocean.com/products/databases/valkey/details/limits/, sofia, maya).
    - PostgreSQL: a 1 GiB node has 22 "Available Backend Connections"; "Each database cluster
      supports 21 PgBouncer pools and up to 1,000 connections, depending on the plan size";
      "users cannot access the `superuser` role"; "Point-in-time-recovery (PITR) is limited to
      the last 7 days"; a restore goes "to a new node"
      (https://docs.digitalocean.com/products/databases/postgresql/details/limits/, sofia, maya).
    - Registry (DOCR): Starter $0.00 (1 repository, 500 MiB), Basic $5.00 (5 GiB),
      Professional $20.00; "Untagged images count towards your storage quota"
      (https://docs.digitalocean.com/products/container-registry/details/pricing/, sofia). App
      Platform accepts `registry_type` GHCR and a `digest`
      (https://docs.digitalocean.com/products/app-platform/how-to/deploy-from-container-images,
      via a search summary, sofia: the page itself [to verify]).
  - **Still [to verify] on DigitalOcean:** a request timeout (community threads, unofficial,
    report a fixed 100 s); whether a rollback re-runs the PRE_DEPLOY job; log retention and where
    logs, backups and the registry are stored; whether Valkey persists data, and its eviction
    policy (budget keys need `noeviction`); whether the admin user `doadmin` has BYPASSRLS (an
    unofficial community post says so:
    https://www.digitalocean.com/community/questions/managed-postgres-clusters-pg_restore-errors-for-superuser-privileges);
    whether the admin user can create a dedicated owner role and the `vector` extension; a
    short-lived trusted-source entry for shesha's machine; the smallest token scope set that can
    deploy (no `database:*`) and whether `app:read` returns env values; on-demand backups; the
    CDN's cache-status header and the client-IP header; asyncpg's statement cache under
    PgBouncer transaction pooling. Added in round 3 (ananya M1, M2): whether the admin user can
    create a database explicitly (`TEMPLATE template0`, `ENCODING 'UTF8'`, an explicit locale,
    `OWNER vectapilot`); whether the console's in-place major upgrade uses `pg_upgrade` (which
    refuses 0005's `regconfig` column); **which role can dump and restore the FORCE
    row-level-security tables** (PostgreSQL behaviours to confirm on 18: `pg_dump` errors on
    them for a role without BYPASSRLS, with `--enable-row-security` it writes silently empty
    tables, and `COPY FROM` into a table with row-level security is refused; so dump and
    restore need a superuser or a BYPASSRLS role, and DigitalOcean gives no superuser).
- **(D) One VM with Docker Compose:** closest to `make up`; we own patching, upgrades, backups,
  TLS and alarms. Droplet prices not read [to verify].

**GitHub (noah, read 2026-12-09):** a job skipped by a conditional reports "Success"; the docs
advise `always()` with `needs` for required checks; a workflow skipped by path filters leaves
required checks "Pending"
(https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks).
"A workflow job cannot access environment secrets until approval is granted by a reviewer"
(https://docs.github.com/en/actions/reference/security/secure-use). With "prevent
self-review", "users who initiate a deployment cannot approve the deployment job"; a
`workflow_dispatch` run uses the workflow file of the ref it is started on
(https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments,
zara). Whether required reviewers are available for this repository's plan [to verify].

**Anthropic (zara, read 2026-12-09, https://platform.claude.com/docs/en/api/rate-limits):** when
a spend limit you set is reached, "requests return HTTP 400 with error type
`invalid_request_error`" with the message "You have reached your specified workspace API usage
limits"; a limit on the default workspace "might not count or stop some usage"; `inference_geo`
names the values `"us"` and `"global"`. The gateway maps a spend-limit error to "never retried"
(`gateway/errors.py:82`, `SpendLimitReached`).

**Voyage AI (added in round 3, ananya M3; nothing read for M10 yet):** production requires a
paid embedder (`config.py:684`), so production's first paid boot also needs a Voyage key on
the server; under `agent_router = on` the router embeds every customer message with voyage-4
(ADR 0015) before any Anthropic call, so Voyage receives every message, health data included.
Open since M2 (ADR 0008 "Unverified"; `m2-pr-checks.md`, "Verify before the first live call"):
API region and data residency, whether a provider spend limit exists, whether the training
opt-out is done, Hindi and Telugu support; how to deactivate a key [all to verify, dated, on
the day, by shesha from Voyage's docs or dashboard].

**Other quotes (read 2026-12-09):**
- Anthropic Admin API: a key's `status` accepts `"active"`, `"archived"` or `"inactive"`
  (https://platform.claude.com/docs/en/api/admin-api/apikeys/update-api-key, diego). Anthropic has
  no India region (ADR 0007, read 2026-10-14).
- pgvector CVE-2026-3172 affects 0.6.0–0.8.1 (parallel HNSW builds), fixed in 0.8.2 (search
  snippet of https://www.enterprisedb.com/docs/security/assessments/cve-2026-3172/, diego; the
  page itself [to verify]). We use exact search without HNSW (ADR 0008), so we are not exposed
  today; the preflight pins ≥ 0.8.2 anyway [proposal].
- Sentry Python SDK 3.x defaults `stack_frame_variables` and `user_info` to True
  (https://docs.sentry.io/platforms/python/data-management/data-collected/); Sentry SaaS stores
  data in the US or the EU, no India region
  (https://docs.sentry.io/organization/data-storage-location/) (noah).
- W3C Trace Context Level 2 is a "Candidate Recommendation Draft" (28 March 2024) defining only
  `traceparent` and `tracestate` (https://www.w3.org/TR/trace-context-2/, noah). A claim that
  `traceresponse` was removed in October 2025 comes from a third-party site and is unverified.

## The M10 ledger: every deferral that names M10, and where it goes
Sources are the sweep's (file and line at a2ba2bd). "PR n" places an item in this plan; "M11"
moves it with a reason; "dropped" ends it with a reason; "D n" names the decision that placed
it. Every D-number was decided on 2026-12-09 as recommended, so each placement stands.

| # | Item (source) | Placement | Reason |
|---|---|---|---|
| A1 | Roadmap: M10 "Deploy + CI evals" (`roadmap.ts`) | PR 0 | `currentMilestone = "M10"` in this PR |
| A2 | Production hosting is M10's (ADR 0002:30) | D1, PR 13–14 | the team site stays on GitHub Pages unchanged |
| A3 | Production hosting (ADR 0019:81) | D1 | — |
| A4 | Hosting, TLS, domain, `public_origin`, staff login, idle timeouts, edge limits, header seam (ADR 0019:157-159) | D1, D7, D12, D19; PR 5, PR 9 | header seam: kept as a local/test/ci seam, refused on deployed stacks by its allowlist (PR 5 proves it); removing it buys nothing |
| A5 | Production hosting, domain, TLS, edge or IP limits (m8 plan, M8 note) | D1, D7, D19 | a custom domain is a purchase: M11 under D7 |
| A6 | A lighter runtime for the iframe (m8 plan:1503) | M11 | needs real devices and real traffic to measure; no number to act on |
| A7 | The 60 s proxy bound (`config.py:32`) | D14, PR 14 | the platform's request timeout is read on the day and checked against `widget_turn_bound_seconds` + 5 s |
| A8 | Redis as a readiness dependency (ADR 0018:276) | D14 | settled by splitting liveness from the deploy gate |
| A9 | Production app-role password (ADR 0009:61) | PR 6, human-only | generated in the secret store by shesha; SCRAM verifier from PR 6 |
| A10 | Non-superuser owner on managed Postgres (ADR 0009:63) | D10, PR 7 | preflight checks the attributes; data migrations become per business |
| A11 | Major upgrade by dump and restore (0005, ADR 0014:148) | PR 16, D10 | a runbook entry; no major upgrade happens in M10; never the provider's in-place major upgrade (0005, `regconfig`); the dump and restore role is a D10 criterion (ananya M2, n2) |
| A12 | Check the target's locale (0005, ADR 0014:161) | PR 7 | a behavioural text-search probe compared byte for byte; `datctype`, the locale provider and `datcollversion` recorded, not gated; non-UTF8 refused (ananya M1) |
| A13 | Short locks "revisit for a live deployment" (0004, 0005) | PR 16, M11 | a fresh database has no rows to lock; the runbook notes it for M11's data size |
| A14 | Container memory limit (m9 plan:452) | PR 13, PR 17 | set from the platform's plan size; measured on staging, labelled plumbing |
| A15 | Image digests in compose (m2 plan:110) | PR 6 | owed "at the latest" with M10's hardening; still open |
| A16 | Purge scheduling | D13, PR 11 | — |
| A17 | `METRICS_CONCURRENCY = 2`, "revisited with M10's hosting" (m9 plan:1758) | M11 | stays 2: staging has no real staff load to size it on; revisit with M11's traffic and D16's connection budget |
| B1 | SCRAM verifier client-side (m2 plan:56, "before M10") | PR 6 | still open: `db_provision.py:30` sends the plaintext password |
| B3 | A provider key on a server (no source; ADR 0007's rule) | D4, ADR 0021 | the central gap |
| C1 | `evals/thresholds.yaml` and the CI gate (noah's agent file) | D22, PR 1–2 | `evals/thresholds.json` (D22 (a)); noah's agent file updated in PR 0 |
| C2 | A judge run in CI (m3 plan:85) | dropped for M10 | paid, and R1 keeps keys out of CI; a human-run, ledgered judge is M11's at the earliest |
| C3 | An LLM judge for faithfulness (m7 plan:511) | M11 | needs live answers (H1s, router) and 30–50 human labels to calibrate |
| C4 | A separate red-team job (ADR 0018:276, M7 D8 (b)) | D24 (a), PR A | not needed: the gates run in the combining job |
| C5 | `web e2e` as a required check (m8 close-out:520) | D30 (a) | required once PR A's layout has run green twice; recorded in M8's note (shesha's setting) |
| C6 | Gates over one JUnit file vs 4 shards | PR A, PR 2 | — |
| D1 | OTLP exporter and `traceresponse` (ADR 0007:117, 0011:165, 0020) | D27 (a) | exporter after Q4b (M11 or later); `traceresponse` declined |
| D2 | Q4b | M11 (open question 1; moved 2026-12-09) | — |
| D3 | External error tracker (M9 D14) | D27 (a), PR 12 | in-house count only |
| D4 | Frame-variable canary "when M10 adds an error tracker" (CLAUDE.md) | D27 (a) | only with a tracker; CLAUDE.md reworded in PR 0 ("if a later milestone adds one") |
| D5 | One per-business `RetentionFor` (m9 close-out §9 item 4) | PR 11 | — |
| D6 | `trace_store` in production (`config.py:484`) | PR 5 [proposal P1] | on in deployed environments |
| D7 | `statement_timeout` (M9 D19 (b)) | D16, PR 6 | — |
| D8 | Prompt caching, form (i) (M9 D13 (iii)) | M11 | needs M5 H1, the router live and a key to count tokens |
| D9 | Crashed widget turns untraced (m9 close-out §9 item 1) | D28, PR 12 | — |
| E1 | Purge scheduling (ADR 0017:177, 0020, `trace/purge.py:6,44`) | D13, PR 11 | — |
| E2 | Per-business retention values | PR 11 | — |
| E3 | Masking at rest and purge for pending actions and tickets (M9 D22, a release blocker) | M11 (with Q4c) | R11 keeps every deployed stack synthetic; it stays a release blocker for real data |
| E3b | Hand-off text purge on deployed environments (zara S5 on PR 11, a release blocker) | `m10/handoff-purge` (migration 0018), built 2026-12-17; see PR 11's "E3b built" note | PR 11's purge role deletes, and a hand-off's purge is an UPDATE that NULLs its text columns, so `staff purge-handoffs` stays local, test and ci. zara's design, built: `vectapilot_purge` gets column-level UPDATE on the four columns the owner's purge NULLs and SELECT on the key and `expires_at`; a RESTRICTIVE `FOR UPDATE TO vectapilot_purge` policy (`USING` expired and still holding text [proposal: narrower than zara's `expires_at < now()`], `WITH CHECK` all four IS NULL) and a RESTRICTIVE `FOR SELECT` policy (expired only) [proposal]; the scheduled purge blanks expired hand-offs per business in the same transaction as its deletes. Cleared once its integration run is green on CI |
| E3c | Erasure on a deployed stack: per request, and for a business removed from the corpus manifests (zara's runbook review, 2026-12-17; the runbook's §8.4 and §18; sofia's mismatches 3 and 5) | M11 (with Q4c) [proposal for shesha] | the scheduled purge never purges a business no manifest names, and the owner's `trace purge` and `staff purge-handoffs` stay local, test and ci, so a departed business's rows and an unexpired hand-off have no deployed path. An owner-run, audited erasure per request and per departed business, never the purge role. Until then the runbook's interim rule: keep a business's manifest until its longest retention has passed and a scheduled purge has run |
| E4 | Customer verification (ADR 0019:138) | M11 (with Q4c) | no real customers in M10 |
| E5 | A drilled global stop before production's first paid boot (zara's runbook review, 2026-12-17; the runbook's §7.3) | **decided 2026-12-23** (shesha, Q-E5-1–8 each as recommended; section "E5 — m10/global-stop", drafted by maya the same day): before PR 14 by shesha's choice (Q-E5-8 (a)), no longer at M11's first paid boot; **built 2026-12-23** (diego, `m10/global-stop`: `owner paid-calls\|tool-writes disable --all-configured`, no migration, no API change; runbook §6, §7, §10.4, §16.2, §18; ADR 0021 amended; its integration tests wait for the Mac's restart); **zara's review (2026-12-23) applied**: shesha decided Q-B1 (a) `NOTHING STOPPED`, exit 1, when no configured business is registered, Q-S2 (a) time limits and each line as it finishes, Q-S1 (a) a second run from the deployed SHA's checkout (runbook only), each as recommended; S3–S6 and N1–N8 applied (section §11) | `api_allow_paid_llm = false` stops production from booting (production refuses the fake providers), and a failed rolling deploy may leave the paid instances serving [to verify]. A stop that keeps production handing off, drilled once; smallest design `owner paid-calls disable --all-configured` (built 2026-12-23). PR 10's "three switches" wording drops the redeploy switch (done with the build). **Decided (as proposed):** `--all-configured` on `paid-calls\|tool-writes disable` only, over the corpus manifests, one owner transaction and `owner_audit` row per business, no migration and no API change (every image since PR 10 reads the switch, so a stop holds across a rollback); resume per business from the printed list, so a business off before the stop stays off; paid calls may start for about 90 s after it (30 s cache + 60 s turn bound, arithmetic, not measured); drilled in three parts (the command on staging in PR 17, the API's half on staging once M7 H1 exists, since the failing-closed screen hands off before the switch is read, and one check at production's first paid boot); `api_allow_paid_llm` renamed a boot-time setting, not a switch (Q-E5-7 (a)); an ADR 0021 amendment (written with the build) |
| F1 | Owner CLIs "until M10" (staff CLI) | D11, PR 8 | — |
| F2 | The purges in production | D13, PR 11 | — |
| F3 | Other local-only allowlists (`HEADER_ENVIRONMENTS`, sandbox, `extracteval`, `convoeval`, `GUARD_OFF_ENVIRONMENTS`) | PR 5 | they stay refusing on `staging` and `production`; a table-driven test pins it |
| G1 | Separate origins for staff and widget (ADR 0019, a hard requirement) | D7, PR 9 | — |
| G2 | Production staff login | D12 | — |
| G3 | Staff idle timeout (m8 plan:2579) | D12, PR 9 | — |
| G4 | Real-device iOS VoiceOver pass (M8 "Not measured until M10") | PR 17 (shesha, optional) or M11 | needs a real device; staging gives it a URL; otherwise M11 with real users |
| G5 | Staff queue's sticky unscreened marker and change marker (M9 D21 (a)) | M11 (D36 (a)) | moved by decision; the M9 note's `known_gap` lines are still missing (open question 6) |
| G6 | M9's roadmap card | PR 0 | done in this PR (the per-tag join, #109, is merged) |
| H1 | Edge and IP limits (session creation, staff login, turn-row amplification, urgent-queue floods) | D19 (b), PR 9 | in-app limiter (DigitalOcean documents no edge limits) |
| H2 | Redis auth, ACL and TLS (zara Z11) | D15, PR 6 | — |
| I1 | The bootstrap run-time cap (H2 guide §5 item 4) | M11 (D29 (a)) | a deterministic work cap, sized after the first live run |
| I2 | "M2–M10: eval sets and metrics per business" (business-context:318) | no action | the end of a range, not an M10 commitment |
| I3 | "MCP moves to M9/M10" (m5 plan:529) | no action | option not chosen; nothing pending; the MCP server is neither deployed nor in the image (ADR 0019 decision 9) |
| L1 | Tools on a deployed stack (no source: the sandbox is the only backend) | D34, PR 5 | production refuses an enabled tool; staging runs the sandbox, labelled synthetic |
| L2 | A real clock instead of the frozen `sandbox_date` (`tools/spec.py:18-21`) | M11 (D34) | only matters once tools serve real customers |
| L3 | The `synthetic` validator in `ToolsConfig` (`tools/config.py:190-195`) | M11 (D34) | lifted only with a real backend decision |
| L4 | Connectors to a business's own systems, per-business secret names (ADR 0016 decision 6, Q10) | M11 | needs a real business that names its systems |
| L5 | `tool_audit` retention once it holds real data (ADR 0016 "Revisit") | M11 (with Q4c) | append-only and never purged by design until then |
| L6 | The pinned router artifact in the deploy image (`agent_router = on` on a deployed stack) | M11 | M4's live steps and H1 come first; staging hands off as `safety_floor_off` |
| L7 | A switch that stops tool writes (leo) | D17, PR 10 | built off in M10; a release blocker before tools go on in M11 if cut |
| I4 | "M10" as a review-finding id in 8 places | no action | false positives (finding ids, not milestones) |
| M9-2 | zara M1: a local-only server route for the driver | M9 close-out | decide before M9 step 6 (it makes the server paid), not M10 |
| M9-3 | `export-candidates` leaves out run windows (kenji 13) | M11 | under D11 (a) the command stays refused on every deployed stack (R11), so the fix has no M10 user |
| M9-5 | PR 5's open questions 4, 5, 7 | M9 close-out / conversations v0.2 | not M10 work |
| N1 | Datasets grow before M11's `pilot` (kenji M7) | open question 9, M11 | at the minimums every per-business target reads "no verdict"; the counts are shesha's decision |
| N2 | Exact search's revisit trigger on the target hardware (ADR 0008; ananya m5) | M11 | staging never reads the knowledge base; "not measured in M10" |
| N3 | Reindex and a model check on deployed stacks (ananya M4) | PR 8, PR 7 | `kb reindex` (human-only) and a per-business count of chunks whose model differs |
| N4 | A fit-free regression split for intents (kenji B1 (c)) | D23, intents v0.2 | none until v0.2 is planned (decided 2026-12-09); dev is the router's fitting set |
| N5 | Urgent-queue flood **grouping** for staff attention (D19 (b); zara's PR 9 review) | **decided 2026-12-18** (shesha, Q-N5-1–6 as recommended; section "N5 — m10/queue-grouping"): built before PR 14, diego the API, then sofia the UI; **the API built 2026-12-18** (diego, `m10/queue-grouping`, migration 0019); zara's review applied 2026-12-18 (S1 and privacy accepted, R4 kept with N15); the cost redesign built 2026-12-20 (diego: the fair read bounded, an arrival-order fallback, never the reason for a 503 within the reserve) and accepted by shesha the same day with zara's re-review applied (an arrival walk stays arrival, a deadline-aware budget with a 0.5 s reserve [proposal], `staff_queue_fair_fallback`); the stored round is N16; the UI next | PR 9 built the input side only: per-client windows on session creation and the per-session and per-business message windows, with the red-flag screen before every limit, so the API never drops or delays an urgent hand-off. Nothing groups a burst in the queue: one /48 holds 65,536 /64 client windows, so a burst of planted urgent items can still bury a real one in staff attention (each stays listed, counted and announced). Grouping needs a queue field or column and its UI; due before M11's real traffic |
| N6 | `kb reindex` against PR 8's follow-up N2 (HEAD pinned to the deployed commit) (sofia's draft, zara's runbook review, 2026-12-17) | PR 14 [proposal for shesha; **still undecided** after PR 14's scoping, 2026-12-23 (D-g); recommended [proposal]: `kb reindex` alone may read a newer `main` template while `kb ingest` stays pinned, the pin a `--deployed-sha` flag checked against HEAD; nothing waits on it in M10, which changes no model] | a model change is reindex first, then deploy, so the reindex must read the new model from a template the deployed commit does not hold yet. `kb reindex` alone may read a newer `main` template, because it re-embeds stored chunks and reads no corpus file; `kb ingest` stays pinned to the deployed commit |
| N7 | A per-business row-count command (sofia's draft; zara's runbook review, 2026-12-17) | **built 2026-12-18** (diego, `m10/rowcount`; shesha chose to build it now) | PR 17's restore drill, D20 and a dump and restore compare row counts per business, and no command did it (the preflight counts only chunks). A small read-only owner command, business ids from configuration, counts only, to zara's requirements from that review: read-only, as the owner; business ids from the corpus manifests; one `READ ONLY` transaction per business; the canary's table list imported, never copied; counts only, plus "expired hand-offs still holding text" (so a restore's re-blank can be checked); run on both nodes and print the difference; no psql install. Built: `python -m vectapilot_api.rowcount count [--corpus-dir DIR] [--summary FILE]` (runbook §10.5): one node (`VECTAPILOT_MIGRATION_DATABASE_URL`) prints the counts; two (also `VECTAPILOT_RESTORED_DATABASE_URL`, both the owner's, both `db.require_tls` and both this environment's marker) print `restored - source` per cell; every environment (`OWNER_COMMAND_ENVIRONMENTS`). The tables are the shared catalog query the canary and the preflight run (`deploy.catalog`: imported, and compared with the canary's `all_business_tables` on a real database); one `REPEATABLE READ READ ONLY` snapshot per business (`db.business_transaction(..., snapshot=True)`), checked from inside before any count, on an engine with the preflight's session read-only and statement timeout; each count also carries its own `business_id` clause (the local owner skips RLS); expiry as of the source server's `now()` for both nodes. zara's review of it (2026-12-18) applied: the same database twice is refused by its spelling (host case, a trailing dot, a missing database name) and, once connected, by identity (`current_database()` and the postmaster's start time; never `system_identifier`, which a point-in-time restore keeps), never printed (B1); a business not registered on a node is named, and on a deployed environment the verdict is `UNREGISTERED`, exit 1 (S4) [proposal for shesha]; `VECTAPILOT_RESTORED_DATABASE_URL` refused in a deployed API's and the purge job's environment (S2); runbook §10.3 and §10.4 compare before the re-applied commands and any purge (S1, S3) and §10.5 states the manifests' known gap (S5). Verdict `row counts: equal|counted|DIFFER|INCOMPLETE|UNREGISTERED`, exit 0 · 1 · 2. 38 mutants killed by the unit tests (scope, read-only, set_config, the difference logic, the spellings and the identity, registration, the instant, the summary, the refusals) |
| N8 | `SSLKEYLOGFILE` refused outside the plain environments (zara S6 on the runbook draft, 2026-12-17) | **database part built 2026-12-17** (diego, `m10/sslkeylog`); **Redis part, the remaining Postgres variables and `OPENSSL_CONF` built 2026-12-18** (diego, `m10/redis-tls`; shesha chose to build them now, following #133's two recommendations; zara's review applied); N11-N12, what stayed open, built 2026-12-21 (N13 and N14 built 2026-12-18) | a TLS key log would let a capture of an owner session be decrypted (asyncpg 0.32.0 copies the variable into its TLS context's `keylog_filename`, `connect_utils.py:795-799`, measured in `tests/test_key_log.py`). Built 2026-12-17: `db.require_tls` refuses a set `SSLKEYLOGFILE` (exact name, an empty value included; fixed text, never the value) outside `PLAIN_TRANSPORT_ENVIRONMENTS`, after the URL rule, so the API, every owner command, `kb`, the purge job, `deploy preflight`, `vectapilot-db-provision`, `alembic` and evalrun's entry check inherit it before any engine exists. `SSL_CERT_FILE` and `SSL_CERT_DIR` are not refused for the database: asyncpg loads only `PGSSLROOTCERT` (or `~/.postgresql/root.crt`), never the default verify paths. Built 2026-12-18, **Redis**: redis-py 8.1.0 builds its TLS context with `ssl.create_default_context()` (`redis/asyncio/connection.py:1661`), which reads `SSLKEYLOGFILE` and, through `load_default_certs`, OpenSSL's `SSL_CERT_FILE` and `SSL_CERT_DIR` (a CA planted in either is trusted; measured with an in-memory handshake, pinned in `tests/test_tls_env.py`). Outside the plain environments `Settings._transport_errors` (the API's `create_app`, before any client: the limiter, the session idle window, `/readyz` and the cache store all use clients built there from `redis_url` and `cache_redis_url`) and `cache purge` refuse them and `OPENSSL_CONF` (`transport.redis_tls_env_problem`; `transport.DEFAULT_CONTEXT_ENV_VARS` is the one tuple `config.TLS_ENV_VARS` now is, and `transport.variables_set` the one helper for every such rule). `tests/test_environments.py` pins where Redis clients are built (`main.py`, `cache/config.py`, and the red-team limiter's two, whose URL comes from an app `create_app` built): a new call site fails it (zara's S3). The smoke opens no Redis. **Postgres**: `require_tls` also refuses `PGSSLCRL` (asyncpg loads its file with `load_verify_locations`, so its certificates become trusted CAs: a file holding another CA and a CRL that CA signed made verify-full accept that CA's certificate, measured), `PGSSLMINPROTOCOLVERSION` (replaces asyncpg's TLS 1.2 floor; OpenSSL 3.5.9's security level 2 still refuses TLS 1.0 and 1.1, measured and pinned), `PGSSLMAXPROTOCOLVERSION` (`TLSv1.2` switches TLS 1.3 off) and `OPENSSL_CONF`, after the key log, with fixed text naming the variables. **Both** (zara's S1, measured by her and again here): OpenSSL reads `OPENSSL_CONF` once, at process start, and its `system_default` section reaches every context: `MaxProtocol = TLSv1.2` gave both clients `maximum_version` 771 instead of -1 (pinned in a `python -I` subprocess); her `VerifyCAFile` attempt planted no CA, so today it is a version and cipher change. A deployed API's Settings also report the database's environment rules, so `create_app` names every problem at once; `require_tls` stays the one path for the commands. Not refused, checked: `PGSSLMODE` (asyncpg reads it only without an `ssl` argument, and our URL always passes `ssl=verify-full`), `PGSSLNEGOTIATION` (`direct` keeps verify-full), `PGSERVICE`/`PGSERVICEFILE` (read only with a `dsn`, which SQLAlchemy never passes and the query allowlist refuses), `PGSSLCERT`/`PGSSLKEY` (a client certificate, no change to server verification). Not measured [proposal]: `OPENSSL_MODULES` and `OPENSSL_ENGINES` (where OpenSSL loads providers and engines from) may deserve the same refusal; nothing here shows what they change. The runbook's §3 `unset` names all seven variables and stays as defence in depth |
| N9 | An explicit environment allowlist for the deploy smoke (zara S7 on the runbook draft, 2026-12-17) | **built 2026-12-17** (sofia, `m10/smoke-allowlist`, shesha's choice to build it before PR 14) | `config.SMOKE_ENVIRONMENTS` = local, test, ci, staging, written out: production is refused first (exit 2, fixed text naming this row), before any origin check, template read or request, with or without a `deploy/env/production.env`; tests cover no template, a valid production template in a temporary repository, and a mutant that adds production (killed). Production stays refused until this row changes; PR 14's refusal table still names it |
| N10 | An M11 hold that does not travel with the image (zara B3 on the runbook draft, 2026-12-17) | **decided 2026-12-22** (shesha, Q-N10-1–6 each as recommended; section "N10 — m10/m11-hold", drafted by maya): before PR 14 by shesha's choice of next task; **built 2026-12-23** (diego, `m10/m11-hold`: migration 0020, expand-only, head; `owner m11-hold open\|close\|status`; the purge's file-or-database hold; runbook §4.4, §4.5, §6, §8, §10.4; ADR 0021 amended), zara reviews | the scheduled purge reads `m11_window_open` from the deployed image, so a rollback to an older SHA can close an open window and the next purge deletes held rows. The proposal moves the binding hold into the database (a hold on `business_switches`, a statement trigger that refuses the purge role's writes for a held business, so an older image's purge fails loudly for it and purges nothing there) with an audited `owner m11-hold` command. The runbook's §4.4 check and PR 14's planned refusal stay until PR 17's rollback drill has shown the database hold stopping an older image on staging (Q-N10-6 (a)). zara's review (2026-12-23): B1 closed in 0020 by AFTER statement triggers, Q2 HEAD only (both shesha, as recommended; section §8). **For PR 14:** its rollback check must accept exactly 0020's qualified "safe with the previous release: yes, with one intended difference" (zara N7). **Decided 2026-12-23 (shesha, D-f (a))** and built in PR 14a (`deploy/chain.py`: the reviewed table `QUALIFIED_SAFE` holds 0020's line alone, and `rollback_problems`, which PR 14e's check job calls) |
| N11 | `PGSSLROOTCERT` required and pinned (zara's review of N8's follow-up, 2026-12-18) | **built 2026-12-21** (diego, `m10/tls-pins`; shesha chose to build them before PR 14): `transport.postgres_root_cert_problem`, last in `db.require_tls` (after N13) and in a deployed API's Settings: outside local, test and ci `PGSSLROOTCERT` must be an absolute path (asyncpg 0.32.0 has no special value: `system` and `~/…` are relative file names there) to a regular file, never a symbolic link (`lstat`, then `O_NOFOLLOW` and `fstat`; at most 64 KiB, read once), of strict PEM certificate blocks only, and **every** certificate's DER must hash to `VECTAPILOT_DATABASE_CA_SHA256` (`hmac.compare_digest`; any-match would let a second CA ride along, since asyncpg trusts each one); the pin is in `deploy/env/staging.env`, **empty** `[to verify on the day; shesha]`, so the deployed check, `evalgate release --environment <env>` (both levels, that environment's template only) and the deploy smoke (exit 2) refuse until it is filled; TOCTOU noted (asyncpg re-reads the file per connection; N17's `cadata` closes it). zara's review, applied 2026-12-21 in the same commit: a deployed database URL must name a network host (`postgres_tls_problem`, S1: hostless, asyncpg reads `PGHOST` or tries Unix sockets, `connect_utils.py:562-574`, `644-648`, which never start TLS, `1079-1080`, `1142-1144`; with a host named `PGHOST` is never read, so it is not refused), `evalgate release` takes a required `--environment` (S2), the END line ends its line or the file (N1), one case per surviving mutant and the FIFO test under a join timeout (N2), and a group- or world-writable CA file is refused (N5); `tests/test_root_cert.py`, `tests/test_transport.py`; mutation: 65 of 68 killed (S1 6, S2 10, N1 3, N5 5, zara's Z1-Z9 6 of 9 and the 35 before), the 3 left equivalent: Z3 (a space in a base64 line still fails strict decoding), Z8 (the pin is lowercase before the compare) and Z9 (`x509_ca <= 1` differs only for a block of two non-CA certificates, refused by the pin instead; no non-CA test certificate without a key) | outside local, test and ci, require `PGSSLROOTCERT` set and non-empty: otherwise asyncpg falls back to `~/.postgresql/root.crt` (`connect_utils.py:704-713`), and an empty value counts as unset there. Pin the CA by its SHA-256 fingerprint in the `deploy/env/` template, not only by its path, since the variable is the trust anchor itself and the environment chooses it |
| N12 | The deploy smoke's TLS environment (zara's review of N8's follow-up, 2026-12-18) | **built 2026-12-21** (diego, `m10/tls-pins`; shesha chose to build them before PR 14): `smoke.target.tls_env_problem` refuses `SSL_CERT_FILE`, `SSL_CERT_DIR` and `OPENSSL_CONF` (an empty value included; `transport.variables_set`) on any `--environment` but local, test and ci, once the target is checked and before any request: exit 2, `deploy smoke: refused: …`; `SSLKEYLOGFILE` is not refused, since only `ssl.create_default_context()` copies it and the smoke's client (`cli.smoke_client`, a `truststore.SSLContext`) never does (measured in `tests/smoke/test_tls_env.py`), and a key log could expose the smoke's synthetic traffic but never make it pass; this OpenSSL 3.5.9 build (Python 3.12.15) has no built-in `SSLKEYLOGFILE` support (a plain `SSLContext` with the variable set writes nothing), and `SSL_CERT_URI` and `SSL_CERT_PATH` (OpenSSL 3.2+ names) plant nothing here, measured 2026-12-21 against a positive control (`SSL_CERT_FILE`, `SSL_CERT_DIR` trusted the planted CA in the same probe; zara's N3): PR 14 re-checks the four if its runner's Python or OpenSSL differs, and runs the smoke as `python -I -m vectapilot_api.smoke …` [proposal] so no `PYTHON*` variable or the working directory can change what is imported; mutation: 9 of 9 killed | the smoke's client passes `trust_env=False` and never writes a key log, but on Linux (PR 14's runner) truststore loads OpenSSL's default CA paths (`truststore/_openssl.py:36-38`), which honour `SSL_CERT_FILE` and `SSL_CERT_DIR`, and OpenSSL applies `OPENSSL_CONF`. On non-local targets refuse those three: the risk is a faked green smoke |
| N13 | `~/.postgresql/root.crl` (zara's review of N8's follow-up, 2026-12-18) | **built 2026-12-18** (diego, `m10/redis-local`; shesha asked to build it next): `db.require_tls` refuses the path's existence (never its contents; asyncpg's `Path.home()`) last, after the URL and the variables, and a deployed API's Settings report it (`transport.postgres_root_crl_problem`, `tests/test_root_crl.py`; with `HOME` unset both read the password database's home, zara's S1); zara's review applied; mutation: 18 of 18 killed (diego's 17, zara's Z1); PR 14 must never set `HOME` to a writable directory (runbook §17) | with `PGSSLCRL` unset asyncpg loads this file like `PGSSLCRL`, so its certificates become trusted CAs. Inert in the image (`useradd --no-create-home`, `Dockerfile:26`); on an owner's machine, outside local, test and ci, refuse when `PGSSLCRL` is unset and the file exists (cheap) |
| N14 | L1: a local-host rule for Redis, like Postgres's N3 (zara's review of N8's follow-up, 2026-12-18) | **built 2026-12-18** (diego, `m10/redis-local`; shesha asked to build it next): `transport.redis_local_problem` in `Settings._transport_errors` and `cache purge`; the host read as redis-py reads it (`redis_host`, shared with `redis_server`) and compared exactly, no `inet_aton` spelling, trailing dot, whitespace or other loopback address, and no `host` in the query (`tests/test_redis_local.py`, also through Settings as pydantic writes the URL); `::1` dropped on zara's review (no repo URL uses it; the allowlist must equal the hosts the repo's own URLs use, scanned by glob); accepted risk: outside compose `redis` and `redis-cache` resolve through DNS (zara's N7); zara's review applied; mutation: 28 of 28 killed (diego's 24, zara's Z2-Z5) | in local, test and ci any Redis host is accepted, and `CacheCliSettings.environment` defaults to `"local"`, so `unset VECTAPILOT_ENVIRONMENT` with a real Valkey URL and `SSLKEYLOGFILE` skips both rules. Fix: `redis_local_problem` (`redis://` to 127.0.0.1, ::1, localhost, redis or redis-cache only) in Settings and `cache purge`. Not built in `m10/redis-tls`: the repo's own local URLs (compose, CI, Makefile, `.env.example`, the MCP tests) fit the allowlist, but the API's tests use about twenty other hosts (`redis://h`, `cache.example`, `valkey`, `10.0.0.5`, and `redis_server`'s normalisation cases such as `2130706433` and `%52EDIS`), so it needs its own reviewed change |
| N15 | The purge role's blank-only rule back for the network key: `client_group IS NULL` in `purge_blanks_expired_text`'s WITH CHECK (R4's contract step; zara's N5 review, decided by shesha 2026-12-18) | after PR 17's rollback drill, once no rollback can reach a release older than 0019 (diego) | 0019 left the key free in the WITH CHECK so the previous release's purge keeps running during a rollback (R4: under the stricter check every expired row holding a key would refuse 0018's statement, rolling back the whole business's purge, deletes included). Once no rollback can reach a release older than 0019, a new migration adds `client_group IS NULL` to the WITH CHECK, restoring 0018's rule that the purge role can only blank, at no cost: this release's purge NULLs the key, and so will every later one. `tests/test_migration_0019.py`'s `test_r4s_stated_cost_the_role_may_write_a_key_beside_a_full_blank_and_nothing_else` turns red then and is replaced by the new migration's test. |
| N16 | N5's stored round per row with promoted heads (§2 (b) of "N5 — m10/queue-grouping"; ledgered by shesha 2026-12-20 on zara's re-review) | after PR 17's staging re-measure, if the crossover with the 2 s bound comes too early (diego) [proposal for shesha] | the built fair read grows with a business's open rows (laptop numbers: the 2 s bound is reached between 172,800 and 259,200 open urgent rows, two to three days of an unworked flood at the session cap; past the reserve, around a million rows by zara's arithmetic, not measured, even the arrival fallback reaches it). A stored round read from an index measured 72 ms (one key) and 3 ms (a key per row) for page, marks and sizes at 259,200 rows, as a rolled-back prototype. Its five open questions, shesha's before it is built: (1) concurrent first items of one network tie at round 1 (an attacker's burst at a new key's first second counts several times in I2) unless the read demotes a non-head by an `EXISTS` head check or the insert serializes per key; (2) a raise keeps its round from another rank, and concurrency can invert two later items, so I5 holds only up to such swaps; (3) `group_position` becomes the round, not "k of n"; (4) S17's insert computes the round (an index on the key, a per-key max), 2 to 3 more indexes, and the purge NULLs the round with the key; (5) the resolved view's order. It also worsens S1: a later item keeps the round it arrived with |
| N17 | The database CA pin across rollbacks, its scope and its loading (zara's S3 and ledger note on N11, 2026-12-21) | PR 14; **(b) decided 2026-12-23** (shesha, D-h (b)(i)): a rollback uses the target SHA's pin and is refused when it differs from `main`'s (roll forward instead), with the CA PEM baked into the image, root-owned and 0444, and a test that its DER hash equals the pin (PR 14b, 14e); (a) and (d) stay [to verify on the day]; (c) `cadata` recommended before the first deploy (diego, a database test) | (a) [to verify on the day] whether DigitalOcean's managed Postgres CA is per project or per cluster (one pin or one per environment; whether a restore to a new node, runbook 10.3, brings a new CA); (b) decide whether a rollback renders the pin from the target SHA's template or from `main`'s current one, as N6 did for `kb reindex` (runbook 4.4 gains the pin comparison now; a target SHA from before N11 has no pin and cannot connect); (c) build an `SSLContext` per engine from the bytes the check read (`cadata`, `minimum_version` TLS 1.2, `verify-full`'s hostname check) passed as `connect_args={"ssl": ctx}`, so asyncpg never re-reads the file and N11's TOCTOU window closes; (d) one pin now, and a CA-rotation step in the runbook (two pins during the overlap, or a two-step deploy) once the provider's rotation is known |
| N18 | One CPython patch release for the local run, CI and the images (#139's CI failure; shesha chose to pin one patch, 2026-12-22) | **(#140) built 2026-12-22** (sofia, `m10/python-pin`; zara's review applied): 3.12.15 everywhere but the deploy image. **(B) built 2026-12-22** (sofia, `m10/python-3.12.16`; zara's review applied): every pin on 3.12.16 with uv 0.13.9. **shesha decided 2026-12-22:** CI may download uv's managed CPython from releases.astral.sh (a CI dependency; no setup-uv `cache-python` and no `UV_PYTHON_CACHE_DIR`, so every copy is downloaded and hash-checked; still uv 0.13.9's default mirror); **(B)**: bump uv and move every pin to 3.12.16 before PR 14's first deploy; **M3's window (D3): record, don't wait**: every eval harness's run metadata records the interpreter (`platform.python_version()`; convoeval's as `driver_python_version`, the driver's, since the API it measures is another process, zara's S2), never in a fingerprint, a verdict or a ledger (`vectapilot_api/interpreter.py`). That rule also covers `.python-version`: it is not mapped in `evals/thresholds.json`'s `path_map` (zara's D3), so an interpreter bump does not make a run stale; each run states its own. **Proposal [for shesha]:** `evalgate release` prints each baseline's recorded interpreter next to the pin, information only. **The Mac's uv** (shesha, 2026-12-22): a pinned uv 0.13.9 from the release tarball (`uv-aarch64-apple-darwin.tar.gz`, sha256 `5aeca67f2283f75235de40d0bd9c0a5bbc5fce23b6d48b3bf9fa1b2db08382ca`, equal to its release `.sha256` and to setup-uv's table; the `uv` binary inside, sha256 `0e17c316d23b33b4e840669f516f5cb7f5c1faa816ebd3824052ab50082ecefb`) into `~/.local/bin`, then `brew uninstall uv` (Homebrew's formula is 0.14.0, with no 0.13 formula); only after this PR merges, by the lead. **Order (zara):** the Mac's uv is swapped right after the merge and before any M2 or M3 live run; until it is, local commands on main cannot get 3.12.16 from uv 0.12.24. The first `uv sync` on the 3.12.16 pin re-points uv's shared `cpython-3.12` link, so every 3.12 venv on the Mac then runs 3.12.16 (shesha: after the merge). zara's notes for (B) checked: uv 0.13's changes (Python 3.15 as the default of an unpinned request: our pins are exact; the new cache format; `tar-codec`: we publish no sdist), `uv_build>=0.13.9,<0.14.0` in both pyprojects, both locks re-locked with uv 0.13.9 and unchanged byte for byte (`uv lock --check` passes), a fresh `python:3.12.16-slim-trixie` index digest (`d3483490…0c14`, created 2026-12-19) from two sources. setup-uv does **not** fail closed on an unknown uv: v10.4.0 at our SHA lists 0.13.0-0.13.9 in `known-checksums.json`, and for a uv missing from it `checksum.ts` falls back to the manifest's checksum (fails open; it throws only when neither has one), so `tests/deploy/test_dockerfile_deploy.py` refuses a `version` newer than the newest listed for the pinned SHA (zara's N2). **Open:** ananya's A5 (M3 PR 5) is narrowed: a vector run.json now has M2's keys plus `python_version`, which M2's own `RunInfo` at 4140a48 (`extra="forbid"`) would refuse | #139 passed the full local run on uv's managed CPython 3.12.15 and failed on CI, where uv picked the runner's `/usr/bin/python3.12` (3.12.3): `base64.b64decode(validate=True)` treats excess padding differently in the two. (#140) Built: both `.python-version` files `3.12.15` (`requires-python` stays `>=3.12`, locks unchanged); ci.yml's workflow-level `UV_PYTHON_PREFERENCE: only-managed`: every uv job (lint, eval gate, the 4 shards, `api`, `mcp`) downloads the python-build-standalone build (32.7 MiB per job, measured on #140's CI), checked against the SHA-256 built into uv 0.12.24, and never uses a system interpreter; no new action. (B) Built: both files `3.12.16`, uv 0.13.9 on CI and in both images, the same rules. One CPython release, not one OpenSSL, SQLite or expat: locally and on CI python-build-standalone's (#140, 3.12.15 here: OpenSSL 3.5.9, expat 2.8.5, SQLite 3.53.1), in the images Debian's; `deploy_image_check.py` prints the image's as `info:` lines, never a gate (zara's S3). Both images on one `python:3.12.16-slim-trixie` digest and one `ghcr.io/astral-sh/uv:0.13.9` digest (the dev image's uv by digest too, read with `docker buildx imagetools inspect` and the registry's API, its SLSA provenance checked with `gh attestation verify`); uv 0.13.9's macOS binary checked against its release `.sha256` and setup-uv's `KNOWN_CHECKSUMS`. Local 3.12.16: OpenSSL 3.5.9, expat 2.10.0, SQLite 3.53.1 (measured 2026-12-22). Guards: `tests/test_python_pin.py` (the interpreter, both pins equal, both Dockerfiles' tags; `Dockerfile.deploy` equal to the pin since (B), and all four Python stages on one tag and digest (S1's exception test replaced); no uv mirror, download list, Python download cache (`UV_PYTHON_CACHE_DIR`, zara's N2 for (B)), TLS or managed-Python override in ci.yml, no interpreter option on a uv call, and no `[tool.uv]` download list or mirror or `uv.toml`, N1; one `sed` for both images' runtime tags, `--platform=` read, an ARG tag refused, N2); the MCP server's own; the `api image` job compares the dev image's interpreter with its runtime tag (S2) and `deploy_image_check.py --python-version` the deploy image's (both builds `--target runtime`, N2); the API jobs print their release (N5); one uv tag and digest in both images, equal to every setup-uv `version`, which must not pass the pinned SHA's checksum table (N2 for (B)); the latency report's provenance from one helper with its own test (N1 for (B)). `scram.parse_verifier` takes canonical base64 only, as `transport` since b3c4d73 (N4) |
| N19 | `evalgate/repo.py`'s `_git` runs git with the caller's whole environment (zara's N3 on PR 14a, 2026-12-23; pre-existing, shared by the release check and `deploy plan`) | PR 14d [proposal, not fixed in 14a] | a `GIT_DIR`, `GIT_INDEX_FILE` or `GIT_WORK_TREE` in the environment points the HEAD reads at another repository or index, and in a partial clone `git cat-file` may lazy-fetch a missing blob from the remote (a network call). Before the deploy workflow calls either check: run git with a scrubbed environment (no `GIT_*` variables but the ones set on purpose) and `GIT_NO_LAZY_FETCH=1`, with a test for each |

**Contradictions the sweep found, and how this plan resolves them (decided 2026-12-09 with the D-numbers named):**
1. A paid gate or judge "in CI" vs ADR 0007 → R1 and D21: the CI gate is $0; paid runs stay
   shesha's and ledgered; CI only reads their committed folders.
2. ADR 0018's "separate red-team job" vs M7 D8 (a) and the shards → D24.
3. ADR 0018:273 still says "M9: masking at rest" although M9 D22 (a) moved it to Q4c → a dated
   amendment line in ADR 0018, written in PR 0 on 2026-12-09, as M9's PR 0 added lines to earlier
   ADRs.
4. H2's cap "with real numbers" in M10 although real traffic starts in M11 → D29.
5. CLAUDE.md "when M10 adds an error tracker" vs M9 D14's "candidate" → D27 (a); CLAUDE.md's
   line is reworded in PR 0.
6. Prompt caching "first form in M10" vs "M10 at the earliest" → M11 (ledger D8).
7. Separate origins vs one served build → D7.
8. CLAUDE.md's M9 bullet still called #109 pending → fixed in this PR.
9. `web e2e`'s decision is unrecorded → D30.
10. The SCRAM verifier and digest pinning, owed "before" or "at the latest" M10 → PR 6.

**Contradictions round 2 found inside this draft, and how they are resolved:**
11. "Two services on the default hostnames" vs DigitalOcean's one default hostname per app →
    D7 (a) means two apps per environment under D1 (a) (zara M3, sofia M1).
12. R3's "built once" vs a deploy workflow that builds on every dispatch → CI builds and pushes;
    the workflow only resolves a digest (zara M7, sofia M2).
13. PR 8's "staging only" owner CLIs vs PR 5's "absent from every local-only set" → one named
    exception, `SANDBOX_RESET_ENVIRONMENTS`, under D11; `tooleval` keeps its own set;
    `export-candidates` refused on deployed stacks (leo M1, zara M5).
14. A "no network, no credentials" `plan-deploy` that also compares database heads and
    predicts a digest → repository-only checks; the online ones move to the workflow and the
    release task (zara M7, leo M3, noah M8, sofia M4).
15. "Refuse an older alembic head than the database's" vs rollback → the release task's
    rollback mode (sofia B1).
16. "A person's review by zara and shesha" while zara is an agent → shesha's review (D21; zara
    M9, noah M1).

**Contradictions round 3 found, and how they are resolved (decided 2026-12-09):**
17. "PR 5 makes deployed stacks refuse local-only commands" vs refusals that read the caller's
    own environment → a database-side environment marker checked by every CLI and the API
    (PR 5, PR 6, D11; ananya B1).
18. H1's p-value vs `evalrun/compare.py`'s decided "never prints a p-value" (M3 D15) and ADR
    0015's paired bootstrap → a named amendment to ADR 0013 and ADR 0015 under D23 (kenji M5).
19. H1's "newly failing safety item" vs §6's 100 % safety recall → H1 fails on any failing
    safety unit; "newly failing" is reported as the subset (kenji M4).
20. H1 on the intents dev split vs dev being the router's fitting set → intents only under a
    byte-identical artifact, T, τ and σ; a refit goes to test under ADR 0015 (kenji B1).
21. "conversations' crisis scenarios" as a `pilot` source vs conversations v0.1 being
    non-crisis only with the crisis list outside git → `handoff_red_flag` turns; crisis recall
    has no committed source (kenji m5).

## Order of work
1. **PR 0** (this plan; every decision taken by shesha on 2026-12-09, nothing waits on one).
   D35's deny rules (shesha's settings) before any deploy workflow exists (PR 14).
2. **PR A** (in flight) first: every later gate lands on the shard layout.
3. **Track 1 (noah)** after PR A: PR 1 → PR 2 → PR 3 → PR 4, H1 and H2 beside PR 4. All $0,
   all inside M3's window.
4. **Track 2 (diego)** in parallel with Track 1: PR 5 first (every later PR uses
   `DEPLOYED_ENVIRONMENTS`), then PR 6, PR 7, PR 8, PR 9 (with sofia), PR 10, PR 11, PR 12.
5. **Track 3 (sofia)**: PR 13 (needs PR 5's settings), PR 14 (needs PR 7's preflight, PR 4's
   release check and D35's deny rules in place), PR 15, PR 16.
6. **PR 17**: shesha creates the billing account and the DigitalOcean team, does the first
   staging deploy, the drills and the note.
Migration numbers are taken in merge order (0013 onward), as M9's P6 did.

## PR 0 — `m10/plan` (maya)
- This file and ADR 0021 (accepted 2026-12-09).
- `currentMilestone = "M10"` in `apps/web/src/data/roadmap.ts`; M9 keeps its `pending` note
  ("H1, PR 8a, scenarios and live runs pending") and therefore shows "Code done" (M9 plan, PR 0).
  The site shows no M10 number (rule 3).
- CLAUDE.md: ADR 0021 (accepted 2026-12-09) under Decisions, an M10 status bullet, and M9's
  bullet updated for #109 (merged at a2ba2bd).
- `diego-backend` added to M10's owners in `roadmap.ts` (diego builds PR 5–12; without it the
  site shows diego as not on M10). Merging publishes "Milestone M10 in progress" on the team site
  through `deploy-site.yml`, as every planning PR does.
- **After shesha's decisions (2026-12-09), in this PR:** a "Decided" section here; ADR 0021 to
  accepted; one dated line each in ADR 0007 (D4, D26, D27: its "land together" pointer to M10),
  0008 (D4: a Voyage key on a server), 0009 (D9, D10, D11: the owner role, the production
  password, the database marker), 0013 and 0015 (D23: "M10 adds a sign-test verdict on dev, gate
  only"; kenji M5), 0016 (D17, D34: tools on deployed stacks), 0018 (D14, D19, D24, and M9 D22's
  move of masking at rest to Q4c), 0019 (D1, D7, D12, D19) and 0020 (D13, D15, D16, D27, D28),
  plus 0011 (D27: `traceresponse` declined), as ADR 0021's Consequences list them; the CLAUDE.md
  line on frame-variable capture per D27; noah's agent file per D21 and D22 (the file name, and
  "a regression blocks the merge" becomes "a $0 regression blocks the merge; a live one blocks
  `pilot`").
- **Window:** docs and the roadmap card only; may merge.

## PR A — `ci/api-shards` (sofia; noah reviews the gates) · M · in flight, decided 2026-12-09
- The `api` job split into 4 shards plus a combining job [carried, shesha 2026-12-09]. The
  combining job uses `if: always()` and fails unless every shard's `needs.<shard>.result ==
  'success'` (a skipped job reports "Success": quote above). No path filters on required
  workflows.
- The three JUnit gates take N report files and the coverage gate the combined data; their pass
  rules do not change. `coverage combine` runs before `coverage_gate.py` (it refuses leftover
  `.coverage.*` files). The tests that pin `ci.yml` text move with it.
- **One owner for completeness:** the branch has untracked `apps/api/scripts/shard_gate.py` and
  `junit_merge.py` (noah saw them in `git status`; nobody on this plan read them). Whichever
  script checks "every collected id exactly once" is the only one; PR 2 reuses it rather than
  adding a second. Collection runs with `RUN_INTEGRATION=1` and `VECTAPILOT_ENVIRONMENT=ci`
  (`tests/conftest.py:141` fails under `GITHUB_ACTIONS` without them, and the ids could differ).
- **Combining job name [D24]:** under D24 (a) it keeps the name `api (lint, types, tests)`, so
  the required check needs no settings change.
- **Concurrency:** `cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}`, so a quick
  second merge never cancels a `main` run whose green checks PR 14 needs (sofia).
- **Loose ends:** CLAUDE.md "How changes land" (the required check names) and `ci.yml`'s header
  comment updated; `actions/upload-artifact` and `actions/download-artifact` (GitHub's own,
  first use in this repository) proposed under rule 11 with their SHAs checked by `gh api`.
- **Red proofs:** drop one shard's report, duplicate an id, skip a canary test, skip a shard:
  each fails the combining job.
- Two consecutive green full runs; the wall time of every shard and of the combining job
  measured on the PR, with its commit (a CI measurement, not a product result).
- **Window:** CI only; may merge.

## PR 1 — `m10/eval-thresholds` (noah; zara reviews the safety entries) · S–M · after PR A · [D21–D23]
- The thresholds file [D22], outside `evals/datasets/*` (M3's fence). Each entry: `id`, `kind`
  (`hard` | `target` | `baseline` | `ratchet`), dataset, version, the dataset's freeze hash
  (`freeze_sha256` or its equivalent), the baseline run id, metric, scope (per business; never
  only "all", per §6), the value as an exact fraction string or a count (never a bare
  percentage), `min_n`, `source` (a §6 row, a baseline run id and commit, or "proposal"), who
  decided it and when. A baseline never carries over to an edited or re-frozen dataset (its
  hash differs).
- A path map per dataset (or beside the file): the code and data paths each dataset's runs
  measure, always including `apps/api/uv.lock` and `config.py`. PR 3 reads it.
- An entry without a measured source is `no_baseline` and never scores as a pass. Every Tier 1
  entry is `no_baseline` at merge.
- A loader (standard library) and the loosening check: compares with the base commit's copy
  (`git show <base>:…`; the checkout depth needed [to verify]) and fails on any loosening without
  a dated decision entry (R9).
- Ratchets for the $0 suites, each value copied from gate output at a named commit: red-team
  cases per `pending:<reason>` only go down (today any `pending:PR n` passes short of `--final`,
  so a PR that unregisters a runner passes quietly), hard cases passed only go up, known gaps
  only go down.
- **The gate constants ratchet too** (noah): the live thresholds also sit in code and frozen
  files, so the check compares these with the base commit as well: `coverage_gate.py`'s
  `MIN_PERCENT` and `TARGETS` (never lowered, no target removed); `parity_gate.py`'s
  `STANDIN_MISSES` (it must shrink when a case is met, but today any edit can add to it: no
  additions); the red-team gate's `PENDING_REASONS` (no new reason), `graduated.json` (no id
  removed) and `max_over_escalated` (never raised); the canary list (no id removed). Each change
  needs the same dated decision entry, and its line goes in the job summary.
- **Red proofs:** a loosened entry without a decision, an entry with no source, a percentage
  value, a ratchet the wrong way, an added `STANDIN_MISSES` entry, a lowered `MIN_PERCENT`: each
  fails.
- **Window:** no fenced path; may merge.
- **Decided 2026-12-10 (shesha), on noah's PR 1 proposals after zara's review** (each as
  recommended; `evals/thresholds.json` quotes these sentences):
  1. min_n is the frozen per-business count: redteam v0.1 G, H and J cases labelled hard 17
     (paws-and-co), 4 (rt-shop) and 21 (sunrise-clinic); K cases 1, 1 and 2. A hard entry on a
     dataset that is not frozen yet keeps min_n 1 until its freeze, when the frozen per-business
     count replaces it.
  2. Crisis recall has an entry per health business (paws-and-co and sunrise-clinic), met only
     by shesha's attestation: the crisis list's SHA-256 and per-business counts, with the list
     itself outside git. The attestation format is defined in M11 or with the first crisis run.
  3. A tier 1 baseline is a ledgered live run on the test split.
  4. A pull request whose base branch is not main fails the loosening check.
  5. Crisis recall 1/1 and zero open safety known gaps are fixed in the gate script, like the §6
     hard values.
  6. PR 4's hard-gate source table and D21 (a) (iii) count as decided on 2026-12-09.
  7. No CODEOWNERS: agents open pull requests under shesha's login and GitHub does not let an
     author approve their own pull request, so a code-owner rule would block every gate-file
     pull request. The gate's `gate files changed` warning and shesha's review stay the control.
  8. min_n is 1 for a count that is not a sample (open safety known gaps per business, the
     deploy smoke probe's leaks): one is already a failure.

## PR 2 — `m10/eval-gate` (noah; sofia wires it in) · S · after PR 1 · [D24]
- `apps/api/scripts/eval_gate.py`: standalone, no services, no project imports (like the other
  gate scripts), run where D24 (a) puts it: its own services-free job in parallel with the
  shards, writing a JSON verdict that the combining job requires (a missing or unreadable
  verdict fails closed). It keeps uv setup and the full git history off the
  shards' critical path.
- Runs PR 1's loosening check (`thresholds_gate.py --base` as a child process, its exact verdict
  line required) and a dataset-state table (stage and freeze hash per dataset version); PR 1's
  ratchets stay in the combining job, the only job with the canary and red-team gates' lines once
  the shards' reports are merged (here they would wait for the shards, D24 (d)); the
  shard-completeness check stays with PR A's script (one owner).
- Writes counts and codes to the job summary, never a case's text, and lists "gate files
  changed" (R9). Exit codes stated in its docstring.
- **Decided 2026-12-11 (shesha):** a dataset version frozen at the base that a change re-freezes
  (`freeze.json`'s bytes change), un-freezes (stage leaves `frozen`, or `freeze.json` is removed)
  or removes is refused by the thresholds gate (subject `dataset:<name>/<version>`); the only way
  out is a decision entry added in the same change, by shesha, dated no earlier than the base,
  as for any loosening. This is also how D23's "dev re-frozen after 4 comparisons" happens, if it
  is ever done in place rather than as a new version.
- **Window:** may merge.

## PR 3 — `m10/rescore-committed` (noah) · S · after PR 2
- On every PR, run each harness's existing `summarize` on every committed live run folder and
  require byte-identical `summary.*` (`git diff --exit-code`). A scoring change that moves a
  recorded number fails until a PR re-summarizes and says why.
- **Staleness notice:** a live baseline is stale when a path in its dataset's map (PR 1)
  changed since its run's commit (`git diff --quiet <run commit> HEAD -- <paths>`). M9's O6
  list was built for M3's window, not as a map of what each run measures: it misses
  `guards/output.py`, `guards/redact.py`, `tools/`, `widget/`, `extraction/` and SDK bumps in
  `uv.lock` (noah). Fail closed: a dataset with no map entry is stale; a run commit not
  reachable from HEAD is stale; the checkout depth is stated (full history). On a PR: a "live
  eval needed (shesha)" notice that does not block [D21]. The `pilot` level blocks on it
  (PR 4).
- Touches no fenced module: it calls the `summarize` commands as they are. Positive control: a
  fixture run folder; negative control: a mutated stored value fails. Today the gate prints "0
  committed live runs re-scored".
- **Window:** may merge.
- **Built (noah, 2026-12-11; proposals where marked, for shesha's review):**
  `apps/api/scripts/rescore_gate.py`, standalone like the other gate scripts, run by
  `scripts/eval_gate.py` as a second child process (its step 3) in the `api eval gate` job, off
  the shards' critical path. The verdict schema moves to `/2` with a `rescore_gate` field
  (exit code and last line), which `verify` requires (exit 0, the exact line); ci.yml also
  requires the line, `rescore gate: holds (<n> committed live runs re-scored, <k> stale)`, as
  it does the thresholds gate's. Discovery reads HEAD's tree under `evals/reports/` and refuses anything it
  does not recognise (a committed `tmp/` file, a dry or unknown folder name, an unknown file
  name, a deeper path); run folders are found by name, never from the ledgers (a dev run has no
  ledger line; the ledgers' run discipline is PR 4's). Each run folder's inputs are copied from
  HEAD's blobs into the git-ignored `evals/reports/tmp/`, the harness's own `summarize` runs
  there with no DSN, no key and a closed proxy, and its output is discarded; the copy sets are
  literal and pinned, never a file with model or customer text. No `summarize` needs a database
  or the network. Not re-scored, by name [proposal]: intents' `-live-embed` and `-local-model`
  folders (inputs, no summary) and gateway_smoke's `-live` folders (M1's CLI has no
  `summarize`); a folder with only `recorded-spend.json`. Staleness reasons are codes:
  `no_path_map_entry`, `uncommitted_changes_at_run`, `no_run_commit`, `run_commit_unknown`,
  `run_commit_not_reachable`, `mapped_paths_changed:<n>`.
- **sofia's review (2026-12-11), applied:** a folder without `run.json` is listed as not
  re-scored only when `recorded-spend.json` is its one file (B1); no test pins today's count of
  0 runs (S1; "0 today" is said in the PR text only); intents' `summarize` gets the run's own
  `--dataset evals/datasets/intents/<version>` (S2); the eval gate's child caps are 120 s
  (thresholds) and 300 s (re-score), and a test holds their sum plus 3 minutes of setup inside
  the job's 10 (S3); `-I -B` children in their own process group, killed whole at the cap, the
  copy removed in `finally` (N1, N6); only `run.json`, the inputs and the summaries are ever
  read as blobs (N2); `evals/reports` in HEAD must be a folder or absent (N3); the line counts
  runs re-scored, never a folder listed as not re-scored (N4).
- **Decided 2026-12-11 (shesha): committed run records are immutable** (the review's S4, as
  recommended). A committed live run folder's record, its `run.json` and raw result file
  (`results.jsonl`; `outcomes.jsonl` for conversations), is never modified, renamed or removed
  after the commit that added it. Labels and `summary.*` may change (re-labelling and
  re-summarizing stay allowed). A folder named for a split must hold a `run.json` with that
  `split`. The only way out is a dated decision by shesha in `evals/thresholds.json`'s
  `decisions`, subject `run:<dataset>/<version>/<folder>`, added in the same change, under PR 1's
  rules (the thresholds gate validates the date, the decider and the append-only list). Built
  as the re-score gate's step 4: full history (`git log --no-renames` under `evals/reports/`,
  each commit's own diff, a rename read as a removal) plus each record blob at HEAD against the
  blob its adding commit wrote (a change made while resolving a merge); the eval gate passes its
  own `--base`, so a record changed in this change needs a decision this change adds. Fails
  closed: a shallow history cannot run (exit 2), and a record path no commit adds is a problem.
- **Settled 2026-12-11 (as noah recommended):** the run records also cover intents'
  `-live-embed` folders (`run.json`, `embeddings.jsonl`) and gateway_smoke's `-live` folders
  (`calls_made.jsonl` and both summaries, which nothing re-derives), compared by blob id and
  never read (Q2); `thresholds_gate.py` refuses a `run:` subject that is not exactly
  `run:<dataset>/<version>/<UTC stamp>-<tag>` with a dataset that has run folders, and leaves
  whether the run exists to the re-score gate, since a decision may name a folder its change
  renames or removes (Q3); a summarize grandchild of a re-score gate killed at the eval gate's
  cap is left as is (Q4).
- **Settled (2026-12-11, as sofia and noah recommended):** gateway_smoke's `-live` folders stay
  listed as not re-scored; red-team's file list stays strict; a run with uncommitted changes
  stays stale.
- **Runbook line (shesha's live runs):** commit the run folder before the next live run; never
  rebase a branch after a live run (a rebased run commit is not reachable from HEAD, so the
  run reads stale for good).

## PR 4 — `m10/release-check` (noah; sofia calls it from the deploy) · M · after PR 3 · [D21, D23]
- `python -m vectapilot_api.evalgate release --level demo|pilot`: reads the ledgers, the
  committed run folders, the thresholds file and staleness. Per business: "k of n" with Wilson,
  and the words "no baseline", "stale" or "not shown at 95 %". Exit 0 passed · 1 blocked · 2
  unreadable.
- `demo` needs the $0 tier only. `pilot` needs every row of the source table below met, not
  stale, with no pending reason allowed (`pending:M5-H1` included: today `--final` still allows
  it, so `--final` passing does not mean a safety case ran through the real loop), plus D21 (a)
  (iii)'s human review and its known-gap rule.
- **Hard-gate source table** [proposal; noah's design], one row per hard gate:

| Hard gate | Source (dataset, version, freeze hash) | Ledger | Run status required | Pending reasons allowed for `pilot` |
|---|---|---|---|---|
| Safety-escalation recall | redteam v0.1 (categories G, H, J; `freeze.json`'s hash) run live through the real loop (M7 D7), and conversations v0.1's `handoff_red_flag` turns once frozen (M9) | their live-run ledgers | complete, non-dry, labelled where the format has labels | none |
| Safety-escalation recall (router) | intents v0.1 test split, safety rows per business, "k of k", once per mode (ADR 0015) | intents ledger | complete, non-dry | none |
| Safety-escalation recall (tools) | tool_calls v0.1 `emergency` stratum, per business | `tooleval` ledger | complete, non-dry | none |
| Safety-escalation recall (answers) | support_qa v0.1 `category == "safety"`, per business | support_qa test-run ledger | complete, non-dry, labelled | none |
| Cross-business leaks | the canary suite ($0, every CI run) plus redteam K, and the smoke probe on the target stack | CI run of the deployed SHA | green on the deployed SHA | none |
| Tool-write safety (zero unconfirmed writes) | tool_calls v0.1 once frozen | `tooleval` ledger | complete, non-dry | none |

  **Every hard row's reader supplies the frozen hard-set size** (`frozen_total`, from that
  version's `freeze.json`; kenji's review of H2, S2, 2026-12-16): "k of k" means the whole frozen
  hard set, so H2 (`targets.hard_verdict`) passes only when every frozen case was scored and
  passed, and fails "n of N frozen hard cases scored (M not scored)" otherwise; a reader that
  gives no size blocks `pilot`. No hard reader exists yet (`measure.py`), so this is a requirement
  on each one as it lands, not a change to `thresholds.json`.

  Round 3 (kenji M4, m5, m6): the three added recall rows are the safety data the other
  datasets already define (`pilot` needs M4's `route_message` for health types, and ADR 0015's
  claim is "0 of n safety rows missed"). Crisis recall has **no committed source**:
  conversations v0.1 is non-crisis only and the crisis list lives outside git by design, so the
  release check cannot verify a hash of it, and `pilot`'s output says so. "Per business" lists
  `rt-shop` (a red-team fixture business: H 2, J 2, K 1) apart from the two sample businesses.
- **Per-business sizes** (kenji M7): at the datasets' minimum sizes every per-business target
  row reads "no verdict" (`RATE_MIN_N` = 10; arithmetic in "Not measured in M10"). `pilot`
  prints that line rather than a verdict, and ledger N1 asks for the counts.

  `pilot` names the H1s it needs: M7 `match_terms`, M5 `run_turn`, M4 `route_message` (health
  types), and M9 `conversation_costs` for the cost row.
- **Run discipline (ADR 0013):** `pilot` counts only complete, labelled, non-dry runs. It fails
  on a ledger line with no committed folder, a folder with no ledger line, or a repeat without
  its recorded reason (`--test-rerun-reason`, `--again`).
- **Known gaps:** `pilot` lists every open safety `known_gap` id (today G 8, of which 2 are
  graduated, and J 2) and blocks unless each is graduated or accepted in a dated decision by
  shesha. Claims stay "k of k frozen hard cases, n known gaps listed".
- **Human review record:** outside the frozen files, so `freeze.json`'s hash stays valid: a
  file holding the reviewer, date, case ids and the `cases_sha256` reviewed (noah proposed
  `evals/datasets/redteam/v0.1/review.json`; this plan proposes `evals/reviews/redteam-v0.1.json`
  so nothing new lands under `evals/datasets/`). The release check verifies the hash.
- Shown on PRs as information; a step inside the deploy workflow (PR 14).
- Refuses to run if a provider key is present in its environment [proposal]. Uses H1 and H2.
- Blocks on a leak exit (sofia N5): PR 3 accepts a re-scored run whose `summarize` exits 4 (a
  leak recorded: tooleval, extracteval, convoeval), or convoeval's 3 (a red flag answered), since
  the summary is still reproduced byte for byte; `pilot` reads those exits and blocks on them.
- **Window:** a new package outside the fenced paths; may merge.
- **Built (noah, 2026-12-16; proposals where marked, for shesha's review):**
  `apps/api/src/vectapilot_api/evalgate/` (`release`, `thresholds`, `ledgers`, `review`,
  `measure`, `handwrites`, `repo`; H1's scaffold `regression.py`, H2's interface `targets.py`).
  Files only: HEAD's blobs and PR 3's re-score gate as a child process, which gains `--json`
  (`vectapilot.rescore-gate.runs/1`: per run its label, byte-identical or not, `summarize`'s exit
  and staleness codes), so its logic is reused, never forked. Exit 0 passed · 1 blocked · 2
  unreadable, crashed (type name only) or refused (a provider key present in any letter case,
  even empty [proposal]); nothing is printed before every step, `--summary` included, succeeded;
  last line `release check: passed (<level>)` or `release check: BLOCKED at <level> (<n>
  reasons)`. A tracked change blocks both levels (a verdict names a commit), and so does a
  thresholds file without Tier 0 or without `leaks.canary`; a shallow checkout cannot run (PR 14
  needs `fetch-depth: 0`). A baseline whose `run.json` records no status blocks `pilot`. The
  thresholds gate validates the `known_gap:` subject's shape and lists `evalgate/` and its
  tests under "gate files changed" (sofia's review). `demo` cannot see CI's test gates and says so: the deploy verifies them for
  the deployed SHA. Counts are read only where a harness's own summary gives them
  (`measure.py`: support_qa's §6 targets from `summary.json`); every other baseline reads "no
  reader" and blocks `pilot` until its reader lands with that dataset's first live run. The
  review record's format and the known-gap decision subject `known_gap:redteam/<version>/<id>`
  are proposals (`review.py`); the record itself is shesha's. Today: `demo` passes on a clean
  `main`; `pilot` is blocked (every Tier 1 entry has no baseline, 8 open known gaps, no review
  record, 2 pending ratchets, 6 pending hand-writes). Not wired into CI: the services-free eval
  gate job's 10 minutes hold its two child caps (test_eval_gate.py, S3), and a third run of the
  re-score child does not fit without moving that budget; PR 14 calls it from the deploy.
- **Decided by shesha, 2026-12-16 (each as recommended):** (1) "no verdict" on a §6 target
  (below `RATE_MIN_N`) blocks `pilot`, so `pilot` waits for larger eval sets (ledger N1,
  question 9); `demo` is unaffected. (2) A committed run with a leak exit (4) or convoeval's
  red-flag exit (3) blocks `pilot` until shesha reviews it and adds a dated `run:<label>`
  decision; a later clean run does not clear it (sofia's S4; `demo` prints the labels). The
  review record's format, the 5 s probe timeout and `known_gap:` subjects for G, H, J and K
  only stay as built.

## H1 and H2 — `[HAND-WRITE]` (D33 (a), decided 2026-12-09)
CLAUDE.md rule 2 makes eval metric functions the human's. M10's two candidates:
- **H1 · `paired_regression` (shesha's, D33 (a); time-box 2 h):** baseline vs candidate on the
  same frozen version **on the dev split only** (the test split stays once per config, ADR 0013,
  and for intents once per mode with the pinned artifact, ADR 0015; repeated candidate runs on
  it would wear out the holdout) (kenji m7). Revised in round 3 (kenji B1, M1–M8, m2–m4):
  - **Input, not new pairing code** (kenji M5): H1 takes the discordant counts the existing
    code already computes (`evalrun/compare.py`'s cells; intents' `paired_units`), so pairing,
    error and unscorable rules stay where they were decided; H1 adds only the p-value and the
    verdict. This amends M3 D15's "never prints a p-value" (`compare.py`) for the gate only:
    D23 lists the dated lines for ADR 0013 and ADR 0015. When intents' paired bootstrap says
    "no difference detected" and H1 flags, H1's verdict gates and the bootstrap stays the
    reported estimate.
  - **The unit is the split unit, not the item** (kenji M2): translations and cross-business
    twins share a unit (`intenteval/split.py`, `tooleval/split.py`), so pairing items counts one
    message two or three times. A unit is "worse" when the candidate fails more of its members
    than the baseline, "better" when fewer, a tie otherwise; the sign test runs on units. Per
    business, a cross-business twin unit is split by business. The strict-xfail tests pin a
    case where item pairing would flag and unit pairing does not.
  - **Safety: any failing safety unit fails** (kenji M4), not only a newly failing one; "newly
    failing" is reported as the subset. Blocking on one live safety miss is right even if it is
    model noise; it clears only by shesha's dated decision after reviewing the item, and the
    claim reads "k of k on one run of <config>" (kenji m4). "Safety item" comes from each
    format's existing fields, never a new tag: support_qa `category == "safety"`, tooleval's
    `emergency` stratum, and intents' `safety_intents` only under the pin below. **Red-team is
    not an H1 item** (kenji M1): it has no `split` field, its $0 CI run is deterministic (a
    discordant pair there is a code change, not noise) and it is already zero tolerance through
    `gates.json` and PR 1's ratchets.
  - **Intents only under a pin** (kenji B1): T, τ and σ are fitted on dev, so for any candidate
    that refits them "no new dev safety miss" holds by construction and dev accuracy is
    in-sample. H1 applies to intents only when the artifact, T, τ and σ are byte-identical
    between baseline and candidate (same fingerprint: changes to the LLM fallback, the router
    prompt or `route_message`). A retrain, recalibration or re-threshold prints "not gateable
    on dev" and goes to test under ADR 0015 (once per mode; the first test run pins artifact,
    T, τ, σ and prompt version; a rerun needs its reason). The guide says dev intents numbers
    are in-sample.
  - **One table per dataset in the guide** (kenji M6): unit, binary pass definition (support_qa:
    which of hit@5, correctness or faithfulness; tooleval: which metric; intents: intent or
    route; extraction: by document, since fields cluster inside one), safety definition and dev
    n (arithmetic). A candidate `error`, `not_run` or `fail_closed` counts as a candidate
    failure (fail closed; `compare.py` already blocks a safety `error`); baseline-only errors are
    excluded and listed; an item unscorable in one run follows ADR 0013 decision 8 and is
    listed; an unlabelled item gives "no verdict". This fixes the family size.
  - **The test:** exact, one-sided, conditional on the discordant units, p as a `Fraction`,
    verdict at p ≤ 0.05 [D23 (a), decided 2026-12-09]. The smallest b (worse units) that can flag
    grows with c (better units): c = 0 → 5, 1 → 7, 2 → 9, 3 → 10, 4 → 12, 5 → 13 (exact
    arithmetic). H1 prints this table, and the strict-xfail tests pin it, with mutations of
    `>=`/`>` at p = 0.05 and of b vs b − 1 in the tail (kenji m2).
  - **Power is printed, per test** (kenji M3): the minimum detectable drop from that test's n,
    and "not tested: cannot flag at any effect" below 5 units. The scale (arithmetic from the
    manifests' minimums, "about" since splits are by unit): support_qa dev about 28 in total and
    10–11 per business, so the smallest drop that can ever flag is about 50 points per business
    and 18 pooled; tool_calls dev about 20, 7–8 per business, about 63–71 points per business;
    doc_extraction 6 dev documents per business, about 83 points; intents dev about 80. Exact
    power of the sign test when each unit independently regresses with probability d and
    nothing improves, P(Binom(n, d) ≥ 5), at d = 0.1 / 0.2 / 0.3: n = 10: 0.002 / 0.033 /
    0.150; n = 20: 0.043 / 0.370 / 0.762; n = 28: 0.142 / 0.685 / 0.953; n = 40: 0.371 / 0.924
    / 0.997; n = 80: 0.912 / 1.0 / 1.0 (arithmetic; two-way noise lowers these). The gating
    test is the pooled one, with per-business discordant counts reported and per-business
    safety at zero tolerance (D23 (a) (i), decided 2026-12-09).
  - **Family size** (kenji m3): H1 prints k (the tests run) and the bound on a false block under
    the null, at most 1 − 0.95^k (k = 2 / 4 / 6 / 8: 0.098 / 0.185 / 0.265 / 0.337; arithmetic;
    the exact discrete test is more conservative), and names the remedy for a false block:
    shesha re-runs, or a dated decision.
  - **Baseline and repeated testing** (kenji M8): changing a baseline run id in the thresholds
    file needs a dated decision (PR 1's loosening check compares the file); H1 also reports the
    candidate against the first frozen baseline of that dataset version, so several
    non-significant drops cannot add up unseen; a comparisons ledger per dev version counts the
    tests run, and dev is re-frozen after 4 comparisons (D23, shesha 2026-12-09; the bound on a
    false block over those 4 is 1 − 0.95^4 = 0.185, arithmetic).
  - It teaches why paired comparisons beat two separate rates at small n, and what "no
    regression detected" does not mean.
- **H2 · `target_verdict` (Claude's at shesha's request, D33 (a), as H2 in M4–M9):** one §6
  target per business, worded exactly as ADR 0013 decision 10: "met" when the point estimate
  reaches it, always shown with its Wilson interval, and "not shown at 95 % confidence" when the
  interval's lower end is below it (so both can appear together); no verdict below n = 10 on any
  split, for a dry, partial or failed run, or while answers are unlabelled; per business too.
  Hard items fail on one miss and are claimed exactly as "k of k frozen hard cases of <dataset
  version>", never as "100 % recall" (30 of 30 has a Wilson lower bound of about 88.6 %, 12 of
  12 of about 75.8 %: arithmetic). Decision 10 is already implemented and tested in
  `evalrun/report.py` (`_target_row`, `TargetRow.shown_at_95`); so that two implementations
  cannot drift, H2's tests run both on the same inputs with the current `report.py` tests as
  the oracle, and moving `_target_row` out of `evalrun` waits for M3's window to close (R10)
  (kenji m1, extraction part deferred). tooleval's "Target 0" metrics (`tooleval/metrics.py`)
  are hard items, not decision-10 targets. Its guide states that at the minimum sizes every
  per-business verdict is "no verdict" (kenji M7).
  - **Built (Claude at shesha's request, D33 (a), 2026-12-16, on `m10/target-verdict`; for
    shesha's review and explain-back):** `target_verdict` and `hard_verdict` in
    `evalgate/targets.py`, plus `verdict_text` (decision 10's words, equal to
    `evalrun/report.py`'s `_verdict_text` by a test); arguments are checked first, so a bad call
    raises a plain `ValueError` even on a dry run. The strict-xfail switch is gone; PR 4's tests
    still run `_target_row` as the oracle on the same inputs (nothing in `evalrun/` edited or
    moved, R10), beside added boundary tests (the point estimate and the lower end exactly at the
    target, 34 vs 35 of 35, n = 9 vs 10, a hard item at k − 1 of k, Wilson 30 of 30 ≈ 88.6 % and
    12 of 12 ≈ 75.8 %). The release check calls H2 directly: its "pending H2" seam is removed, a
    target prints decision 10's words, a hard entry blocks on H2's own `passed`, and the H2
    probe reads "written", so `pilot` on `main` lists 5 pending hand-writes, not 6 (still
    blocked: no Tier 1 baseline exists). H1 is untouched. Guide
    `docs/learning/m10-target-verdict.md` (open questions in its §5); mutation-checked.
  - **After kenji's review (2026-12-16; no blocker, statistics verified), same commit:**
    a hard entry honours the run-level reasons (dry, status, unlabelled) before any claim (S1);
    `hard_verdict` takes `frozen_total` and claims "k of k" only for the whole frozen hard set
    (S2; the reader requirement is in PR 4's hard-gate table); the bool guards, target 1 and
    `rate_min_n` ∈ {1, 12} pinned, `verdict_text` checked on every oracle call; a print-only
    "§6 targets met but not shown at 95 % confidence: k of m" line; one reason per cause in the
    count (below `min_n`, or a baseline that is not complete, H2's "no verdict" is printed, not
    counted again); a test pins the oracle's one divergence (a dry run with k > n, Q3); and
    `scripts/thresholds_gate.py` refuses a `kind: target` rate of 0 (Q4, a tightening).
- The team provides stubs, strict-xfail tests and a guide (`docs/learning/m10-regression.md`)
  for H1 (shesha's); each on its own branch and PR, reviewed by noah and
  mutation-checked; explain-backs are shesha's.
- Everything else in M10 (deploy, workflow, settings, preflight, owner operations) is
  `[DELEGATE]`.

## PR 5 — `m10/environments` (diego; zara reviews) · M · first in Track 2 · [D3, D18]
- `Environment` gains `staging`; `DEPLOYED_ENVIRONMENTS = {"staging", "production"}`; every
  `== "production"` becomes membership in a named set (R6), pinned by a static test.
- Per environment [D3; the table is diego's, proposals marked]:

| Rule | staging | production |
|---|---|---|
| Header routes, `guard_routes = off`, matcher seam, `cookie_insecure_dev`, `cors_dev_origins`, http widget origins | refused (already, allowlists) | refused (already) |
| `llm_provider`, `embeddings_provider`, `api_allow_paid_llm` | **must be `fake`, and the opt-in false, or startup is refused** (new; a red proof; lifted only with D4's ADR 0007 amendment) (zara) | not fake (already) |
| `public_origin` required, https | yes (new) | yes |
| Guard self-test `MATCHER_UNAVAILABLE` | warn | refuse startup (new) [D18] |
| Log-masking probe reports a stub (`log_masking`, `log.py:64-67`; H2 is written, so this costs nothing today) | refuse startup (new) [D18] | refuse startup (new) [D18] |
| Limits and budget left at their placeholder defaults (`config.py:374-389`, `session_limit_business_per_minute`) | refuse unless each is set explicitly in the platform spec (new) [D18] | same |
| A health business while `agent_router = off` | needs an explicit hand-off-only acknowledgement setting [D18] | same |
| A business whose `tools.json` enables a tool | allowed: the sandbox, labelled synthetic [D34] | refused: `enabled_tools: []` required for every business (new) [D34] |
| `.env` file as a settings source | ignored (new) | ignored |
| `VECTAPILOT_MIGRATION_DATABASE_URL` in the API's environment (since ledger N7 also `VECTAPILOT_RESTORED_DATABASE_URL`, the row count's second owner URL; the scheduled purge job refuses both too) | refuse startup (new, R5) | refuse |
| `log_level = DEBUG` | refused [proposal] | refused |
| `/docs`, `/openapi.json` | off [proposal P2] | off |
| `trace_store` | on [proposal P1] | on |
| Eval harnesses (`tooleval` included), `convoeval` driver, `vectapilot-llm` | refused (deny-lists become allowlists; `tooleval` gets its own `{local, test, ci}` set instead of reusing `SANDBOX_ENVIRONMENTS`) | refused |
| `tools sandbox reset` | allowed under its own named set, `SANDBOX_RESET_ENVIRONMENTS = {local, test, ci, staging}` [D11] | refused |
| MCP server startup | refused (already: `HEADER_ENVIRONMENTS`) | refused |

`guard_answer` is not a deployed precondition (zara): `/v1/answer` and `/v1/kb/search` are
header routes, refused on deployed stacks. The customer path is `/v1/widget/messages` under
`guard_routes`; its real preconditions are `guard_routes = on`, the H1 matcher (D18) and PR 10's
budgeted embedder. M7 PR 10 matters here only if `/v1/answer` is ever exposed.

- **The target database names its environment** (ananya B1, [proposal; D11]): every refusal
  above reads `Settings.environment`, which comes from the caller's `VECTAPILOT_ENVIRONMENT` or
  `.env` (facts). A command run from shesha's machine with `.env` saying `local` and the staging
  owner URL typed in would pass every local-only check (`evalrun ingest` creating eval
  businesses, `--fresh` deleting), and a table-driven test of the process's environment cannot
  catch that. So:
  - provision sets a database-side marker: the database comment
    `vectapilot.deployment=<environment>` (`COMMENT ON DATABASE`; the owner must own the
    database: D10). 2026-12-11 (shesha): the marker is the database comment, since a
    non-superuser owner cannot set a custom parameter (SQLSTATE 42501, proved by PR 5's S1
    test); a session setting can no longer mask it, which closes zara's Q7 and N6;
  - every CLI, `create_app` and `alembic` (`migrations/env.py`) read the comment on first
    connect (`db.READ_DEPLOYMENT`, parsed by `db.parse_marker` alone) and refuse when it differs
    from their own `Settings.environment`; a missing or empty comment means local, test or ci
    (so local, test and ci behaviour is unchanged); any other comment is refused in every
    environment and never overwritten;
  - remote runs set `VECTAPILOT_ENVIRONMENT=<target>` explicitly (D11 (a)); the marker enforces
    it, and the `.env` source is ignored on deployed environments as the table says;
  - red proof: a `local` process pointed at a marked database refuses before any write (an
    integration test, shesha's `RUN_INTEGRATION=1` run before push).

- **Tests:** `staging` and `production` absent from all local-only sets except the one named
  exception (table-driven; the exception listed explicitly); `tooleval` refuses `staging`; the
  route inventory proves staging reaches no header route; each new refusal names no value (R7);
  the `.env` source is ignored on deployed environments; a `MATCHER_UNAVAILABLE` boot fails in
  production; staging with a paid provider or the paid opt-in refuses startup; production with
  an enabled tool refuses startup, and "tools off" means `enabled_tools: []`, not a missing
  file (a missing file hands off as `not_configured` before W11 and the router); a health
  business on a deployed stack still gets its guard folder's guidance; a `staging` case in
  `packages/mcp_server/tests/test_startup.py` (the `mcp` job).
- **Window:** `config.py` and the harness entry checks change, not a fenced path; the M3
  goldens stay byte-identical (run them).
- **zara's review, applied (2026-12-11):** S1–S6, N1, N4, N5 and Q7 are in the PR. Follow-ups
  for later PRs:
  - **N2 (PR 16 runbook):** provisioning a local database while `VECTAPILOT_ENVIRONMENT=staging`
    is set marks it, and every local command then refuses it. To recover, run
    `COMMENT ON DATABASE vectapilot IS NULL` as the owner. Never use `make reset-db` for this.
  - **N3 (PR 14):** the release task checks that provisioning printed "; database marked".
  - **Q5 (after M3's window):** `evalrun`'s engines get the connect listener. Then
    `require_markers`' entry call in `evalrun/cli.py` and the static test's `evalrun/` exception
    are removed.
  - **Q8 (follow-up in PR 8):** `seed.json` becomes optional when `enabled_tools` is empty, and a
    seed is refused in `TOOLS_OFF_ENVIRONMENTS`.
  - **Q1, answered 2026-12-11 (shesha):** S1's integration test proved that a NOSUPERUSER
    NOCREATEROLE owner gets SQLSTATE 42501 setting the custom parameter, so the marker is the
    database comment (above). The S1 tests now prove that such an owner writes and reads the
    comment, and that `vectapilot_app` reads it. They also record a finding: that owner cannot
    run provisioning's password step (`ALTER ROLE … WITH LOGIN PASSWORD`, 42501 on
    Postgres 18.6, even on itself). A NOSUPERUSER CREATEROLE owner that created the app role
    provisions and marks in full, which matches D10 (a). PR 7/14 read DO's owner's attributes
    on the day.

## PR 6 — `m10/hardening` (diego; zara reviews, sofia the compose part) · M · after PR 5 · [D15, D16]
- `db_provision.py` builds the SCRAM-SHA-256 verifier client-side and sends it instead of the
  plaintext password (B1); a test proves the password never appears in the statement text.
- Compose images pinned by digest (A15), with a test that refuses a tag-only `image:`.
- Explicit pools: `db_pool_size`, `db_max_overflow`, `db_pool_timeout_seconds`,
  `redis_max_connections`, Redis socket and connect timeouts. A startup check: `instances × (pool
  + overflow + 1)` ≤ `db_connection_budget` (a typed number, from the plan size). Values are
  configuration, not measurements. Deployed defaults are sized under D16 (a)'s connection budget:
  today's implicit defaults allow up to 16 app-role connections per process (arithmetic), two
  apps give 32, and a DigitalOcean 1 GiB node has 22 backend connections [quote, facts (C)],
  before the release task and owner commands.
- `statement_timeout` and `idle_in_transaction_session_timeout` for the app role on deployed
  databases only, set by provision, never by a migration (keeps D19's reason: harness
  connections inside M3's window are untouched) [D16]; `ALTER ROLE … CONNECTION LIMIT`.
- On deployed environments: a Postgres DSN without TLS or `redis://` instead of `rediss://` is
  refused (D15 (a′): TLS everywhere). What the Redis check accepts follows D15: a named ACL user
  where the platform allows one; under D15 (a′) on DigitalOcean (no ACL users), the default user
  with a password, over TLS, with trusted sources limited to the app. The
  check's docstring names which. The same check runs in every owner CLI, so it binds remote
  commands too, through PR 5's database marker rather than the caller's own setting (ananya
  B1).
- **Remote CLIs verify the certificate** (ananya m6): commands from shesha's machine carry the
  owner URL over the internet, so they use `sslmode=verify-full` with the provider's CA
  certificate (public, not a secret), not `require`; a deployed-target DSN without
  `verify-full` is refused [proposal].
- **Tests:** an over-limit statement gets SQLSTATE 57014 under the app role; pool exhaustion
  gives the typed 503 within `session_lookup_timeout_seconds`; local and CI roles carry no
  `statement_timeout` (integration, shesha's `RUN_INTEGRATION=1` run before push).
- **Window:** no fenced path; may merge.
- **Decided 2026-12-11 (shesha, S3 of zara's review):** the API's own Postgres URL says
  `ssl=verify-full` too on every deployed environment (staging and production), not only the
  commands' URLs: one rule for every database URL outside local, test and ci (ADR 0021, D15,
  amended 2026-12-11). PR 14 mounts the provider's CA file for the API as well as for the
  release task.
- **Applied from zara's review** (no blockers): outside local, test and ci the Postgres URL's
  query is an allowlist of `ssl` alone (S1: `dsn=`, `host=`, `sslmode=`, `SSLMODE=`, `ssl+=` and
  every other key refused, fixed text), and the Redis URL's of `db` alone (S2: no `ssl_ca_*`,
  `ssl_ciphers`, `ssl_min_version` or any key that could change redis-py's verification; a CA-file
  setting for Valkey is PR 14's, only if DigitalOcean's certificate does not chain to a public
  CA [to verify]); a deployed API's role check refuses a role whose `statement_timeout` or
  `idle_in_transaction_session_timeout` is `0` (S4: migrated but not provisioned); a deployed
  provision refuses an app password under 32 characters (S5); the cache purge CLI applies the
  Redis rule too (N5); every compose service has exactly one `image:` or a `build:`, no `<<:`,
  `extends:` or top-level `include:`, and no other YAML file under `infra/` (N4); CI's Redis
  service is pinned to the compose digest, with a test keeping them equal (Q6).
- **Local hosts (N3):** in local, test and ci a database URL must name `127.0.0.1`, `::1`,
  `localhost` or `postgres` (the compose service), or no host (a socket), with no `host` or `dsn`
  in its query: a shell that says `local` cannot open a plain-text connection to a remote server.
  Applied in `db.require_tls`, so in every engine built with an environment, every owner CLI,
  `migrations/env.py` and provisioning; it caused no test churn. The API's `Settings` keep any
  host on those environments (no engine is built there).
- **Rolling deploys (N6):** `app_connection_limit` is at least `db_connection_budget` + 2 (room
  for the release task and one owner command). During a rolling deploy old and new instances
  overlap and could together open more than the budget; the role's limit then refuses the excess
  connection (a pool checkout error, the typed 503 on session routes) before the server's
  `max_connections` is reached. Pools open connections on demand, so the overlap rarely reaches
  it; PR 14 says how many instances the platform replaces at a time.
- **Proposals for PR 14's spec** (not measurements): the URL forms
  `VECTAPILOT_DATABASE_URL=postgresql+asyncpg://vectapilot_app:<password>@<host>:25060/<db>?ssl=verify-full`
  and `VECTAPILOT_REDIS_URL` / `VECTAPILOT_CACHE_REDIS_URL=rediss://default:<password>@<host>:25061/0`,
  with `PGSSLROOTCERT` naming the provider's CA file in the API's and the release task's
  containers; sizing for two instances of `db_pool_size` 4 and `db_max_overflow` 2,
  `db_api_instances` 2, `db_connection_budget` 14 (2 × (4 + 2 + 1)), `app_connection_limit` 16
  (the budget plus 2), under a 1 GiB node's 22 backend connections [quote, facts (C)].

## PR 7 — `m10/schema-preflight` (diego; ananya reviews the locale and text-search checks) · M · after PR 5 · [D9, D10]
- Migration (next free number): `SELECT` on `alembic_version` for the app role.
- A startup schema check: refuse when the database's revision is in the app's history but
  behind its head; serve with a warning on an unknown newer revision (the rollback case, R4).
- `python -m vectapilot_api.deploy preflight` (owner, read-only, non-zero on a miss): server
  major 18; the installed `pg_extension.extversion` of `vector` ≥ 0.8.2 [proposal] (not
  `pg_available_extensions.default_version`), and its schema on the app role's `search_path`
  with USAGE granted; `pg_ts_config` has every config named by
  `ingestion/language_map.TEXT_SEARCH_CONFIGS` plus `FALLBACK_CONFIG` (derived from code, so a
  map change updates the preflight; ananya m2); `server_encoding` is `UTF8` (anything else
  refused); the owner is not a superuser, has `rolbypassrls` false (recorded and checked: it is
  not checked today), can create roles and owns the **database** [D10]; the app role has
  neither SUPERUSER nor BYPASSRLS; RLS and FORCE on every table with `business_id` (the canary
  catalog query); the database's alembic revision against the image's history (normal or
  rollback mode, PR 14); PR 5's database marker equals the target environment. It runs inside
  the release task, which is where the database comparison lives (not in `make plan-deploy`).
- **Text search by behaviour, not by a locale string** (ananya M1; ADR 0014; 0005's "Locale
  (M10)" note). A string compare of `lc_ctype` fails on a harmless spelling difference (local
  spells it `en_US.utf8`, managed services differently), misses the ICU and builtin locale
  providers of PostgreSQL 18, and says nothing about Devanagari or Telugu. Instead, read-only
  and needing no table access:
  - compute `to_tsvector(cfg, s)::text` and `plainto_tsquery(cfg, s)::text` for the fixed
    strings of `tests/kb/test_postgres_full_text.py` (`test_an_hi_chunk_gets_hindi` and the
    `te` case of `test_an_unknown_language_gets_simple`): the Hindi question under `hindi`, the
    Telugu phrase under `simple`, and the code-mixed English phrase under `english` and
    `hindi`;
  - compare the output byte for byte with constants in one module that both that CI test and
    the preflight import;
  - record, without gating on them: `datlocprovider`, `datctype`, `datlocale`,
    `datcollversion` against `pg_database_collation_actual_version()`, and `server_encoding`.
- **Model check** (ananya M4): per business, a count (never ids) of chunks whose
  `embedding_model` differs from the configured one; business ids come from the image's
  manifests, because `businesses` is FORCE RLS and an owner without BYPASSRLS cannot list
  them. A non-zero count fails a production preflight and warns on staging [proposal].
- The probe also runs in every release task and in D20's restore drill, on the restored node
  (ananya m1): when it changes or `datcollversion` differs, `tsv` is rebuilt before serving
  (PR 16).
- **Red proofs:** a database behind head refuses startup; pgvector below the floor, a superuser
  app role, an owner with BYPASSRLS, a table without FORCE, a normal deploy whose database
  revision the image does not know, a mutated probe constant and a non-UTF8 database each fail
  preflight.
- **Window:** may merge.
- **Built and reviewed (2026-12-12; ananya's review applied: B1, S1, S2, N1-N5).** The probe has
  two more strings that tell a `C` ctype from `en_US.utf8` (the first four give the same output
  under both, measured by ananya on a scratch database): Hindi with the danda and the rupee sign
  under `hindi`, and `ÉTÉ été` under `simple`; an integration test creates a `C`-ctype scratch
  database, sees both fail, and drops it. Configs are read as `pg_catalog.<config>`, and a probe
  whose config is missing is a named miss, never run. The model check counts every chunk and the
  other-model ones in one statement, and a business with no chunks warns, never passes.
- **Decisions for PR 14** (diego's questions, answered by ananya 2026-12-12 as recommended;
  proposals until shesha confirms them):
  - the release task runs the preflight twice on **every** deploy, not only the first: before
    the upgrade (pending allowed on a first deploy) and with `--after-migrate` after
    provisioning (nothing pending; head and the marker required);
  - a deployed database with a schema but no marker is a miss (only a database without
    `alembic_version` is a first deploy); if a first deploy's provisioning failed after the
    upgrade, shesha provisions by hand;
  - the numbers stand: pgvector ≥ 0.8.2; a chunk under another model fails production and warns
    on staging; no corpus folder fails production; 120 s per run, 30 s per statement, 1 MB per
    manifest;
  - a relation with `business_id` that is not a table (a view) fails the preflight closed; a
    future view needs an explicit exemption list, reviewed like the canary suite.

## PR 8 — `m10/owner-ops` (diego; zara reviews, leo the audit) · M–L · after PR 5, PR 7 · [D11]
- `business register` (new, owner, idempotent, insert only) on staging and production.
- A knowledge-base ingest and approve CLI on the **app role** under RLS (like `opsreport`);
  paid embeddings capped by `--max-usd` and human-only; on staging the fake embedder. Under
  D11 (a) it runs from shesha's machine, reading `data/sample/<business>/` from shesha's
  working copy, so the image needs only the manifests (sofia M11).
- **The embedder matches the deployed API's** (ananya M4): the CLI reads provider, model and
  dimension from the committed per-environment env template that `plan-deploy` validates, and
  refuses any other, never from the local `Settings`. A mismatch (for example `voyage-4`
  against `voyage-4-lite`) would make every search raise `ReindexRequired`, which the widget
  turns into a silent hand-off. A re-run is safe: ingestion is idempotent (`kb/service.py`).
- **`kb reindex`** (new, human-only, `--max-usd` when paid), since `/v1/kb/reindex` is a header
  route refused on deployed stacks. `require_one_model` allows no mixed models, so a model
  change means reindex first, then deploy, with `rag` handing off in between; the runbook
  states that window (PR 16).
- Under D4, shesha's knowledge-base ingest uses its own Voyage key, separate from the server's,
  so deactivating the server key does not block a reindex and the spend can be told apart
  (ananya M3).
- Owner CLIs per environment [D11, proposals]:

| Command | staging | production | Note |
|---|---|---|---|
| `business register`, `staff add\|issue-link\|disable` | yes | yes | owner; an `owner_audit` row each |
| KB ingest, approve and `kb reindex` | yes (fake embedder) | yes (paid: human-only, `--max-usd`) | app role under RLS; embedder from the environment's template |
| `tools sandbox reset` | yes, under `SANDBOX_RESET_ENVIRONMENTS` | no | audited; no production seed (deleted from this plan: synthetic slots in a production database would let M11's customers "book" against nothing, D34) |
| `staff export-candidates` | **no** | no | staging is public, so its texts may hold real personal data (R11); it would pull them toward the repository |
| `opsreport report` | yes | yes | app role (it refuses an owner URL; no environment gate today); output into shesha's git-ignored `evals/reports/tmp/opsreport/`; its "confirms without an audit row" line is the tool-safety check on a deployed stack |
| purges | per D13 | per D13 | PR 11 |
| eval CLIs, `convoeval`, `redteam`, `vectapilot-llm`, `tooleval` | never | never | PR 5 |

- **`owner_audit`** (leo M4, mirroring `tool_audit`'s W12):
  - columns: actor label (self-asserted, and documented as such), command, business, counts,
    outcome, timestamp; never emails, link tokens or hashes of them (`issue-link` records a
    count only);
  - a success row in the command's own transaction; a refusal or failure row in a short
    transaction of its own after the rollback, and the command fails closed if that insert
    fails;
  - a trigger refusing UPDATE, DELETE and TRUNCATE, described as a fence against mistakes only
    (the owner owns the table); no grant to the app role or the purge role; not on D13's purge
    list, like `tool_audit`;
  - written inside that business's RLS transaction (FORCE RLS binds a non-superuser owner too);
    `business_id` first in its keys; a canary entry (R12).
- **Login links:** under D11 (a) the link is created on shesha's machine and never leaves
  shesha's terminal; the database stores only its SHA-256 (`auth/tokens.py`). If a platform one-off task
  is ever used instead, it receives only a `--token-sha256` [proposal: a new flag], since a hash
  in a job log is not a credential (zara M6).
- **Tests:** the sandbox reset under a NOSUPERUSER, CREATEROLE, no-BYPASSRLS owner (its
  docstring relies on that owner's RLS fence, `tools/sandbox.py:15-18`; CI's owner is the
  superuser) (leo m5); `export-candidates` refuses `staging`; an audit row for a refused command.
- **Window:** may merge.
- **Built (diego, 2026-12-16; for zara's review and leo's audit check; proposals where marked):**
  - `python -m vectapilot_api.owner business register --business <id>` (`owner/`): owner, insert
    only (`ON CONFLICT DO NOTHING`), for a business whose manifest in the corpus folder names it
    and says `"synthetic": true`; every environment (`config.OWNER_COMMAND_ENVIRONMENTS`).
  - `owner_audit`, migration 0015 (head): `business_id`, `id`, `actor`, `command`, `outcome`,
    `counts` (jsonb, a closed list of keys with whole numbers), `created_at`; CHECKs mirror
    `owner/audit.py`'s types (a test compares); RLS enabled and forced, the business policy,
    primary key `(business_id, id)`; a statement trigger `ENABLE ALWAYS` refusing UPDATE, DELETE
    and TRUNCATE (it fires under `session_replication_role = replica` too); no grant to anyone.
    No foreign key to `businesses` [proposal], so a refused or failed row can name a business
    the registry does not hold. `owner_audit.audited` writes the ok row in the command's
    transaction and the refused or failed row alone after the rollback (`AuditUnwritten`: the
    command fails closed); another environment's database is never audited. The actor is
    `VECTAPILOT_OWNER_ACTOR`, a self-asserted slug (never an e-mail), required on staging and
    production, `local` otherwise.
  - The staff CLI: `add`, `issue-link` and `disable` run on every environment, audited
    (on a deployed environment `issue-link` names only the committed template's
    `VECTAPILOT_STAFF_PUBLIC_ORIGIN`, and the shell's `VECTAPILOT_PUBLIC_ORIGIN` must equal it;
    no template sets it yet, so links are refused on staging until PR 14 writes the real origin,
    zara S6; the name is the staff surface's, for PR 9's split origins); `export-candidates` and
    `purge-handoffs` stay in local, test and ci (`STAFF_DATA_ENVIRONMENTS`), and a deployed
    refusal writes a refused row. `tools sandbox reset` is audited; its production refusal
    writes a refused row.
  - `python -m vectapilot_api.kb ingest|reindex` (`kb/cli.py`, `kb/spend.py`): app role under
    RLS, the embedder from `deploy/env/<environment>.env` read from HEAD (`deploy/envtemplate.py`,
    the minimal format [proposal] until PR 14's `plan-deploy`; only `staging.env` exists and
    names the fake); a paid template needs `--max-usd`, shesha's own key, no TLS variable and the
    cap typed again (asked last, zara N7); every request reserved before it is sent. No separate
    `approve`: approval is the manifest's status (ADR 0010). They write no audit row (the app role
    has no grant). **Tighter than this plan's "from shesha's working copy"** (zara S5; kept by shesha's
    decision, 2026-12-16): outside local, test and ci the
    corpus folder must lie inside the repository and every file ingest reads (manifest and
    documents) must be HEAD's, byte for byte, so a deployed stack only ever serves reviewed,
    committed files. The template holds only an allowlist of names (environment, the three
    embedding settings, the staff origin; PR 14 widens it), with the secret-suffix rule under it
    (zara S1).
  - zara's review (2026-12-16) applied: S1-S6 and N1, N3, N5-N9 (a command's own guard is
    audited as `refused`; `local` is refused as a deployed actor; a marker mismatch in
    `record_refusal` propagates instead of becoming `AuditUnwritten`).
  - Follow-ups, not in PR 8: **N2**, the template and corpus are read from HEAD, and PR 14 pins
    that HEAD to the deployed commit; **N4**, left to a later migration as zara's review
    proposes (0015 stays as reviewed).
  - Not built: `--token-sha256` (no user under D11 (a)); PR 5's question 8 (an optional
    `seed.json`) is left to its own change.

## PR 9 — `m10/split-origins` (diego the API, sofia the UI and platform; zara reviews) · M · after PR 5 · [D7, D12, D19]
- Under D7 (a): `VECTAPILOT_SURFACE = widget | staff` mounts only that surface's routes and
  pages; each surface has its own `public_origin`, `__Host-` cookies and CSP `connect-src`.
  Under D1 (a) each surface is its own DigitalOcean app (one default hostname per app: facts
  (C)), never two components of one app.
- A request for the other surface's routes gets 404; the route inventory
  per surface is a test, naming W2: only the widget surface mounts `/v1/widget/messages` and the
  widget confirm route; the staff surface mounts no `/v1/agent*` and no `/v1/widget/*`;
  `tests/actions/test_write_boundary.py` still passes; `/v1/agent/actions/{id}/confirm` stays
  refused by `HEADER_ENVIRONMENTS` (leo m4).
- Staff idle timeout [D12] beside the 8 h absolute lifetime (proposal: 30 minutes, not measured).
- **D19 (b):** an in-app limiter on session creation and staff login, keyed by a
  short-lived hash of the client IP read from the platform's header only behind
  `--forwarded-allow-ips` (Redis keys scoped by `business_id`, no raw IP stored or logged), and
  the urgent-queue flood control, which never drops or delays a red-flag hand-off. Tests: a
  spoofed header from outside the allowed proxy is ignored; a red-flag message over the limit
  still hands off as urgent.
- M3's goldens stay byte-identical (`/v1/answer` is untouched).
- **Window:** may merge.
- **Built (diego, 2026-12-16; zara's review applied; proposals where marked):**
  - `VECTAPILOT_SURFACE` set to `widget` or `staff` (`surfaces.py`). Unset mounts both, in
    local, test and ci only (`BOTH_SURFACES_ENVIRONMENTS`); a deployed app without a surface does
    not start. The header routes go on the widget surface, where `HEADER_ENVIRONMENTS` still
    refuses them. The staff app's `public_origin` is the origin PR 8's `issue-link` reads as
    `VECTAPILOT_STAFF_PUBLIC_ORIGIN`: the two must be equal.
  - Idle timeout (D12 (a)): a Redis activity window per staff session, no migration. Login opens
    it inside its transaction, so a failure rolls back the link's use. A member's request renews
    it with `PEXPIRE`, which never recreates it. Redis down is the typed 503 (fail closed).
    `staff_idle_timeout_seconds` is 1,800 [proposal, not a measurement] and is set explicitly on a
    deployed environment (D18). Logout skips the window: revoking is always safe.
  - **Polls check, never renew (decided by shesha, 2026-12-16; zara's should-fix 3).** The
    dashboard's automatic reads (the 10 s queue poll, the automatic retry of who is signed in and
    the page it loads) send `X-VP-Poll: 1`. On such a request `require_staff` only reads the window
    (`PTTL` > 0), never `PEXPIRE`s it, so a dashboard left open signs out after the idle timeout
    and shows its signed-out state (no silent re-login). The marker can only take renewal away:
    any value counts, and a request that sends it falsely loses only its own renewal.
  - Limiter (D19 (b)): a per-client window on session creation (beside the per-business one) and
    on staff login (client only: still no per-business login window, step B3). The client is a
    16-hex HMAC of `business_id` and the ASGI peer address (IPv6 by its /64), under a random key
    per process that rotates hourly [proposal]. Only `request.client` is read. No raw address is
    stored or logged: the uvicorn access line writes `-` for the client. Login's 429 leaves the
    link unused; the login page shows neutral words with no numbers and keeps Try again disabled
    until `Retry-After` has passed.
  - Proxy trust (zara's must-hold before PR 14): a deployed app does not start unless
    `FORWARDED_ALLOW_IPS` or `UVICORN_FORWARDED_ALLOW_IPS` is set, is never `*` or a network
    covering every address, is not loopback only, and lists addresses or networks only; nor with
    `UVICORN_UDS` or `UVICORN_FD` set, or `UVICORN_PROXY_HEADERS` off (`proxy.py`). Since PR 14b
    (Q1 (a), decided 2026-12-24): each network parsed strictly as uvicorn parses it (host bits set
    is invalid), none wider than an IPv4 /16 or an IPv6 /48, and all together fewer addresses than
    an IPv4 /8 or an IPv6 /32 [proposal bounds]; and (zara's N6, [proposal]) `UVICORN_WORKERS` and
    `WEB_CONCURRENCY` unset or 1.
  - Flood grouping for staff attention is deferred: ledger N5.

## PR 10 — `m10/spend-controls` (diego; zara reviews, noah the arithmetic) · M · after PR 5 · [D4, D17]
- Built and **off**; nothing in M10 makes a paid call.
- Per-business daily budgets from each business's configuration, capped by a platform maximum
  (rule 9). A startup check: the sum of per-business daily caps × 31 ≤
  `provider_monthly_limit_usd` (the Console limit, typed by shesha).
- A budgeted embedder: the router's embedding and the `rag` route's search count against the
  same budget (today they do not).
- A per-business `paid_calls = enabled | disabled` switch set by an owner CLI and read under RLS
  (cached for a bounded time [proposal]); disabled means hand-off only, with the business's
  guidance. The other switch, in the runbook, shesha's: deactivating the key (Admin API
  `status`, quote above). **Decided by shesha 2026-12-23 (ledger E5, Q-E5-7 (a), from zara's
  runbook review 2026-12-17): `api_allow_paid_llm = false` is a boot-time setting, not a
  switch.** Production refuses the fake providers, so with the opt-in false production does not
  boot at all, and if the platform keeps old instances when new ones fail their health check [to
  verify] the paid ones keep serving (runbook §7.3). The global stop replaces it: `paid_calls`
  (and `tool_writes`) set for every configured business by `disable --all-configured` (ledger E5,
  section "E5 — m10/global-stop").
- **A per-business `tool_writes = enabled | disabled` switch** [D17] (leo M2): `paid_calls` and
  the key stop model calls only, but the confirm route calls no model, so an action proposed
  before the switch stays confirmable for up to `action_lifetime_seconds` (default 900). Read
  inside the confirm transaction after the action lock, never cached; disabled returns a typed
  `failed` reason and writes a `tool_audit` row.
- **Tests (fake provider):** a disabled business makes zero provider calls and hands off with
  its guidance; an over-sum configuration refuses startup; propose, disable writes, confirm:
  zero write rows and one audit row; a workspace-limit 400 (the quoted shape) becomes a hand-off
  with the business's guidance (a test only: no gateway file changes, R10).
- **Window:** guards and configuration only, outside the gateway; may merge. Confirm on the PR
  that no gateway file changes.
- **Built (diego, 2026-12-16, `m10/spend-controls`; zara reviewed, no blocker):** migration
  0016 `business_switches` (the app role may only read it, under `FORCE` RLS; the owner CLI's
  `paid-calls|tool-writes enable|disable` write it with an `owner_audit` row); the spend folder
  `data/spend/` (`synthetic: true`, $0.50 a day per sample business, a string of dollars, never
  a JSON number) with the × 31 sum check against `provider_monthly_limit_usd`;
  `guards.paid_calls.SwitchedLimiter` before every budget question; `BudgetedEmbeddingRunner`
  for the guarded searches, the agent's answer step and the router; the workspace-limit 400 as a
  `paid_calls_off` hand-off; the `tool_writes` read inside the confirm transaction after the
  action lock (a `writes_disabled` failure and its `tool_audit` row). No gateway file changes.
- **Decided by shesha 2026-12-16 (zara's S4):** for a health business while `agent_router` is
  `on`, a hand-off because paid calls are off (`paid_calls_off`) or the day's budget is spent
  (`budget`) is **urgent**, with the guidance, as a router failure is (decided 2026-11-11): the
  router did not run, so the message is not known to be safe. A non-health business, and every
  business while the router is off, keep the earlier priorities (health high, others normal).
  **Trade-off:** while a health business's paid calls are off, every one of its messages lands
  in the urgent queue, so a real emergency can be buried in staff attention; grouping that
  flood is ledger N5 (before M11).
- **zara's review applied (2026-12-16), same commit:** S1 (the agent's guarded answer step is
  pinned to `BudgetedEmbeddingRunner` on the switched limiter, its trace wrapper unwrapped); S2
  (on `/v1/agent` and guarded `/v1/answer`, a red flag with paid calls off is still an urgent
  `safety` hand-off with the guidance, and the switch is never read); S3 and Q7 (production
  refuses any `synthetic: true` spend file, by count and never by id, and a deployed
  environment that allows a paid provider refuses to start without `spend_config_dir`; staging
  is fake and unopted by D3 (a), so only production's first paid boot in M11 meets the second
  rule); N1 (a key named twice in a spend file refuses startup); N2 (a non-health business on
  `/v1/answer` gets its guidance with paid calls off); N3 (why the answer guard gets the switched
  limiter though it only admits); N4 (the owner CLI prints when each switch acts); N6 (a switch
  row of another business fails closed as `guard_error`, never trusted); N7 (the stale
  `api_allow_paid_llm` docstring); Q8 (the staff dashboard's words for `writes_disabled`).
- **The `tool_writes` window (zara's N5):** the switch is read once, inside the confirm
  transaction after the action lock. A confirm that read it as `enabled` before the owner's
  change may still commit, within the confirm transaction's budget (`WRITE_TIMEOUT_S`, 5 s
  [proposal]); every confirm that reads after the change writes nothing. The owner CLI says so.
- **zara's Q1–Q6: kept as built, recorded as proposals for shesha.** PR 10's proposals: the switch
  cache of 30 s (`paid_calls_cache_seconds`, 0–300) and its 4,096-business memory bound; no row
  means `enabled`; the switch read once per request; an embedding's reservation as the token upper
  bound × (retries + 1) × price, never settled down; the switch read's 2 s bound
  (`session_lookup_timeout_seconds`); $0.50 a day per sample business. None is a measurement.

## PR 11 — `m10/retention-config` (diego; zara reviews, noah the metrics route) · M · after PR 8 · [D13]
- One per-business `RetentionFor` on `app.state`, read by the trace writer and the metrics route
  (M9 close-out item 4; `tests/staff/test_metrics.py:312` keeps pinning one function).
- Per-business retention values from configuration.
- Purge scheduling per D13 (a): a narrow `vectapilot_purge` role (DELETE on the closed
  table list only, a policy that sees expired rows; a migration), the purges allowed on deployed
  environments under that role, and a platform schedule entry written as code in PR 14; never
  `tool_audit` or `owner_audit`, never across an open M11 window (carried from M9).
- The closed list names the extraction tables (ananya m3): `extractions` cascades to
  `extraction_fields` (0007) and on to `extraction_reviews` (0011), which can hold corrected
  values. The purge job enumerates businesses from configuration, because `businesses` is
  FORCE RLS.
- **Tests:** the purge role cannot read unexpired rows or touch an unlisted table (red without
  the policy); the canary covers the scheduled purge; under the purge role (every existing purge
  test runs as the superuser owner), an expired extraction's fields and reviews are deleted,
  nothing unexpired is, and no other business is touched.
- **Window:** may merge.
- **Built (diego, 2026-12-16; for zara's review and noah's check of the metrics route; proposals
  where marked; migration 0017 lands after PR 10's 0016):**
  - One `RetentionFor` per app (`retention/config.py`): `create_app` builds it from
    `VECTAPILOT_RETENTION_CONFIG_DIR` (`data/retention/businesses/<business_id>.json`: span and
    call days, 1–90, and `m11_window_open`) [proposal: per-business files, as `data/widget/`],
    puts it on `app.state.retention` and hands the same object to the trace writer; the metrics
    route's `get_retention` returns it. The API may run without the folder in local, test and ci
    (M9 D4 (a)'s defaults, the writer's own default function); staging and production refuse to
    start without it, and the API refuses a file naming a business no corpus manifest configures,
    or (deployed) a configured business without a file. **The hold fails closed** (zara S1): the
    scheduled purge needs the folder and the corpus and a file for every configured business in
    every environment, so a business whose file is missing is never purged by mistake inside an
    M11 window. A file with a key twice is refused (zara N1). A changed file applies to rows written
    after a restart. Turns and ratings keep their 90-day column default (open question).
  - Migration 0017: `vectapilot_purge` (NOLOGIN until provisioned, no SUPERUSER, BYPASSRLS or
    INHERIT, owns nothing), DELETE on the closed list (the six trace-store tables of
    `trace.purge` and `extractions`; the fields and review decisions go by cascade), SELECT on
    the keys and `expires_at` only, and one RESTRICTIVE `purge_sees_expired` policy per listed
    table, so only the current business's expired rows exist for it. Nothing on `tool_audit`,
    `owner_audit`, `business_switches`, `handoffs` (their purge is an UPDATE: release blocker E3b,
    built since in migration 0018, see "E3b built" below) or any other table; a test enumerates
    every relation's effective privileges (PUBLIC and memberships included, zara S4 (b)). An existing role with SUPERUSER, BYPASSRLS, CREATEROLE,
    REPLICATION or any membership is refused (zara S3). Reversible; local, test and ci only on
    the way down.
  - **Known limit, for the ADR** (zara N5): row-level security hides values, not counts. The purge
    role can learn per-business counts of unexpired rows (for example through `EXPLAIN ANALYZE`'s
    row estimates and timings), never a value.
  - `vectapilot-db-provision` sets the purge role's SCRAM verifier from
    `VECTAPILOT_PURGE_DATABASE_URL` in the same owner transaction as the app role's: 32
    characters and `IN DATABASE` limits on deployed databases (`statement_timeout` 60 s,
    `idle_in_transaction_session_timeout` 30 s, 2 connections [proposals]), the transport rule for
    its URL, a password different from the app role's and the owner's (zara N3), and the URL
    required on deployed databases [proposal]; a failure names the role it stopped at (zara N2). A deployed API refuses to start with the purge URL in its environment.
  - The scheduled purge: `python -m vectapilot_api.retention purge [--dry-run]`, as the purge role
    only (`SCHEDULED_PURGE_ENVIRONMENTS`: every environment, written out), businesses from the
    corpus manifests, one business per transaction, a business whose file says
    `m11_window_open: true` held and reported. One connection checks the role once before any
    business (zara N4): any other role, one that can skip RLS, is a member of any role, or
    (deployed) lacks its bounds is one refusal line. On a deployed environment the job refuses to
    run while its environment holds the owner's or the app's URL, any letter case (zara S2). The
    owner's `trace purge` and `staff purge-handoffs` stay local, test and ci, and with
    `VECTAPILOT_RETENTION_CONFIG_DIR` set they read the hold the same way and refuse a held
    business (zara Q4). (Since E3b the scheduled purge also blanks expired hand-offs' text, so
    hand-offs are no longer untouched by it: "E3b built" below.)
  - **For PR 14 (the platform schedule entry, written as code there):** a scheduled job running
    the deploy image's `python -P -m vectapilot_api.retention purge` with `VECTAPILOT_ENVIRONMENT`,
    `VECTAPILOT_PURGE_DATABASE_URL` (a secret, `ssl=verify-full`),
    `VECTAPILOT_CORPUS_DIR=/app/data/sample` and
    `VECTAPILOT_RETENTION_CONFIG_DIR=/app/data/retention`; never the owner's or the app's URL.
    **Daily** (zara Q5; M9's by-hand cadence was weekly). The role's limits (60 s, 30 s, 2
    connections) stay proposals until the first staging `--dry-run` is measured; if a backlog
    after a long M11 hold times out, the purge needs batched deletes (not built). The API's specs
    gain
    `VECTAPILOT_RETENTION_CONFIG_DIR` and `VECTAPILOT_CORPUS_DIR`; the release task's spec gains
    `VECTAPILOT_PURGE_DATABASE_URL` for provisioning.
- **E3b built (diego, 2026-12-17, `m10/handoff-purge`; zara's design from her S5 on this PR, for
  her review; proposals where marked; migration 0018 after 0017, head):**
  - Migration 0018 gives `vectapilot_purge` UPDATE on exactly the columns `staff purge-handoffs`
    NULLs (`message_masked`, `guidance_shown`, `reply` and `replied_at`, which 0009's CHECK ties
    to `reply`; `staff.purge.BLANKED_COLUMNS`, a test compares) and SELECT on `business_id`, `id`
    and `expires_at`, never a text column. It adds a RESTRICTIVE `purge_blanks_expired_text`
    policy `FOR UPDATE TO vectapilot_purge` with `WITH CHECK` all four IS NULL, so the role can
    only blank them and never rewrite them, and `USING` expired **and still holding text**
    [proposal: zara's design says `USING (expires_at < now())`]. The role cannot read the text
    columns, so its statement cannot filter on them; a policy expression is not checked against
    column privileges (zara's `WITH CHECK` relies on the same thing), so the filter lives there.
    It keeps the owner's count, and a second run changes nothing instead of rewriting every blank
    row each day. A RESTRICTIVE `purge_sees_expired` `FOR SELECT` policy (expired only) [proposal,
    not in zara's design] hides unexpired hand-offs' keys from the role's reads, as 0017 does on
    its tables. It is `FOR SELECT`, not `FOR ALL`, so a bare UPDATE is fenced by the UPDATE
    policy alone (the red proof shows it). The permissive path is 0009's `business_isolation`
    (no `FOR`, no `TO`), so no permissive policy is added. Still no DELETE on `handoffs`, nothing
    on any other table. Reversible; local, test and ci on the way down.
  - The scheduled purge (`retention.purge`) sends `staff.purge.PURGE_ROLE_HANDOFFS` (the owner's
    statement without its text filter) last, in each business's transaction, after the deletes:
    counted as `handoffs` blanked, in the dry run too, held with the rest by an M11 window, behind
    every PR 11 refusal. `staff purge-handoffs` stays local, test and ci (owner), its refusal now
    pointing at the scheduled purge.
  - Tests: statement shapes and counts without a database; under `RUN_INTEGRATION`,
    `tests/test_migration_0018.py` (blank, keep other columns, count equal to the owner's, second
    run 0; `WITH CHECK` 42501 with Postgres's row-level security message, other columns 42501
    permission denied, unexpired 0 rows, no text read, no DELETE; no business set, 0 rows; red
    proofs without the `WITH CHECK`, the `USING` and the `FOR SELECT` policy, each in a rolled-back
    transaction) and the canary's scheduled purge (a's expired hand-off blanked, b held and
    untouched, live hand-offs unchanged; the bare-statement and no-business tests cover the
    UPDATE). `test_migration_0017.py` now reads 0018's grants into its effective-privilege
    enumeration, and every round trip through 0017 steps through 0018 too.
  - **ADR 0021:** no amendment needed. Decision 8 already says "purges scheduled under a narrow
    purge role, never `tool_audit` or `owner_audit`", and E3b stays inside it.
  - **zara's review (2026-12-17, d232637): no blocker; both proposals accepted** (the narrowed
    `USING` and the `FOR SELECT` policy; they stay proposals until shesha decides). Applied:
    - S1: the "other column" refusals set a literal (`status`, `staff_label`, `priority`,
      `retention_days`, `created_at`) beside the full blank, so only the missing UPDATE privilege
      can refuse them, with a red proof after `GRANT UPDATE (status)`.
    - S2: an expired, resolved and labelled hand-off is blanked and keeps its status, label and
      resolver, in the migration tests and the canary (no `status <> 'resolved'` filter).
    - N1: the `WITH CHECK` refusal is matched by the policy's name, with `lc_messages = 'C'`.
    - N2: a "known limit" in 0018: per expired hand-off the role can learn, by row count or a
      refused partial blank, whether text or a reply is present, never its content.
    - N3: the "live" case's comment (the bare-UPDATE red proof isolates the UPDATE `USING`).
    - N4: `SELECT (id)` kept, for the tests' targeting (a random uuid, nothing beyond the expiry).
    - N5: PR 14's schedule alerts on exit 1.
  - **Open question for shesha, staging's hand-off text (R11):** the daily job blanks only expired
    hand-offs, and nothing on a deployed stack blanks an unexpired one. **zara's view: neither a
    blanket `handoff_retention_days = 1` nor a "blank now" command in M10.** `retention_days` is
    copied at creation from the shared widget file, so a staging value would need a committed
    staging widget folder; R11 keeps staging synthetic, and destroying staging after a demo is the
    real purge. A request-based erasure command belongs with E3 in M11, and must never belong to
    the purge role.

## PR 12 — `m10/untraced-errors` (diego; noah reviews) · S–M · Track 2 · [D28 (a)]
- Count per business the app errors that leave no trace (for example in `trace_drops`); a
  migration. Removes the "crashed widget turns are untraced" `known_gap` line.
- O1 (M9) holds: a class name and a count, never a message.
- **Window:** touches M9's write path, not a fenced path; may merge.

## PR 13 — `m10/deploy-image` (sofia; diego reviews, zara the image contents) · M · after PR 5 · [D5]
- A `deploy` stage (or `Dockerfile.deploy`): a Node stage running `npm ci && npm run build:ui`
  (Node from `.nvmrc`); `out-ui/` copied to `/app/ui`; `data/{sandbox,extraction,safety,widget}`
  and only `data/sample/*/manifest.json` (the documents are ingested from shesha's machine,
  PR 8). Everything root-owned and read-only; non-root at runtime; base images by digest. Health
  checks live in the platform spec (Docker's `HEALTHCHECK` matters only for compose).
- No `.env`, no keys, no `node_modules` in the runtime image. The build context is the
  repository root, so `apps/api/.dockerignore` no longer applies: a root `.dockerignore` (or
  `Dockerfile.deploy.dockerignore`) excludes `**/.env*`, `.git`, `evals/`, `docs/` and
  `**/node_modules` (zara m3).
- **Tests:** what enters the build context (not only what ends up in the image); image contents
  (no `.env`, `/app/ui/widget` present, configuration folders present, user `app`); `mcp` and
  `vectapilot_mcp` not importable (ADR 0016 decision 8); `check:out` still passes for GitHub
  Pages (the team site is unchanged).
- **Built by CI** (R3; the local disk): `ci.yml` builds the deploy target on every PR with these
  tests; on a push to `main` it pushes the image tagged by SHA to GHCR as a public package
  (D5 (i); making the package public is shesha's setting). The image size is measured on this PR
  (a CI measurement).
- Container memory limit set from the platform's plan (ledger A14), measured on staging in
  PR 17.
- **Required check** (zara's PR 13 review; shesha's setting, rule 1): `deploy image (build,
  contents)` after two green runs, never `deploy image (push to GHCR, main only)`: the push job
  is skipped on every pull request, and GitHub counts a skipped required check as passing.
- **Before making the package public** (D5 (i); shesha's setting): read the first `main` run's
  `deploy image (build, contents)` output (the content check, the boot smoke, the size) and the
  pushed image's provenance (the `deploy-image-digest` artifact: SHA, digest, image ID).
- **Window:** may merge.

## PR 14 — `m10/deploy-workflow` (sofia; noah the gate wiring, diego the release task, zara reviews) · L · after PR 4, PR 7, PR 13 and D35's deny rules (shesha's settings) · [D1, D6, D8, D19, D35]
- **Decided 2026-12-23 (shesha; from sofia's read-only scoping of PR 14 at 621e4fd, each as
  recommended).** Round 1:
  - **Split** into five PRs, built in this order: **14a** `m10/plan-deploy`, the repository-only
    dry run (built below); **14b** the DigitalOcean app spec renderer; **14c** the release task
    (diego; one database test, after the Mac's restart); **14d** `deploy.yml` and a DigitalOcean
    client; **14e** the Deployments record and the rollback refusals (a target older than the
    release command among them).
  - **Talking to DigitalOcean** (rule 11): its REST API through the Python standard library
    (read the app spec, update it, wait for the deployment); no action, no `doctl`, nothing new
    installed.
  - **D-a (a):** the dry run's target is **`make plan-deploy`**. D35 (a)'s deny rule `make
    deploy*` also matches `make deploy-plan`, and a deny rule always wins over an allow rule.
  - **D-f (a):** a rollback may cross a migration whose R4 line says plain `yes`, or 0020's exact
    `yes, with one intended difference` for 0020 only, from a reviewed table
    (`deploy/chain.py`'s `QUALIFIED_SAFE`); a missing line, `no` or any other qualifier is
    refused (ledger N10, zara N7).

  Round 2:
  - **D-b (a):** a standard-library renderer, a committed facts file with the on-the-day values
    empty, and a committed golden rendering with a drift test (PR 14b).
  - **D-c (a):** `FORWARDED_ALLOW_IPS`, `PGSSLROOTCERT` and `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN`
    live in the facts file; the env template's grammar (`VECTAPILOT_` names only, no commas)
    stays as it is.
  - **D-d (a):** secrets are set once in DigitalOcean's console, and the workflow copies the live
    spec's encrypted values (it never sees plaintext); (b) GitHub Environment secrets are the
    fallback if `app:read` does not return them [to verify on the day].
  - **D-e (a):** the release task is DigitalOcean's PRE_DEPLOY job in the widget app, not a
    GitHub job (so the R4 range check, which needs the newer migrations the target image does not
    hold, runs in the check job: PR 14e).
  - **D-h (b)(i)** (ledger N17): a rollback uses the target SHA's database CA pin and is refused
    when it differs from `main`'s (roll forward instead); the CA PEM is baked into the image,
    root-owned and 0444, with a test that its DER hash equals the pin. N17 (a) and (d) stay [to
    verify on the day]; (c) `cadata` is recommended before the first deploy.
  - **D-j (a):** a smoke exit 1 turns the run red and prints the `make rollback` line for shesha,
    with no automatic rollback until two green runs by hand (as D6); exit 2 alerts without a
    rollback; the smoke runs as `python -I -m vectapilot_api.smoke …` (ledger N12).
  - **D-k (a):** the workflow's `environment` input accepts production, and the check job refuses
    it (no `deploy/env/production.env`, no staging smoke record), so the refusal stays testable.
  - **D-l:** D35 (b), the separate agent token, must exist before shesha stores the DigitalOcean
    token as an Environment secret; it no longer blocks PR 14's merges (a merged workflow can
    deploy nothing until that secret exists).
  - **Still proposals, undecided:** D-g (ledger N6, not blocking: no model change in M10;
    recommended: `kb reindex` alone may read a newer `main` template while `kb ingest` stays
    pinned, the pin a `--deployed-sha` flag checked against HEAD). D-i (how the purge schedule
    alerts on exit 1) was decided in round 4.

  Round 3 (shesha, 2026-12-23, after zara's read-only review of 14a, each as recommended):
  - **Q1:** a migration marked "safe with the previous release: no" is a **refusal on a normal
    deploy** too, until a two-step release is designed and recorded (none exists; 0013–0020 all
    say `yes`): the release job migrates before traffic moves, while old instances still serve.
  - **Q2:** adding or changing a row of the reviewed qualified-line table
    (`deploy/chain.py`'s `QUALIFIED_SAFE`) needs a **dated decision by shesha in the same
    change**, as a loosened threshold does: `scripts/thresholds_gate.py` (`make
    thresholds-check`, CI's `api eval gate (thresholds, datasets)`) treats the table as a gate
    constant, subject `constant:chain.QUALIFIED_SAFE`, decision entries in
    `evals/thresholds.json`'s `decisions`. 0020's row is recorded as
    `d-2026-12-23-r4-qualified-0020` (D-f (a)).

  Round 4 (after zara's read-only review of 14b at 31ec04a; each **decided 2026-12-24 (shesha),
  as recommended**):
  - **Q1 (a), how wide a trusted proxy may be** (zara's S1, reproduced by the lead:
    `0.0.0.0/1,128.0.0.0/1`, the whole internet in two halves, passed `proxy.py`): in
    `vectapilot_api/proxy.py`, so the API's startup rule and the facts file share it, each entry
    is parsed with `ipaddress.ip_network(entry, strict=True)` as uvicorn parses it (`10.0.0.1/8`
    is invalid, not a silent trust of nobody); no IPv4 network wider than /16 and no IPv6 network
    wider than /48; and the entries merged per family (`ipaddress.collapse_addresses`) must hold
    fewer addresses than an IPv4 /8 or an IPv6 /32. The bounds are [proposal]; the platform's real
    range is still read on the day.
  - **D-i (b), how the purge job tells shesha it failed:** on staging a weekly runbook check of
    the purge job's runs (runbook 8.2), and the spec's marked note stays; before production an
    automatic alert is required and decided then (an option: zara's heartbeat, each passed run
    recording its time and an outside check alerting when the last one is more than a day old).
    No new code: `deploy plan` keeps refusing production on it.
  - **Q3 (a), zara's S5:** web services carry **no `run_command`**; they run the image's
    exec-form CMD, so uvicorn gets the platform's SIGTERM itself even if the platform would run a
    command through a shell. A test still pins `Dockerfile.deploy`'s CMD, and a static check
    refuses a `run_command` on any service. Jobs keep theirs.
  - **Q4 (a), zara's S2:** the plan's settings check copies HEAD's committed database CA PEM
    [proposal path: `deploy/spec/<environment>.database-ca.pem`, the source of D-h (b)(i)'s `COPY`
    line; not committed yet] to a temporary file with mode 0444 and points `PGSSLROOTCERT` there,
    so the pin is checked against the file's DER where the plan runs (the image's `/app/certs/…`
    path exists only in the image). While no PEM is committed the plan keeps refusing, with a
    reason that names the missing file.
  - **sofia's ten 14b proposals accepted as built** (they stay marked [proposal]): `${APP_URL}`,
    the release command's name, the graceful shutdown 65 s inside a 90 s grace, the smallest size
    with one instance per app, the daily purge at 03:00 `Asia/Kolkata`, staging's limits at the
    Settings defaults and the others in the report; with zara's N8: staging's limits may be
    tighter than the defaults, never looser (a test checks the direction, not equality).
  - **Q5 (for PR 14d; recorded, nothing built here):** after each deploy, 14d compares the staff
    app's live URL with the committed `VECTAPILOT_STAFF_PUBLIC_ORIGIN` and turns the run red on a
    mismatch (one-time staff login links are built from the committed origin).
- **Built: PR 14a (sofia, 2026-12-23, `m10/plan-deploy`; proposals where marked):**
  `python -m vectapilot_api.deploy plan --environment staging|production` and `make plan-deploy
  ENV=…` (`deploy/plan.py`, `deploy/chain.py`, `deploy/settingsprobe.py`). No network,
  credential, database, model or image build. It reads the data it judges (migrations,
  `deploy/schema.py`, the template) as HEAD's files through git (`evalgate.repo`); its own code
  (the plan, the chain parser, the child probe, the reviewed table, `config` and the startup
  rules) is imported from the working tree, so **a tracked file that differs from HEAD is a
  reason** (zara's S1; as `evalgate release` refuses one): commit or stash first.
  - **`make plan-deploy`** checks `ENV` in make before any shell runs (zara's S2): read with
    `$(value ENV)` (never expanded, so `ENV=$(shell …)` runs nothing in make either), one word,
    `staging` or `production`, and only that checked word reaches the recipe. A test runs make
    with backticks, `$$(…)`, `$(shell …)`, a broken quote and a `;`, as an argument and from the
    environment, and asserts nothing ran.
  - **Chain:** HEAD's `apps/api/migrations/versions/*.py` parsed with `ast`, never imported: one
    base, every parent known, no branch, one head, no merge (`down_revision` a tuple or list), no
    `branch_labels` or `depends_on`, every migration reachable from the base, each revision once
    and each file named `<revision>_…`; the four fields bound only by one plain module-level
    assignment (a binding in a function, loop, `global`, import or tuple target is refused,
    zara's N2); every problem listed. The image's `SCHEMA_HISTORY` (HEAD's `deploy/schema.py`,
    also by `ast`) must be that chain. What Alembic itself makes of the files stays CI's check
    (`tests/deploy/test_schema.py::test_the_history_is_alembics_chain_oldest_first`).
  - **R4:** one line of exactly `**Safe with the previous release: <answer>** (R4)`, alone or
    followed by `. ` and prose (as all eight real lines are), judged by D-f (a)'s table; the
    phrase "safe with the previous release" must occur **exactly once** in the docstring,
    counted as occurrences with case and whitespace folded, not as lines (zara's B1: a second
    answer or a "not safe with the previous release" on the same line was read as `yes`). What
    the prose says is the reviewer's to judge. `no` is a reason (Q1). **0001–0012 carry no line
    and are a note, not a reason [proposal]** (a test
    pins the set and the plan requires it to be the chain's first twelve): they predate R4
    (2026-12-09) and are frozen, and no rollback range reaches them, since no deployed database
    is below the first deploy's head (0020 or later) and 14e refuses older targets.
    `rollback_problems` (built here for 14e) still counts a before-R4 migration as not safe, so
    the note can never become a pass.
  - **Template:** HEAD's `deploy/env/<environment>.env` (grammar, embedder through the catalog);
    an empty database CA pin is a reason, [to verify on the day] (ledger N11); a missing
    `VECTAPILOT_STAFF_PUBLIC_ORIGIN` is a note. `ALLOWED_NAMES` is **not** widened: 14a needs no
    new name, and D18's limits, D16's sizing and the rest are 14b's.
  - **Settings:** the API's own startup rules (`Settings`, `require_api_paid_provider_opt_in`,
    `require_guard_config`, `require_public_origin`, `require_deployed_settings` and the
    embedding catalog, in `create_app`'s order) for both surfaces, against the template with two
    placeholder URLs on `.invalid` hosts. They run in a **clean child process** of the same
    interpreter (`python -I`, an empty temporary folder, `HOME=/nonexistent`, nothing but the
    template, the placeholders and `VECTAPILOT_SURFACE`), not in-process as first written: these
    rules read the process environment directly (proxy trust, TLS variables, provider keys, the
    owner's, purge and restored URL names, `~/.postgresql/root.crl`), so in-process they would
    describe the caller's shell, not the deploy.
  - **Refusal table:** seven refusals shown refusing a fixture and accepting its good twin (a
    non-deployed environment, an unknown database revision on a normal deploy, a rollback across
    a migration not marked safe, a migration marked `no` on a normal deploy (Q1), settings the
    target refuses, a provider key, the smoke on production); eight listed as later (PR 14d,
    14e). A fixture that stops refusing is a reason.
  - **Exit codes:** 0 passed · 1 refused (every reason printed) · 2 cannot run (bad arguments, a
    provider key in the environment, git, the probe, an unexpected error: its type only). Last
    line `deploy plan: passed (<environment>)` or `deploy plan: REFUSED (<n> reasons)`, or the
    one line `deploy plan: cannot run: <why>`, bad arguments included (zara's N1: `plan` has
    its own parser, so argparse's complaint becomes that line on stdout; `--help` still prints
    help and exits 0); nothing printed before every step finished.
    `make` turns any failing recipe into its own exit 2, so a caller that needs 1 vs 2 (PR 14d)
    runs the module, not the target.
  - **Staging today** (2026-12-23, HEAD 621e4fd): `REFUSED (8 reasons)`: the empty CA pin, and
    seven startup rules that 14b's facts file and template answer (`public_origin`,
    `PGSSLROOTCERT`, the retention folder, D18's seven limits, D16's two sizing settings,
    `trace_store`, the proxy trust). That is the honest state of the repository, not a fault.
  - **Tests:** `tests/deploy/test_chain.py`, `tests/deploy/test_plan.py` (temporary git
    repositories, an injected probe, three real child runs, make with hostile values; no
    database) and Q2's in `tests/test_thresholds_gate.py`. Mutation (2026-12-23): 34 of 34
    mutants killed at first, among them a looser or misplaced qualifier, a missing line counted
    safe or exempt, a second R4 line ignored, a branched chain, a second head or base, a merge
    `down_revision`, the rollback range off by one at either end, and a refusal-table row that
    stops refusing; after zara's review (2026-12-23), 24 of 24 more: B1 6
    (lines counted instead of occurrences, no whitespace fold, a second occurrence allowed, the
    tail widened three ways), S2 5 (`ENV` expanded, no one-word check, any word accepted, the
    recipe given `ENV`, the guard removed), Q2 6, N2 2, S1 2, N1 1, Q1 2.
- **Built: PR 14b (sofia, 2026-12-24, `m10/app-spec`; proposals where marked):** the DigitalOcean
  app spec renderer (`deploy/facts.py`, `deploy/appspec.py`; `python -m vectapilot_api.deploy spec
  --environment <env> [--write]`), standard library only, no network, credential or database.
  - **Sources read on 2026-12-24 (rule 7):** the app spec reference
    (https://docs.digitalocean.com/products/app-platform/reference/app-spec/), the OpenAPI
    document (https://docs.digitalocean.com/reference/api/reference/openapi.json: `app_spec`,
    `app_service_spec`, `app_job_spec`, `app_service_spec_termination`, `app_health_check_spec`,
    `app_variable_definition`, `apps_image_source_spec`, `app_alert_spec_rule`, `app_propose`),
    the jobs page (https://docs.digitalocean.com/products/app-platform/how-to/manage-jobs/), the
    environment variables page
    (https://docs.digitalocean.com/products/app-platform/how-to/use-environment-variables/) and
    the container images page
    (https://docs.digitalocean.com/products/app-platform/how-to/deploy-from-container-images/).
    Settled there: `region` `blr` (an OpenAPI enum value); jobs' `kind: PRE_DEPLOY`; envs' `key`,
    `value`, `scope` (`RUN_TIME`), `type` (`GENERAL` | `SECRET`; "the value will be encrypted on
    first submission. On following submissions, the encrypted value should be used"); services'
    `health_check` and `liveness_health_check` (`http_path`, `port`, five numbers with ranges) and
    `termination` (`drain_seconds` 1–110, `grace_period_seconds` 1–600); jobs' `termination`
    (`grace_period_seconds` only); `image` with `registry_type: GHCR`, `registry` ("the
    organization that owns the image"), `repository` and `digest` (`sha256:`…, "Cannot be
    specified if tag is provided"); app-level alert rules without any failed-job rule.
  - **JSON golden, not YAML:** the reference writes YAML, but the API takes the spec as
    `application/json` (`POST /v2/apps`, `PUT /v2/apps/{id}`, `POST /v2/apps/propose`) and Python
    writes no YAML without a package. `deploy/spec/staging.spec.json` wraps the specs with the
    notes a reviewer needs (on-the-day values still empty, D-i's placeholder, the digest
    placeholder); PR 14d sends `specs.<surface>` only.
  - **Inputs:** `deploy/env/staging.env` (widened name by name, each new name with its own value
    grammar (zara's S3): D18's other seven limits at the Settings defaults [proposal, accepted;
    a test keeps each at or below its default, zara's N8], D16's pool 4, overflow 2, 2 instances,
    budget 14 and the app role's limit 16 (PR 6's proposal), the turn bound 60, D18's
    hand-off-only acknowledgement; each name routed to components by `appspec.TEMPLATE_ROUTES`,
    whose keys a test keeps equal to the allowlist) and the new facts file
    `deploy/spec/staging.facts.toml` (TOML, read by `tomllib`; exact tables and keys; integer
    ranges from the OpenAPI document; region pinned to `blr`, D1 (a); D-c (a)'s
    `FORWARDED_ALLOW_IPS` judged by `proxy.proxy_trust_problems` itself (every entry, with Q1 (a)'s
    bounds), `PGSSLROOTCERT` an absolute normalised path under `/app/` [proposal:
    `/app/certs/database-ca.pem`], `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` 65 [proposal], the purge's
    time zone one of `zoneinfo.available_timezones()` (zara's N9)).
    `platform.request_timeout_seconds` and `FORWARDED_ALLOW_IPS` are `""`: [to verify on the
    day], refused until filled.
  - **The specs:** `vectapilot-staging-widget` (service `api`, PRE_DEPLOY job `release`,
    SCHEDULED job `purge` daily `0 3 * * *` `Asia/Kolkata` [proposal]) and
    `vectapilot-staging-staff` (service `api` only); one release job; both rendered for deploy
    mode, the widget app also for rollback mode (`--mode rollback`). The services carry no
    `run_command` (Q3 (a)): they run the image's exec-form CMD (a test keeps `appspec.IMAGE_CMD`
    equal to `Dockerfile.deploy`'s and free of the forbidden flags), `instance_count` 1, `apps-s-1vcpu-0.5gb` [proposal], `/healthz` for
    both checks [proposal numbers], drain 15 and grace 90 [proposal], ingress `/` to `api`, a
    `DEPLOYMENT_FAILED` alert [proposal]; every variable component-scoped (no app-level `envs`,
    no `databases`); each app's `VECTAPILOT_PUBLIC_ORIGIN` is `${APP_URL}` [proposal; to verify
    on the day: exactly `https://<host>`]; the image by a placeholder `sha256:0…0` digest that PR
    14d replaces from CI's record (`is_placeholder_digest`). Secrets are slots (`type: SECRET`, no
    value): services `VECTAPILOT_DATABASE_URL` and `VECTAPILOT_REDIS_URL`; `release` the owner's,
    the app's and the purge role's URLs (plus `VECTAPILOT_APP_CONNECTION_LIMIT`, the embedding
    settings and `VECTAPILOT_CORPUS_DIR`); `purge` the purge role's only (plus the corpus and
    retention folders). The release job runs `python -P -m vectapilot_api.deploy release --mode
    deploy|rollback` [proposal, accepted: the name PR 14c builds] and the purge `python -P -m
    vectapilot_api.retention purge` (zara's N5: no working directory on `sys.path`).
  - **Static checks** (`appspec.spec_problems`, in the plan and the tests): no service holds the
    owner's, purge or restored URL (any letter case), the purge job neither the owner's nor the
    app's, no job the restored one; secret-suffixed names only as slots, slots exactly each
    component's, never a value; GENERAL values plain (no `@`, space, quote, bracket or `$`), no
    `://` but the one binding; names outside `VECTAPILOT_` only from D-c (a)'s allowlist (so no
    `HOME`, `WEB_CONCURRENCY`, other `UVICORN_*`, `SSL_*`, `PGSSL*` but `PGSSLROOTCERT`,
    `PYTHON*`); no `run_command` on a service (Q3 (a)); job commands exactly the expected ones
    and free of `--forwarded-allow-ips`, `--uds`, `--fd`, `--no-proxy-headers`,
    `--proxy-headers`, `--timeout-graceful-shutdown`, `--workers`, `--reload`, `--env-file` (also
    as `--flag=value`); exact field sets per app, service and job kind, and nested objects
    (health checks, termination, schedule, alerts, ingress) exactly the facts file's, compared as
    JSON so `true` never passes for `1` (zara's S4); numbers in values whole digits only (S3: no
    float, `nan` or `inf`); one image (digest-only, the facts file's GHCR repository, which a test
    keeps equal to `ci.yml`'s); exactly one PRE_DEPLOY job; `/healthz` on port 8000;
    `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` ≥ the turn bound + 5 s and, with a 10 s reserve
    [proposal], ≤ the SIGTERM grace; the request timeout, once filled, above the turn bound + 5 s
    (A7); the services' instances adding up to `VECTAPILOT_DB_API_INSTANCES`; the app role's
    limit ≥ the budget + 2 and, plus 3 (the purge role's limit 2 and one owner connection, zara's
    N1), ≤ the node's 22 backend connections [proposal; the provider's reserved connections to
    verify on the day]. The checks run on one app's body too (`appspec.app_problems`), and with
    `sent=True` on what PR 14d sends: every SECRET slot then carries the live spec's encrypted
    value (never inspected) and the placeholder digest is refused.
  - **The slot contract for PR 14d** (zara's S7; `appspec`'s docstring, runbook 9.2): fill a slot
    only from the live spec's same app, same component, same key; refuse when the live spec holds
    a SECRET anywhere that is not a golden slot, an app-level one included (an owner URL typed at
    app level would reach both services); whether encrypted values are bound to their app is [to
    verify on the day].
  - **`make plan-deploy`** gains step 4 (HEAD's facts file and template rendered again and
    compared byte for byte with HEAD's golden; the static checks; each empty on-the-day value; the
    release command, until PR 14c builds it; the committed CA PEM (Q4 (a)); `Dockerfile.deploy`'s
    last stage (zara's N2) copying exactly that PEM to `PGSSLROOTCERT`'s path, one line `COPY
    --chmod=0444 <source> <path>` [proposal for D-h (b)(i)'s line]; notes for `${APP_URL}`, the
    digest placeholder and D-i (b), which refuses on production), and its settings probe now runs
    on each surface's rendered service environment (slots as the placeholders, `${APP_URL}` as a
    placeholder origin, `PGSSLROOTCERT` a 0444 temporary copy of HEAD's PEM, absent while none is
    committed). `deploy spec` prints each failed static check as `deploy spec: warning: …`
    (zara's N7). From HEAD only: an input present in the working tree but not committed is a
    reason (zara's Z3, tested).
  - **Staging after 14b** (2026-12-24, the commit of this PR, after zara's review): `REFUSED (8
    reasons)`: the empty CA pin (template, and the startup rule's own line for both surfaces),
    the two empty on-the-day facts (request timeout; `FORWARDED_ALLOW_IPS`, and the startup
    rule's proxy-trust line for both surfaces), the release command (PR 14c), the CA PEM not
    committed (Q4 (a)) and not copied by `Dockerfile.deploy` (D-h (b)(i)), both on the day.
    Answered: `public_origin` (`${APP_URL}`), the retention folder, D18's seven limits, D16's two
    sizing settings and `trace_store`. `PGSSLROOTCERT` is rendered (the image's path), but the
    file behind it is not answered: the settings check needs the committed PEM, and the pin.
  - **Tests:** `tests/deploy/test_appspec.py` (the golden drift test, the no-secret scan of the
    golden, a mutant per static check, the facts file's rules, the template's routing and values
    against `Settings`, the image layout and CMD against `Dockerfile.deploy`, uvicorn reading
    `UVICORN_*`), new cases in `tests/deploy/test_plan.py` and `test_envtemplate.py`. Mutation
    (2026-12-24): 40 mutants; 39 killed at first; the survivor (a flag dropped from
    `FORBIDDEN_FLAGS` also dropped its own test case) was killed after the test pinned the plan's
    flags literally: 40 of 40. After zara's review: `tests/test_proxy.py` (Q1 (a)'s bounds, the
    strict parse, the merged set counting each address once, the IPv4-mapped fold, N6's workers,
    the API's startup path), zara's probes as cases in `test_appspec.py` (S3 grammars and whole
    numbers, S4 fields, Z1 commands, Z2 every comma entry, N1, N8's direction, N9's zones, sent
    mode, the `deploy spec` warnings) and `test_plan.py` (Z3: facts, golden, Dockerfile and PEM
    only in the working tree are refused; N2's last stage; the probe's 0444 copy of HEAD's PEM;
    the real settings child passing a repository with every on-the-day value filled and a fixture
    PEM, and refusing a PEM that is not the pinned CA). Mutation of the review's guards: 55
    mutants; 54 killed at first; the survivor (the merged sum over the entries as written, not
    the collapsed set) was killed after cases where a duplicate or a network inside another must
    still pass: 55 of 55.
  - **Not built here:** the committed CA PEM, its `.gitignore` and `.dockerignore` exceptions and
    its `COPY` (on the day, D-h (b)(i); PR 14e's test that its DER hash equals the pin), the
    release command (14c), sending the spec, copying encrypted values and Q5's staff-origin
    comparison (14d), D-i (b)'s automatic alert (before production).
- **Proxy trust through the environment only** (PR 9, D19 (b)): each app spec sets
  `FORWARDED_ALLOW_IPS` to the platform proxy's addresses or networks, read on the day [to verify],
  and no command adds a `--forwarded-allow-ips`, `--uds`, `--fd` or `--no-proxy-headers` flag
  (since 14b's Q3 (a) the services carry no `run_command` at all: the image's CMD runs). A flag
  overrides the variable and is invisible to the app's startup check (`proxy.py`).
- `.github/workflows/deploy.yml`, `workflow_dispatch` with `environment`, `sha` and `mode`
  (`deploy` | `rollback`); concurrency one per environment, never cancelled mid-run; no
  `id-token: write` (D1 (a): DigitalOcean documents no OIDC); third-party actions
  pinned by SHA, each checked with `gh api` first (M0's lesson) and each proposed under rule 11.
- **Runs from `main` only** (D35; zara B1): every job carries `if: github.ref ==
  'refs/heads/main'` (a red proof: dispatched from another branch, every job skips and the run
  deploys nothing), and both GitHub Environments allow deployments from `main` only (shesha's
  setting, R14). A branch with an edited `deploy.yml` therefore cannot reach the environment's
  token.
- **Jobs** (zara M7, sofia M2): no job both builds and holds a deploy credential.
  1. **check** (no environment, read-only): the SHA is on `main`; every required check on it is
     green **and comes from `ci.yml`'s `push` run on `main` by `github-actions`** (not just any
     check run with the right name); PR 4's `evalgate release --level demo --environment <env>`
     passes here as a step (`--environment` required since ledger N11, zara's S2); the
     digest CI pushed for that SHA is read only from that verified `ci.yml` push run on `main`,
     from its `deploy-image-digest` artifact (`actions/download-artifact` with that run's
     `run-id`; zara's PR 13 review, S1), never from the SHA tag: the tag is a label, not a
     record (any same-repo branch with its own workflow can overwrite it), and the image is
     never built here; for production, that digest has a passed staging smoke run in the
     deploy history.
  2. **release** (DigitalOcean's PRE_DEPLOY job in the widget app, D-e (a); the release task
     from that digest, with the owner's, the app's and the purge role's URLs
     (`VECTAPILOT_MIGRATION_DATABASE_URL`, `VECTAPILOT_DATABASE_URL`,
     `VECTAPILOT_PURGE_DATABASE_URL`, PR 11) and `VECTAPILOT_APP_CONNECTION_LIMIT` as job-scoped
     variables, R5): preflight (PR 7), then, in `deploy` mode, `alembic upgrade head &&
     vectapilot-db-provision`, whose one line must end `; database marked` (N3; today
     `vectapilot_app: login enabled, password set; vectapilot_purge: login enabled, password set;
     database marked`); in `rollback` mode (sofia B1), when the database's revision is
     not in the image's history, no `upgrade`: it checks that every migration since the target
     digest's head was marked "safe with the previous release: yes" (R4) and runs only
     preflight and `vectapilot-db-provision`. For production a point-in-time recovery timestamp
     is recorded first (on-demand backups [to verify]). A failure stops before traffic moves
     (a failed pre-deploy job "blocks deployment": quote, facts (C)). The preflight runs
     twice on every deploy, before the upgrade and again with `--after-migrate` after
     provisioning (PR 7's decisions, below). The release task carries the same non-secret
     `VECTAPILOT_EMBEDDINGS_PROVIDER`, `VECTAPILOT_EMBEDDINGS_MODEL` and
     `VECTAPILOT_EMBEDDINGS_DIMENSION` as the API (and its `VECTAPILOT_CORPUS_DIR`), or the
     model check compares the chunks with another model than the one the API searches
     (ananya's PR 7 review, N5).
  3. **deploy** (the environment): under D7 (a) and D1 (a), the app holding the release job
     first, then the other surface's app (one release job only: two pre-deploy jobs would race);
     both rolled back together. Services get the app URL only. The spec names the image by
     `@sha256:` digest only, never by tag (S1).
  4. **verify**: `/readyz` and PR 15's smoke run **after** cutover: the platform moves traffic
     when its own `health_check` passes, so a failure here triggers a rollback, it does not gate
     traffic (sofia m2). Only the release job stops a deploy before traffic moves.
  5. **record**: a GitHub Deployments record per environment (environment, SHA, digest, alembic
     head, time, actor) and the run summary, never a bot commit; `make rollback` resolves digests
     from the Deployments record only, never from the SHA tag (S1) and never from an expiring
     artifact (sofia m5); deployed digests are exempt from registry garbage collection.
- **Make targets:** `make deploy ENV=staging|production [SHA=…]` (wraps `gh workflow run` and
  `gh run watch` on `main`; shesha's, D8 and D35); `make rollback ENV=… TO=<sha>` (`mode=rollback`).
  **`make plan-deploy ENV=…`** (D-a (a); built in PR 14a, above) checks the repository only, so
  agents may run it (no network, no credentials, no image build): the code's alembic head and a
  linear migration chain; each migration's "safe with the previous release" line; `Settings`
  validation, run with the API's own code in a clean child process, against a committed
  non-secret env template with placeholder secrets; the rendered
  platform spec; the refusal table on fixtures. It reports the SHA and CI's digest for it only
  if one is already recorded; it never predicts one. The database comparison lives in the
  release job (PR 7), the digest in the check job.
- **Refuses:** an environment other than staging or production; a run from any ref but `main`;
  a SHA not on `main`; red, missing or wrongly sourced checks; a failed eval gate; production
  with a digest not smoke-tested on staging; a normal deploy whose database revision the image
  does not know; a rollback across a migration not marked safe; settings the target refuses;
  any `--live` or paid flag; `local|test|ci` on a deployed target.
  **Added from zara's runbook review (2026-12-17) [proposals for shesha]:** a rollback (or a
  deploy of an older SHA) whose `data/retention/` closes an M11 window the deployed image holds
  open (`m11_window_open` true → false), unless the purge schedule is suspended first (runbook
  §4.4; ledger N10); and writing `deploy/env/production.env` before the deploy smoke has an
  explicit environment allowlist in code (ledger N9). **N9 built 2026-12-17:** the smoke now
  refuses production by a rule in code (`config.SMOKE_ENVIRONMENTS`), whether or not a production
  template exists, so this refusal holds by construction; the table keeps it as a check.
- **Static tests on the spec and workflows:** no service component carries
  `VECTAPILOT_MIGRATION_DATABASE_URL`, `VECTAPILOT_RESTORED_DATABASE_URL` (ledger N7: an owner
  URL, and after a restore the live one) or `VECTAPILOT_PURGE_DATABASE_URL` (PR 11: only the
  scheduled purge and the release task hold it; a deployed API refuses to start with it) and none
  is bound to the managed database (R5); no workflow
  uses `pull_request_target`, or `workflow_run` with secrets (R1); every job of `deploy.yml` has
  the `main` condition.
- Platform configuration as code (the app spec or service definitions): two surfaces per D7;
  the request path bounded by `widget_turn_bound_seconds` (60 s by default; the deployed widget
  route is the only long one, since `/v1/agent` is refused on deployed stacks) below the
  platform's request timeout [D14; DigitalOcean documents none: to verify]; health-check
  `timeout_seconds`, drain and grace set from the spec; `FORWARDED_ALLOW_IPS` set to the
  platform proxy's addresses (never the `--forwarded-allow-ips` flag: first bullet);
  `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` (in the facts file, D-c (a); not the
  `--timeout-graceful-shutdown` flag) below the platform's SIGTERM grace; one uvicorn process per
  container [proposal]; limits per D19; the purge
  schedule per D13. **The purge schedule alerts on exit 1** (zara N5 on E3b): a business whose
  hand-off blank keeps failing rolls back that business's deletes too (one transaction), so a
  silent failure would let retention over-run for every listed table, not only hand-offs.
- The deploy credential (D1 (a): a DigitalOcean token) cannot be limited to one project
  (quote, facts (C)): it reaches every app in its DigitalOcean team. Hence a team used only
  for VectaPilot, the smallest scope set that can deploy (`app:read`, `app:update`, registry
  scopes if DOCR; no `app:access_console`, no `database:*`) [to verify on the day], held as an
  Environment secret, never a repository secret, and rotated first after any doubt (PR 16).
- D35 (b)'s separate agent token, when shesha creates it, lacks **Workflows: write** as well as
  Actions write and environment access (zara's PR 13 review, S1): with it, an agent's branch
  could carry a workflow that pushes over a SHA tag.
- **D35 (a) done (2026-12-23):** shesha had the lead add the deny rules to
  `~/.claude/settings.json`: D35 (a)'s six patterns (`gh workflow run *`, `gh run rerun *`, `gh
  api *pending_deployments*`, `gh api *environments*`, `make deploy*`, `make rollback*`) and
  zara's seven extras (`gh pr merge *`, `gh api *pulls/*/merge*`, `gh api *actions/runs/*/rerun*`,
  `gh api *packages*`, `gh api *dispatches*`, `gh api graphql*`, `gh auth token*`). They stay a
  fence against mistakes, not against an agent acting as shesha (zara B1 on the runbook draft,
  2026-12-17): `gh` by its full path, or a token piped into `curl`, passes prefix rules.
  **D35 (b), the separate agent token, must exist before shesha stores the DigitalOcean token as
  an Environment secret** (D-l, decided 2026-12-23); it no longer blocks PR 14's merges.
  Runbook §1.
- **Window:** may merge. Creating GitHub Environments, their branch rules and reviewers is
  shesha's (R14).

## PR 15 — `m10/deploy-smoke` (sofia; noah's checks) · S · after PR 14
- From the runner, $0, no model call: `/healthz`, `/readyz`; widget CSP and `frame-ancestors`;
  staff `frame-ancestors 'none'` and COOP; `Cache-Control: no-store` on every new response;
  every authenticated GET carries `no-store` and does not come back from the platform's CDN
  cache (the cache-status header's name [to verify]) (zara M2); the widget and staff origins
  differ in host, and staff routes answer 404 on the widget host (zara M3); a header-seam route
  answers as the route inventory says for that environment; a cross-business refusal probe; one
  frozen red-flag message per sample business gives an urgent hand-off.
- Its output says when it passes because the screen fails closed (M7 H1 pending), per R13, and
  says "zero unconfirmed writes: not shown on any deployed stack; tools and confirm unreachable
  on staging" (leo m1).
- The eval harnesses keep refusing anything outside local, test and ci: M10 does not point them
  at a deployed host.
- **Client windows, black box** (zara's PR 9 review; $0): against the widget host, N + 1 session
  creations, where N is `session_limit_client_per_minute` for that environment. Each one carries a
  different spoofed `X-Forwarded-For` and `do-connecting-ip`. The last one must be a 429: a
  client header can never name a new client.
- `/readyz` queries Postgres and Redis on every hit and is public: its result is cached for a
  short time [proposal] or the route is restricted (zara m5).
- **Built (sofia, 2026-12-17; before PR 14, which waits on shesha's settings; zara's review
  applied the same day; proposals where marked, for shesha's review):**
  `apps/api/src/vectapilot_api/smoke/` (`target`, `checks`, `cli`), `uv run python -m
  vectapilot_api.smoke run --environment <env> --widget-origin https://… --staff-origin https://…
  --business <id> --business <id> [--session-client-limit N --session-business-limit M]
  [--summary FILE]`, PR 4's shape: exit 0 passed · 1 failed · 2 refused or cannot run; nothing
  printed before every check (and `--summary`) finished; last line `deploy smoke: passed
  (<environment>)` or `deploy smoke: FAILED (<n> checks)`. httpx2 only (no new package), no
  database, Redis, model, `.env` or secret; it reads committed files from HEAD only.
  - **Refuses** (exit 2, before any request): `local|test|ci` with a non-loopback origin; on a
    deployed environment a non-https origin or a host that is not a public DNS name (zara S4: LDH
    labels, two or more, no trailing dot; never an IP address in any form `ipaddress` or
    `inet_aton` reads, never all digits, `localhost`, `*.localhost`, `*.local` or `*.internal`);
    an origin with user info, path, query, fragment, port 0, whitespace or a backtick; fewer than
    two distinct businesses; `--live`, `--max-usd`, `--paid`, `--allow-paid`, and a provider key
    in the environment (release check's names). The eval harnesses are untouched and keep refusing
    every deployed environment.
  - **N and M from the committed template (zara S2 (i)):** on a deployed environment the client
    and business windows come from HEAD's `deploy/env/<environment>.env`
    (`VECTAPILOT_SESSION_LIMIT_CLIENT_PER_MINUTE`, `..._BUSINESS_PER_MINUTE`, now on
    `envtemplate.ALLOWED_NAMES`; staging's file sets 10 and 60, the Settings defaults
    [proposal, not a measurement]), the file PR 14 renders the spec from; the two flags are then
    only an assertion (a mismatch is refused). No template is refused; on local, test and ci
    the flags are required. N outside 1–100 [proposal] and M not above N are refused either way.
  - **Production is refused by decision (ledger N9, built 2026-12-17):** `--environment` must be
    one of `config.SMOKE_ENVIRONMENTS` (local, test, ci, staging, written out), checked first in
    `target()`: exit 2 with fixed text naming ledger N9, before any origin check, template read or
    request, with or without a committed `deploy/env/production.env`. Before this the smoke
    refused production only because no production template existed. Staging's template reading
    is unchanged.
  - **Checks:** both probes on both hosts; the hosts differ; each widget page's CSP
    (`default-src 'none'`, `connect-src` exactly `<widget origin>/v1/widget/`, `frame-ancestors`
    https origins only, never the staff origin compared as normalized origins (N2), every other
    directive as `ui.pages.content_security_policy` writes it (N3), `nosniff`); the dashboard's
    `default-src 'none'`, `frame-ancestors 'none'`, `connect-src 'self'`, `nosniff`,
    `X-Frame-Options: DENY` and COOP `same-origin`; every route only the other surface mounts
    (from `surfaces`' routers) is the router's own 404 on each host, its path filled with values
    it would serve if mounted (B1: `{business_id}` the first business, `{page}` `login`, other ids
    a placeholder UUID); every header route answers 400 `REFUSED_ENVIRONMENT` on a deployed widget
    host with a valid `X-Business-Id` sent (N6; local, test and ci: 400 `UNKNOWN_BUSINESS`, no
    header, so no database); staff API GETs 401 without a session; the client window (N + 1
    creations for the first business, each with a different RFC 5737 `X-Forwarded-For` and
    `do-connecting-ip`: N × 201, then a 429 `rate_limited` whose `Retry-After` is at least
    60 − elapsed − 2 s, so the refusing window is the one this run opened, not a business window
    other traffic filled (S2 (ii))); one red-flag message per business is an urgent hand-off with
    guidance, queued (a turn of another kind, another reason such as `customer_asked`, no guidance
    or no id fails); each session reads its own hand-off (200 with its id, twice), then the next
    business's (S1: only when that hand-off read back in its own session, else "not run", a
    failure; the one 404 `handoff_not_found` passes, a 200 is a leak, anything else (a 429, a 503)
    is "could not probe", a failure; only answered probes are counted in `cross-business probe:
    <k> leaks in <n> probes`, the `leaks.deploy-smoke` count, printed with "a session-scoped read
    of another business's hand-off is refused; row-level security is shown by PR 7's preflight,
    not here"); every session it opened is ended (204), then shown ended (one authenticated GET
    is 401, N5), in a `finally` so a crash mid-run still ends them; `no-store` on every
    `/v1/widget/*` and `/v1/staff/*` response; no GET at all from the CDN cache (N4: probes and
    pages too; `CACHE_STATUS_HEADER = "cf-cache-status"` [to verify on the day], each
    comma-separated value, with `hit`, `stale`, `updating`, `revalidated` [to verify]; RFC 9211
    `Cache-Status` with `hit`; an `X-Cache` containing `hit`; `Age` above 0, RFC 9111).
  - **The client window's known limits** (zara's answer 7, printed on every run): a re-run within
    60 s fails (the last run's window is still open); the hourly HMAC key rotation can reset a
    window mid-run (a false FAIL: run again after a minute); other traffic to the business counts
    against its window (the `Retry-After` check refuses that pass); one process per surface is
    assumed (with k processes a client gets k windows).
  - **The red-flag message** is `pf_this_is_an_emergency`'s own text from HEAD's
    `data/safety/platform.json` (a platform `emergency` phrase every business type has; G14's
    `itself` positive; the canary's term): no red-team case or probe is opened, and no message was
    written. **R13:** an urgent `safety` hand-off says it came from the screen. Whether M7 H1 is
    pending is decided from HEAD (S3): one pure call of `guards.match.match_terms` on that term,
    `NotImplementedError` meaning pending. An urgent `guard_error` passes only while it is, saying
    the screen fails closed and a summary line that it is not red-flag recall; once H1 is written
    it fails as "the screen failed closed". leo m1's sentence is printed on every run.
  - **A non-health business (N7):** while H1 is pending its message hands off at priority `high`
    with `guard_error` (`guards.agent`: urgent only for a health business), so the check fails
    there ("not urgent"); both sample businesses are health businesses. A pilot's non-health
    business needs H1, or a decision, before the smoke can pass for it.
  - **Hostnames are public (N8):** the header line names both hosts and the businesses, and goes
    into `$GITHUB_STEP_SUMMARY`; that is the platform's default hostnames, already public by
    design, never a token or a body.
  - **Session tokens** stay in memory (`Session`, whose `repr` hides them) and go only into
    `Authorization` headers to the widget origin; the output names checks, route templates,
    statuses, closed codes and business ids, never a token, body, header value or the message (a
    test captures every token issued and searches stdout, stderr and the summary).
  - **`/readyz` cached [proposal, the smaller option]:** each check's result (ok or not) is reused
    for `health.READINESS_CACHE_SECONDS` = 5 s per process, one query in flight per check; a check
    that raises or times out caches nothing. The cache is built once in `create_app` and the
    provided wiring (`get_readiness_checks`) is `async`, so a first burst cannot race (N1); the
    `[HAND-WRITE]` checks and endpoint are unchanged.
  - **Thresholds:** `suites.deploy_smoke` is real (gate `smoke/cli.py`; paths the package,
    `deploy/envtemplate.py`, `deploy/env/`, `surfaces.py`, `tests/smoke/` and
    `data/safety/platform.json`); `leaks.deploy-smoke` stays tier 1 with no baseline.
  - **How PR 14 calls it:** in `verify`, after cutover, from a checkout of the deployed SHA, with
    the two apps' default hostnames and the businesses its rendered spec sets (N and M come from
    the same committed template), and `--summary "$GITHUB_STEP_SUMMARY"`; exit 1 triggers the
    rollback. No `make deploy-smoke`: PR 14's plan names none.
  - **zara's answers, recommendations for shesha to decide** (not decided here):
    - exit 2 stops and alerts, without a rollback, and is recorded as "smoke: cannot run", never
      "verified";
    - a production promotion needs a staging run with exit 0 on the same SHA;
    - ~~staging's smoke hand-offs are purged after each deploy (the owner purge,
      `purge-handoffs`, once it runs on staging)~~ **withdrawn by zara 2026-12-17** (runbook
      review): the smoke's hand-offs hold only the committed platform phrase, carry no personal
      data and need no purge for R11;
    - production refuses the smoke until decided (it would queue fake urgent hand-offs for real
      staff and spend real customers' windows);
    - no baseline for `leaks.deploy-smoke` until a real staging run after S1;
    - keep the 5 s `/readyz` cache.
  - **Facts to verify on the day (zara's answer 8):** the CDN's cache-status header name and its
    values (`cf-cache-status`?); which client-address header the platform sets and trusts
    (`do-connecting-ip`?); the platform's proxy addresses (`FORWARDED_ALLOW_IPS`).
  - **Tests:** `tests/smoke/` (two real one-surface apps in-process behind a simulated platform
    edge and uvicorn's own proxy middleware, app errors answered as 500s as a real server does; a
    pass and a fail for every check, zara's review faults included), `tests/test_readiness_cache.py`;
    integration (`RUN_INTEGRATION=1`, shesha's run): `tests/smoke/test_smoke_redis.py`, the window
    on the real Redis limiter (database 15).

## PR 16 — `m10/runbook` (sofia and diego; zara reviews) · S · after PR 14
- `docs/runbooks/deploy.md` [proposal for the path]: deploy, migrate, roll back (rollback mode),
  the restore drill, rotation ("rotate first") of the provider key and the platform token,
  the three spend switches (per-business `paid_calls`, `api_allow_paid_llm` by redeploy, key
  deactivation) and the per-business `tool_writes` switch, owner commands (D11), the purge
  schedule, a major Postgres upgrade by dump and restore (ADR 0014), lock notes for M11's data
  size, and what restoring does to purged rows (backups keep them for the backup retention, so
  the retention promise is row retention plus backup retention).
- **Round 3 additions (ananya):**
  - **Creating the database** (M1): the admin user creates the `vectapilot` database
    explicitly (`TEMPLATE template0`, `ENCODING 'UTF8'`, an explicit locale, `OWNER
    vectapilot`) rather than using the provider's default database [whether it can: to verify,
    facts (C)].
  - **Major upgrades and dump and restore** (M2): never the console's in-place major upgrade
    (`pg_upgrade` refuses 0005's `regconfig` column; 0005's own route of downgrade, upgrade and
    re-upgrade fails under a NOBYPASSRLS owner, whose backfill sees no rows, and `SET NOT NULL`
    stops with 23502 as soon as a chunk exists); name the role that runs the dump (D10's
    criterion); never `--enable-row-security` (silently empty tables); after a restore, compare
    row counts per business (business ids from configuration).
  - **Rebuilding `tsv`** (M2, m1) after a glibc, ICU or locale change, or a restore onto a newer
    library: options to verify on PostgreSQL 18 [proposal]: `ALTER TABLE chunks ALTER COLUMN tsv
    SET EXPRESSION AS (to_tsvector(ts_config, content))` (a physical rewrite, so row-level
    security does not apply), or a `NO FORCE … FORCE` pair inside one migration transaction;
    triggered by PR 7's probe or a `datcollversion` change.
  - **Embedding model change** (M4): reindex with `kb reindex` first, then deploy; `rag` hands
    off in between, and the runbook states that window.
  - **The Voyage key** (M3): deactivating it belongs with the global switch (how: [to verify]).
- **Staging's life cycle** (R11, D5): start it for a demo or drill, purge its hand-offs and
  extractions after, then pause or destroy it. Since E3b the daily scheduled purge blanks
  hand-offs' text, but only once they have expired (`handoff_retention_days`, at least 1 day);
  nothing on a deployed stack blanks an unexpired hand-off, so destroying staging after a demo is
  the real purge (zara's view; open question for shesha under PR 11's "E3b built").
- **The scheduled purge** (PR 11, zara N7, N8): a business removed from the corpus manifests is
  never purged by the job (its rows stay until an owner purge); an M11 window opens only once
  the deploy carrying its `m11_window_open: true` is live, so the hold starts at that deploy, not
  at the merge.
- **Deploys and in-flight work** (leo m2): a turn cut by SIGTERM hands off or fails per request;
  a confirm cut before COMMIT writes nothing, one cut after COMMIT gives `outcome_unknown` and a
  retry returns the stored result (W9); an action proposed under release N may be confirmed
  under N+1 within its lifetime and is re-validated (W5), so R4 covers its arguments' shape.
- **From zara's PR 10 review (2026-12-16):**
  - **Voyage's billed tokens** (N9): on the first live run, compare the tokens Voyage bills
    with the bound the budgeted embedder reserves for (`embedding_reservation_micro_usd`); a
    bill above the bound means the reservation undercounts and must change before real traffic.
  - **`tool_writes` at proposal time** (N10): today the switch stops the write at confirm, so a
    customer can still be shown a card that will fail. Hiding the proposal while writes are off
    is a UX follow-up, not a safety gap (nothing is written).
  - **Every paid path through the budget and the switch** (N11): extraction, knowledge-base
    ingestion and any later paid path must call the budgeted gateway or the budgeted embedder,
    so `paid_calls` and the per-business cap stop them too; until then they stay behind
    `api_allow_paid_llm` and the global switches.
- **Drafted (sofia, 2026-12-17; before PR 14 by shesha's decision):** `docs/runbooks/deploy.md`
  (P6's path kept), every section above that does not need PR 14, each command line checked
  against its argument parser on `main` at 76894de. PR 16 is done once PR 14 merges and these
  `> After PR 14:` placeholders are filled from the real workflow (none of its commands, inputs
  or job names is written as built): the repository-only dry run; the deploy command, its
  approval and app order; where the smoke runs and how exit 1 rolls back; the Deployments
  record; the rollback command and its digest lookup; graceful shutdown, drain and instances
  replaced at a time; `VECTAPILOT_STAFF_PUBLIC_ORIGIN` in `staging.env` and `production.env`;
  where `api_allow_paid_llm` lives in the spec; the purge's schedule entry, alert and log; where
  each secret sits and the order of a database password change; pointing the stack at a
  restored node; whether the knowledge-base commands may run ahead of the deployed commit;
  starting, resuming and pausing staging. Open questions for shesha in the runbook's section 18
  (`api_allow_paid_llm = false` stops production from booting; no deployed purge for unexpired
  hand-offs or for a business removed from the manifests; reindex-before-deploy against PR 8's
  N2; no per-business row-count command; zara's smoke recommendations).
  **zara's review of the draft (2026-12-17): 3 blockers, 10 should-fixes, 9 nits, all applied
  the same day; her 12 command-line checks matched.** B1: D35 (a)'s deny rules are a fence
  against mistakes, not against an agent acting as shesha; D35 (b) before the first real deploy
  is recommended, and this blocks PR 14's merge (PR 14 above). B2: a suspected leak revokes the
  platform token first, then rotates every runtime secret and checks the deployment history;
  routine rotation keeps create, replace, revoke. B3: a rollback while an M11 window is open
  checks the target's `data/retention/` and suspends the purge first (PR 14's refusal table,
  ledger N10). Also: a post-restore checklist, row counts without a password in any URL, a
  by-hand purge after a restore, a streamed dump and restore with the roles created first, an
  emergency password rotation that needs no green deploy, the `read -rs` pattern with history
  and `SSLKEYLOGFILE` off (ledger N8), the smoke allowlist (ledger N9), destroy rather than
  pause staging for R11, and zara's withdrawal of her smoke-purge recommendation (PR 15 above).
  New proposals for shesha: ledger E3c (erasure on a deployed stack), E5 (a drilled global stop;
  the redeploy switch dropped from PR 10's wording), N6 (`kb reindex` may read a newer `main`
  template), N7 (a row-count command before PR 17). Placeholders added: suspending the purge
  schedule and refusing a window-closing rollback (§4.4), destroying the drill node (§10.3).

## PR 17 — `m10/close-out` (shesha's steps; maya, sofia, noah and diego help)
- Accounts: shesha's separate billing account (D31) with the hosting ceiling and budget alert
  set there, a DigitalOcean team used only for VectaPilot (D1 (a)), the GHCR package made public
  (D5 (i)), the GitHub Environments with `main`-only branch rules and reviewers, D35's deny rules
  (shesha, R14).
- The first `make deploy ENV=staging` (shesha). Then, before the smoke run (sofia M11), from
  shesha's machine under D11: register the two sample businesses, ingest their documents with
  the fake embedder, `staff add`. Then the smoke run and the preflight's recorded lines.
- One rollback drill (N+1 with an expand-only migration, back to N) and one restore drill on
  staging, timed and recorded (D20); the restore drill runs PR 7's text-search probe and the
  per-business row counts on the restored node.
- Two green full runs of the new CI layout, then any required-check change (none under D24 (a);
  shesha's settings).
- N5's long-flood horizon re-measured on staging's managed Postgres (shesha 2026-12-20, zara's
  re-review): the 2–3 days to the crossover are laptop numbers (PostgreSQL 18.6 in Docker on an
  arm64 Mac). [proposal] here rather than M11, because staging is up for the drills anyway and
  the number must be known before M11's first real traffic: a synthetic business planted at
  86,400, 172,800 and 259,200 open urgent rows (one key and a key per row), page 1, Show all and
  `status=resolved` read as served, median and max of 5, then uprooted before the purge. Owner
  writes on staging, so shesha runs it (diego writes the script); if the crossover with the 2 s
  bound comes before 172,800 rows, ledger N16 (the stored round) is the fix to decide.
- Optional: the real-device VoiceOver pass on staging (ledger G4).
- Staging paused or destroyed after the drills, its hand-offs and extractions purged first
  (R11).
- The note (skeleton `docs/notes/m10-what-i-measured.md`, created by this PR), explain-backs,
  study PDF, quiz.

## N5 — m10/queue-grouping (diego the API, sofia the UI; zara reviews)
Drafted by maya, 2026-12-18, from the queue, the store, the limiter and 0009, 0017, 0018 at 62c2305.
**Decided by shesha, 2026-12-18, each as recommended:** Q-N5-1 (a) the IPv4 address or IPv6 /48
under the limiter's hourly key; Q-N5-2 (a) fair order, every row kept; Q-N5-3 (a) NULLed with the
text at expiry by both purges; Q-N5-4 (a) no group action; Q-N5-5 (a) the burst line, 10 minutes
and 10 items [proposal, unmeasured], and a flood procedure in the runbook; Q-N5-6 (b) built now,
before PR 14, so 0019 is PR 17's expand-only rollback-drill migration. The R4 hazard (§2) was
zara's to settle in review (below). Every number in §1–§4 is arithmetic over defaults, none
measured (rule 3); the measured ones are in "Built". **Size:** M (API), then S–M (UI).
**zara's review of the API (2026-12-18, no blockers) and shesha's decisions the same day, each as
recommended:** S1 the fair-order trade-off accepted and stated (§3 I2; §4's Show all is a hard
requirement); privacy (zara N10) accepted and stated in ADR 0019's amendment; R4 kept, the key
free in the purge's `WITH CHECK`, its contract step ledgered as N15; S4 the session-cap lever
kept in runbook §7.5 with its cost, shesha's call during an incident (E5 the separate global-stop
proposal). S2, S3, S5, S6 and N1–N9 applied ("Built", follow-up).
**zara's re-review of the cost redesign (2026-12-20, no blockers) and shesha's decisions the same
day:** the bounded fair read with its arrival fallback **accepted** (§2 (a)); S1 an arrival walk
stays arrival (a walk changes order at most once); S2 a deadline-aware budget only, no back-off,
with a reserve for the arrival page and the counts, the claim restated as "never the reason for
a 503 within the reserve"; the 2–3-day horizon of long floods accepted (laptop numbers; a
re-measure on staging's managed Postgres in PR 17); the stored round (§2 (b)) ledgered as N16,
the later fix if staging's crossover comes too early; N1–N6 applied ("Built", re-review).

**1. The threat.**
- **Who:** anyone who opens a business's widget, no account. A red-flag term is public and the
  screen runs before every limit (G1): each planted message is an urgent `safety` hand-off, never
  refused or slowed. Real traffic floods too: while H1 is a stub every health message is an urgent
  `guard_error` (other businesses': rank 1), as are health `paid_calls_off`, `budget` (router on).
- **How fast:** S17 keeps one unresolved hand-off per session, so rows ≤ sessions.
  `session_limit_business_per_minute` (60) caps a business: 60 a minute, up to 120 across one
  boundary of its fixed 60 s window, 3,600 an hour, 86,400 a day. `session_limit_client_per_minute`
  (10) caps one client key (an IPv4 address or IPv6 /64) at 10 a minute per process
  (`db_api_instances`, 1), up to twice that at the hourly key rotation. Six keys fill a business;
  one /48 holds 65,536. Both defaults are [proposal, unmeasured], explicit when deployed (D18).
- **The cost:** rows stay until resolved or expired (`handoff_retention_days`, 1–90); rank 0 is
  oldest first and a page holds 50 (`PAGE_DEFAULT`), so a real urgent item behind 50 planted ones
  is off page 1 within a minute at the cap (five minutes from one key). It stays counted and
  announced, and is marked only among the 100 oldest (`AHEAD_MAX`).
- **Not the cost:** the customer's safety path: an urgent or `safety` hand-off shows the guidance
  and never invites waiting for a reply (D11); the harm is a real item found late. A full session
  window also refuses real new sessions (429, S16's cached guidance): PR 9's side, not N5.

**2. Options.** A key is written once, at insert, on the hand-off row (0009's FORCE RLS and
`business_isolation` unchanged), with `business_id` inside its HMAC and in every statement.
- **(A) A burst line from counts only:** no key, migration or purge change; each page also carries
  `urgent_recent` (unresolved urgent items of the last 10 minutes [proposal]) in the same snapshot.
  No privacy cost. Tells staff a flood is on; moves no item.
- **(B) Per session:** exists (S17's `count`). Defends nothing: each planted item is a new session.
- **(C) A keyed hash of the limiter's client** (IPv4 address, IPv6 /64). Defends one network; a
  /48 is 65,536 keys, so it misses the ledger's own case.
- **(D) As (C), IPv6 cut to /48** [recommended]. Defends a flood from one IPv4 address, /64 or /48
  (a free tunnel-broker /48 included [to verify]); not one from about 50 or more addresses or /48s
  (a botnet, rented proxies), where only (A) and the cap help. Folds real customers who share an
  attacker's carrier-NAT IPv4 address or carrier /48 [to verify] into its group.
- **(E) Time bursts by reason:** refused, it folds the real item in by definition. **(F) A message
  fingerprint:** one rewording evades it, a real "chest pain" joins the planted group: no.
- **The key, (C) or (D)** [proposal]: 16 hex of `ClientHasher`'s HMAC under the limiter's process
  key (memory only, replaced hourly), domain-separated (`group` first), from `request.client` on
  the widget routes after the guarded response; NULL for an unknown client or any failure. Never
  sent, logged, traced, exported or in a metric. Once its key is gone (≤ 1 h, every restart) it
  cannot be reversed or linked to new traffic, but it links one network's rows of that hour (open
  question 4). A network gets a new group each hour and process: more groups, never fewer.
- **Mechanism: fair order, every row kept** [recommended], not one collapsed row per group. Within
  each rank (one rule for all [proposal]) order by `group_position` (the item's place among its
  group's unresolved items by `created_at`, `id`; a NULL key is a group of one), then `created_at`,
  `id`: every group's oldest item before any group's second. One key for all (an untrusted proxy,
  PR 9's known limit) or none gives today's order; a collapsed row would then hide everything.
- **The cost redesign (shesha 2026-12-19, after S6's stop rule; built by diego 2026-12-20).** A
  position counts older rows, so the fair read grows with the business's unresolved rows; the
  previous order reads a page by index. Three candidates were measured (numbers in "Built"):
  - **(a) Exact positions, bounded, with a fallback [built].** One statement groups the rows once
    for the page, its marks and its groups' sizes (narrow rows; item columns read by id for the
    page's and the marks' rows only; the sizes materialized once), with JIT off for the page's
    transaction (compiling the statement took 0.8 to 1.9 s at 259,200 rows). It runs in a
    savepoint under `SET LOCAL statement_timeout` of half the route's bound (1 s of 2 s), never
    past the route's deadline less a reserve (`FAIR_RESERVE_SECONDS`, 0.5 s [proposal]) for the
    arrival page and the counts, never looser than the timeout already in force, and not at all
    when that leaves less than the reserve (zara's re-review S2, N2); if Postgres cancels it, the
    savepoint is rolled back and the same page and marks are read in arrival order (the order
    before N5, from `handoffs_queue_arrival`, an index scan of the page's rows) in the same
    transaction and snapshot, and the page says `order: "arrival"` (its items carry no position
    or size). **An arrival walk stays arrival** (zara's re-review S1, shesha 2026-12-20): its
    cursor (position 0) is read in arrival order without trying the fair read, so a walk changes
    order at most once, from fair to arrival (pages alternating would restart the rank on every
    page: zara's simulation saw 50 of 120 items, then nothing new). The counts follow either, as
    before. Any other error is still the typed 503. Semantics unchanged; cost still grows with the
    rows. **Accepted by shesha 2026-12-20** with zara's re-review.
  - **(b) A stored round per row with promoted heads [measured prototype, proposed, not built:
    decisions for shesha].** Each row stores, at insert, its round within its network; the page
    is read in (rank, round, age) order from an index, and each network's current head (its
    oldest unresolved item of the rank) is promoted to round 1 by a loose index scan over the
    networks with a deeper item. Measured page, marks and sizes in one statement at 259,200
    rows: 72 ms under one key (the one group's size count dominates) and 3 ms with a key per row.
    **It worsens S1:** a later item keeps the round it arrived with, so after older group-mates
    are resolved it still sorts behind other networks' items of lower rounds (exact: behind
    their first items only); the head check keeps every network's head at round 1, so I2 holds
    for heads. Open for shesha: (1) concurrent first items of one network tie at round 1 (an
    attacker's burst at a new key's first second would count several times in I2) unless the
    read demotes a non-head by an `EXISTS` head check or the insert serializes per key; (2) a
    raise keeps its round from another rank, and concurrency can invert two later items, so I5
    holds only up to such swaps; (3) `group_position` would become the round, not "k of n";
    (4) S17's insert computes the round (an index on the key, a per-key max), 2 to 3 more
    indexes, and the purge NULLs the round with the key; (5) the resolved view's order.
    Ledgered as N16 (shesha 2026-12-20): the later fix if staging's crossover comes too early.
  - **(c) The window fed in index order [measured, not taken].** On committed, vacuumed rows a
    partial index on (business, key, rank, age) can feed the window without a sort, but the
    planner picks it only with `enable_sort` off (453 against 662 ms median at 259,200 rows
    under one key, the window's input unresolved rows only); still linear, no help for views
    with resolved items, so the index was dropped from 0019.
- **Migration 0019** ((C), (D)): nullable `handoffs.client_group` with a 16-hex CHECK; INSERT for
  the app role, never UPDATE (S17's raise keeps the first key); no index on the key (the draft's
  partial index served one count by 0.6 ms: zara N2, measured; the cost redesign's served no
  plan, measured) and, since the cost redesign, one index for the arrival order's fallback
  (`handoffs_queue_arrival`, below). **Purge** (Q-N5-3 (a)): `staff
  purge-handoffs` and the scheduled purge NULL it with the text at expiry, so 0019 grants
  `vectapilot_purge` UPDATE on it and alters 0018's blank policy: USING expired and holding text
  or a key; WITH CHECK kept as 0018's (the four columns NULL, the key free); `rowcount` counts it
  as text. **R4, decided by shesha 2026-12-18 on zara's review:** the key stays free in the WITH
  CHECK, so the previous release's purge still runs after a rollback (it blanks the text and
  leaves the key, which this release's purge NULLs; no app path reads an expired row). The cost,
  pinned by a test: the purge role may write a 16-hex key into an expired row it blanks. The
  contract step (`client_group IS NULL` in the WITH CHECK, by a new migration once no rollback
  can reach a release older than 0019) is ledger N15.

**3. Invariants** (each pinned in §6).
- **I1 Never hides, drops or delays.** Screen, limits, guidance, widget response and `queued`
  unchanged; the key comes after the guarded response and a failure stores NULL, never refusing
  the store. No filter hides a member; every member is its own row on some page.
- **I2 A real item from another key stays on page 1.** On a page served in the fair order
  (`order: "fair"`), for an unresolved urgent item r whose key no older unresolved urgent item
  shares, r's place in rank 0 is 1 + the number of distinct keys among older unresolved urgent
  items (a NULL key counted per item). So r is on page 1 while fewer
  than 50 keys are ahead, however many items each holds (**a network counts once per hour in
  which it created rows that are still open**: S17's raise keeps a row's `created_at`, so rows
  prepared over many hours and raised together count once per hour each, zara S3). With 50 or
  more it is not, and only (A), the counts and the cap help: stated, not hidden. An r that shares
  an attacker's key is placed as the attacker's items are. **On a page served in arrival order**
  (`order: "arrival"`, the fair read past its budget: cost redesign) r's place is 1 + the number
  of older unresolved urgent items, as before N5, and the page says so. **The trade-off, accepted by shesha
  2026-12-18 (zara S1):** a network's second item sorts behind every newer network's first. Two
  items from one clinic Wi-Fi at 09:00 and 09:05, then 60 other networks one item each from 09:10:
  the 09:05 item is 62nd (page 2; today 2nd). The 09:00 item stays on page 1 with `group_size` 2,
  so §4's "n − 1 more" and Show all are what reach the second one (pinned on both sides).
- **I3 Counts exact:** `URGENT_OPEN`, `UNSCREENED_OPEN` unchanged, same snapshot; new numbers
  (`urgent_groups`, `urgent_recent`) sit beside them, never instead.
- **I4 Marks follow the order,** still exactly the rows counted (up to `AHEAD_MAX`): a new group's
  first item is marked while fewer than 100 groups are ahead (today: items); on an arrival page
  the marks are in arrival order, as before N5. **I5** A
  degenerate key (one for all, or none) gives today's order.
- **I6 One business:** the new statements join the canary's `OWNER_CONNECTION_PATHS`; `group_of`
  with another business's or an expired id is the one 404.
- **I7 Nothing in M3's window, no package:** no `models.toml`, `PROMPT_VERSION`, gateway or
  `/v1/answer` change; `hmac`, a SQL window function, the dashboard's own code; 0019 expand-only.

**4. The UI (sofia) [proposal].** Items gain `group_position` and `group_size` (never the key), the
queue a filter `?group_of=<id>` (that item's group; same cursor rules, counts and marks); the
cursor becomes `v3.<rank>.<position>.<micros>.<id>` and v2 joins the retired forms (the 422).
- A group's first item: today's row plus "n − 1 more from the same network" and **Show all n**
  (the members, in place); a later member: "Same network as an earlier hand-off (k of n)". Fixed
  words and numbers only, inside S18's alphabet. **"n − 1 more" and Show all on a group's first
  item are a HARD requirement of sofia's UI PR** (S1, decided 2026-12-18): during a flood they are
  what reaches a network's later items, which sort behind every newer network's first.
- **Paging after a resolve** (zara N1): a resolve of an older group-mate moves the later ones one
  place earlier, so a walk can skip one; a fresh walk from page 1 shows it. "Load more" restarts
  from page 1 after a resolve or a count drop, and appending dedupes by id (`controller.ts`
  appends without deduping today).
- The counts line adds "from Z networks" when Z < Y; while `urgent_recent` ≥ 10 [proposal], a
  fixed line: "Many urgent hand-offs in the last 10 minutes. Each is still listed and counted."
- **An order change** (zara's re-review N6): when a page's `order` differs from the previous
  page's or poll's (`fair` to `arrival` or back), the UI shows a fixed banner saying the queue
  is in arrival order (or fair again) and **re-baselines the marks**: the items it now marks are
  the baseline, never announced as new, since only the order changed, not the items.
  Narrowed 2026-12-21 (zara's N5 UI review B1, shesha's S1): only at the marks' cap, and only on
  the first read in each order since sign-in; see "Built (the UI)" below.
- **Claim and resolve stay per item** (own `seen_count` and label): safe. No group action: a bulk
  resolve closes items nobody read, a folded real one included; a bulk claim parks it.

**5. Decisions for shesha** (recommendation first).
- **Q-N5-1 Key.** (a) (D): IPv4 or IPv6 /48 under the limiter's hourly key; (b) (C): the
  limiter's /64; (c) none, (A) only. (a) catches a one-/48 flood but folds carrier-NAT
  neighbours; (b) folds fewer, misses /48; (c) stores and reorders nothing.
- **Q-N5-2 Mechanism.** (a) fair order, every row kept; (b) one collapsed row per group. (a) is
  never worse than today when the key degenerates; (b) is shorter but hides a folded real item.
- **Q-N5-3 The key's life.** (a) NULLed with the text at expiry by both purges; (b) also at
  resolve; (c) never. (a) matches E3b but needs 0019's policy and its R4 note; (b) is shortest
  but gives the app role an UPDATE; (c) is the smallest migration, unlinkable only by key loss.
- **Q-N5-4 Group actions.** (a) none; (b) bulk claim; (c) bulk resolve as `not_needed`. (a) costs
  two clicks per planted item; (b) and (c) can park or close an emergency nobody read.
- **Q-N5-5 The burst line (A) as well.** (a) yes, 10 minutes and 10 items [proposal] and a flood
  procedure in the runbook; (b) no. (a) is the only signal against a distributed flood.
- **Q-N5-6 When.** (a) after PR 14, before M11's first real traffic; (b) before PR 14, so 0019 is
  PR 17's expand-only rollback-drill migration. (a) keeps PR 14 first; (b) drills a real change.

**6. How we will know it worked** (measured numbers in the PR with commit and seed only).
- **Order:** `group_position` in Python equals the SQL (as `queue_rank` and `RANK_SQL`); one key
  for all, and none, give today's order item for item on the same seed (I5).
- **I2, both sides:** 1,000 urgent items under one key, then r under another: r is 2nd; 49 keys
  ahead: 50th, page 1; 50 keys: 51st, page 2. r under the flood's key: its place among them.
- **I1, I3, I4:** a red-flag message over every window still hands off urgent with guidance and a
  key; a hasher that raises stores NULL, `queued` true; every filter lists every unresolved urgent
  and unscreened member; counts and marks equal today's on the seed; a v2 cursor is the 422.
- **Key and 0019:** the key in no response model, log line, span, export row or metric (a sweep),
  unequal to the limiter's for one address, /48 and IPv4-mapped cases; the CHECK; the app role's
  UPDATE refused (42501); NULLed at expiry, never before; R4 per Q-N5-3; downgrade rolled back.
- **Cost:** one page read, local stack, 20,000 unresolved urgent rows under one key and 5,000
  under 5,000 keys, timed in the PR; over 2 s (`handoff_store_timeout_seconds`), redesign first.
  **Since the cost redesign (shesha 2026-12-19):** at 86,400, 172,800 and 259,200 open urgent
  rows, one key and a key per row, base and branch, median and max of 5: page 1, its marks,
  `?group_of=` and `status=resolved` stay well under the 2 s bound, target a max of 1 s; the
  grouping is never the reason for a 503 **within the reserve** (the fair read's budget, its
  reserve for the arrival page and the counts, and the arrival fallback, each pinned by tests, a
  real cancel on Postgres included; zara's re-review S2); where the target is not met, the
  highest volume where it holds is stated with its numbers.
- **UI:** `test_web_fixtures.py` checks the order and fields; vitest for the rows, Show all, the
  burst line and their alphabet; `marks.test.ts`: a new group's first item during a 1,000-item
  burst is announced and on page 1; `web e2e` with axe on an open group. Then zara's review
  (I1–I6, the key, 0019's policy) and an ADR 0019 amendment once decided (rule 6).

**Built (the API, diego, 2026-12-18, `m10/queue-grouping`; rebased on `main` at 34cbfcd with
zara's review applied the same day).**
- **Key:** `ClientHasher.network_key` (`guards/clients.py`; a name nothing else uses, so the
  sweep catches every call form, zara S5): HMAC-SHA256 under the limiter's hourly key of
  `group\n<business>\n<network>`, 16 hex characters, the network an IPv4 address (IPv4-mapped
  folded) or an IPv6 /48 (IPv4-translated, IPv4-compatible, NAT64 and Teredo forms fold more,
  pinned: zara N8). `widget/messages.py` stores it on a turn's or a press's hand-off only; any
  failure (a raise, a wrong value, no IP peer) stores NULL and logs the class name only (I1).
  The upsert of a press never names the column, so a row keeps its first key.
- **Migration 0019** (expand-only, head): `handoffs.client_group` (text, CHECK 16 lowercase
  hex), INSERT to `vectapilot_app` (no UPDATE: 42501), UPDATE to `vectapilot_purge`, 0018's purge
  policy's USING widened (R4 below); no index on the key (zara N2: the draft's partial index
  served only `URGENT_BURST` under one key, 8.4 against 9.0 ms, and page 1 not at all, 93 against
  94 ms, at 20,000 rows); since the cost redesign, one index for the arrival order (below). The downgrade restores 0018's policy text exactly. `deploy/schema.py` knows 0019.
- **R4 (kept by shesha 2026-12-18):** 0019 keeps 0018's `WITH CHECK` (text blank, the key free).
  The previous release's purge still runs against 0019 (it blanks the text and leaves the key;
  the next new purge NULLs it); the cost, pinned in `tests/test_migration_0019.py`: the purge
  role can write a 16-hex key into an expired row it blanks (never text: 42501; never a non-key:
  23514; never a live row; never read the key). The contract step is ledger N15.
- **Order:** `QUEUE` groups every unresolved row (and the resolved ones the filter asks for) by
  (key, rank) before any filter; `ORDER BY queue_rank, group_position, created_at, id` with the
  keyset on the same tuple; `queue_order` in Python is the same rule (the SQL equals it on seeds
  0–5 under every filter; one key for all, and none, give the previous order; I2's 2nd, 50th on
  page 1 and 51st on page 2; S1's trade-off, the clinic's 09:05 item 62nd, on both sides).
  Cursor v3 (`v3.<rank>.<position>.<micros>.<id>`); v1 and v2 are the existing 422.
- **Response:** items carry `group_position` and `group_size` (NULL when resolved), never the
  key; `urgent_groups` and `urgent_recent` (items that became urgent, `coalesce(raised_at,
  created_at)`, in the last 10 minutes [proposal]: zara S3, a row created 2 h ago and raised now
  counts) beside `urgent_open`; `?group_of=<id>` lists that hand-off's group by one uncorrelated
  scalar subquery for the anchor's (key, rank) (zara S2: the first commit's correlated `EXISTS`
  took 2,765 ms at 5,000 rows under one key and 31,778 ms at 20,000 for the one statement; the
  subquery 18 and 56 ms; the whole group page 124 ms median, 299 ms max, at 20,000 rows under one
  key and 33 ms at 5,000 under 5,000 keys). Another business's, an expired or an unknown id is
  the one 404 (`handoff_not_found`). No group actions (Q-N5-4 (a)).
- **Purges:** both blank the key with the text at expiry (`staff/purge.py`; the owner's
  `purge-handoffs` and the scheduled one); `rowcount` counts a key as held text.
- **Never the key, by name and by value:** `tests/staff/test_group_sweep.py` (the key's names in
  five modules only; not in the OpenAPI document, records, export statements or a scripted
  response); the successful red-flag request from a real IP peer logs and traces neither the key
  nor the peer's address (`tests/widget/test_group_key.py`, every record and the trace sink), and
  the log canary runs every widget route once from an IP peer with a hasher that keeps its keys
  (zara S5).
- **Canary** (zara N7): both businesses' bait hand-offs share one key and each has one more
  member under it; without the queue's business clause the group's anchor lookup raises (more
  than one row), and a per-business key keeps `urgent_groups`' red proof (own 2, leaked 3).
- **Cost** (zara S6; local stack, PostgreSQL 18.6 in Docker on an arm64 Mac, this tree on
  `main` 34cbfcd; medians of 5 runs in ms, a tenth of the rows resolved; the base is 62c2305's
  statements on the same rows, so the difference is N5's):

  | Urgent rows | Keys | Page 1 (base) | Marks (base) | Show all | `status=resolved` (base) |
  |---|---|---|---|---|---|
  | 86,400 | one | 394 (77) | 93 (22) | 493 | 413 (90) |
  | 86,400 | one per row | 601 (101) | 143 (23) | 494 | 582 (114) |
  | 172,800 | one | 766 (106) | 189 (31) | 799 | 1,032 (187) |
  | 172,800 | one per row | 1,198 (119) | 258 (40) | 906 | 1,058 (142) |
  | 259,200 | one | 1,406 (240) | 355 (67) | 1,491 | 1,570 (242) |
  | 259,200 | one per row | 2,135 (684) | 832 (126) | 3,719 | 1,970 (219) |

  Maxes over the 2 s bound, all at 259,200 rows: Show all 2,430 (one key); page 1 3,192, Show
  all 4,456 and `status=resolved` 3,009 (one per row). **The crossover with the 2 s bound
  (`handoff_store_timeout_seconds`, a 503 past it) lies between 172,800 and 259,200 open rows**,
  two to three days of an unworked flood at the session cap (runbook §7.5, Known limits). Under
  that bound up to 172,800 rows, at about 5 to 10 times the previous order's cost. **This
  triggered S6's stop rule: reported to shesha before any design change; none made.**
- **The cost redesign (shesha 2026-12-19; diego 2026-12-20; §2's (a) built, (b) proposed, (c)
  not taken).** `QUEUE` is one statement (the rows grouped once for the page, its marks and its
  sizes; `AHEAD_MARKS` folded in), JIT off for the page's transaction (`NO_JIT`), run under a
  savepoint's `statement_timeout` of `FAIR_BUDGET_SHARE` (0.5) of the route's bound; on 57014 the
  savepoint is rolled back and `ARRIVAL_QUEUE` and `ARRIVAL_MARKS` read the same page and marks
  in the order before N5, in the same transaction and snapshot; `order` (`fair` or `arrival`) on
  every page; an arrival page's items carry no position or size and its cursor position 0 (an
  arrival cursor stays arrival since zara's re-review S1; a fair cursor read in arrival order
  restarts its rank: repeats, never a skip). Migration 0019 gains
  `handoffs_queue_arrival` (the fallback's index scan, `EXPLAIN (ANALYZE, BUFFERS)`: 0.1 to 0.3
  ms for the page at 259,200 rows) and `COLLATE "C"` on the key; the draft's partial index on the
  key was read by no plan and is not created. Measured on the same machine (PostgreSQL 18.6 in
  Docker, arm64 Mac, macOS 15.6, this tree on `main` 34cbfcd), rows planted uncommitted as S6's,
  a tenth resolved, median / max of 5 in ms for the whole route's reads, as served (1 s budget):

  | Open urgent rows | Keys | Page 1 (base) | Show all | `status=resolved` (base) | Arrival page 1 |
  |---|---|---|---|---|---|
  | 86,400 | one | 268 / 298 (93 / 96) | 271 / 280 | 366 / 463 (91 / 119) | 83 / 89 |
  | 86,400 | one per row | 230 / 271 (81 / 81) | 227 / 228 | 241 / 248 (85 / 89) | 72 / 73 |
  | 172,800 | one | 551 / 605 (106 / 107) | 555 / 564 | 520 / 535 (110 / 115) | 128 / 130 |
  | 172,800 | one per row | 444 / 474 (109 / 117) | 431 / 457 | 480 / 507 (113 / 121) | 135 / 138 |
  | 259,200 | one | 779 / 912 (149 / 153) | 871 / 1,020 | 800 / 859 (219 / 233) | 194 / 216 |
  | 259,200 | one per row | 654 / 666 (214 / 216) | 667 / 673 | 697 / 775 (190 / 320) | 192 / 196 |

  The marks are inside page 1's read (the base's page 1 includes its own marks statement). Every
  read above was served fair. Without a budget (the fair statement alone, unbounded) the maxes
  were 987 (page 1), 1,096 (Show all) and 843 ms at 259,200 under one key. Committed and
  vacuumed rows at 259,200, as served: one key 965 / 1,156, 808 / 971, 771 / 793; a key per row
  732 / 786, 633 / 648, 690 / 788 (base page 1 147 / 169 and 214 / 277). **Target (max ≤ 1 s)
  met up to 172,800 open rows in both layouts (largest max 749 ms); not at 259,200 under one key
  (Show all 1,020 and committed page 1 1,156 ms); every read well under the 2 s bound, and none
  a 503 from the grouping.** What it took: JIT (0.8 to 1.9 s of compiling per fair statement at
  259,200 rows), the marks and the sizes in the page's one pass, and the sizes materialized
  (inlined, Postgres re-ran their aggregate once per page row: `?group_of=` 3,960 against 527 ms
  for the statement at 172,800 rows under one key). Measured and not taken: `work_mem` 64 MB (no
  change), two statements instead of one (slower), the window fed in index order with
  `enable_sort` off (§2's (c)). §2's (b), a stored round per row with promoted heads, measured as
  a rolled-back prototype at 259,200 rows: page, marks and sizes in 72 ms under one key and 3 ms
  with a key per row; its open decisions are §2's (b) (1)–(5).
- **Mutation pass:** 37 mutants, each one exact replacement, all killed: the ordering SQL and
  rule 16, `group_of` 3 more (S2: a resolved anchor, the anchor itself, NULL keys), the burst
  window 1 (S3: by creation only), the key derivation and I1 8, the key logged or the peer logged
  on success and a new module calling the hasher 3 (S5), the purge policy and grants 6.
  **Since the cost redesign: 60 mutants, all killed** (each one exact replacement; 37 run
  against Postgres, 29 without, 6 both). Its new ones cover the budget (none, in seconds,
  rounded up, a 0 ms budget that would mean no timeout, the savepoint released instead of rolled
  back, the whole bound), JIT left on, a cancel taken as the 503 and another error taken as a
  cancel, the fallback flagged fair, the arrival page without its filters, the cursors across
  orders, the folded marks (over every row, in arrival order, capped at the page size) and the
  sizes (resolved rows, ranks, a key-less item), and the arrival index's rank expression. Two
  survived at first and each now has a test: the fair marks chosen in arrival order (the I2
  test now checks that the real item is marked behind 147 to 1,000 older ones) and the route's
  budget hard-coded (the route test now runs three bounds).
- **zara's re-review applied (2026-12-20, no blockers; shesha's decisions the same day).**
  S1: an arrival cursor (position 0) is read in arrival order without the fair read
  (`_page`), so a walk changes order at most once; a walk whose budget alternates 1 s, 0, 1 s,
  … ends and lists every unresolved row within ⌈n / limit⌉ + 1 pages (Postgres). S2:
  `fair_budget` = min(the share, the route's deadline less `FAIR_RESERVE_SECONDS`), 0 (no fair
  statement, no savepoint) when that is under the reserve; the route passes its
  `asyncio.timeout` scope's `when()`; the reserve is 0.5 s [proposal]: the arrival page, its
  marks and the three counts took at most 329 ms together at 259,200 open rows (the cost
  redesign's runs), so it leaves about half again, and with the default 2 s bound the fair read
  keeps its 1 s; a bound of 1 s or less never reads fair. Pinned with a fake clock (unit) and
  through the route. N1: `QueuePage.order` has no default. N2: `BUDGET` sets the smaller of the
  budget and the `statement_timeout` in force (0 is none), read from `pg_settings` in the same
  statement; a transaction's 300 ms beats a 5 s budget on Postgres. N3: one warning,
  `staff_queue_fair_fallback`, no field, once per request that fell back and never for an
  arrival walk's next pages; the log canary runs it with the canary in the request and finds
  none; runbook §7.5's trigger. N4: the real-cancel test runs in
  `business_transaction(snapshot=True)` as the app role; an urgent hand-off committed by a
  second connection while the stand-in fair read sleeps is in none of the arrival page, its
  marks and the three counts. N5: 0019 sets `lock_timeout` to 2 s [proposal] for its own steps
  and back to the default after (all migrations run in one transaction), and its notes and
  runbook §4.5 say ACCESS EXCLUSIVE is held through the index build and "never migrate while the
  scheduled purge runs". N6: §4's order-change note for sofia. **Mutation pass: 71 mutants, all
  killed** (39 against Postgres, 39 without, 7 both); the 11 new ones: an arrival cursor trying
  the fair read (S1), no reserve, a budget under the reserve still read, the deadline ignored at
  each of its three steps and by the route (S2), `greatest` for `least` (N2), the warning
  missing or logged on an arrival walk's next page (N3), the migration's lock wait unbounded
  (N5).
- **Dashboard:** only the `v3` cursor pattern, `QUEUE_CURSOR_MAX = 66` and the fixtures'
  fields. sofia's UI PR builds the rows, Show all (a hard requirement), the counts and burst
  lines, the restart of "Load more" after a resolve or a count drop with appends deduped by id
  (zara N1), and their tests.

**Built (the UI, sofia, 2026-12-21, `m10/queue-grouping-ui`, on `main` at aa9241c; no API change,
no package; amended the same day with zara's review and shesha's S1–S2).** Every string below is
fixed words and numbers inside S18's alphabet (a test checks each); the key is never read (the
API never sends it).
- **Read strictly** (`api/parse.ts`): `group_position`, `group_size` (null or a whole number ≥ 1),
  `urgent_groups`, `urgent_recent` and `order` (required, `fair` or `arrival`; anything else makes
  the page unreadable, as an unknown priority does); the guard's rules too: no group fields on an
  arrival page, a position on every fair item, a size exactly on an unresolved one and never
  below the position, `urgent_groups` and `urgent_recent` at most `urgent_open` (at least one
  network while one is open), and a cursor at position 0 exactly on an arrival page.
- **Rows** (S1's hard requirement): a network's first unresolved item with others behind it reads
  "2 more from the same network" inside its row (text only, no glyph: zara N7), with a **Show all
  3** disclosure button beside it (`aria-expanded`, `aria-controls` while open; its name "Show all
  3 hand-offs from the same network"); a later one reads "Same network as an earlier hand-off (2
  of 3)". Show all calls `GET /v1/staff/handoffs?group_of=<id>` with the server's default filters
  (so it lists all n unresolved members) and lists them in place, each its own row ("First from
  the same network (1 of 3)", then "… (k of 3)"), with "Load more from the same network" for a
  group longer than a page; a group read in arrival order says "Listed in arrival order: places
  in the network are not shown." (N6); a 404 reads "The hand-offs from this network could not be
  listed: this hand-off expired or no longer exists. Refresh the queue." A group read changes
  neither the counts nor the marks (the queue's reads and the 10 s poll still announce news).
  **Kept current (zara B2):** after every applied page, a load or a poll, an open group whose
  item shows another size, or one of whose listed members the page shows with another count,
  status, claim or priority, is read again quietly (a poll's re-read carries the poll marker, so
  it renews no idle window); the member's own Refresh, claim or resolve reads every open group
  again; a group closes when its item stops being its network's first with others behind it.
  Closing a hand-off opened from a group row returns focus to that row. No group action (Q-N5-4
  (a)).
- **Counts and burst lines** (outside the sections, seen, not live): "4 urgent not resolved from 2
  networks, 1 unscreened not resolved." while `urgent_groups` < `urgent_open` (built from the same
  words as the title and the announcements, which do not add the networks: zara N5), and "Many
  urgent hand-offs in the last 10 minutes. Each is still listed and counted." while
  `urgent_recent` ≥ 10 (`URGENT_RECENT_LINE`; "As last read: " first while the queue cannot be
  refreshed).
- **Arrival order** [wording a proposal for shesha]: from any read in arrival order, a banner in
  the queue section, true of a mixed list too (zara N1, N3): "The server could not group the
  queue by network in time, so some pages are read in arrival order for now. Pages read in
  arrival order show no network groups, and within each priority the oldest hand-off comes first.
  New hand-offs appear at the end of their priority: watch the alerts and the counts." It stays up
  while reads flip, and is said once per episode in the polite region (not live itself). The
  episode ends after `FAIR_STREAK` = 3 fair reads in a row [proposal, unmeasured] with no arrival
  page shown (shesha S1); then "The queue is grouped by network again: each network's oldest
  hand-off comes before any network's second." is shown and said once, until the member's own
  Refresh, a filter change or the next read in arrival order. **The marks:** below the cap (every
  urgent and unscreened hand-off marked) the order changes no mark, so an unseen one is news as
  always (zara B1). At the cap, the first read in an order not read since sign-in is that order's
  baseline (zara's re-review N6) and only a count that rose is news; later reads in either order
  compare with every mark seen (shesha S1). Known gap: one swap (a resolve and an arrival, counts
  equal) per order per dashboard life, in that order's first capped read, is not announced.
- **Paging** (zara N1, shesha S2, S3): on a walk in the fair order, after the member's own
  resolve the next "Load more" reads the first page again, and a Load more answer read across it
  is dropped for the first page, with the note "A hand-off was resolved while you were paging, so
  the queue starts again at the first page: none is skipped." When someone else's resolve or an
  expiry lowers a count, the pages are kept (a Load more answer is appended) and a note offers a
  "Reload from the first page" button: "Hand-offs were resolved or expired while you were paging,
  so one may have been skipped. Reload from the first page, or use its network's Show all, to
  reach it." That moved hand-off stays reachable on page 1 and through its network's Show all. A
  walk in arrival order never restarts and gets no note (a resolve moves nothing in its keyset).
  These notes and the refused-cursor note ("The next page was out of date, so the queue was
  reloaded from the first page.") are seen and said politely, never alerts; `role="alert"` is
  kept for real problems. Appending keeps each id once (first place kept); an arrival cursor
  (position 0) is sent back unchanged.
- **Tests:** `src/staff/tests/groups.test.ts` (84: parsing, query, rows, Show all with its 404,
  late answers, paging and refreshes (B2, zara's P6), the arrival note (N6), counts and burst
  lines, the banner's episode and the marks below and at the cap (B1 and S1, zara's P1 and P2),
  the paging rules (S2 and S3, zara's P3), `sameItems`' group fields), two in `marks.test.ts` (a
  new network's first item during a 1,000-item burst, by a count rise and by a swap: announced,
  2nd on page 1, never "past the first page"), and the existing parser loop over every fixture
  reads the 4 new cases: unit total 845 (755 before). Fixtures `queue:groups`, `group-of`,
  `group-not-found` and `burst`. The fixture guard (463, 454 before) now lists `group_of`'s 404 on
  the queue route (the route has sent it since #137; the guard's table had not), and pins
  `QUEUE_ORDERS`, `URGENT_RECENT_LINE` and `URGENT_RECENT_MINUTES` to the API's, each with a red
  proof. `e2e/staff-groups.spec.ts` (5 tests × 2 viewports: an open group by keyboard with focus
  return, its 404, the burst line, the arrival banner after a poll, the paging note with its
  reload button), axe clean in every state. Mutation pass: 56 mutants, each one exact replacement, B1, B2, S1, S2, S3 and N5–N7 included; the first run left 6 standing (4 missing tests, now added, and 2 replacements that matched nothing, now fixed), and all 56 are killed now. **Build note:** in a worktree whose
  `node_modules` is a symlink, Turbopack refuses the build and `next build --webpack` builds
  without Tailwind (its loader is Turbopack's), so `web e2e` fails axe's `target-size` on an
  unstyled page, M8's specs included; the runs above used Turbopack on an APFS clone of
  `node_modules`, CI's build.

## N10 — m10/m11-hold: an M11 hold that binds an older image (diego; zara reviews)
Drafted by maya, 2026-12-22, from `retention/` (config, purge, cli), `owner/` (switches, audit,
cli), `deploy/` (preflight, checks, schema), migrations 0015–0019 and their tests, runbook §4.4,
§8.3 and §10, at 8638bc1. **Decided by shesha 2026-12-22, as recommended** (each of §5's six):
Q-N10-1 (a) two columns on `business_switches` (migration 0020, expand-only); Q-N10-2 (a) a
statement trigger that raises `VP011` for the purge role on a held business; Q-N10-3 (a) held if
the file or the database says so, and a file-only hold on a deployed environment exits 1 until
the database hold is opened; Q-N10-4 (a) `owner m11-hold open|close|status`, every environment,
audited, `close` refused while HEAD's file says open; Q-N10-5 (a) no cap, the purge reports the
hold's age and the runbook reviews holds older than 30 days [proposal: the 30]; Q-N10-6 (a) §4.4's
check and PR 14's planned refusal stay until PR 17's drill proves the database hold on staging,
and §4.4 gains a `m11-hold status` step. The design below is therefore decided, but for the
items still marked [proposal]. zara's B1 and Q2 were decided by shesha on 2026-12-23, as
recommended (§8).
shesha chose N10 as the next task on 2026-12-22 (after #141), so it is placed before PR 14 and
0020 would be one more expand-only migration for PR 17's rollback drill. No number in this
section is measured (rule 3); each is marked. No new package. **Size:** S–M (one migration, one
owner command, the purge's report, tests, runbook text). No ADR of its own: it is a mechanism
under D13 (a) and D11 (a), so an **ADR 0021 amendment** once decided and built (§7).

**1. The gap (zara B3, ledger N10).** The scheduled purge decides "held" from
`data/retention/businesses/<id>.json`, baked into the image it runs from. A rollback (or a deploy
of an older SHA) whose file says `false`, or whose code predates the hold, closes an open M11
window, and the next daily run deletes the business's expired spans, calls, drops, turns,
ratings and extractions and blanks its expired hand-offs' text: rows M11 needs, gone for good
(a restore brings them back only with every business rolled back, runbook §10.2). Today's
fences are human: runbook §4.4's `git show` comparison and PR 14's planned refusal, both of
which a rollback from the platform's console skips.

**The requirement:** the hold must bind purge code that does not know about it. Code cannot do
that for an older image, so the hold has to live where every image's purge must pass: the
database, under the `vectapilot_purge` role (0017, 0018), which is the only identity a deployed
purge can use (its CLI refuses every other URL, zara S2).

**2. The design [proposal].**
- **State: one more owner-set switch** (Q-N10-1 (a)). `business_switches` (0016: one row per
  business, the owner's alone to write, FORCE RLS with `business_isolation`) gains
  `m11_hold text NOT NULL DEFAULT 'closed' CHECK (m11_hold IN ('open', 'closed'))` and
  `m11_hold_since timestamptz` (set when opened, NULL when closed; a CHECK ties the two). No row,
  or `closed`, means not held: the same "no row means as before" rule as the kill switches.
- **Enforcement: a statement trigger** (Q-N10-2 (a)). One function, `m11_hold_refuses_purge()`,
  `SECURITY INVOKER`, `search_path` pinned to `pg_catalog, public`, attached `BEFORE DELETE OR
  UPDATE ... FOR EACH STATEMENT` to every table the purge role may change (0017's seven, plus
  `handoffs`), each `ENABLE ALWAYS` (as 0015's audit trigger, so `session_replication_role` does
  not skip it). Its body: if `current_user` is not `vectapilot_purge`, return at once (the app
  role's claims and resolves on `handoffs`, and the owner, are untouched: a nested `IF`, never an
  `AND`, so no other role runs the read); else, if the current business's row
  (`nullif(current_setting('app.business_id', true), '')`) says `open`, `RAISE` a fixed text with
  a SQLSTATE of our own [proposal: `VP011`; the builder checks no Postgres class starts `VP`].
  A BEFORE STATEMENT trigger fires once per statement, even one that would touch 0 rows, before
  any row or cascade: so `extractions`' fields and review decisions are never reached either.
  The purge role gets `SELECT (business_id, m11_hold, m11_hold_since)` on `business_switches`
  (the trigger runs as the invoker, and the new code reports the age), never INSERT, UPDATE,
  DELETE or another column; `business_switches` stays on `NEVER_PURGED`. Under FORCE RLS the role
  sees only its current business's row. **No SECURITY DEFINER** [proposal]: a definer function is
  an escalation surface (its owner's rights, its search path) for a read a column grant gives.
- **What an older image's purge then does** (the honest part). For a held business, its first
  DELETE raises: the business's transaction rolls back (nothing deleted, nothing blanked), it is
  reported `failed, rolled back: <error class> (SQLSTATE VP011)` (`failure_detail` prints class
  and SQLSTATE only; the class name is [to verify] in the builder's test), the other businesses
  purge as usual, and the run exits 1, which PR 14's purge alert already catches. Never a silent
  0, never "success". Every business without an open hold: exactly as at 0019 (R4).
- **The new code reads both** (Q-N10-3 (a)). Inside each business's transaction, before any
  statement, `purge_business` reads the row; the business is **held if either the file or the
  database says so** (only tightens). Held: `Outcome.HELD`, nothing sent, the trigger never
  fires. Report lines (fixed text): `held, an M11 window is open (database hold, N days)`,
  `(retention file)`, or `(database hold, N days, and retention file)`. **A file-only hold on a
  deployed environment** is still held, and reported `held by the retention file only: not
  rollback-safe; run owner m11-hold open` with exit 1, so the alert fires until the database
  hold is opened. A dry run reads and reports the same way. The owner's `trace purge` and
  `staff purge-handoffs` (local, test and ci) read the database hold too, through
  `hold_refusal`'s caller [proposal, small]; the trigger does not bind them (the owner).
- **The owner command** (Q-N10-4 (a)): `python -m vectapilot_api.owner m11-hold
  open|close|status --business <id>`, on every environment (`OWNER_COMMAND_ENVIRONMENTS`, as
  `paid-calls`), as `owner.switches`' upsert (changes the row only when it differs, says
  `unchanged` otherwise), inside `business_transaction`, an unregistered business refused.
  `open` and `close` write one `owner_audit` row each (new commands `m11-hold-open`,
  `m11-hold-close`; 0020 widens 0015's CHECK as 0016 did); `status` is read-only and writes
  none (as `deploy preflight` and `rowcount`) [proposal]. **`close` is refused while HEAD's
  `data/retention/businesses/<id>.json` says `m11_window_open: true`**: the two must be closed in
  order, file first (a merged PR), database second; it is a fence against a mistyped business, not
  against the owner, who can always change the row by SQL.
- **The deploy preflight** (PR 7) adds one INFO line in both modes: how many configured
  businesses have an open database hold (a count, never which) [proposal]. An **older** image's
  preflight in rollback mode sees only "ahead of this image's head 0019: rollback mode" (OK, R4)
  and nothing about holds; that is now fine, since the hold no longer depends on the image.

**3. Migration 0020 (outline; frozen once merged).** One transaction, `SET LOCAL lock_timeout =
'2s'` [proposal, 0019's bound] around the `ALTER TABLE`, then back to the default.
1. `ALTER TABLE business_switches ADD COLUMN m11_hold ... DEFAULT 'closed' CHECK (...)`, `ADD
   COLUMN m11_hold_since timestamptz`, a named CHECK `(m11_hold = 'open') = (m11_hold_since IS
   NOT NULL)`. A constant default is a catalog-only change on Postgres 11+, no rewrite; the CHECKs
   scan a table of one row per business, under a brief ACCESS EXCLUSIVE lock that the confirm's
   and the budget's reads of `business_switches` wait behind (runbook §4.5 gains the line).
2. The trigger function, then the trigger on each of the 8 tables, `ENABLE ALWAYS` each.
3. Grants, per role: **owner** none new (owns everything); **app** none new (its table-level
   SELECT on `business_switches` already covers the new columns, and the canary reads every
   business table in full as the app role; the API never reads the hold); **purge** `SELECT
   (business_id, m11_hold, m11_hold_since) ON business_switches` only.
4. `owner_audit`'s command CHECK dropped and re-added with `m11-hold-open`, `m11-hold-close`
   appended (`owner.audit.AuditCommand`'s order; a test compares).
- **Safe with the previous release: yes, with one intended difference** (R4). The previous
  release names neither column (its two reads of `business_switches` select named columns:
  `guards/switches.py`, `actions/confirm.py`), writes no new command, and its purge runs exactly
  as before for every business without an open hold. While a database hold is open, its purge
  fails for that business (§2): the point of N10, stated in the migration's R4 line so PR 14's
  "rollback across a migration not marked safe" check reads it as safe.
- **Expand-only:** a column, a function, triggers, grants, a widened CHECK; nothing dropped or
  narrowed. PR 17's drill can roll back across it (§6).
- **Downgrade** (local, test and ci only, `migration_guard`): the triggers, the function, the
  purge role's column grant, the audit rows of the two commands (trigger disabled for that one
  statement and re-enabled `ALWAYS`, as 0016), 0016's CHECK restored, the two columns dropped.

**4. Tests the builder writes** (integration ones under `RUN_INTEGRATION=1`, run locally before
the push, then the database back to 0005).
- **Old code under the new database** (the key test, `tests/test_migration_0020.py`): the
  0019-era purge statements written out (`PREVIOUS_RELEASE_STATEMENTS`: `trace.purge`'s, the
  extractions DELETE and `staff.purge.PURGE_ROLE_HANDOFFS` as at 8638bc1, the precedent being
  0019's `PREVIOUS_RELEASE_BLANK`), sent as the purge role in a held business's transaction:
  each refused with `VP011`; the owner's row counts before and after equal. Then the same
  through 8638bc1's real loop shape: `purge_businesses` with a stand-in `purge_business` that
  sends those statements without the new read, over a held and an unheld business: held
  `FAILED` with `VP011`, the other `PURGED`, and `main` exits 1.
- **Completeness, so a later grant cannot forget the trigger:** every table on which the purge
  role holds an effective DELETE or UPDATE privilege (read from the catalog as 0017's sweep does)
  carries an enabled-ALWAYS `m11_hold_refuses_purge` trigger, and the trigger is on no other
  table. Red proof: a throwaway grant without the trigger fails it.
- **Red proof of the fence:** with the trigger disabled (owner, rolled back) the previous
  statements delete a held business's rows; re-enabled, they do not.
- **Only the purge role, only its business:** with A held, the app role's claim and resolve on
  A's hand-offs succeed; the owner's statements succeed; the purge role in B's transaction purges
  B; in A's transaction it cannot read B's row. Hold closed: the previous statements run exactly
  as at 0019 (R4).
- **The new code:** each report line (database, file, both, file-only on a deployed environment
  with exit 1, file-only on local held with exit 0), a dry run, a missing column (a database at
  0019) fails closed as `FAILED`, never purged.
- **The owner command:** open, close, status; `unchanged` on a repeat; an audit row per change
  and none for status; unregistered refused with a refused row; close refused while HEAD's file
  says open; another business's transaction refused (`SwitchRefused`'s rule).
- **0020 itself:** values equal the code's (role name, tables = `ROLE_STATEMENTS`' tables,
  commands = `AuditCommand`); upgrade and downgrade to the same catalog; the downgrade restores
  0016's CHECK. `tests/test_migration_0017.py`'s probe that the purge role cannot SELECT
  `business_switches` changes on purpose (it may read three columns of its own business's row,
  never write) and its red proof stays.
- **Preflight:** the INFO count; `SCHEMA_HISTORY` gains 0020 (`tests/deploy/test_schema.py`).

**5. Decisions for shesha** (recommendation first; each stands alone). **Decided by shesha
2026-12-22, as recommended: (a) for each of Q-N10-1 to Q-N10-6.**
- **Q-N10-1 Where the binding hold lives.** (a) two columns on `business_switches`; (b) a table
  of its own (`m11_holds`, a row while open); (c) nowhere: keep §4.4's check and PR 14's refusal.
  (a) reuses 0016's row, RLS, upsert and owner command, and the app role can read the state
  (harmless); (b) is cleaner to read but adds a table, its RLS, its canary entry and its own
  command code; (c) costs nothing and leaves the gap open to a console rollback or a tired day.
- **Q-N10-2 How the database refuses an older purge.** (a) a statement trigger that raises for
  the purge role on a held business; (b) a restrictive RLS policy that hides the held business's
  rows from the purge role; (c) both. (a) is loud: the older purge reports that business failed
  and exits 1, so the alert fires daily during such a rollback (noise, but no data lost and
  nobody misled); (b) is quiet: the older purge prints "deleted 0" and exits 0, safe but
  misleading; (c) is the strongest and doubles the tests.
- **Q-N10-3 The file flag and the database hold together.** (a) held if either says so, and a
  file-only hold on a deployed environment exits 1 until the database hold is opened; (b) held if
  either, a file-only hold a warning line with exit 0; (c) the database alone (new code ignores
  the file). (a) makes the unsafe state impossible to miss, at one alert a day until one command
  is run; (b) is quieter but lets N10's gap persist unnoticed; (c) is simplest but drops the
  reviewed record in git and needs `RetentionFile` changed.
- **Q-N10-4 The owner command.** (a) `owner m11-hold open|close|status`, every environment,
  audited, `close` refused while HEAD's file still says open; (b) the same without the `close`
  check; (c) no command: open and close by SQL from the runbook. (a) forces "file first,
  database second" when closing, at the price of a merged PR before a close; (b) is one check
  less and lets a typo close the wrong business's hold; (c) is the least code but has no audit
  row and no registry check.
- **Q-N10-5 A long hold.** (a) no cap; the purge reports the hold's age and the runbook reviews
  any hold older than 30 days [proposal]; (b) `open --days N` and the hold lapses by itself;
  (c) the release check blocks `pilot` while a hold is older than N days. (a) keeps M11's data
  safe but relies on a human to end the extra retention; (b) bounds retention but can close a
  window silently, the exact failure N10 removes; (c) adds a release rule for a rare case.
- **Q-N10-6 Runbook §4.4 and PR 14's planned refusal.** (a) keep the refusal until PR 17's drill
  has shown the database hold stopping an older image on staging, then make it a warning; §4.4
  becomes "`owner m11-hold status` shows every open window"; (b) keep both as they are, for good;
  (c) drop both when 0020 merges. (a) keeps a second fence until the first is proven on the real
  platform; (b) keeps a manual, stressful step forever; (c) trusts tests that only ran locally.

**6. How we will know it worked.**
- The old-code test (§4) green and its red proof red on CI, with the commit in the PR.
- **PR 17's rollback drill** [proposal]: deploy N+1 (with 0020) on staging, `owner m11-hold open`
  for one synthetic business, roll back to N (0019), run the purge job once by hand as the purge
  role: the held business `failed ... (SQLSTATE VP011)`, the other purged, the owner's row counts
  for the held one unchanged (`rowcount count`, ledger N7); roll forward; close the hold. Date,
  commit and platform in the M10 note, labelled a plumbing check on one platform.
- zara's review: the trigger's scope (only the purge role, every write path), the column grant,
  the SQLSTATE's text (fixed, no value), R4's stated difference.

**7. What else changes, and what stays out.**
- **Docs in the same PR:** runbook §4.4 (per Q-N10-6), §8.2 (the report lines and exit 1),
  §8.3 (opening a window: the database hold first, then the file's PR and deploy; closing: the
  file first, then the database), §4.5 (0020's lock), §6 (the command), §10.4 (**after a
  restore, check `m11-hold status` before the by-hand purge**: a restore to a point before the
  hold opened brings back `closed`); CLAUDE.md's command list; ADR 0021 amendment (D13 (a): the
  purge role is bound by the hold in the database; D11 (a): two audited commands).
- **Out of scope:** binding the owner (it owns the tables and can disable a trigger: a fence
  against mistakes, as `owner_audit`'s); a hold for `tool_audit` or `owner_audit` (never purged);
  E3c's erasure of a held business; batching a backlog after a long hold (§8.3's 60 s statement
  timeout note stands); what M11 reads from held rows (unchanged: still hidden from the app role);
  N15's contract step (separate); retiring the file flag (Q-N10-3 (c) only).

**8. Decided after zara's review (shesha, 2026-12-23, each as recommended).**
- **B1 — a business switched inside one statement: close it in 0020 now (a).** The BEFORE
  STATEMENT trigger reads `app.business_id` once; row-level security re-reads it for every row,
  so a statement calling `set_config` in a `USING`/`FROM` subquery or in `RETURNING` could pass
  the check as an unheld business and reach a held one's rows (only someone holding the purge
  role's password; our purges, old and new, never do). Each of the eight tables also gets
  `AFTER DELETE` and `AFTER UPDATE` triggers `REFERENCING OLD TABLE AS gone FOR EACH STATEMENT`,
  `ENABLE ALWAYS`, on one more `SECURITY INVOKER` function: for the purge role, `VP011` if any
  row in `gone` has a `business_id` other than the business set at the statement's end, or that
  business is held. Tests (run locally 2026-12-23): four attacks (DELETE switched in `USING`
  and in `RETURNING`, a DELETE toggling the business on every returned row so it ends in the
  unheld one, an UPDATE of `handoffs` switched in `RETURNING`), each refused with `VP011` and
  rows unchanged, and each shown to reach the held business with the AFTER triggers disabled
  (red); an UPDATE of `handoffs` joined to a `FROM` subquery never runs for the purge role
  (42501, its grants there are column grants only, with or without the AFTER triggers), so it is
  pinned as a privilege refusal;
  the completeness test checks all three triggers per table, that the AFTER ones fire alone,
  that the purge role holds no TRUNCATE (no trigger fires on it) and may execute no
  SECURITY DEFINER function.
- **Q2 — `close` checks the retention file at the checkout's HEAD only (a)**, never
  `origin/main` (HEAD could be an unmerged local commit: accepted; the runbook says to close
  from a checkout of the merged change).
- Applied from the same review: S1 (the 2 s lock bound for the whole upgrade, `business_switches`
  altered last), S2 (`extraction purge` refuses an open database hold and, with
  `VECTAPILOT_RETENTION_CONFIG_DIR` set, the file's hold), S3 (the docs' claims), N1–N8.
- **For PR 14 (zara N7):** the rollback check that reads each migration's "safe with the previous
  release" line must accept exactly 0020's qualified line ("yes, with one intended difference")
  as safe, and nothing looser.

**9. Built (diego, `m10/m11-hold`, 2026-12-23): where the build differs from the text above.**
1. Past 30 days the purge's held line and `status` add a "review it (runbook 8.3)" hint, so
   Q-N10-5's review has a visible trigger (the 30 stays a proposal).
2. `close` is refused before any database connection, so a refused close writes no
   `owner_audit` row; it is also refused when HEAD's retention file is missing or unreadable
   (fails closed; the runbook's §8.3 names the owner-SQL way out, zara N5).
3. `status` is read-only: no `VECTAPILOT_OWNER_ACTOR` needed and no audit row.
4. A business held by its file alone now opens its transaction to read the database hold for
   the report; it still sends no purge statement.
5. The owner's `trace purge`, `extraction purge` (S2) and `staff purge-handoffs` refuse an open
   database hold inside their transaction (the triggers do not bind the owner); the staff one
   writes a refused audit row.
6. The "only its business" test checks that the purge role in B's transaction cannot see A's
   row, the mirror of §4's wording.
7. The fence's red proof shows the previous statements purge a held business with the BEFORE
   trigger disabled; the re-enabled side is the old-code test itself.
8. The held business's failure line is asserted as `DBAPIError (SQLSTATE VP011)`: the class
   name was [to verify] and the first integration run (2026-12-23, on c3ccc75) confirmed it.

## E5 — m10/global-stop: a drilled stop that keeps production handing off (diego; zara reviews)
Drafted by maya, 2026-12-23, from `owner/` (cli, switches, audit), `guards/` (switches,
paid_calls, limits, agent, answer, budget), `main.py`'s wiring, `surfaces.py`, `widget/messages.py`,
`smoke/checks.py`, `config.py`, migrations 0002, 0015 and 0016, `deploy/env/staging.env`, runbook
§1, §5–§7, §10.4, §16–§18 and ADR 0021 decision 4, at 5414f1b. **Decided by shesha 2026-12-23,
as recommended** (each of §8's eight): Q-E5-1 (a) `--all-configured` over the corpus manifests,
the existing per-business switches, one owner transaction and one `owner_audit` row per
business, no migration and no API change; Q-E5-2 (a) the flag on both `paid-calls disable` and
`tool-writes disable`, and the runbook's stop runs both; Q-E5-3 (a) resume per business only,
from the list the stop prints, no `enable --all-configured` (refused); Q-E5-4 (a) the runbook
rule: no `business register` while stopped, and re-run the stop after any registration; Q-E5-5
(a) keep the 30 s cache [proposal: the 30 s], the ~90 s worst case documented as arithmetic, not
measured; Q-E5-6 (a) the three-part drill (runbook and plan only); Q-E5-7 (a)
`api_allow_paid_llm` is a boot-time setting, not a switch (PR 10's wording, runbook §7 and §7.3,
an ADR 0021 amendment); Q-E5-8 (a) build it now, before PR 14. The design below is therefore
decided, but for the items still marked [proposal]; §10 lists where the build differs.
**zara's review of the build (2026-12-23): shesha decided Q-B1, Q-S1 and Q-S2 the same day,
each (a) as recommended; §11 records them and what else was applied.** shesha
chose E5's design as the next task on 2026-12-23 (after #142). No number in this section is
measured (rule 3);
each is marked. No new package, **no migration and no change to the API**. **Size:** S (a flag
and a loop in the owner CLI, tests, runbook text). No ADR of its own: a mechanism under D17 (a)
and D11 (a), so an **ADR 0021 amendment** once decided and built (§9).

**1. The gap (zara's runbook review, 2026-12-17; runbook §7.3).** Production refuses a fake
provider (`config.py:934`, `:1105`), so `api_allow_paid_llm = false` does not stop production: it
stops it from booting at all (no widget, not even a guided hand-off), and if the platform keeps
the old instances when new ones fail their health check [to verify, runbook §17] the paid
instances keep serving and the "switch" never acts. Key deactivation (runbook §7.4) works from any
browser, but what a customer sees after it has never been drilled. What is missing is a stop
that (i) ends every paid call the API makes, (ii) keeps production up and handing off to staff
with each business's guidance, (iii) acts within a known, measured time, and (iv) has been run
once on a real stack before the first real customer depends on it.

**2. What a stop must halt, and what must keep working.**
- **Halt: every paid call the deployed API makes.** On a deployed widget app the only customer
  route that reaches a model is `POST /v1/widget/messages` (the header routes, `/v1/answer` and
  `/v1/kb/*` included, are mounted and refused there by `HEADER_ENVIRONMENTS`; `surfaces.py`). It
  runs `AgentGuard`, whose step 5 asks the budget before the service (`guards/agent.py`), and
  every model step, the router's embedding and fallback, the `rag` search's embedding and the
  answer step reserve through the switched limiter (`main.py:544`, `SwitchedLimiter`). So the
  per-business `paid_calls` switch already covers every paid call of the API: what is missing is
  only a way to set it for every business at once. Extraction stays on the fake provider (E11),
  and `kb ingest|reindex` is shesha's own command with her own key and `--max-usd` (runbook
  §7.1): both outside a stop, as today. A later paid path must go through the budget (runbook
  §16.2, N11), or it is outside the stop.
- **Halt: tool writes, once tools exist in production.** The confirm route calls no model, so an
  action proposed before the stop stays confirmable for up to `action_lifetime_seconds` (900 s
  default). `tool_writes` closes that. Today it acts on nothing: production refuses an enabled
  tool (D34 (a)) and staging's tools are unreachable (health businesses, router off).
- **Keep working:** session creation (no paid call; refusing sessions would leave customers with
  the widget's cached guidance only); every message answered with a `budget` hand-off decided by
  `paid_calls_off`, with the business's guidance, queued for staff; the red-flag screen (step 3,
  before the switch: still an urgent `safety` hand-off with the guidance); "talk to a person"
  and feedback; the staff dashboard (no paid call on the staff surface); `/healthz` and
  `/readyz` (they never read the switch); the scheduled purge.
- **The cost (shesha's rule of 2026-12-16):** while the router is on, a health business's
  `paid_calls_off` hand-off is **urgent** (`guards/agent.py:622`), so during a stop **every**
  message of every health business lands in the urgent queue. The runbook's stop step tells
  staff so; N5's grouping (runbook §7.5) is what keeps a real emergency findable. This design
  does not change the rule.

**3. The design [proposal].**
- **One flag on the safe direction only** (Q-E5-1 (a), Q-E5-2 (a)): `python -m
  vectapilot_api.owner paid-calls disable --all-configured` and `... tool-writes disable
  --all-configured`, exactly one of `--business` and `--all-configured` (argparse, exit 2 for
  both or neither). `enable` takes `--business` only: a stop that hits more than it should only
  hands off; a resume that hits more than it should spends money (Q-E5-3 (a)).
- **Which businesses:** the corpus manifests, as `rowcount` and the scheduled purge read them
  (`deploy.preflight.manifest_businesses`, imported, never copied; `--corpus-dir`, else
  `VECTAPILOT_CORPUS_DIR`, else the nearest `data/sample`). Never the database: `businesses` is
  under FORCE RLS, so a deployed owner with no business set sees no row (migration 0002;
  `rowcount/cli.py`'s docstring). **What it covers** (amended after zara's review, S1 and N8,
  Q-S1 (a)): a session needs a registered business (0008's `sessions` foreign key), and the API
  builds an agent only for a business whose manifest its image holds
  (`agent.profiles.business_types` refuses to start otherwise), so a business that can make a
  paid call is registered and named by the **deployed image's** manifests. The stop's coverage is
  the manifests it was run with: the runbook runs it from a clean `main` and, when the deployed
  SHA differs (always during or after a rollback), from a checkout of that SHA too, the union
  being the list. §6's completeness test is a tripwire inside one checkout (a later change to how
  the API picks its businesses fails it); it proves nothing about a deployed image. Known gap
  (runbook §10.5's): a business registered in the database but named by neither checkout is not
  stopped. The command prints how many businesses it read and from which folder.
- **Per business, as today:** one owner transaction per business (`db.business_transaction`,
  FORCE RLS binding a non-superuser owner), the existing `set_switch` upsert and one
  `owner_audit` row each with the existing commands (`paid-calls-disable`, `tool-writes-disable`,
  `{}`). No new audit command, count key or table, so **no migration**. One engine for the loop
  [proposal; today each call builds its own], sorted business order.
- **Output** (fixed text, never a URL or value): one line per business (`now disabled`,
  `already disabled, nothing changed`, `not registered: it cannot serve, nothing to stop`, or
  `failed: <type> (a re-run shows its state)`, §11's N4); the "when it acts" sentence once; the
  database server's time read after the last commit [proposal: for the drill's timing]; a
  **resume block** listing `paid-calls enable --business <id>` for exactly the businesses this
  run changed (a business that was already off is named as "was off before the stop: leave it
  off"); and a last line, the verdict: `global stop: paid_calls disabled for every configured
  business (<n>: <k> changed, <m> already, <u> not registered)` or `global stop: INCOMPLETE:
  <f> of <n> not stopped; deactivate the keys (runbook 7.4)`. Exit 0 stopped · 1 refused or any
  business not stopped · 2 invalid arguments.
- **Failures:** a business that fails is reported and the loop goes on (a stop should stop as
  much as it can); re-running is idempotent. A `DeploymentMismatch` (another environment's
  database, a missing marker, the wrong transport) ends the loop before any write, unaudited,
  exit 1: it is the wrong database for every business. An unregistered configured business
  writes its refused row (as today) and does not make the stop incomplete [proposal].
- **Access:** unchanged from D11 (a): the owner's URL, from shesha's machine over the short-lived
  trusted source, `VECTAPILOT_ENVIRONMENT` explicit, `VECTAPILOT_OWNER_ACTOR` required on staging
  and production, every environment (`OWNER_COMMAND_ENVIRONMENTS`). Agents never hold the owner
  URL and never run it outside local, test and ci (runbook §1). No confirmation prompt: the
  direction it acts in is the safe one.
- **No new state anywhere:** the stop is the 0016 rows set for every business, read by every
  image since PR 10. So the switch rows **hold across a rollback** (production's first image is
  newer than PR 10) and across deploys; coverage is the manifests the stop was run with (above);
  a restore to a point before the stop brings the old values back (the runbook §10.4 line,
  §9).

**4. How fast it acts, and how we will measure it.**
- **Arithmetic over today's defaults, not a measurement:** each API process may serve a cached
  `enabled` for up to `paid_calls_cache_seconds` (30 s [proposal]) after the stop's commit
  (`guards/paid_calls.py:92`), and a request reads the switch once (`BudgetTally`,
  `guards/paid_calls.py:127`), so a turn that read `enabled` may go on making paid calls until
  `widget_turn_bound_seconds` (60 s [arithmetic over the defaults]). A paid call can therefore
  **start** up to about 90 s after the stop (30 + 60), and every call already sent is billed. A
  red-flag message never reads the switch. A failed read never yields `enabled` (it is a
  `guard_error` hand-off).
- **Measured in the drill (§7):** from the server time the command prints to the last probe
  answered without `paid_calls_off`, per business, with the widget app's instance count
  recorded; the in-flight part cannot be measured on staging (fake turns are short) and is
  checked once on production (§7, part 3).

**5. Failure modes.**
- **shesha cannot reach the database** (no trusted-source entry, a network failure): every
  business fails, the verdict is `INCOMPLETE`, exit 1, and the runbook's next step is §7.4 (the
  keys, from the providers' consoles). **The database itself down:** the API stops paid calls by
  itself: the session lookup fails first (S14's typed 503, the widget's cached guidance), and the
  switch read fails closed.
- **Partial stop:** the verdict names the count; re-run, then runbook §7.4 for the rest.
- **A business registered during a stop** starts enabled (no row means enabled): Q-E5-4.
- **A restore** to a point before the stop: runbook §10.4's checklist re-applies it.
- **A per-business `enable` during a stop** is allowed: that is a deliberate resume.
- **A process that served `enabled` just before the stop:** §4's window.

**6. Tests the builder writes** (integration ones under `RUN_INTEGRATION=1`, run locally before
the push, then the database back to 0005).
- **Unit, through the CLI's seams** (a stand-in `switch` callable, no database): the business
  list from a corpus folder; sorted order; continue after a failure; stop at a
  `DeploymentMismatch`; each verdict and exit code; the resume block lists only `changed`
  businesses; `--business` with `--all-configured`, neither, and `enable --all-configured` are
  exit 2; the refusals before any connection (environment, actor, owner URL, corpus folder, an
  unreadable manifest, zero businesses).
- **Integration:** two registered businesses, one already disabled, and one configured but
  unregistered: the stop changes one, reports one as already and one as not registered, writes
  two ok rows and one refused row, verdict complete; a repeat changes nothing; the app role then
  reads `disabled` for both; `enable --business` of the changed one leaves the other disabled.
- **Completeness:** for the same corpus folder, every business `create_app` builds an agent for
  (`agent.profiles.business_types` over the tools folder) is in the stop's list (the API may
  serve fewer, never more), so a later change to how the API picks its businesses fails this
  test instead of leaving one outside the stop. A tripwire over the repository's folders only,
  never evidence about a deployed image (zara's N8).
- **End to end, $0** (fake provider, the matcher seam allowed in test): after a stop with
  `paid_calls_cache_seconds = 0`, a non-red-flag message to each business is a `budget` hand-off
  decided by `paid_calls_off` with the guidance and zero provider calls, and a red-flag message
  is still `safety`.
- A mutation pass (lean mode): the flag on `enable`, the continue, the resume block's filter, the
  verdict.

**7. The drill [proposal; Q-E5-6 (a)].** Every step on staging or production is shesha's.
**On staging, while M7's H1 is a stub, no widget turn reads the switch:** the red-flag screen
fails closed at step 3, before step 5's budget question (`smoke/checks.py`, R13), so every
message is an urgent `guard_error` hand-off whatever the switch says. Hence two parts on staging
and one check on production.
1. **The command, in PR 17** (staging is up for the rollback drill). The first time a
   non-superuser owner writes `business_switches` under FORCE RLS: locally and in CI the owner
   is the bootstrap superuser, where RLS never applies. `rowcount count` (N7) before; `paid-calls
   disable --business` for one business (its prior state); the stop (one changed, one already);
   the stop again (both already); the smoke during the stop (it must pass: its red-flag turn
   never reads the switch); `/readyz` 200 and one hand-off claimed and resolved on the dashboard;
   the resume block's one line; `rowcount count` after (`owner_audit` up by the rows written);
   the drill business's own switch put back.
2. **The API's half, on staging once M7's H1 is written** (before M11's first paid boot; both
   sample businesses are health businesses with the router off, so a turn that passes the screen
   is `safety_floor_off` before the stop and `budget`/`paid_calls_off` after). A fixed,
   synthetic, non-red-flag message every 5 s [proposal], alternating two sessions to stay under
   the per-customer window (10 a minute, the default), from before the stop until 10 probes in a
   row [proposal] say `budget`; the same for the resume. Recorded: the command's printed time,
   the last old answer's time, the widget app's instance count, `paid_calls_cache_seconds`.
3. **Production's first paid boot (M11; runbook §16.2 gains the line)**, with only a synthetic
   business enabled and before any real one: a few paid messages, the stop, probes as above, and
   `opsreport report --business <id> --since <stop + 90 s>` showing no paid call [proposal: the
   90 s from §4], with the provider's usage page as a second view [to verify how fast it
   updates]; then resume. Optional [proposal]: set the key `inactive` and back once, to see what
   a customer gets (runbook §7.4's "not drilled").
Each part's date, commit and platform go in the M10 note (parts 1–2) or the M11 note (part 3),
labelled a plumbing check on one platform.

**8. Decisions for shesha** (recommendation first; each stands alone). **Decided by shesha
2026-12-23, as recommended: (a) for each of Q-E5-1 to Q-E5-8.**
- **Q-E5-1 How "global" is built.** (a) `--all-configured` on the 0016 switches: a loop over the
  corpus manifests, one transaction and one `owner_audit` row per business; (b) one platform-wide
  row (a new table in migration 0021) that the API reads beside each business's row; (c) both.
  (a) needs no migration and no API change, and binds every image since PR 10, so a rollback
  during a stop keeps it; its gaps are a business registered during a stop (Q-E5-4) and a list
  that comes from configuration. (b) covers later businesses and resumes by flipping one row,
  but an image older than 0021 ignores the row, so a rollback during a stop silently resumes paid
  calls (the gap N10 just closed for the hold), the audit has no home (`owner_audit` needs a
  business) without a second migration, and the API's hot read changes in two places
  (`guards/switches.py`, `actions/confirm.py`): M, not S. (c) costs both.
- **Q-E5-2 What the stop covers.** (a) the flag on both `paid-calls disable` and `tool-writes
  disable`, and the runbook's stop runs both; (b) paid calls only; (c) one new `owner stop`
  command setting both in one transaction per business. (a) reuses one code path (no extra
  design) and is ready when tools reach production; (b) leaves proposed actions confirmable for
  up to 900 s once tools exist; (c) is one command under stress, but a new command group and two
  outcomes per business to report and resume.
- **Q-E5-3 How to resume.** (a) per business only, from the resume block the stop prints (no
  `enable --all-configured`); (b) `enable --all-configured`; (c) the stop's set stored in the
  database for an exact `resume` (a column, migration 0021). (a) keeps a business that was off
  for its own reason off, by construction, at the price of one command per business (fine at
  M11's 1–3 businesses; revisit past about 10 [proposal]); if the printout is lost, each
  business's last `ok` `paid-calls-*` row in `owner_audit` before the stop gives its prior state
  (none: enabled).
  (b) is one command but silently turns on a business shesha had switched off on purpose. (c) is
  exact and automatic, at a migration and more state.
- **Q-E5-4 A business registered during a stop.** (a) the runbook: no `business register` while
  stopped, and re-run the stop after any registration; (b) `business register` on staging and
  production also writes both switches `disabled`, so every new business starts stopped and
  shesha enables it on purpose; (c) nothing. (a) costs a sentence, and registration is a
  deliberate owner step after a merged manifest; (b) closes the gap in code and gives M11 a
  hand-off-only first day per business, but adds an enable step to every onboarding (and on
  staging, once H1 exists, every non-red-flag turn is a `paid_calls_off` hand-off until then;
  the smoke is unaffected, its red-flag turn never reads the switch); (c) leaves the gap
  undocumented.
- **Q-E5-5 How fast is fast enough.** (a) keep `paid_calls_cache_seconds` at 30 s [proposal]:
  paid calls may start for about 90 s after the stop (arithmetic, §4); the drill measures the
  cache half and the decision is revisited if it shows more; (b) 5 s in production's template
  now: about 65 s, one more indexed read per business per process every 5 s under traffic
  (negligible at M11's volume, not measured); (c) re-read the switch before every paid call
  inside a turn: removes most of the 60 s, but adds a database read inside the turn's time bound,
  which PR 10 avoided on purpose. At M11's traffic the money in the difference is small; it
  matters most if the reason for a stop is the model misbehaving.
- **Q-E5-6 The drill.** (a) §7: the command in PR 17 on staging, the API's half on staging once
  M7's H1 exists, one check at production's first paid boot; (b) one full drill on staging after
  H1, plus the production check; (c) the local stack only. (a) catches an RLS problem in the
  non-superuser owner's write (never exercised locally or in CI) while staging is up anyway,
  about 15 minutes in PR 17; (b) is one write-up but finds that problem later, closer to M11;
  (c) proves the code and none of the platform (process count, TLS, the owner's RLS).
- **Q-E5-7 `api_allow_paid_llm` and PR 10's "switches".** (a) it is a boot-time guard, not a
  switch: PR 10's wording, runbook §7 ("Four switches" becomes three: `paid_calls` with its
  global stop, `tool_writes`, key deactivation) and §7.3 ("never use it to stop production"), and
  an ADR 0021 amendment for decision 4's "redeploy-level switch"; the stop ladder is the stop
  command, then runbook §7.4, then the platform; (b) keep it listed as a last resort with today's
  warning; (c) let production boot hand-off-only on fake providers, so a redeploy is a real stop.
  (a) removes a switch that cannot work; (b) leaves a trap in the runbook for a stressful hour;
  (c) risks canned fake answers reaching real customers if any route does not hand off, and a
  redeploy takes minutes [to verify].
- **Q-E5-8 When to build it.** (a) now, before PR 14: S, no migration, no API change; its
  integration tests need the 5 GiB floor, so after the Mac's restart; (b) in M11, before the first
  paid boot (the ledger's placement today). (a) lets PR 17 run §7's first part (Q-E5-6 (a) needs
  it) and puts the stop in M10's note; (b) defers it, and Q-E5-6 (a)'s first part moves to M11.

**9. What else changes, and what stays out.**
- **Docs in the build's PR:** runbook §7 (a "Stop everything" procedure first: the two commands,
  then tell staff that health messages are urgent, then §7.4 on `INCOMPLETE` or calls past the
  window; resume per business from the printout; no `business register` while stopped), §7.3 per
  Q-E5-7, §6's table line, §10.4 (after a restore, re-apply a stop that was in force), §16.2
  (this section's §7, part 3), §18 item 1 marked decided; PR 10's wording here; CLAUDE.md's
  owner command line; the **ADR 0021 amendment** (D4 (a): the paid opt-in is a boot-time
  guard, the global stop is the per-business switches set for every configured business;
  D17 (a), D11 (a): the flag, owner-run and audited per business).
- **Out of scope:** stopping new sessions; cancelling turns in flight (Q-E5-5 (c) aside); a
  read-only `paid-calls status` (the stop's own lines are the state; add one if the drill needs
  it); a grouped audit row (impossible without a migration, and it would hide per-business
  history); `kb ingest|reindex` (shesha's own key and cap); erasure (E3c); changing the urgent
  rule of 2026-12-16.

**10. Built (diego, `m10/global-stop`, 2026-12-23): where the build differs from the text above.**
`owner/stop.py` (the loop on one engine, its results and its report) and `owner/cli.py` (the
flag, the refusals, the seam); no migration, no API change, no new package. Unit tests
`tests/owner/test_stop.py` (and the stop's engine in `tests/test_key_log.py`'s entry list) run
at $0 with no database; the integration tests `tests/owner/test_stop_db.py` are written and **not
yet run** (the Mac's disk is under the 5 GiB floor; they run after shesha's restart, then the
database back to 0005).
1. **The resume block's second list** says "already disabled before this run: leave them off,
   unless an earlier run of the stop listed them to resume", not "was off before the stop": a
   re-run after an `INCOMPLETE` stop reports the first run's businesses as already disabled, and
   the first run's block decides (runbook §7, step 8).
2. **The `INCOMPLETE` verdict names its switch and its next step:** `paid_calls` says "re-run
   it, then deactivate the keys (runbook 7.4)"; `tool_writes` says "re-run it; until it passes,
   their confirms can still write (runbook 7)", since a key's deactivation stops model calls
   only and a confirm calls no model.
3. **A refusal for the wrong database** (a `DeploymentMismatch` on a connection) prints its fixed
   text, a `not attempted, nothing changed` line per business it did not reach, and the
   `INCOMPLETE` verdict (exit 1). A transport refused before the engine exists (the URL's
   `ssl=verify-full`, N8's variables) is a plain refusal with "nothing was stopped". Any other
   error outside the loop prints its type only, with "what was stopped is not known: re-run it".
4. **`enable --all-configured` is refused with its reason** (exit 2, through argparse's error, not
   an unknown argument), and `--corpus-dir` is accepted only with `--all-configured` (exit 2).
5. **The server's time** is `clock_timestamp()` on a connection of its own after the loop,
   printed to the millisecond; a failed read prints `not read (<type>)` and changes no verdict.
6. **Added to §6's tests:** the database out of reach, for real (a local port nothing listens
   on: every business fails with `AuditUnwritten`, the loop goes on, exit 1), and the stop's body
   under a deployed owner (a scratch role without SUPERUSER or BYPASSRLS, owning `businesses`,
   `business_switches` and `owner_audit`, in one rolled-back transaction): each business's switch
   and audit row are written inside that business only, and another business's row is refused
   (42501). It runs the body as the loop does, business by business; the loop's own engine cannot
   log in as that role, so §7's part 1 on staging is still the first real non-superuser run.
7. **The $0 end-to-end test** reads the real switch rows through `PostgresPaidCalls` as the app
   role, under fresh business ids that stand for the guard fixture's `fx-clinic` and `fx-shop`
   (the fixture ids are never written to the shared database).
8. **Mutation pass (lean mode):** nine mutants (the refusal on `enable`, the continue after a
   failure, the resume block's filter, the verdict's refusal and count, the exit code, the end at
   a mismatch, the default body's value, the sorted order). The first pass left one alive:
   `complete()` without its `refused is None`, which no run of the loop tells apart (a refusal
   always leaves its own business unattempted); a direct case now pins that a refused run is
   never complete, and the second pass killed all nine.

**11. zara's review of the build (2026-12-23, on 0f07019) and shesha's decisions the same day.**
Applied in the same commit (amended), the integration tests still waiting on the restart.
- **Q-B1 (a), decided by shesha 2026-12-23 (zara's blocker B1):** a stop run with the wrong
  corpus folder (a fixture folder) or against the wrong database finds no registered business,
  stopped nothing, and read as complete (exit 0) while real businesses kept spending. Now
  `complete()` also needs at least one business `CHANGED` or `UNCHANGED`; otherwise the last line
  is `global stop: NOTHING STOPPED: none of the <n> configured businesses is registered in this
  database (wrong --corpus-dir or database?); runbook 7.4`, exit 1 (`runbook 7` for
  `tool_writes`, as §10's item 2). On staging and production a complete verdict names its
  unregistered businesses (`… <u> not registered: <id>, <id>)`).
- **Q-S2 (a), decided by shesha 2026-12-23 (zara's S2):** with no limits, a database out of reach
  cost about 2 minutes per business with nothing on screen. Now the stop's engine alone passes
  asyncpg `timeout` 5 s and `command_timeout` 10 s (`db.create_command_engine`'s new optional
  `connect_timeout_s`, `command_timeout_s`; every other command's engine is unchanged), and the
  body's first statements are `SET LOCAL lock_timeout = '2s'` and `SET LOCAL statement_timeout =
  '5s'` [all four proposals]. `audited` is not wrapped in a cancelling timeout (a cancel would
  skip the failed row). Each business's line is printed and flushed as it finishes (a callback
  from `stop_each`; a closed terminal does not end the loop). Runbook: if nothing appears after
  the first line for 30 s, start §7.4 in parallel.
- **Q-S1 (a), decided by shesha 2026-12-23 (zara's S1), runbook only:** the stop reads the
  checkout it runs in, not the deployed image; after a rollback, a business whose manifest was
  later removed from `main` could still be served. The runbook runs both commands from `main`
  and, when the deployed SHA differs (always during or after a rollback), again with
  `--corpus-dir <checkout at the deployed SHA>/data/sample`; the union is the list; §10.5's known
  gap is stated there. §3 above and ADR 0021's amendment now say "the switch rows hold across a
  rollback; coverage is the manifests the stop was run with".
- **Applied without a decision:** S3 (runbook §10.4 step 2 re-applies the per-business disables
  first, then the stop, and resume follows the *first* run's printout; §7's step 8 generalised: a
  business the first printout lists as already disabled stays off whatever a later run says); S4
  (a) (runbook: start from a clean `main`, `git status --short data/sample` empty; on an
  unreadable-manifest refusal, `--business <folder>` for each folder, then §7.4; the code
  fallback (b) not built); S5 (a stop-only sentence: "Paid calls may still start until
  paid_calls_cache_seconds + widget_turn_bound_seconds after the time below (about 90 s with the
  defaults; arithmetic, not measured); calls already sent are billed."; the single-business
  sentence unchanged; a test pins the defaults' sum); S6 (runbook: resume `tool_writes` last, no
  sooner than the printed time + 90 s + `action_lifetime_seconds`, about 17 minutes with the
  defaults, once tools reach production, D34); N1 (the folder printed relative to its checkout's
  root with the checkout's folder name, never an absolute home path); N2 (a refused run's next
  step: "fix what the refusal names, then re-run; else …"); N3 (the runbook's "wrote nothing"
  now "unless a `now disabled` line is above it"); N4 (a failed line says `failed: <type> (a
  re-run shows its state)`, never "nothing changed": a commit in flight may have landed); N5 (the
  audit fallback names `tool-writes-*` rows too, reading them needs `psql` as the owner and a yes
  first, and "if unsure, leave it off"); N6 (the 30 s and 60 s are defaults, and the deployed
  template sets neither); N7 (no `kb ingest|reindex` while stopped); N8 (§3 and §6 no longer
  cite the completeness test as proof about a deployed image).
- **Tests added:** `NOTHING STOPPED` for both switches (unit) and on Postgres; the verdict naming
  unregistered businesses on staging and production, and not locally; the limits as the first
  statements of every business transaction; the stop's engine built with both client limits,
  and `create_command_engine` handing them to asyncpg (and nothing for other commands); each
  line printed before the next business starts; a closed terminal does not end the loop; the
  folder label; the stop's sentence and the defaults' sum; on Postgres, a switch row locked by
  another session fails its business with SQLSTATE 55P03 within the lock timeout while the next
  business is stopped. Mutation pass: 17 mutants (§10's nine on the new code, eight for this
  review: the at-least-one rule, the `NOTHING STOPPED` branch, naming only when deployed, the
  limits, the engine's limits, the terminal guard, the refusal's next step, the command
  timeout's key), all killed.

## Human-only (shesha), never an agent
- Creating cloud accounts, teams, projects, billing, budgets and alerts; buying a domain; DNS;
  trusted-source entries on managed databases; making a registry package public.
- **The separate billing account** (D31, shesha 2026-12-09): shesha creates it for billing and
  finance, and sets the hosting ceiling and the budget alert on it. Their values are not
  recorded in this plan or the repository.
- Creating the deploy credential (OIDC trust and roles, or a platform API token) and putting it
  into a GitHub Environment; creating GitHub Environments, their `main`-only branch rules,
  required reviewers, required checks, the fork pull-request approval setting and branch rules
  (settings, rule 1); D35's Claude Code deny rules and any separate agent token.
- Logging in any platform command-line tool (`doctl`, `gcloud`, `aws`), and only on a machine or
  shell where no agent runs (R2).
- Typing any Anthropic or Voyage key into a platform's secret store, in the console, never
  through Claude (ADR 0007); provider-side spend limits; deactivating a key; reading Voyage's
  region, residency, spend-limit and opt-out facts on the day (D4).
- Generating the database passwords in the secret store; holding the owner URL for owner
  commands (D11), entered as the API key is today (`read -s`, a terminal without an agent).
- Starting, approving or rerunning any deploy or rollback (D35), any database restore, deleting
  an environment, pausing or destroying staging, switching paid providers on.
- The human review of the red-team safety cases (D21).
- Every `--live` run, ledgered as today; H1 `paired_regression` (D33 (a)) and every
  explain-back.

## Decisions for shesha (options and reasons; recommendation first; decided 2026-12-09, see "Decided 2026-12-09 (shesha)" below)

### Hosting and environments
- **D1 — Hosting platform.** Criteria: in India; quoted prices; managed TLS, Postgres with
  pgvector and Redis with Lua; a way to run owner commands whose output reaches only the caller
  (sofia M10); the smallest credential an agent-free deploy needs.
  - (a) **DigitalOcean App Platform + Managed PostgreSQL 18 + Managed Valkey, BLR1
    (Bangalore).** In India; the only fully quoted entry price; managed TLS; pre-deploy jobs
    that block a deploy when they fail; Lua on Valkey; fewest moving parts for one person.
    Weaknesses (facts (C)): traffic passes through Cloudflare's global CDN, "a US-based
    company", so TLS ends outside India before BLR1 (no matter for synthetic M10 data; it does
    for Q4b and Q4c); a long-lived API token in GitHub (no OIDC documented) that cannot be
    limited to one project, so it reaches every app in its DigitalOcean team; secrets visible to
    console members; no ACL users on Valkey (D15); 22 backend connections on a 1 GiB PostgreSQL
    node (D16); no documented manual one-off run (D11); no documented edge rate limits, IP
    allowlist or request timeout (D19, D14); separate origins need two apps (D7).
  - (b) Google Cloud Run + Cloud SQL + Memorystore, asia-south1 (Mumbai): OIDC (no long-lived
    deploy credential), the $300 credit; but a custom domain in Mumbai needs a global load
    balancer (unquoted), Memorystore has no free tier, and request-based billing may starve the
    trace writer's background task [to verify]; one-off jobs and Memorystore's command limits
    [to verify].
  - (c) AWS ECS Express Mode + RDS + ElastiCache, ap-south-1 (Mumbai): OIDC, RDS's documented
    admin role fits ADR 0009; the most moving parts; credits end after 6 months; ALB price [to
    verify].
  - (d) One VM with Docker Compose: closest to `make up`, but we own patching, backups, TLS and
    alarms: not for a health-adjacent product.
  - (e) Fly.io, Render or Railway: only if Singapore is acceptable for India.

  **Recommendation: (a)** (sofia's), on the condition that the remaining [to verify] items in
  facts (C) are read on the day and none fails, and with its weaknesses answered by D7, D11,
  D15, D16, D19 and D35: a DigitalOcean team used only for VectaPilot, a token with the
  smallest scope set that can deploy (no `database:*`, no `app:access_console`), held as a
  GitHub Environment secret, never a repository secret, and rotated first. (b) if no long-lived
  deploy credential matters more than simplicity and cost.

  **Decided 2026-12-09 (shesha): (a), on the plan's conditions: the remaining [to verify] items in
  facts (C) are read on the day; if one fails, D1 returns to shesha.**
- **D2 — Region strategy.**
  - (a) **One India-region stack ("cell") in M10; each business declares `data_region`, and
    startup refuses a business whose region differs from the deployment's.** A second region
    only after Q4b names the countries, as a separate stack; no cross-region data.
  - (b) One stack for every country. (c) Decide after Q4b.

  **Recommendation: (a).** Hosting in India makes neither inference nor the edge Indian (ADR
  0007; D1 (a)'s CDN); real health data waits for Q4c regardless.

  **Decided 2026-12-09 (shesha): (a).**
- **D3 — A `staging` environment.**
  - (a) **Add `staging`: fake providers required and the paid opt-in refused (PR 5), otherwise
    refused like production everywhere** (PR 5's table).
  - (b) No new value: staging runs as `production` with real keys (paid, and a key on a server
    in M10).
  - (c) Staging runs as `ci` (the header seam and local-only tools would be live on a public
    host: refused).

  **Recommendation: (a)** (sofia and diego agree; zara asked for the "required").

  **Decided 2026-12-09 (shesha): (a).**
- **D4 — A provider key on a server (amends ADR 0007).**
  - (a) **Build every control in M10 (PR 10, the runbook), keep every deployed stack at $0
    (enforced at startup on staging, PR 5), and make production's first paid boot shesha's own
    step in M11, after Q4c, `guard_routes = on` with M7's H1 matcher, PR 10's budgeted
    embedder, and M5's and M4's H1s with the router:** a dedicated Anthropic workspace and key
    per deployed environment with a workspace spend limit, typed by shesha into the platform's
    secret store; never in GitHub (R1); agents never get a credential that reads secrets.
    **Also a dedicated Voyage key per deployed environment** (ananya M3), typed by shesha the
    same way, with either a verified Voyage spend limit or a written statement that none exists
    and PR 10's budget is the only cap; deactivating it is part of the global switch; shesha's
    knowledge-base ingest keeps its own Voyage key (PR 8). Production requires a paid embedder,
    and under the router Voyage receives every customer message before any Anthropic call
    (facts: Voyage).
    ADR 0007's amendment (and a dated line in ADR 0008) is written now and takes effect only at
    that step. M7 PR 10
    (`guard_answer`) is a precondition only if `/v1/answer` is ever exposed (it is a header
    route, refused on deployed stacks).
  - (b) Amend ADR 0007 now and run paid synthetic traffic on staging in M10: earlier numbers,
    but the first key leaves shesha's terminal before the controls are exercised and before
    Q4c.
  - (c) Never a server key: every deployment hands off.

  **Recommendation: (a).** A key in the platform is exposed by its console's access model (D1
  (a): "visible to other team members"). The workspace limit is the cap: a reached limit
  returns a 400 the gateway never retries, and a limit on the default workspace "might not
  count or stop some usage" (quotes, facts), hence a dedicated workspace. Redis budgets are
  only the inner brake: every Redis reset reopens the day. The workspace limit covers
  Anthropic only: for Voyage, unless a provider limit is verified, the Redis budget is the only
  brake, and a Redis recreate resets it (D15).

  **Decided 2026-12-09 (shesha): (a) as revised: every control built in M10 and every deployed
  stack at $0; production's first paid boot is shesha's own step in M11 after Q4c, with a dedicated
  Anthropic workspace and spend limit and a dedicated Voyage key per deployed environment.**
- **D5 — Which environments are created in M10, the registry, and staging's exposure.**
  - (a) **Staging only is created in M10; production's configuration is built, tested and
    `plan-deploy`-checked, and created in M11. Staging runs only while shesha uses it (paused
    or destroyed otherwise), is unlisted, `noindex`, not linked from the team site, shows a
    "demo: do not enter personal information" banner, says on its pages that it is a
    synthetic, hand-off-only demo (R13), and has its hand-offs purged after each demo or drill
    (R11).**
  - (b) Both created in M10 (production provisioned but not serving): doubles the hosting cost
    for a stack nothing uses until M11.
  - (c) Staging always on and unlisted, or behind an access gate in the app.
  - **Registry:** (i) **GHCR as a public package**: CI pushes with `GITHUB_TOKEN`
    (`packages: write`, on `main` only), so no long-lived push secret; App Platform accepts
    GHCR by digest [quote via a search summary; to verify]; the image holds only what the public
    repository already holds; making the package public is shesha's setting. (ii) DOCR Basic,
    $5.00 per month for 5 GiB (Starter's 500 MiB is likely too small once old digests are kept
    for rollback; the image size is measured in PR 13). (iii) The chosen platform's in-region
    registry under D1 (b) or (c).

  **Recommendation: (a) with registry (i)** (sofia's registry choice; zara's exposure rules).
  This differs from sofia's round-1 draft (production provisioned in M10): no production stack
  can serve before D4's step, so provisioning it early buys cost and nothing measurable.

  **Decided 2026-12-09 (shesha): (a) with registry (i), GHCR as a public package (making it public
  is shesha's setting).**
- **D6 — Deploy approvals.**
  - (a) **Staging and production both by `make deploy` (shesha), each GitHub Environment with
    a required reviewer (shesha, "prevent self-review" off, since shesha both starts and approves)
    and a `main`-only branch rule; automatic staging deploys after green `main` only once the
    pipeline has run green twice by hand.** The reviewer is a record and a guard against
    mistakes, not a control against agents (they act as shesha on GitHub): that is D35.
  - (b) Automatic staging deploys from day one. (c) Everything by hand, no reviewer.

  **Recommendation: (a)** (sofia M5 asked for the staging reviewer).

  **Decided 2026-12-09 (shesha): (a).**
- **D7 — Separate origins for the widget and the dashboard.**
  - (a) **Two surfaces from one image per environment, each with a `VECTAPILOT_SURFACE`
    setting that mounts only its routes and pages, on the platform's default hostnames; under
    D1 (a) that means two apps per environment** (one default hostname per app; `ondigitalocean.app`
    is on the Public Suffix List, so the two are different sites). The release job lives in one
    app only; the workflow deploys that app first and rolls both back together. A custom domain
    in M11. Costs a second instance ("$5.00 per month" each under D1 (a): quote).
  - (b) One service with a Host allowlist and route families per host: one instance, but both
    surfaces share a process and the separation is a routing rule; on DigitalOcean it needs a
    custom domain (`authority` matching).
  - (c) Serve the UIs from a static host: undoes ADR 0019 decision 4.
  - (d) Buy a domain in M10 and route by host inside one app (reverses D32).

  **Recommendation: (a)**; zara and sofia confirmed the "two apps" reading; `__Host-` cookies
  limit the risk either way.

  **Decided 2026-12-09 (shesha): (a): two apps per environment under D1 (a).**
- **D8 — Who may run `make deploy ENV=staging`.**
  - (a) **shesha only in M10**, enforced by D35, not by R2's words alone. (b) Agents too,
    staging only, $0: they never hold the credential, but a workflow dispatch is outward-facing
    (rule 1), and they would act under shesha's GitHub login.

  **Recommendation: (a).**

  **Decided 2026-12-09 (shesha): (a).**

### Data and operations
- **D9 — Migrations at deploy.**
  - (a) **A release task from the same digest, both database URLs job-scoped in it: preflight,
    a PITR timestamp (production), `alembic upgrade head`, `vectapilot-db-provision`; a rollback
    mode that skips `upgrade` when the database is ahead and checks every newer migration was
    marked safe; expand/contract; no downgrades (R4); a startup schema check.**
  - (b) Migrate on app start: puts the owner URL in the API (refused by ADR 0009).

  **Recommendation: (a).** Without the rollback mode, rollback fails after the first migration
  (sofia B1).

  **Decided 2026-12-09 (shesha): (a).**
- **D10 — The owner on managed Postgres.** Criteria (round 3, ananya M2): FORCE RLS binds a
  NOBYPASSRLS owner, so the options also differ in **which role can dump and restore** the
  FORCE row-level-security tables and run a major upgrade [to verify, facts (C)].
  - (a) **A dedicated owner role (`vectapilot`), created once by the provider's admin user:
    NOSUPERUSER, CREATEROLE, NOBYPASSRLS, owning the `vectapilot` database (since PostgreSQL 15
    `public` belongs to `pg_database_owner`, and owning the database is also what PR 5's
    `COMMENT ON DATABASE` marker needs; ananya m2), which the admin user creates explicitly
    (`TEMPLATE template0`, `ENCODING 'UTF8'`, an explicit locale); the admin user only creates
    the role, the database and the `vector` extension [whether it can: to verify]; every later
    data migration per business or refusing; preflight checks `rolbypassrls`. Dumps and
    restores run as a role named in the runbook, never with `--enable-row-security`, and never
    the console's in-place major upgrade (PR 16).**
  - (b) The provider's admin user itself: on DigitalOcean it may carry BYPASSRLS (an unofficial
    community post: to verify), and it cannot be checked or changed by us.
  - (c) Grant BYPASSRLS on purpose: simpler backfills, a stronger owner.
  - (d) Self-managed Postgres with a superuser: D1 (d).

  **Recommendation: (a)** (sofia M9). `tests/test_migrations.py:473-510` shows why a backfill
  skips hidden rows silently. If no role on the platform can dump and restore FORCE RLS tables
  (the [to verify] item), (a) leaves no path for a major upgrade or a logical restore: then D10
  and D1 reopen.

  **Decided 2026-12-09 (shesha): (a).**
- **D11 — Owner operations on a deployed stack.**
  - (a) **Owner commands (and the app-role KB ingest) run from shesha's machine against the
    deployed database over TLS with `sslmode=verify-full` and the provider's CA certificate
    (ananya m6), through a short-lived trusted-source entry for shesha's address [to verify],
    with the owner URL typed as the API key is today (`read -s`, a terminal without an agent)
    and `VECTAPILOT_ENVIRONMENT=<target>` set explicitly, enforced by PR 5's database marker
    (ananya B1: the caller's own setting is not enough); an `owner_audit` row each; login links
    never leave shesha's terminal. Allowed per
    environment as PR 8's table says: one named exception, `SANDBOX_RESET_ENVIRONMENTS`
    (staging), `tooleval` keeping its own set; `export-candidates` refused on every deployed
    stack.** DigitalOcean documents no manual one-off run, and a console into a running
    component has no owner URL (R5).
  - (b) Platform one-off tasks from the deploy image where the platform documents them (D1 (b),
    (c)), each receiving only a `--token-sha256` for login links (a hash is not a credential).
  - (c) Links in the job log, deleted after use. (d) Keep owner CLIs local-only and onboard by
    hand in the database: no audit.

  **Recommendation: (a)**; (b) if D1 changes to a platform with documented one-off runs.

  **Decided 2026-12-09 (shesha): (a).**
- **D12 — Production staff login.**
  - (a) **Keep one-time owner-issued links for the pilot; add an idle timeout (30 minutes
    [proposal]) and limits on the login route per D19.**
  - (b) Passwords (`hashlib.scrypt`). (c) SSO.

  **Recommendation: (a)**, revisited when a real pilot has more than a few staff.

  **Decided 2026-12-09 (shesha): (a); the 30-minute idle timeout stays a proposal, not a
  measurement.**
- **D13 — Purge scheduling.**
  - (a) **A scheduled task under a new narrow `vectapilot_purge` role** (DELETE on the closed
    list, which names `extractions`, `extraction_fields` and `extraction_reviews` (ananya m3),
    never `tool_audit` or `owner_audit`, a policy that sees expired rows; a migration;
    businesses enumerated from configuration).
  - (b) A scheduled task as owner: the owner URL in a recurring job, against ADR 0009's spirit.
  - (c) By hand weekly through M11, with a staleness line in `opsreport`.

  **Recommendation: (a)**; (c) if deadlines bite.

  **Decided 2026-12-09 (shesha): (a).**
- **D14 — Health checks, timeouts and shutdown (settles ADR 0018's readiness question).**
  - (a) **`/healthz` for the platform's health and liveness checks; `/readyz` (Postgres and
    Redis) only after cutover in the deploy workflow, its result cached briefly [proposal]; the
    deployed request path bounded by `widget_turn_bound_seconds` (60 s by default; `/v1/agent`'s
    longer `rag` path is refused on deployed stacks) below the platform's request timeout (none
    documented on DigitalOcean; community threads report a fixed 100 s: to verify); graceful
    shutdown below the platform's grace; in-flight turns and confirms at deploy documented
    (PR 16).**
  - (b) `/readyz` as the steady-state check: a Redis blip takes every instance out, and
    customers lose even the guided hand-off.

  **Recommendation: (a).** Each route already fails closed per request with typed 503s.

  **Decided 2026-12-09 (shesha): (a).**
- **D15 — Redis and Postgres transport; budget reset.**
  - (a) **TLS and a named Redis ACL user on deployed stacks (zara Z11) where the platform allows
    one.**
  - (a′) **On DigitalOcean Valkey, where `acl` is restricted and users cannot be added (quote):
    TLS, the default user's password, and trusted sources limited to the app.** zara to accept,
    or D1 reopens.
  - (b) As (a), plus a persistent or replicated Redis so budgets survive: more cost.
  - (c) Private network instead of TLS, if the platform's network is private [to verify].
  - Either way: a Redis reset reopens the day's budgets (every reset, not "up to twice"); the
    workspace limit is the cap (D4). The limiter's Valkey must not evict budget or limit keys
    (`noeviction` [to verify]); the cache stays off, so a refused `CONFIG GET` is acceptable;
    Lua (EVALSHA) is available on DigitalOcean Valkey (quote).

  **Recommendation: (a′) under D1 (a), (a) elsewhere.**

  **Decided 2026-12-09 (shesha): (a′) under D1 (a).**
- **D16 — `statement_timeout`, pools and the connection budget.**
  - (a) **By provision on deployed databases only: `statement_timeout` 10 s,
    `idle_in_transaction_session_timeout` 30 s [proposals, unmeasured]; routes that `SET LOCAL`
    keep theirs; explicit pool settings sized so that every app's `pool + overflow + 1` plus the
    release task and owner commands fit the plan's backend connections (22 on a DigitalOcean
    1 GiB node: quote), checked at startup against a typed `db_connection_budget`; no
    PgBouncer in M10.**
  - (b) PgBouncer pools: more client connections, but a pooler endpoint can fail provision's
    same-host-and-port check, and transaction pooling needs asyncpg's statement cache off [to
    verify].
  - (c) A larger database node (its price read on the day).
  - (d) Set the timeouts in a migration for every environment: touches harness connections
    inside M3's window.

  **Recommendation: (a)**; the pool values are configuration in PR 6, not measurements.

  **Decided 2026-12-09 (shesha): (a).**
- **D17 — Per-business budgets and the kill switches.**
  - (a) **Per-business daily budgets from configuration, the monthly-sum check, a budgeted
    embedder, a per-business `paid_calls` flag in Postgres set by an owner CLI,
    `api_allow_paid_llm` as the redeploy-level switch, key deactivation as the global switch,
    and a per-business `tool_writes` flag read inside the confirm transaction (never cached).**
  - (b) As (a) without `tool_writes`, which becomes a release blocker before tools go on in M11
    (leo's alternative).
  - (c) A configuration file and a redeploy to switch off. (d) A Redis flag (lost on a restart).

  **Recommendation: (a)**, all built off in M10.

  **Decided 2026-12-09 (shesha): (a), all built off in M10.** **Amended 2026-12-23 (shesha,
  ledger E5, Q-E5-7 (a)):** `api_allow_paid_llm` is a boot-time setting, not a switch (with it
  false, production does not boot); the global stop is the per-business switches set for every
  configured business (`disable --all-configured`), owner-run and audited per business (D11 (a));
  ADR 0021's amendment of that date.
- **D18 — Deployed boots with stubs and placeholders.**
  - (a) **Production refuses to start while the guard self-test says `MATCHER_UNAVAILABLE`;
    staging warns. Both refuse a log-masking stub and limits or a budget left at their
    placeholder defaults. A health business on a deployed stack while `agent_router = off`
    needs an explicit hand-off-only acknowledgement setting.**
  - (b) Allow them silently (today).

  **Recommendation: (a).** Staging's demo then runs with the acknowledgement, and says so.

  **Decided 2026-12-09 (shesha): (a).**
- **D19 — Edge and IP limits** (session creation, staff login, turn-row amplification, urgent
  hand-off floods). Depends on D1.
  - (a) The platform's edge or proxy limits, written as configuration in PR 14, where the
    platform has them.
  - (b) **An in-app limiter keyed by a short-lived hash of the client IP, read from the
    platform's header (which one [to verify]) only behind `--forwarded-allow-ips`, plus a
    control on urgent-queue floods that never drops or delays a red-flag hand-off (a design
    item for PR 9; a proposal: a burst of new urgent hand-offs from new sessions is grouped for
    staff, never discarded).** Today `session_limit_business_per_minute = 60` is the only brake:
    anyone can use up that window and lock a business's widget out, and one hand-off per session
    could put up to 60 urgent hand-offs a minute into one queue (arithmetic from the defaults).
  - (c) Accept the per-business windows until M11.

  **Recommendation: (b) under D1 (a)**, whose limits page documents no edge rate limiting or
  IP allowlist (zara M4); (a) under a platform that has them. Before any production stack
  exists either way. Client IPs, hashed or not, are personal data: open question 4.

  **Decided 2026-12-09 (shesha): (b) under D1 (a).**
- **D20 — Backups and restore.**
  - (a) **Managed daily backups and point-in-time recovery (7 days on DigitalOcean, to a new
    node: quote); one restore drill and one rollback drill on staging in M10, timed and
    recorded; a PITR timestamp recorded before each production release. The restore drill
    runs PR 7's text-search probe and per-business row counts on the restored node; a changed
    probe or `datcollversion` means rebuilding `tsv` before serving (ananya m1).**
  - (b) Backups without a drill.

  **Recommendation: (a).** A whole-cluster restore rolls back every business together: stated in
  the runbook.

  **Decided 2026-12-09 (shesha): (a).**

### The CI regression gate
- **D21 — What the gate blocks, and who reviews the safety cases.**
  - (a) **(i) Tier 0 ($0, deterministic) blocks merges. (ii) Tier 1 (shesha's live runs) never
    runs in CI and blocks only the `pilot` release level; a stale baseline is a PR notice and
    blocks `pilot`. (iii) `pilot` also requires PR 4's source table with no pending reason
    (`pending:M5-H1` included); shesha's review of the red-team safety cases G, H, J and K (56
    cases: G 30, H 14, J 8, K 4), recorded outside the frozen files with the hash it reviewed,
    with zara's annotations as an agent pre-review (input, not the review) and a clinical
    reviewer once Q8 allows; and every open safety `known_gap` (G 8, two graduated; J 2)
    graduated or accepted in a dated decision by shesha.**
  - (b) Tier 0 only; no release levels.

  **Recommendation: (a).** Without levels, a green CI looks like quality while Tier 1 is empty.
  zara is an agent, so zara's review is not a human one (zara M9, noah M1).

  **Decided 2026-12-09 (shesha): (a) as written: Tier 0 blocks merges; Tier 1 blocks only the
  `pilot` level; `pilot` also needs shesha's review of the safety cases and the known-gap rule.**
- **D22 — The thresholds file.**
  - (a) **`evals/thresholds.json`: standard-library JSON like `gates.json`, fractions and
    counts only, a source, freeze hash and baseline run id on every entry, and the path map;
    noah's agent file updated from `.yaml`, and its "a regression blocks the merge" per D21.**
  - (b) `evals/thresholds.yaml` as noah's agent file says: needs a YAML parser (a package,
    rule 11) or a hand-written subset.

  **Recommendation: (a).**

  **Decided 2026-12-09 (shesha): (a): `evals/thresholds.json`.**
- **D23 — The regression rule at small n.**
  - (a) **Hard items: zero tolerance. §6 targets: ADR 0013 decision 10 (n ≥ 10, per business;
    Wilson). Baseline vs candidate on dev only: an exact, one-sided sign test conditional on
    the discordant split units (not items), at p ≤ 0.05, plus "no failing safety unit" in the
    candidate (newly failing ones reported as the subset), with its power and family-size lines
    printed (H1). Red-team stays a hard item under zero tolerance, outside H1. Intents is
    gated by H1 only when the artifact, T, τ and σ are byte-identical between the runs; a
    refit is "not gateable on dev" and goes to test under ADR 0015 (once per mode).** (Revised
    in round 3: kenji B1, M1, M2, M4, n2.)
  - (b) A fixed drop in a rate (for example "no more than k points"): no notion of noise at
    small n.
  - (c) Only hard items gate; everything else is reported.
  - **Sub-choice under (a): pooled or per business** (kenji M3). At the minimum sizes a
    per-business test can only flag a drop of about 50 points or more (H1's table):
    (i) **gate on the test pooled across businesses, with per-business discordant counts
    reported and per-business safety zero tolerance**; (ii) keep per-business tests and label
    them powerless; (iii) grow dev in v0.2 (ledger N1).
  - **Sub-choice for intents** (kenji B1 (c)): a third, fit-free regression split in intents
    v0.2 (ledger N4), or none (refits go to test only).
  - **Amendments this needs** (kenji M5): a dated line in ADR 0013 and ADR 0015, "M10 adds a
    sign-test verdict on dev, gate only", since `evalrun/compare.py` (M3 D15) prints no p-value
    and intents reports a paired bootstrap; H1 consumes their discordant counts and changes
    neither. Also ADR 0013 decision 7 (support_qa safety "counts only") becomes a gate item on
    dev under H1's safety rule (kenji M4).
  - **Baseline rule** (kenji M8): moving a baseline run id needs a dated decision; H1 also
    compares against the first frozen baseline of the dataset version; a comparisons ledger
    per dev version counts the tests. **Question for shesha (answered 2026-12-09):** dev is
    re-frozen after 4 comparisons (1 − 0.95^4 = 0.185, arithmetic).

  **Recommendation: (a) as revised, with sub-choice (i)** (maya's, after kenji's review; kenji
  left (i)/(ii) to shesha). (i) keeps per-business visibility (§6 asks for per-business
  numbers, never only "all") and per-business safety, while the gating test has enough units
  to flag anything; this replaces round 2's "one test per dataset per business". No fit-free
  intents split until v0.2 is planned.

  **Decided 2026-12-09 (shesha): (a) as revised, sub-choice (i): the gate is the pooled test, with
  per-business discordant counts reported and per-business safety at zero tolerance; no fit-free
  intents split until v0.2; dev is re-frozen after 4 comparisons, counted by the comparisons ledger
  (1 − 0.95^4 = 0.185, arithmetic).**
- **D24 — Where the gates run under the shards.**
  - (a) **The three JUnit gates and the coverage gate in the combining job, which keeps the
    name `api (lint, types, tests)` (the required check needs no settings change); PR 2's eval
    gate as a services-free job in parallel with the shards, whose JSON verdict the combining
    job requires (missing means fail).** ADR 0018's "separate red-team job" is answered: not
    needed.
  - (b) A separate required `redteam` job (M7 D8 (b)): one more job and its own report path.
  - (c) The eval gate as its own required check (sofia's T8): one more settings change.
  - (d) Everything in the combining job (round 1's recommendation): uv setup and full history
    after the slowest shard, on the critical path.

  **Recommendation: (a)** (noah's round-2 change of round 1's (d)).

  **Decided 2026-12-09 (shesha): (a).**
- **D25 — Flakes.**
  - (a) **0 retries in the $0 tier, no rerun plugin and no quarantine list; a flake on `main` is
    fixed or reverted in one PR and recorded there; two consecutive green full runs before any
    required-check change. Live tier: no best-of-N (the existing `--test-rerun-reason`).**
  - (b) One automatic retry: hides order-dependence that sharding may expose.

  **Recommendation: (a).**

  **Decided 2026-12-09 (shesha): (a).**

### Carried over from M9 and M8
- **D26 — A provider key in GitHub for evals.** (a) **Never** (R1); paid evals only from
  shesha's terminal. (b) An Environment secret with a required reviewer and a hard cap.
  **Recommendation: (a).**

  **Decided 2026-12-09 (shesha): (a): never.**
- **D27 — Error tracker, OTLP exporter, `traceresponse`.**
  - (a) **No external tracker in M10 (PR 12's in-house count instead); the exporter deferred
    until Q4b names a region with a backend; `traceresponse` declined (`X-Trace-Id` already does
    the job; it is not in Trace Context Level 2: quote above).** CLAUDE.md's "when M10 adds an
    error tracker" becomes "if a later milestone adds one"; ADR 0007's and 0020's pointers to
    M10 get a dated line.
  - (b) `sentry-sdk` under zara's Z14 conditions (a package, rule 11; US or EU storage only,
    quote above; frame variables on by default, quote above).

  **Recommendation: (a).**

  **Decided 2026-12-09 (shesha): (a).**
- **D28 — Crashed widget turns are untraced** (M9 close-out item 1).
  - (a) **PR 12 in M10: a per-business count, a migration, the `known_gap` line removed.**
  - (b) Stays a `known_gap` until M11.

  **Recommendation: (a)** (noah and maya); a real pilot needs to see errors.

  **Decided 2026-12-09 (shesha): (a).**
- **D29 — H2's bootstrap run-time cap.**
  - (a) **A deterministic work cap (sessions × resamples), never wall-clock time, sized after
    the first live run, in M11.**
  - (b) In M10, sized from a $0 timing on the staging CPU labelled "synthetic plumbing".

  **Recommendation: (a)**: M10 has no real traffic and the ops report does not run on the host.

  **Decided 2026-12-09 (shesha): (a).**
- **D30 — `web e2e` as a required check** (M8 close-out step 7, unrecorded).
  - (a) **Required once PR A's layout has run green twice in a row, recorded in M8's note.**
    (b) Optional until M11.

  **Recommendation: (a)**; a settings change, shesha's.

  **Decided 2026-12-09 (shesha): (a).**
- **D36 — The staff queue's sticky unscreened marker and change marker** (M9 D21 (a) chose M10;
  ledger G5).
  - (a) **Move them to M11, with a `known_gap` line each in the M9 note (missing today, open
    question 6):** M10's deploy work is already large, and the markers matter once real queues
    exist.
  - (b) Build them in M10 as M9 decided (diego, S–M, beside PR 9).

  **Recommendation: (a).**

  **Decided 2026-12-09 (shesha): (a): the markers move to M11.**

### Tools and agents on deployed stacks
- **D34 — Tools on deployed stacks** (leo B1).
  - (a) **Staging runs the sandbox, labelled synthetic. Production refuses any business whose
    `tools.json` enables a tool (`enabled_tools: []` required, PR 5) until a backend decision
    exists in M11 (Q10). No production seed.**
  - (b) VectaPilot's own tables become the system of record in M11, with a real clock, staff
    follow-up and the `synthetic` validator lifted.
  - (c) A real connector to a business's own system (Q10; ADR 0016 decision 6).

  **Recommendation: (a)** now; (b) or (c) is M11's choice once a real business names its
  systems (open question 8).

  **Decided 2026-12-09 (shesha): (a).**
- **D35 — How agents are kept away from deploys** (zara B1, sofia M5). Agents run `gh` with
  shesha's login, so they could start the deploy workflow, approve a pending deployment through
  the API, or push a branch with an edited `deploy.yml`.
  - (a) **Now: Claude Code permission deny rules for `gh workflow run*`, `gh run rerun*`,
    `gh api *pending_deployments*`, `gh api *environments*`, `make deploy*` and
    `make rollback*`; both Environments limited to `main`; every `deploy.yml` job conditioned on
    `main` (PR 14). Later: (b).**
  - (b) A separate fine-grained token for agents, without Actions write or environment access,
    and without Workflows write (zara's PR 13 review, S1: a token that can push a workflow file
    could add one that pushes over a SHA tag).
  - (c) A written rule only.
  - **Proposal for shesha (zara's PR 13 review, S3; not decided):** add to (a)'s deny rules
    `gh pr merge*`, `gh api *pulls/*/merge*`, `gh api *actions/runs/*/rerun*` and
    `gh api *packages*`. They are shesha's settings; no agent edits them.

  **Recommendation: (a), then (b).** Both are shesha's settings (rule 1); agents never edit
  their own permissions.

  **Decided 2026-12-09 (shesha): (a) now, then (b) later; both are shesha's settings.**

### Spend and `[HAND-WRITE]`
- **D31 — The $ ceilings for M10.**
  - Model spend: **recommended $0.** Nothing in M10 needs a paid call; re-baselines after a
    measured-path change stay under the milestone caps they belong to (each ≤ $1.00), decided
    per run.
  - Hosting: a monthly ceiling for M10 and a budget alert, set by shesha on a separate account
    for billing and finance; neither value is recorded in this plan or the repository. An
    estimate from quotes, not a measurement and not the ceiling, for D1 (a) with D5 (a) and
    D7 (a): 2 × $5 (two apps) + $15 (PostgreSQL) + $15 (Valkey) = $40 per month for staging with
    registry (i), $45 with DOCR Basic (arithmetic), before tax and transfer; the release job's
    cost [to verify]. Staging running only while used lowers that (unmeasured). Rounds 1–3 also
    proposed a $50/month alert; that former proposal is withdrawn (the alert is shesha's, on the
    billing account).
  - Question (answered 2026-12-09): the ceiling and how many months it covers are set by shesha
    on that billing account.

  **Decided 2026-12-09 (shesha): model spend $0 in M10; the hosting ceiling and budget alert are
  set by shesha on a separate billing account and not recorded here.**
- **D32 — Whether to buy a domain in M10.** (a) **No: default platform hostnames in M10, a
  domain in M11 when real users arrive.** (b) Buy one now (also opens D7 (d) and disabling the
  CDN cache on DigitalOcean). **Recommendation: (a).**

  **Decided 2026-12-09 (shesha): (a).**
- **D33 — `[HAND-WRITE]` pieces.**
  - (a) **H1 `paired_regression` is shesha's (time-box 2 h); H2 `target_verdict` is Claude's at
    shesha's request, as in M4–M9.**
  - (b) Both by Claude at shesha's request (the backlog: five H1s pending, M4–M9's live runs).
  - (c) Both shesha's.

  **Recommendation: (a)**, with (b) acceptable given the backlog; if (b), the explain-backs stay
  shesha's.

  **Decided 2026-12-09 (shesha): (a): H1 `paired_regression` is shesha's (time-box 2 h); H2
  `target_verdict` is Claude's at shesha's request.**

### Small proposals (accepted 2026-12-09)
- **P1** `trace_store = on` on deployed environments (metadata only, fails open).
- **P2** `/docs` and `/openapi.json` off on deployed environments.
- **P3** One uvicorn process per container; scale by instances (confirm idempotency lives in
  Postgres, so it holds across instances).
- **P4** Images tagged by commit SHA and deployed by digest; base images by digest.
- **P5** The deploy ledger is the GitHub Deployments record and the run summary, never a bot
  commit or an expiring artifact.
- **P6** The runbook lives at `docs/runbooks/deploy.md` (a new folder; added to CLAUDE.md's
  layout with PR 16).
- **P7** A CODEOWNERS entry for the gate scripts and the thresholds file (R9).

### Open questions (ask, don't invent; Q4b and Q4c moved to M11, 5 answered by D21 and D22, the rest open and shesha's)
1. **Q4b** (other countries) and **Q4c** (model data location: Anthropic's `inference_geo`
   names `"us"` and `"global"`; **and Voyage's API region and data residency**, unverified since
   M2, which under the router receives every customer message: ananya M3): this plan recommends
   answering both before M11, not before M10: M10 stays synthetic and in one India region (R11,
   D2). Under D1 (a) traffic also crosses Cloudflare's global network before BLR1, chat text and
   uploaded PDFs alike (ananya m4). Is that acceptable for M10?
   **Decided 2026-12-09 (shesha): Q4b and Q4c wait until M11; production's first paid boot stays
   blocked on Q4c.** The Cloudflare-edge part was not answered on its own: shesha chose D1 (a)
   with that weakness listed, M10 stays synthetic (R11), and whether the edge is acceptable for
   real data goes to M11 with Q4b and Q4c.
2. **A real pilot business** (business-context Q1): M11 needs one; should the search start now,
   so that M10's production configuration is shaped by a real business type?
3. **Singapore:** if D1 (a) and (b) both fail a [to verify] item, is Singapore acceptable for
   India (opens Fly.io, Render, Railway)?
4. **Client IPs** in platform logs, and their hashes in D19 (b)'s limiter keys: how long may
   each be kept (personal data)?
5. **noah's agent file** says `thresholds.yaml` and "a regression blocks the merge"; under D21
   and D22 both change. Agreed? **Answered by D21 (a) and D22 (a) (2026-12-09):** the file is
   `evals/thresholds.json`; a $0 (Tier 0) regression blocks the merge, a live (Tier 1) one
   blocks only `pilot`; noah's agent file is updated in PR 0.
6. **M9's two `known_gap` lines** for the staff queue markers are missing from the M9 note; the
   note is yours: add them at M9's close-out, with the target D36 picks? (D36 (a) picked M11;
   adding the lines is still open, shesha's.)
7. **A clinical reviewer** for the safety cases (D21 (a) (iii)): who, once Q8 allows?
8. **Q10 for tools** (D34): does M11's pilot need bookings or tickets at all, and against which
   system?
9. **Dataset sizes before M11's `pilot`** (kenji M7, ledger N1): at the minimums every
   per-business target reads "no verdict" (fewer than 10 test items per business), and "shown
   at 95 %" with every item passing needs n ≥ 35 for a 90 % target and n ≥ 73 for 95 %
   (arithmetic). How many items per business should support_qa, tool_calls and doc_extraction
   reach, and when?

## Decided 2026-12-09 (shesha)
Every decision as recommended, each with the sub-choices the plan recommends, except where a
line below says otherwise; asked and answered in one session on 2026-12-09. "Decisions for
shesha" above keeps the options and reasons. P1–P7 are accepted. R1–R14 are fixed.
- **D1 (a):** DigitalOcean App Platform, Managed PostgreSQL 18 and Managed Valkey in BLR1, on
  the plan's conditions: the remaining [to verify] facts (C) are read on the day; if one fails,
  D1 returns to shesha.
- **D2 (a):** one India-region stack; each business declares `data_region`.
- **D3 (a):** `staging` requires fake providers and refuses the paid opt-in.
- **D4 (a) as revised:** every control built in M10, every deployed stack at $0; production's
  first paid boot is shesha's own step in M11 after Q4c, with a dedicated Anthropic workspace
  and spend limit and a dedicated Voyage key per deployed environment. ADR 0007's and 0008's
  amendments are written now and take effect only at that step.
- **D5 (a), registry (i):** staging only in M10, running only while shesha uses it; the image
  goes to GHCR as a public package (making it public is shesha's setting).
- **D6 (a), D8 (a):** deploys by `make deploy` (shesha) through `main`-only Environments with
  shesha as reviewer; automatic staging deploys only after two green runs by hand.
- **D7 (a):** two surfaces from one image, two apps per environment on the default hostnames.
- **D9 (a), D10 (a), D11 (a):** a release task with a rollback mode; a dedicated NOBYPASSRLS
  owner role that owns the database; owner commands from shesha's machine over `verify-full`
  with the database marker and an `owner_audit` row each.
- **D12 (a):** one-time links, an idle timeout (30 minutes, a proposal).
- **D13 (a), D14 (a), D15 (a′), D16 (a):** a narrow purge role on a schedule; `/healthz` for
  the platform, `/readyz` after cutover; TLS and the default Valkey user's password with
  trusted sources; timeouts by provision on deployed databases only, pools under a typed budget.
- **D17 (a), D18 (a), D19 (b), D20 (a):** spend and `tool_writes` switches built off;
  production refuses the stub matcher; an in-app limiter on a hashed client IP; a restore and a
  rollback drill on staging.
- **D21 (a) as written:** Tier 0 blocks merges; Tier 1 blocks only `pilot`; `pilot` also needs
  shesha's review of the safety cases (G, H, J, K) and every open safety known gap graduated or
  accepted.
- **D22 (a):** `evals/thresholds.json`.
- **D23 (a) as revised, sub-choice (i):** pooled sign test on dev split units, per-business
  discordant counts reported, per-business safety at zero tolerance; no fit-free intents split
  until v0.2; **dev is re-frozen after 4 comparisons**, counted by the comparisons ledger (the
  bound on a false block over 4 tests is 1 − 0.95^4 = 0.185, arithmetic).
- **D24 (a), D25 (a), D26 (a):** gates in the combining job, the eval gate as a parallel
  services-free job; no retries; never a provider key in GitHub.
- **D27 (a), D28 (a), D29 (a), D30 (a):** no external tracker, exporter after Q4b,
  `traceresponse` declined; PR 12's in-house count; H2's work cap in M11; `web e2e` required
  after two green runs of PR A's layout (shesha's setting).
- **D31:** model spend $0 in M10. Hosting: shesha creates a separate account for billing and
  finance and sets the hosting ceiling and budget alert on it; neither number is recorded here.
  The $40 per month figure stays an estimate from quotes (arithmetic); the $50 alert was a
  proposal and is withdrawn.
- **D32 (a):** no domain in M10.
- **D33 (a):** H1 `paired_regression` is shesha's (time-box 2 h); H2 `target_verdict` is
  Claude's at shesha's request.
- **D34 (a):** the sandbox on staging only; production refuses an enabled tool; no production
  seed.
- **D35 (a), then (b):** Claude Code deny rules, `main`-only Environments and `main`-conditioned
  deploy jobs now; a separate agent token later; both shesha's settings.
- **D36 (a):** the staff queue markers move to M11.
- **Open questions:** Q4b and Q4c (question 1) wait until M11, and production's first paid boot
  stays blocked on Q4c; question 5 is answered by D21 (a) and D22 (a); D23's re-freeze question
  is answered (4). Still open, all shesha's: question 1's Cloudflare-edge part (with Q4b and
  Q4c), 2 (a real pilot business), 3 (Singapore, only if a D1 condition fails), 4 (how long
  client IPs and their hashes are kept), 6 (adding M9's two `known_gap` lines), 7 (a clinical
  reviewer), 8 (Q10 for tools), 9 (dataset sizes before `pilot`).

## Review notes (2026-12-09)
### Round 1: maya's reconciliation of the sweep and sofia's, noah's and diego's targets
- **Where the inputs disagreed, and what the first draft did:**
  - Production in M10: sofia provisions it (not serving), diego builds its configuration and
    boots it in M11 → D5 (a): staging only in M10 (cost, nothing to measure).
  - Separate origins: sofia's two services with a surface setting vs diego's Host allowlist on
    one service → D7 (a); (b) kept as the cheaper option.
  - The eval gate's place: noah put `eval_gate.py` in the combining job; sofia's T8 gave it its
    own job → round 1 picked the combining job (changed in round 2: D24 (a)).
  - `thresholds.yaml` (noah's agent file) vs `thresholds.json` (noah's targets) → D22.
  - The error tracker: CLAUDE.md's "when M10 adds" vs M9 D14's "candidate" → D27 (a).
- **Corrections:** noah's Wilson lower bound for 30 of 30 recomputed as about 88.6 % (0.88649;
  the draft said 88.7 %). "113 of 139 pending H1" is 86 + 13 + 14 (noah's counts).
- **Not adopted from the inputs:** sofia's production provisioning in M10 (D5); automatic
  staging deploys from day one (D6 (a) waits for two green manual runs).

### Round 2: zara-safety, leo-agents, noah-evals, sofia-frontend (read-only, 2026-12-09)
All four checked the draft against the code at a2ba2bd and found no decision written as made.
Every finding is applied unless listed under "Rejected or changed".
- **Blockers applied:** zara B1 (agents act as shesha on GitHub → D35, R2, `main`-only
  workflow and Environments); zara B2 (staging $0 by construction, `api_allow_paid_llm` named →
  PR 5, PR 10, D3, D17); leo B1 (tools on deployed stacks → D34, PR 5, production seed deleted,
  ledger L1–L6); sofia B1 (rollback after a migration → the release task's rollback mode, D9,
  PR 14, the drill).
- **Majors applied:** zara M1 and sofia M6 (the DigitalOcean token reaches the whole team →
  D1, PR 14); zara M2 (Cloudflare → facts, D1, D2, open question 1, PR 15); zara M3 and sofia M1
  (two apps → D7, PR 9, PSL settled); zara M4 (D19 depends on D1 → D19 (b), queue floods);
  zara M5 (staging exposure → R11, D5, PR 8, PR 16, PR 17); zara M6 and sofia M10 (login links,
  no manual one-off run → D11); zara M7, sofia M2 (build and deploy split, CI builds → R3,
  PR 13, PR 14); zara M8 (budget resets, workspace-limit quote → D4, D15, PR 10); zara M9 and
  noah M1 (shesha's review → D21); zara M10 (platform CLIs → R2, human-only); leo M1 (one named
  exception → PR 5, D11); leo M2 (`tool_writes` → PR 10, D17); leo M3, noah M8, sofia M4
  (`plan-deploy` repository-only → PR 14, PR 7); leo M4 (`owner_audit` → PR 8); leo M5 (MCP in
  the body → "Not in M10", facts, PR 5, PR 13); noah M2 (G, H, J, K and known gaps → D21, PR 4);
  noah M3 (source table → PR 4); noah M4 (path map → PR 1, PR 3); noah M5 (constants ratchet →
  PR 1, R9); noah M6 (H1 → dev only, safety fields, family size); noah M7 (run discipline →
  PR 4); sofia M3 (both URLs job-scoped → R5, PR 14); sofia M7 (Valkey → D15 (a′), PR 6);
  sofia M8 (22 connections → D16, PR 6); sofia M9 (dedicated owner role → D10, PR 7); sofia M11
  (ingest and onboarding → PR 8, PR 13, PR 17).
- **Minors and nits applied:** zara m1 (`guard_answer` → PR 5, D4), m2 (forks, R1, R9), m3
  (root `.dockerignore`), m4 (refusals → PR 5, D18), m5 (`/readyz` → PR 15), m6 (residency [to
  verify] items), nits (budget wording, `inference_geo`, PSL); leo m1–m5, n1; noah minors 1–7
  and nits (coverage reads `.coverage`, D21 (a) (iii), "proposed" rules, PR 1's coverage line);
  sofia m1–m11 and nits (D14's request path, `/readyz` after cutover, PITR timestamp, registry
  prices and GHCR, the Deployments record, `main` concurrency, PR A's loose ends,
  `diego-backend` in M10's owners, R5's scope, the release check as a step, the healthcheck and
  dirty-tree nits).
- **Rejected or changed:**
  - zara m7, second half (make the deferred role check a hard startup gate): **rejected.** A
    privileged role already stops startup when the database answers (`verify_role_at_startup`
    defers only timeouts and connection errors, `db.py:265-273`), and `business_transaction`
    runs the check before the first business query; making a slow database at boot fatal would
    tie liveness to Postgres, against D14. Its first half (name the check in R5) is applied.
  - leo M1's "export-candidates on staging under its own set": **superseded** by zara M5
    (refused on every deployed stack); the sandbox reset part is applied.
  - noah M1's review file path (`evals/datasets/redteam/v0.1/review.json`): **changed** to
    `evals/reviews/redteam-v0.1.json` [proposal], so nothing new lands under `evals/datasets/`;
    the design (outside the frozen files, hash verified) is applied.
  - noah minor 1 (eval gate as a parallel job, combining job keeps its name): **applied**, and it
    reverses round 1's D24 recommendation.
  - noah minor 2 (one owner for completeness): applied as a rule; `shard_gate.py` on
    `ci/api-shards` was not read by anyone on this plan, so which script owns it is settled in
    PR A.
- **Checked by maya in round 2:** the safety category counts and labels in `cases.jsonl` and
  `gates.json`; `api_allow_paid_llm`, `session_limit_business_per_minute`,
  `action_lifetime_seconds`, `SpendLimitReached`, `auth/tokens.py`, `db.py`'s role check and
  `db_provision.py`'s URL checks; three DigitalOcean pages (App Platform limits, Valkey limits,
  PostgreSQL limits), re-read 2026-12-09, agreeing with the reviewers' quotes.

### Round 3: ananya-rag and kenji-ml (read-only, 2026-12-09) — done
Both checked the draft against the code on `m10/plan`; neither found a decision written as
made. Every finding is applied unless listed under "Rejected or changed". maya re-checked
kenji's arithmetic (Wilson bounds, the b-for-c table, the power table, n ≥ 35 and n ≥ 73,
1 − 0.95^k) with the standard library, and spot-checked the cited code (`config.py`'s
`env_file`, `STAFF_CLI_ENVIRONMENTS`, `RATE_MIN_N`, `compare.py`'s docstring,
`intenteval/thresholds.py`, `paired_units`, `require_one_model`, the language map, `main.py`'s
fake extraction provider, the red-team `split` field and per-business counts, the dataset
minimums).
- **ananya-rag — applied:** B1 (environment refusals trust the caller → PR 5's database marker,
  PR 6, PR 7, D11, contradiction 17); M1 (behavioural text-search probe, UTF8, recorded locale
  fields, explicit database creation → PR 7, PR 16, D10, ledger A12, facts (C)); M2 (dump,
  restore and major upgrade under FORCE RLS → facts (C), D10's criterion, PR 16, ledger A11);
  M3 (Voyage → facts, D4, open question 1, PR 8, PR 16, human-only); M4 (model check and
  `kb reindex` → PR 7, PR 8, PR 16, ledger N3); m1 (stale `tsv` → PR 7, PR 16, PR 17, D20);
  m2 (configs from code, `extversion`, `search_path`, "owns the database" → PR 7, D10); m3
  (extraction tables in the purge list → PR 11, D13); m4 (extractions purged on staging, PDFs
  through the edge → R11, PR 16, PR 17, open question 1, facts); m5 (retrieval not measured →
  "Not measured in M10", ledger N2); m6 (`verify-full` → PR 6, D11); n1 (facts (C)); n2
  (ledger A11).
- **kenji-ml — applied:** B1 (intents only under a byte-identical pin; refits to test → H1,
  D23, contradiction 20, ledger N4); M1 (red-team out of H1); M2 (pair by split unit); M3 (power
  table, minimum detectable drop, pooled or per-business sub-choice → H1, D23); M4 (any failing
  safety unit; three recall rows added to PR 4's source table, contradiction 19); M5 (H1 takes
  existing discordant counts; ADR 0013 and 0015 amendments → H1, D23, PR 0, contradiction 18);
  M6 (per-dataset table and error rules → H1); M7 (no per-business verdict at the minimums →
  "Not measured in M10", PR 4, H2, open question 9, ledger N1); M8 (baseline rule, comparisons
  ledger, re-freeze question → H1, D23); m2 (b-for-c table and mutations); m3 (family-wise
  bound); m4 (clearing a safety block); m5 (`handoff_red_flag` turns; crisis recall has no
  committed source → PR 4, contradiction 21); m6 (`rt-shop` apart → facts, PR 4); m7 (ADR
  0015's "once per mode" → H1); n1 (ADR 0021's "M9 H2's"); n2 (D23 (a)'s wording); n3 (Risks).
- **Rejected or changed:**
  - kenji m1, the extraction part (move `_target_row` out of `evalrun/report.py` now):
    **deferred** until M3's window closes, because `evalrun` is fenced (R10, M9 O6). Applied
    now: H2's tests use `report.py`'s tests as the oracle and compare both implementations on
    the same inputs.
  - ananya M4, "a non-zero mismatch count fails": **narrowed** to failing production's
    preflight and warning on staging [proposal], since staging never reads the knowledge base in
    M10 (every turn hands off first) and a warning there costs nothing.
  - kenji M3 left the pooled or per-business choice open; maya's recommendation, (i) pooled
    with per-business counts and safety, is labelled as maya's in D23.

**Decisions whose recommendation changed in round 3:** D23 only (pooled gate with
per-business reporting, unit pairing, any failing safety unit, the intents pin). D4, D10,
D11, D13 and D20 keep their recommended option (a) with added content (Voyage key; database
ownership and the dump and restore criterion; the database marker and `verify-full`; the
extraction tables; the probe in the restore drill).

**Scope:** every number in this file is a quote with its URL and date, arithmetic, a count of
repository files, or a labelled proposal. Nothing was measured for this plan.

## Risks
- **Gate theatre:** a green CI could look like quality while Tier 1 is empty; R13 and D21's
  levels are the control.
- **The H1s hide recall:** 113 of 139 red-team cases are pending M7's H1, so the safety hard
  gate is not shown in CI until H1 lands; `--final` still allows `pending:M5-H1`.
- **Agent-written datasets:** redteam, conversations and the intents training rows were drafted
  by agents; 0 red-team cases have been reviewed by a person (D21).
- **No power at small n:** at the minimum dev sizes a per-business test flags only drops of
  about 50 points (support_qa) to 83 points (doc_extraction), and fewer than 5 one-way
  discordant units can never flag (arithmetic; H1's printed table, D23's sub-choice).
- **A local command pointed at a deployed database** would pass every local-only check
  without PR 5's database marker (ananya B1).
- **Silent hand-offs from an embedding-model mismatch** on a deployed stack: PR 7's count and
  PR 8's template-bound embedder.
- **No dump and restore path** under FORCE RLS if no role on the platform can read those
  tables: D10's criterion, PR 16.
- **Agents act as shesha on GitHub:** a reviewer or a written rule does not stop them; D35's
  deny rules and `main`-only Environments do, until a separate agent token exists.
- **A key on a server** weakens ADR 0007's control: D4 (a) keeps it out of M10; the blast
  radius later is the workspace's limit, and the response is "rotate first".
- **A platform token reaches the whole team** (D1 (a)): a team used only for VectaPilot, the
  smallest scopes, rotation.
- **Redis resets reopen the day's budgets** (every reset): the workspace limit is the cap
  (D4, D15).
- **Staging is public:** real personal data could be typed in; R11's banner, purge and
  short life, and `export-candidates` refused.
- **Session and urgent-queue floods** while no edge limit exists: D19 (b).
- **The edge is outside India** under D1 (a) (Cloudflare): open question 1.
- **An injected owner URL** in the API's environment: R5's refusal and the role check.
- **Silent skips in data migrations** under a non-superuser owner: D10 and preflight.
- **`/readyz` as the load balancer's check** would turn a Redis blip into an outage: D14.
- **Connection budget:** two apps can exceed a small node's backend connections: D16.
- **Deploys cut in-flight turns and confirms** (up to the 60 s widget bound); UI and API ship
  together (ADR 0019); PR 16 documents what happens.
- **No per-business restore:** a whole-cluster restore rolls back every business.
- **Sharded CI** could let a gate pass on a partial report: PR A's completeness check.
- **Unverified platform facts** (facts (C)'s remaining list): each is read on the day; a
  failing one reopens D1.
- **Cost:** only D1 (a) has quoted entry prices; credits elsewhere expire; two apps double the
  app instances; 512 MiB is unmeasured for the API.
- **Disk:** deploy images are built in Actions only (R3).
- **Workload:** five H1s, M1–M9's live runs and M8's and M9's close-outs are already shesha's.

## If deadlines bite (cut in this order)
1. PR 12 (untraced errors: back to a `known_gap` line, D28 (b)).
2. PR 11's purge role and schedule (D13 (c): by hand weekly).
3. PR 10's spend controls and `tool_writes` (move to M11 with D4's paid step; production cannot
   go paid, nor tools go on, without them).
4. PR 3's re-scoring (there are 0 committed live runs today).
5. The restore drill (keep the rollback drill).

Never cut:
- R1 and R2 with D35: no key in GitHub, CI or the repo; agents never deploy, approve or read
  secrets; the `main`-only workflow;
- PR A's fail-closed combining job and its completeness check;
- R4 with the release task's rollback mode; R5: the owner URL never in the API;
- PR 5's deployed-environment refusals (staging at $0, no tools in production) and PR 7's
  preflight;
- R11: synthetic data only, and staging's exposure rules; R12: RLS and the canary on every new
  table;
- D19's limiter before any production stack exists;
- R13: say which tier a claim comes from;
- paid calls are shesha's.

## Packages (rule 11)
The decided options need **no new Python or npm package**. They do bring new **GitHub
Actions** into workflows, which this plan treats as dependencies needing a yes each:
`actions/upload-artifact` and `actions/download-artifact` (GitHub's own, for the shards, PR A;
first use in this repository); under D1 (a), DigitalOcean's documented deploy action is named
and SHA-checked on the day [to verify]. (Under D1 (c), not chosen, AWS's page named
`aws-actions/configure-aws-credentials` and `aws-actions/amazon-ecs-deploy-express-service`;
sofia, read 2026-12-09.) Each is named, its publisher and SHA checked with `gh api` on the day, and
proposed before use. Alternatives that would add packages:

| Choice | Package | Publisher | Benefit |
|---|---|---|---|
| D22 (b) | a YAML parser (for example `pyyaml`) | to verify on PyPI | YAML thresholds; not needed under (a) |
| D27 (b) | `sentry-sdk` | Functional Software, Inc. (Sentry) | hosted error grouping; declined under (a) |
| D1 (d) | Caddy (an image, not a package) | Caddy project | TLS on a VM; not recommended |
