# ADR 0021 — Deploy and CI evals: hosting, environments, the provider key and a regression gate

- **Status:** accepted · 2026-12-09 (D1–D36 decided by shesha, each as recommended with its
  recommended sub-choices; D1 (a) on the plan's conditions; D31's hosting ceiling set by shesha
  on a separate billing account and not recorded; Q4b and Q4c moved to M11:
  `docs/plans/m10-pr-checks.md`, "Decided 2026-12-09 (shesha)"). Drafted the same day by
  maya-tech-lead on `m10/plan` (a2ba2bd) from a sweep of every M10 deferral in the repository
  and from sofia-frontend's, noah-evals' and diego-backend's read-only targets; revised after
  read-only reviews by zara-safety, leo-agents, noah-evals and sofia-frontend (round 2), then
  ananya-rag and kenji-ml (round 3). D1–D36 and R1–R14 refer to that plan, which keeps every
  option and reason. Nothing is built yet.
  Prices and limits below are quotes with their URL and date in the plan's "Facts" section,
  never measurements.

**Context.**
- **The roadmap gives M10** "one-command deploy and a regression gate" (owners sofia-frontend
  and noah-evals; diego-backend builds the production-readiness track); M11 is the pilot with
  real users. Earlier ADRs left M10 these choices: production hosting (0002, 0019), a domain and
  TLS, separate origins for staff and widget as a hard requirement (0019, D12 (b)), staff
  login, idle timeouts and edge limits (0019), the production app-role password and a
  non-superuser owner on managed Postgres (0009), the target's locale and major upgrades
  (0014), Redis as a readiness dependency and the regression gate's shape (0018), purge
  scheduling, `statement_timeout`, Redis auth and TLS, the exporter, `traceresponse` and an
  error tracker (0020, 0007, 0011).
- **The central tension.** Paid model calls are human-only (ADR 0007): agents never pass
  `--live`, the key never sits in the repository, a profile or history. A deployed app that
  answers needs a key on a server, and a paid gate in CI would need one in GitHub, where "any
  user with write access to your repository has read access to all secrets" (GitHub's docs,
  read 2026-12-09). No earlier ADR decides either.
- **Agents act as shesha on GitHub.** They run `gh` with shesha's login, so a required reviewer
  on a GitHub Environment does not stop an agent from starting or approving a deploy, and a branch
  with an edited workflow could reach an environment's secret unless the Environment and the
  workflow accept `main` only.
- **What the code assumes.** Environments are `local`, `test`, `ci` and `production`; production
  refuses fake providers, so a production-valued stack cannot run at $0, and nothing requires
  fake anywhere (the API's paid opt-in, `api_allow_paid_llm`, is only an opt-in). No deployed
  path can register a business or load a knowledge base; owner CLIs and purges accept local,
  test and ci only, and every such refusal reads the caller's own `VECTAPILOT_ENVIRONMENT` (or
  `.env`), not anything stored in the target database. The image carries neither the UI builds nor
  the configuration folders (compose mounts them). The sandbox is the only tool backend, synthetic
  by validation, with a frozen clock. Pools, `statement_timeout` and uvicorn's proxy and shutdown
  settings are defaults. `db_provision.py` still sends a plaintext password; compose pins images by
  tag.
- **What can be measured.** No committed live run exists; support_qa, intents, tool_calls and
  doc_extraction have no eval rows; redteam v0.1 is frozen but 113 of its 139 cases wait on M7's
  H1, and none has been reviewed by a person. Until M7, M5 and M4's H1s and the router, every
  message hands off before any model call.
- **CI.** The `api` job takes about 22–32 minutes (shesha's figure) and is being split into four
  shards and a combining job (decided 2026-12-09, in flight). Three of its gates (canary,
  red-team, parity) read one JUnit file today and the coverage gate reads `.coverage`. A job
  skipped by a condition reports "Success" to required checks (GitHub's docs, read 2026-12-09).
- **Regions.** India plus other countries (Q4); Q4b (which countries) and Q4c (may Indian data,
  health data included, be processed on Anthropic's global or US inference) are open; Voyage's
  API region, data residency and spend limit are unverified since M2 (ADR 0008), and under the
  router every customer message is embedded by Voyage before any Anthropic call. Fly.io,
  Render and Railway have no India region; Google Cloud (Mumbai), AWS (Mumbai) and DigitalOcean
  (Bangalore) do (sofia, read 2026-12-09). DigitalOcean's App Platform routes traffic through
  Cloudflare's global CDN, "a US-based company" (read 2026-12-09), so its edge is not in India.
- **M3's measurement window** still freezes the gateway, its catalog and output path,
  `PROMPT_VERSION`, `answer/prompt.py` and `/v1/answer`.

**Options.**
- Hosting (D1): DigitalOcean App Platform with managed PostgreSQL and Valkey in BLR1; Cloud Run
  with Cloud SQL and Memorystore in asia-south1; ECS Express Mode with RDS and ElastiCache in
  ap-south-1; one VM with Docker Compose; Fly.io, Render or Railway if Singapore is accepted.
- Environments (D3, D5): a new `staging` value that requires fake providers; staging as
  `production` with keys; staging as `ci`. Staging only in M10, or staging and production;
  staging always on, or only while used.
- The key (D4, D26): build the controls in M10 and go paid in M11 after Q4c; go paid on staging
  in M10; never a server key. A key in GitHub for evals: never, or an Environment secret with a
  reviewer.
- Agents and deploys (D35): deny rules in Claude Code's permissions with `main`-only
  Environments, a separate agent token, or a written rule only.
- Origins (D7): two surfaces from one image with a surface setting (two apps on DigitalOcean);
  one service with Host routing; UIs on a static host; a domain bought in M10.
- Migrations and owner (D9, D10): a release task from the same digest with a rollback mode, or
  migrate on start; a dedicated owner role without BYPASSRLS, the provider's admin user, BYPASSRLS
  on purpose, or self-managed Postgres.
- Owner operations (D11): from shesha's machine over a short-lived trusted source, platform
  one-off tasks, links in a job log, or local only.
- Tools (D34): the sandbox on staging and no tools in production until M11, VectaPilot's own
  tables as the system of record, or a real connector.
- The gate (D21–D25): what it blocks (merges only, or merges plus release levels); thresholds in
  JSON or YAML; the regression rule at small n (zero tolerance on hard items plus a paired sign
  test, a fixed drop, or hard items only); where the gates run under the shards; retries or
  none.
- Observability carried from M9 (D27, D28): an external error tracker or an in-house count; an
  OTLP exporter now or after Q4b; `traceresponse` or not.

**Decision** (accepted 2026-12-09; D1–D36 as recommended, with the sub-choices named below).
1. **A $0 regression gate in CI, three tiers** (D21 (a), D23 (a), D24 (a), D25 (a), D26 (a)).
   Tier 0 is deterministic, costs $0 and blocks merges: the existing hard gates, coverage, M3's
   goldens, dataset stage and freeze checks, shard completeness, ratchets on the thresholds file
   and on the gate scripts' own constants, re-scoring of committed live runs, and a check that
   refuses a loosened threshold without a dated decision. Tier 1 is the live runs shesha starts
   from a terminal, ledgered as today; CI only reads their committed folders and never holds a
   key. A baseline-versus-candidate comparison on dev pairs by split unit, fails on any failing
   safety unit, and adds an exact sign test on the discordant units; it amends ADR 0013's and
   ADR 0015's "no p-value" rule for the gate only, never re-gates a refitted router on the dev
   rows it was fitted on, and prints the smallest drop it can detect (D23 (a)).
   Tier 2 is a release check with a `demo` level (Tier 0 only) and a `pilot` level: every hard
   gate measured from a named source, not stale by a per-dataset path map, with no pending
   reason (`pending:M5-H1` included), shesha's review of the red-team safety cases (G, H, J, K)
   recorded outside the frozen files, and every open safety known gap graduated or accepted by
   shesha. The gates run in the sharded `api` job's combining job, which keeps its name (no
   required-check change) and fails closed on a missing, skipped or duplicated shard; the eval
   gate runs as a services-free parallel job whose verdict the combining job requires. A
   versioned `evals/thresholds.json` carries a source, freeze hash and baseline run on every
   entry, fractions or counts only (D22 (a)). The dev comparison gates the test pooled across
   businesses, with per-business discordant counts reported and per-business safety at zero
   tolerance (D23 sub-choice (i)); dev is re-frozen after 4 comparisons, counted by a
   comparisons ledger per dev version (1 − 0.95^4 = 0.185, arithmetic); intents gets no
   fit-free regression split until v0.2. H1 `paired_regression` is shesha's (time-box 2 h) and
   H2 `target_verdict` is Claude's at shesha's request (D33 (a)).
2. **One image, built by CI, deployed by digest** (D5, D9, R3, R4). Code, configuration folders
   and UI builds in one image; CI builds it on every pull request and pushes it by commit SHA on
   `main`; the deploy workflow resolves that digest and never builds; production promotes the
   digest staging smoke-tested. The registry is GHCR as a public package, pushed with
   `GITHUB_TOKEN` on `main` only (D5 (i); making it public is shesha's setting). A release task
   from that digest, holding both database URLs
   job-scoped, runs a database preflight and migrations as the owner before traffic moves; in
   rollback mode it skips `upgrade` and checks every newer migration was marked safe with the
   previous release. The preflight probes text search by behaviour (fixed Hindi, Telugu and
   English strings compared byte for byte), not by a locale string. Migrations are forward-only
   and expand/contract; restores are shesha's, and a major upgrade or a dump and restore needs a
   role that can read FORCE row-level-security tables, never the provider's in-place upgrade.
3. **`staging` beside `production`** (D3 (a), R6). Both are refused by every local-only path,
   with one named exception (the sandbox reset on staging); production's refusals extend to
   both. Staging requires fake providers and refuses the paid opt-in, so it is $0 by
   construction. A deployed database carries its environment's name as its database comment
   (`vectapilot.deployment=<environment>`, written by provisioning as the owner), and every CLI,
   the API and `alembic` refuse a database whose marker differs from their own environment (a
   comment that is not exactly a marker is refused in every environment, never overwritten), so
   a `local` command pointed at staging stops before any write. 2026-12-11 (shesha): the marker
   is the database comment, since a non-superuser owner cannot set a custom parameter (SQLSTATE
   42501, proved by PR 5's S1 test); a session setting can no longer mask it, which closes
   zara's Q7 and N6. Deployed environments ignore
   `.env`, refuse an owner URL in the API's
   environment, refuse DEBUG logs, a log-masking stub and placeholder limits, turn off the API
   docs, and (production) refuse to start on the H1 stub matcher or with any enabled tool.
4. **No model key on a server in M10** (D4 (a)). Spend and write controls are built and off:
   per-business budgets from configuration, a budgeted embedder, per-business `paid_calls` and
   `tool_writes` switches, the paid opt-in as a redeploy-level switch and key deactivation as the
   global one. Production's first paid boot is shesha's step in M11, after Q4c, with the
   guarded widget path, M7's H1 matcher, the budgeted embedder and the H1s, with a dedicated
   workspace whose spend limit is the cap and the key typed by shesha into the platform's secret
   store, and a dedicated Voyage key per environment (with a verified provider spend limit, or a
   written statement that none exists and the budget is the only cap). ADR 0007's and 0008's
   amendments are written now (2026-12-09) and take effect only at that step. Model spend in
   M10 is $0 (D31); Q4b and Q4c wait until M11, and production's first paid boot stays blocked
   on Q4c.
5. **Agents never start, approve or rerun a deploy** (D35 (a) then (b), D8 (a), R2): Claude
   Code deny rules, `main`-only Environments and a `main` condition on every deploy job now, a
   separate agent token later, both shesha's settings; platform command-line tools never logged
   in where agents run.
6. **One India-region stack, staging only in M10** (D1 (a), D2 (a), D5 (a)), on DigitalOcean
   App Platform with Managed PostgreSQL 18 and Managed Valkey in Bangalore (BLR1), on the
   plan's conditions (the remaining [to verify] facts are read on the day; if one fails, D1
   returns to shesha), in a team used only for VectaPilot with a token of the smallest scopes;
   synthetic businesses, fake providers, $0 of model money; running only while shesha uses it, with
   a "do not enter personal information" banner and its hand-offs purged after each use. Each
   business declares its data region. Production's configuration is built and checked, and created
   in M11. The hosting ceiling and budget alert are set by shesha on a separate billing account
   (D31); no number is recorded here.
7. **Separate origins as two surfaces from one image** (D7 (a); two apps per environment on
   DigitalOcean), each mounting one surface's routes; staff keep one-time links with an idle
   timeout (D12 (a)); an in-app limiter keyed by a hashed client IP where the platform has no
   edge limits (D19 (b)).
8. **Operations from shesha's machine** (D11 (a), D13 (a)): owner commands over a short-lived
   trusted source with an append-only `owner_audit` row each, login links never leaving shesha's
   terminal, `export-candidates` refused on deployed stacks; purges scheduled under a narrow
   purge role, never `tool_audit` or `owner_audit`.
9. **No tools in production until M11** (D34 (a)): staging runs the synthetic sandbox; the MCP
   server is neither deployed nor in the image.
10. **Liveness and the deploy gate split** (D14 (a)): `/healthz` for the platform's checks,
    `/readyz` after cutover; the widget's turn bound below the platform's request timeout; Redis
    and Postgres over TLS with a Redis ACL user where the platform allows one, otherwise the
    default user's password and trusted sources (D15); `statement_timeout` by provision on
    deployed databases only, and pools sized under the plan's connection budget (D16 (a)).
    *Amended 2026-12-11 (shesha, S3 of zara's M10 PR 6 review; `docs/plans/m10-pr-checks.md`,
    PR 6):* under D15 every Postgres URL on a deployed environment says `ssl=verify-full`, the
    API's own included (not `require`), with nothing else in its query; PR 14 mounts the
    provider's CA file for the API too.
11. **No external error tracker, exporter later, `traceresponse` declined** (D27 (a)); untraced
    app errors counted in-house per business (D28 (a)).

**Consequences.**
- M10's gate is honest but narrow: it proves plumbing, isolation and that nothing silently
  loosened; it says nothing about answer quality until shesha's live runs exist, and its output
  says so. `pilot` stays blocked at M10's close.
- "Deployed" in M10 means a synthetic, hand-off-only demo on staging that runs only while used;
  any public mention says so. Tools, confirm and the router are unreachable there.
- ADR 0007's rule holds through M10 unchanged; its amendment arrives with the first paid boot.
- Owner operations gain an audit table and a purge role (new migrations, canary entries);
  local, test and ci behaviour is unchanged.
- The team owns a deploy workflow, a preflight and a runbook; the platform owns TLS, backups and
  patching. A long-lived deploy token in a GitHub Environment (under D1 (a)) is the main new
  secret; it cannot be limited to one project, so it reaches every app in its DigitalOcean team,
  hence a dedicated team, minimal scopes and rotation. The Environment's reviewer is a record,
  not a control against agents.
- Two app instances per environment cost a second instance; a whole-cluster restore rolls back
  every business together; the edge under D1 (a) is outside India.
- Amendments, written 2026-12-09: ADR 0007 (D4, D26, D27; its key part takes effect only at
  production's first paid boot in M11), 0008 (D4: the Voyage key on a server, likewise), 0009
  (D9, D10, D11: the owner role, the production password, the database marker), 0011 (D27:
  `traceresponse` declined), 0013 and 0015 (D23: a sign-test verdict on dev, gate only), 0016
  (D17, D34), 0018 (D14, D19, D24; and M9 D22's move of masking at rest to Q4c), 0019 (D1, D7,
  D12, D19), 0020 (D13, D15, D16, D27, D28).
- Retrieval is not measured on a deployed stack in M10: the knowledge base is ingested on
  staging but every turn hands off first; the text-search probe is the only check there, and
  exact search's revisit trigger (ADR 0008) is unmeasured on the target hardware.
- At the datasets' minimum sizes, per-business target verdicts read "no verdict" (fewer than
  10 test items per business) and per-business regression tests can only flag very large
  drops; `pilot` waits for larger datasets, whose counts are shesha's decision.
- No new Python or npm package; new GitHub Actions (GitHub's artifact actions for the shards,
  and the chosen platform's), each pinned by SHA and proposed under rule 11.

**Revisit when:**
- Q4c is answered: production's first paid boot (D4), real customer data, customer
  verification, masking at rest for pending actions and tickets, `tool_audit` retention.
- Q4b names countries: a second regional stack; an OTLP exporter with a backend in that region;
  whether a non-Indian edge is acceptable.
- A real pilot business exists: a custom domain, the response cache for a non-health type,
  prompt caching, the client-side latency beacon, the iframe runtime question.
- A real business names its systems (Q10): tools in production (D34), connectors and their
  secrets, a real clock instead of the sandbox date.
- shesha's first live baselines are committed: Tier 1 entries leave `no_baseline`; the paired
  regression rule gets real pairs; M9 H2's bootstrap gets its work cap.
- A [to verify] platform fact fails on the day (the request timeout, rollback re-running the
  release job, Valkey eviction, the admin user's attributes, a trusted-source entry, token
  scopes, CPU outside requests, a role that can dump and restore FORCE row-level-security
  tables): reopen D1.
- The text-search probe changes, or `datcollversion` differs from the library's version (an OS
  update or a restore onto a new node): rebuild `tsv` before serving.
- Any canary, completeness, loosening or `main`-only red proof passes when it should fail: stop
  and fix it first.

**Amendments to this ADR** (appended; the text above is unchanged; each line points to its PR
in `docs/plans/m10-pr-checks.md`, which keeps the detail and the reviews).
- **2026-12-11 · D15 / PR 6 (#120).** `ssl=verify-full` for the API's own Postgres URL as well,
  outside local, test and ci (shesha): already recorded inline under decision 10, not repeated.
- **2026-12-16 · D7 / PR 9 (#123)**, the team's applied recommendations (PR 9, "Built"):
  `VECTAPILOT_SURFACE` is `widget` or `staff`; unset mounts both, in local, test and ci only, and a
  deployed app without it does not start. The header routes mount on the widget surface, where
  `HEADER_ENVIRONMENTS` still refuses them. The staff app's `public_origin` must equal PR 8's
  `VECTAPILOT_STAFF_PUBLIC_ORIGIN`, the committed template's origin that `staff issue-link`
  uses on a deployed environment.
- **2026-12-16 · D12 / PR 9 (#123).** Staff idle state is a Redis window per session (no
  migration), so the dashboard depends on Redis and fails closed (a typed 503) while Redis is
  down. 30 minutes (`staff_idle_timeout_seconds` = 1,800) is a proposal, not a measurement, set
  explicitly on a deployed environment. **shesha decided 2026-12-16 (zara's should-fix 3): polls
  check and never renew**: the dashboard's automatic reads send `X-VP-Poll`, on which the window
  is only read, so a dashboard left open signs out after the idle timeout.
- **2026-12-16 · D19 (b) / PR 9 (#123).** The limiter's client key is an HMAC of `business_id`
  and the ASGI peer address (IPv6 grouped by its /64) under a random per-process key rotated
  hourly [proposal]; the staff login window is per client and per claimed business (the link's
  prefix). Proxy trust: a deployed app does not start unless `FORWARDED_ALLOW_IPS` (or
  `UVICORN_FORWARDED_ALLOW_IPS`) is set explicitly, never `*` or a network covering every
  address, and not loopback only. The access line writes no client address. Urgent-queue flood
  grouping is deferred (ledger N5, before M11).
- **2026-12-16 · D11 / PR 8 (#122)** (PR 8, "Built"). `owner_audit` is migration 0015
  (append-only by trigger, no grant, RLS forced). The per-environment template
  `deploy/env/<environment>.env` is committed, read from HEAD and holds an allowlist of
  non-secret names (PR 14 widens it). **shesha decided 2026-12-16 (zara's S5): on a deployed
  environment the KB CLI ingests only files inside the repository and byte-identical to HEAD**,
  tighter than the plan's "from shesha's working copy". `staff issue-link` refuses on staging
  until PR 14 writes the staff origin into the template. `--token-sha256` is deferred (no user
  under D11 (a)).
- **2026-12-16 · D21 / D23 / PR 4 (#121), shesha decided (each as recommended; PR 4, "Decided by
  shesha, 2026-12-16").** "No verdict" on a §6 target (below `RATE_MIN_N`) blocks `pilot`, so
  `pilot` waits for larger eval sets (ledger N1); `demo` is unaffected. A committed run with a
  leak exit (4), or convoeval's red-flag exit (3), blocks `pilot` until shesha's dated
  `run:<label>` decision; a later clean run does not clear it.
- **2026-12-22 · D13 (a) / D11 (a) / ledger N10, shesha decided (Q-N10-1 to Q-N10-6, each as
  recommended; section "N10 — m10/m11-hold").** The M11 hold binds the scheduled purge in the
  database, not only in the image: migration 0020 (expand-only, safe with the previous release
  but for one intended difference) adds `m11_hold` and `m11_hold_since` to `business_switches`
  and, on each table the purge role may change, a BEFORE statement trigger that raises
  `SQLSTATE VP011` for that role alone while its business's hold is open, so an older image's
  purge fails for a held business and purges the others (exit 1). shesha decided 2026-12-23
  (zara's B1, as recommended): two AFTER statement triggers per table with the statement's old
  rows (`REFERENCING OLD TABLE`) also raise `VP011` for the purge role when any row it deleted
  or updated belongs to another business than the one set at the statement's end, or that
  business is held, so switching `app.business_id` inside one statement cannot reach a held
  business. `close` checks the retention file at the checkout's HEAD only, never `origin/main`
  (Q2, as recommended). The purge role gains `SELECT` on three columns of
  `business_switches` (its own business's row under RLS) and still writes nothing there. A
  business is held if its retention file or the database says so; on staging and production a
  file-only hold exits 1 until the database hold is opened. D11's owner commands gain
  `owner m11-hold open|close|status` on every environment, an `owner_audit` row for `open` and
  `close`, `close` refused while HEAD's retention file still says open. No cap on a hold's age:
  the purge and `status` report it and the runbook reviews holds past 30 days. The runbook's
  rollback check (§4.4) and PR 14's planned refusal to roll back across an open window stay
  until PR 17's drill has shown the database hold stopping an older image on staging.
- **2026-12-23 · D4 (a) / D17 (a) / D11 (a) / ledger E5, shesha decided (Q-E5-1 to Q-E5-8, each
  as recommended, and zara's review the same day, Q-B1, Q-S1 and Q-S2, each (a); section "E5 —
  m10/global-stop").** The paid opt-in (`api_allow_paid_llm`) is a
  **boot-time setting, not a switch**: decision 4's "the paid opt-in as a redeploy-level switch"
  no longer holds. Production refuses the fake providers, so with the opt-in false production
  does not start at all, and a failed rolling deploy may leave the paid instances serving; it is
  never used to stop production. The switches are three: `paid_calls` and `tool_writes` per
  business, and key deactivation. The **global stop** is those per-business switches set for
  every configured business: `owner paid-calls|tool-writes disable --all-configured`, over the
  corpus manifests (never the `businesses` table, which FORCE RLS hides from a deployed owner),
  one owner transaction and one `owner_audit` row per business (D11 (a): owner-run, audited per
  business, every environment), a failure reported and the loop continued, the verdict last.
  No migration and no API change: the switch rows hold across a rollback (every image since PR
  10 reads them); coverage is the manifests the stop was run with, so the runbook runs it from
  `main` and, when the deployed SHA differs (always during or after a rollback), from a checkout
  of that SHA too, the union being the list (zara's S1, Q-S1 (a)). Resume is per business only,
  from the first run's printout; `enable --all-configured` is refused. A run in which no
  configured business is registered stopped nothing: `NOTHING STOPPED`, exit 1 (zara's B1,
  Q-B1 (a)). Each connection and statement of the stop is bounded, each business's transaction
  sets a lock and a statement timeout, and each business's line is printed as it finishes
  (zara's S2, Q-S2 (a); the values are proposals). The runbook forbids `business register` while stopped (a new
  business starts enabled). The 30 s switch cache stays [proposal]: a paid call may start up to
  about 90 s after the stop (30 s cache plus the 60 s turn bound: arithmetic, not measured). The
  stop ladder is the global stop, then key deactivation, then the platform. A three-part drill:
  the command on staging in PR 17, the API's half on staging once M7's H1 exists, and one check
  at production's first paid boot (M11).
- **2026-12-24 · D19 (b) / D13 / PR 14b, shesha decided (each as recommended, after zara's
  read-only review of 14b; plan section "PR 14", round 4).** Proxy trust is **narrow**, not only
  "never every address": each `FORWARDED_ALLOW_IPS` network is parsed strictly as uvicorn parses
  it, none is wider than an IPv4 /16 or an IPv6 /48, and all of them together hold fewer
  addresses than an IPv4 /8 or an IPv6 /32 (bounds [proposal]; `0.0.0.0/1,128.0.0.0/1` was
  accepted before); and a deployed API refuses a second uvicorn worker [proposal]. The deployed
  web services carry no platform `run_command`: they run the image's exec-form CMD, so uvicorn
  receives SIGTERM itself. The plan's settings check reads HEAD's committed database CA PEM
  (path [proposal]) as `PGSSLROOTCERT`. The scheduled purge's exit 1 is caught on staging by a
  weekly runbook check; an automatic alert is required before production and decided then.
