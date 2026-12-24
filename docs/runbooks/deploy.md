# Runbook — deploy, roll back, restore and operate VectaPilot

> **Status: draft, 2026-12-17 (sofia; zara's review applied the same day: 3 blockers, 10
> should-fixes, 9 nits; diego reviews).** Written before PR 14 (the deploy
> workflow) by shesha's decision. PR 14 waits on shesha's D35 deny rules. Every step that needs
> PR 14's workflow is a marked placeholder (`> After PR 14: …`). Nothing in a placeholder is a
> command you can run today. PR 16 is finished when PR 14 has merged and every placeholder is
> filled from the real workflow.
>
> Sources: `docs/plans/m10-pr-checks.md` (M10's plan; D1–D36, R1–R14), ADR 0021, ADR 0009,
> ADR 0014, ADR 0019, ADR 0020, the migrations' own notes, and each command's own docstring and
> argument parser (checked on `main` at 76894de).

Tags used here, as in the plan:
- **[proposal]**: a suggestion. It applies unless shesha or a review changes it.
- **[to verify]**: not read yet. Read it on the day, from the provider's own docs or console,
  before you rely on it (rule 7). No DigitalOcean fact in this file is "known".
- **[recommendation, not decided]**: a teammate's advice that shesha has not decided yet.
- **`> After PR 14:`**: a placeholder for PR 14's workflow, platform spec or Make targets.

No number in this file is a measurement (rule 3). Every limit and timeout is a proposal or a
quote, and is labelled as one.

---

## 1. Roles and rules (read this first)

- **Every deploy, rollback, restore and owner command on staging or production is shesha's.**
  No teammate (agent) runs one, on any environment that is not local, test or ci.
- **Agents never start, approve or rerun a deploy** (D35, R2). Agents run `gh` with shesha's
  login, so a reviewer on a GitHub Environment does not stop them. D35 (a)'s settings are
  shesha's: Claude Code deny rules (`gh workflow run*`, `gh run rerun*`,
  `gh api *pending_deployments*`, `gh api *environments*`, `make deploy*`, `make rollback*`),
  GitHub Environments that accept `main` only, and a `main` condition on every deploy job.
  **The deny rules are a fence against mistakes, not against an agent acting as shesha.** They
  match command prefixes, and GitHub API calls outside the patterns can still deploy:
  - a POST to `…/actions/workflows/deploy.yml/dispatches` with `ref: main`;
  - a GraphQL mutation that approves a pending deployment (`approveDeployments`; the name is
    [to verify] in GitHub's GraphQL reference);
  - `gh` called by its full path, or `gh auth token` piped into `curl`, gets past prefix rules too.

  **Done 2026-12-23** (shesha, D35 (a)): the deny rules in `~/.claude/settings.json` are D35
  (a)'s six patterns plus zara's seven: `gh pr merge *`, `gh api *pulls/*/merge*`, `gh api
  *actions/runs/*/rerun*`, `gh api *packages*`, `gh api *dispatches*`, `gh api graphql*` and
  `gh auth token*`. None of them closes the gap fully.
  **Decided 2026-12-23 (shesha, D-l):** D35 (b), a separate agent token without Actions write,
  Workflows write or environment access, must exist **before shesha stores the DigitalOcean token
  as an Environment secret**. It no longer blocks PR 14's merges: a merged workflow can deploy
  nothing until that secret exists.
  Agents may write the workflow, scripts, tests and this runbook. They may also run the
  repository-only dry run, `make plan-deploy ENV=…` (built in PR 14a; the deny rule `make
  deploy*` would have matched its first name, `deploy-plan`).
- **Running the smoke against a deployed host is the workflow's or shesha's, never an agent's.**
- **Platform command-line tools (`doctl`) are never logged in on a machine or shell where an
  agent runs** (R2). The same goes for the owner URL and every provider key.
- **No model key on a server in M10** (D4 (a)). Staging refuses to start if a paid provider, the
  paid opt-in or a model key is even present (PR 5). Production's first paid boot is shesha's own
  step in M11, after Q4c.
- **Staging is synthetic, costs $0 in model money, and runs only while it is in use** (D5 (a),
  R11). Only fictional businesses run there, it shows a "demo: do not enter personal information"
  banner, it is unlisted and `noindex`, and it is paused or destroyed after each demo or drill
  (destroying is the real purge: section 15).
  Staging is public, so anyone could still type real personal data into its widget. R11 is a
  rule for us, not a guarantee.
- **Rotate first.** If you think a secret may have leaked, follow section 9's leak order before
  you investigate.
- **Never `alembic downgrade` on a deployed database** (R4). Migration 0012's downgrade drops the
  trace store. A rollback runs the release task in rollback mode instead (section 4).

## 2. Words used here

| Word | Meaning |
|---|---|
| **staging / production** | the two deployed environments (`DEPLOYED_ENVIRONMENTS`). Only staging is created in M10 |
| **owner URL** | `VECTAPILOT_MIGRATION_DATABASE_URL`, the `vectapilot` owner role. It lives only in the release task and in shesha's terminal, never in the API (R5) |
| **app URL** | `VECTAPILOT_DATABASE_URL`, the `vectapilot_app` role the API uses, always under row-level security |
| **purge URL** | `VECTAPILOT_PURGE_DATABASE_URL`, the narrow `vectapilot_purge` role of the scheduled purge (migrations 0017, 0018, 0019) |
| **marker** | the database comment `vectapilot.deployment=<environment>`, written by provisioning. Every CLI, the API and `alembic` refuse a database marked for another environment (PR 5) |
| **release task** | the job that runs before traffic moves: preflight, migrations, provisioning (PR 14) |
| **preflight** | `python -m vectapilot_api.deploy preflight`, the owner's read-only check of a target database (PR 7) |
| **digest** | the image's `sha256:` id. One digest goes from CI to staging to production (R3) |

## 3. Before any command against a deployed database

Every owner command, knowledge-base command and by-hand purge on staging follows the same
pattern (D11 (a)):

1. Use a terminal where no agent runs (no Claude Code, no Cursor).
2. Allow your own address on the managed database for a short time (a "trusted source"
   [to verify on the day: whether a short-lived entry is possible]). Remove it afterwards.
3. Work from a checkout of the deployed commit, in `apps/api/`. The knowledge-base commands read
   the template and the corpus from HEAD, so HEAD decides what they do.
4. Turn off shell history, TLS key logging and the TLS variables that could change what a TLS
   client trusts or which versions it allows, set the target and the provider's CA file
   (public, not a secret), then build the URL in the shell. The password is **pasted from the
   secret store, never typed**, and never goes into a file, an editor, Notes, a profile or
   history (macOS zsh):

   ```sh
   unset HISTFILE SSLKEYLOGFILE SSL_CERT_FILE SSL_CERT_DIR OPENSSL_CONF PGSSLCRL PGSSLMINPROTOCOLVERSION PGSSLMAXPROTOCOLVERSION
                                                # no history file; no TLS key log, planted CA, OpenSSL config or TLS version change
   export VECTAPILOT_ENVIRONMENT=staging        # the target: the marker must agree
   export VECTAPILOT_OWNER_ACTOR=<your-slug>    # self-asserted, never an e-mail; not "local"
   export PGSSLROOTCERT=/absolute/path/to/the-providers-ca.crt   # [to verify: where to download it]
   export VECTAPILOT_DATABASE_CA_SHA256="$(git show HEAD:deploy/env/staging.env | sed -n 's/^VECTAPILOT_DATABASE_CA_SHA256=//p')"
                                                # the pin, from the committed template (ledger N11)
   read -rs "PW?owner password (paste): "; echo
   export VECTAPILOT_MIGRATION_DATABASE_URL="postgresql+asyncpg://vectapilot:${PW}@<host>:<port>/vectapilot?ssl=verify-full"
   unset PW
   pbcopy < /dev/null                           # clear the clipboard
   ```

   The commands refuse these before connecting to a staging or production database or Redis
   (ledger N8): the database's TLS refuses `SSLKEYLOGFILE`, `PGSSLCRL`,
   `PGSSLMINPROTOCOLVERSION`, `PGSSLMAXPROTOCOLVERSION` and `OPENSSL_CONF`, Redis' TLS (the API,
   `cache purge`) `SSLKEYLOGFILE`, `SSL_CERT_FILE`, `SSL_CERT_DIR` and `OPENSSL_CONF`. The `unset`
   stays as defence in depth, because not every TLS client checks them: on Linux (PR 14's
   runner) the deploy smoke's HTTPS client trusts a CA named by `SSL_CERT_FILE`/`SSL_CERT_DIR`
   through truststore (and reads `OPENSSL_CONF`'s settings); it never writes a key log. Since
   ledger N12 the smoke refuses those three itself on any `--environment` but local, test and ci
   (exit 2).
   `PGSSLROOTCERT` is set on purpose: it is the trust anchor, so it is **required and pinned**
   (ledger N11). Outside local, test and ci every command and the API refuse to connect unless
   `PGSSLROOTCERT` is an absolute path (unset or empty, asyncpg would quietly load
   `~/.postgresql/root.crt` instead; `system` or `~/…` are not special words to asyncpg) to a
   regular file (never a symbolic link, and writable by neither its group nor others:
   `chmod 644` or `600` it after the download) of PEM certificates only, and **every**
   certificate in it has the SHA-256 fingerprint `VECTAPILOT_DATABASE_CA_SHA256` names. Take the
   pin from the committed template as above, never type it from somewhere else: the point of the
   pin is that a CA file you did not mean to use is refused. Compare the downloaded file with it
   once, before the first command (`match` printed, or stop):

   ```sh
   [ "$(openssl x509 -in "$PGSSLROOTCERT" -noout -fingerprint -sha256 | cut -d= -f2 | tr -d : | tr A-F a-f)" = "$VECTAPILOT_DATABASE_CA_SHA256" ] && echo match
   ```

   (`openssl x509` reads the first certificate only; a file with more than one is refused unless
   each is the pinned one.) While the template's value is still empty, every deployed command
   refuses: fill it first (section 17).

   The URL must name the database's host (zara's S1 on N11): a URL without one, such as
   `…@/vectapilot?ssl=verify-full`, is refused outside local, test and ci, because asyncpg then
   reads `PGHOST` or tries Unix sockets (`/run/postgresql`, `/tmp`, …), which never start TLS,
   so neither `verify-full` nor the pin would apply. With a host in the URL, asyncpg never
   reads `PGHOST`.

   Check also that nothing sits at `~/.postgresql/root.crl` (`ls -la ~/.postgresql/` shows
   it): with `PGSSLCRL` unset asyncpg loads that file as if `PGSSLCRL` named it, so its
   certificates would become trusted CAs. The commands refuse it before connecting to a
   staging or production database (ledger N13); move it out of `~/.postgresql` for the session.
   The other way round (ledger N14): a shell that says `local`, or names no environment, accepts
   only `redis://` to 127.0.0.1, localhost, `redis` or `redis-cache`, so it never *names* a
   deployed host. A local forward to the deployed Valkey (`socat`, `ssh -L`, `stunnel`) bypasses
   every check: never use one; a purge against staging runs with `VECTAPILOT_ENVIRONMENT=staging`
   and its `rediss://` URL.

   **The URL shape is exact:** `postgresql+asyncpg://<role>:<password>@<host>:<port>/vectapilot?ssl=verify-full`.
   The console's own connection string (`postgresql://…?sslmode=require`) is refused: only
   `ssl=verify-full` may appear in the query (PR 6). The roles are `vectapilot` (owner),
   `vectapilot_app` (app) and `vectapilot_purge` (purge). A password with characters such as
   `@`, `/`, `:` or `?` breaks the URL: generate URL-safe passwords [proposal], or percent-encode
   them. Every later `read -rs` in this runbook follows the same pattern.
5. Remove the trusted-source entry, then close the terminal.

**If a local database ever gets a staging marker** (PR 5, zara N2): every local command then
refuses it. Clear it as the owner with `COMMENT ON DATABASE vectapilot IS NULL`. Never use
`make reset-db` for this. Since PR 6, a shell that says `staging` must use `verify-full`, so this
is now unlikely against a local server without TLS.

## 4. Deploy and roll back

### 4.1 Before a deploy

- [ ] The SHA is on `main`, and `main`'s CI run for it is green (the four required checks plus
  `deploy image (build, contents)` once it is required).
- [ ] **Release check, `demo` level** (PR 4), from a clean, full-history checkout of that SHA:

  ```sh
  uv run python -m vectapilot_api.evalgate release --level demo --environment staging
  ```

  `--environment` is required (staging or production; missing or anything else exits 2): it
  names whose committed template's database CA pin is checked (ledger N11, zara's S2), so an
  unpinned `production.env` never blocks a staging release. Last line
  `release check: passed (demo)`. Exit 0 passed · 1 blocked · 2 unreadable or refused.
  It refuses to run if any provider key is set in the shell, even an empty one. `demo` checks
  the $0 tier only and cannot see CI's test gates. The deploy checks those for the SHA. `pilot`
  is blocked in M10, and that is the honest state.
- [ ] Every migration since the deployed release says "safe with the previous release: yes" in
  its PR (R4). A "no" needs a two-step release (expand first, contract later).
- [ ] The trusted-source and secret-store entries the release task needs exist (shesha's
  settings).
- [ ] For production only (M11): the digest has a passed staging smoke run, and a point-in-time
  recovery timestamp is recorded first (on-demand backups [to verify]).

> After PR 14: what the repository-only dry run's report shows. Built in PR 14a: `make
> plan-deploy ENV=…` (agents may run it), with the code's alembic head, the migration chain, the
> "safe with the previous release" lines, `Settings` against the committed template and the
> refusal table; and since PR 14b the rendered platform spec (below). Its last line is `deploy
> plan: passed (<environment>)` or `deploy plan: REFUSED (<n> reasons)`. Commit or stash first: a
> tracked file that differs from HEAD is a reason, since the checks' own code runs from the
> working tree.

**The platform spec (built in PR 14b).** The two DigitalOcean apps are configuration as code,
rendered by `vectapilot_api.deploy.appspec` from two committed files: `deploy/env/staging.env`
(the `VECTAPILOT_` settings) and `deploy/spec/staging.facts.toml` (platform choices, and
`FORWARDED_ALLOW_IPS`, `PGSSLROOTCERT` and `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN`, D-c (a)). The
rendering is committed as `deploy/spec/staging.spec.json` (JSON, the body DigitalOcean's API
takes), and `make plan-deploy` refuses when it is not the rendering of HEAD's two files. After
editing either file:

```sh
cd apps/api && uv run python -m vectapilot_api.deploy spec --environment staging --write
git add ../../deploy/env/staging.env ../../deploy/spec/   # commit the inputs and the golden together
```

`deploy spec` also prints each static check the new rendering fails as `deploy spec: warning: …`
on stderr (it still writes the file; `make plan-deploy` then refuses it), so fix the input before
committing.

What the spec says: two apps, `vectapilot-staging-widget` (the `api` service, the PRE_DEPLOY
`release` job and the scheduled `purge` job) and `vectapilot-staging-staff` (the `api` service
only); region `blr`; the image by `sha256:` digest only (the golden holds a placeholder that PR
14d replaces with CI's recorded digest); the services carry **no `run_command`**: they run the
image's own exec-form CMD, so uvicorn receives the platform's SIGTERM itself and in-flight turns
can finish (Q3 (a), 2026-12-24); every variable component-scoped (no app-level variable, no
database binding); secrets as empty slots (9.2); `/healthz` for both health checks; each app's
`VECTAPILOT_PUBLIC_ORIGIN` is DigitalOcean's `${APP_URL}` [to verify on the day: exactly
`https://<host>`]. A value written `""` in the facts file is [to verify on the day] and keeps the
plan refused until shesha fills it (section 17): never type a guess to make it pass.
`FORWARDED_ALLOW_IPS` must also be narrow (Q1 (a), `proxy.py`): no IPv4 network wider than /16,
no IPv6 network wider than /48, all together less than an IPv4 /8 or an IPv6 /32, each network
written without host bits (`10.0.0.0/16`, never `10.0.0.1/16`).

**The database CA file on the day** (Q4 (a), D-h (b)(i)): commit the provider's CA certificate as
`deploy/spec/staging.database-ca.pem` [proposal path] together with its pin in
`deploy/env/staging.env`, and add one line to `apps/api/Dockerfile.deploy`'s last stage:
`COPY --chmod=0444 deploy/spec/staging.database-ca.pem /app/certs/database-ca.pem`. The root
`.gitignore` (`*.pem`) and `.dockerignore` (`**/*.pem`) ignore it, so each needs a narrow
exception for exactly that path (a reviewed change, never a wildcard). `make plan-deploy` then
copies HEAD's PEM to a read-only temporary file and the API's own startup rule checks the pin
against it; until both are committed it refuses, naming the missing file and the missing line.

### 4.2 The deploy itself

> After PR 14: the deploy command (the plan names `make deploy ENV=staging|production [SHA=…]`,
> wrapping `gh workflow run` and `gh run watch` on `main`; not built yet), the GitHub Environment
> approval step, and the order the workflow uses: the app that holds the release task first, then
> the other surface's app.

What the release task does on every deploy, from the plan (D9 (a), PR 7's decisions). In the
spec it is the widget app's PRE_DEPLOY job `release`, running `python -P -m
vectapilot_api.deploy release --mode deploy` (or `--mode rollback`) [proposal, accepted 2026-12-24:
the command PR 14c builds; until then the plan refuses; `-P` keeps the working directory off
Python's import path], with the owner's, the app's and the purge role's URLs as its own slots,
and `VECTAPILOT_APP_CONNECTION_LIMIT`, the embedding settings and the corpus folder:

1. **Preflight before the upgrade**: `deploy preflight` (deploy mode). On a first deploy, pending
   items are allowed.
2. `alembic upgrade head`, then `vectapilot-db-provision` (the app and purge roles' passwords as
   SCRAM verifiers, their limits, the marker). On a deployed database its one line ends
   `; database marked`: `vectapilot_app: login enabled, password set; vectapilot_purge: login
   enabled, password set; database marked`. The release task checks for that ending (PR 5, N3).
3. **Preflight again, `--after-migrate`**: nothing pending, the database at the image's head,
   the marker present.

The preflight runs **twice on every deploy**, not only the first time. Its first line is
`preflight: <environment>, mode <mode>` (plus `, after migrate`), then one line per finding, then
the status line, which decides (not the exit code alone):
`preflight passed: <n> miss(es), <n> warning(s), <n> pending` or
`preflight refused: <n> miss(es), …`, with `; run again with --after-migrate after the upgrade`
while anything is pending. A refusal before connecting reads `preflight refused: <reason>`, and a
database error `preflight failed, nothing changed: <type and SQLSTATE>`. Exit 0 no miss · 1 a
miss, refused or failed · 2 bad arguments. Its lines name checks, roles, tables, configs and
revisions, never a URL. It checks: server major 18; installed pgvector at least 0.8.2 [proposal]; the
text-search configs from the code's language map; `UTF8`; the owner is not a superuser, has no
BYPASSRLS, can create roles and owns the database; the app role has neither SUPERUSER nor
BYPASSRLS; FORCE row-level security on every table with `business_id`; the alembic revision
against the image's history; the marker; the text-search probe (fixed Hindi, Telugu and English
strings compared byte for byte); and a per-business count of chunks under another embedding model
(fails production, warns on staging [proposal]).

A failure in the release task stops the deploy **before traffic moves**. A failed pre-deploy job
"blocks deployment" (DigitalOcean quote in the plan, facts (C); [to verify on the day]).

If a first deploy's provisioning failed after the upgrade, shesha provisions by hand (PR 7's
decision), from section 3's terminal, with the app and purge URLs built the same way (both are
required on a deployed database). Then run the preflight's second pass by hand:

```sh
read -rs "PW?app password (paste): "; echo
export VECTAPILOT_DATABASE_URL="postgresql+asyncpg://vectapilot_app:${PW}@<host>:<port>/vectapilot?ssl=verify-full"
read -rs "PW?purge password (paste): "; echo
export VECTAPILOT_PURGE_DATABASE_URL="postgresql+asyncpg://vectapilot_purge:${PW}@<host>:<port>/vectapilot?ssl=verify-full"
unset PW; pbcopy < /dev/null
export VECTAPILOT_APP_CONNECTION_LIMIT=<the spec's value>   # required on a deployed database
uv run vectapilot-db-provision                               # must end "; database marked"
# the preflight reads the template's embedding settings and the corpus folder (section 10.4, step 5)
uv run python -m vectapilot_api.deploy preflight --after-migrate   # must say "preflight passed"
```

### 4.3 After a deploy: the smoke run

The platform moves traffic once its own health check (`/healthz`) passes [to verify: how App
Platform decides cutover]. The checks below run
**after cutover**, so a failure leads to a rollback; it does not hold traffic back (D14 (a)).

1. `/readyz` answers (Postgres and Redis; its result is cached for 5 s per process [proposal]).
2. **The deploy smoke** (PR 15; $0, no model call, no database or secret):

   ```sh
   uv run python -m vectapilot_api.smoke run --environment staging \
     --widget-origin https://<widget app host> --staff-origin https://<staff app host> \
     --business <id> --business <id> [--summary FILE]
   ```

   Last line `deploy smoke: passed (staging)` or `deploy smoke: FAILED (<n> checks)`.
   Exit **0** passed · **1** failed · **2** refused or cannot run. Nothing is printed until every
   check has finished.

> After PR 14: where the smoke runs (the plan puts it in the workflow's verify step, from a
> checkout of the deployed SHA, with the two apps' default hostnames and `--summary
> "$GITHUB_STEP_SUMMARY"`), and how exit 1 starts the rollback.

What to know about the smoke:
- While M7's H1 is pending it passes **because the red-flag screen fails closed**, and it says
  so. That is not red-flag recall (R13).
- It always prints: "zero unconfirmed writes: not shown on any deployed stack; tools and confirm
  unreachable on staging".
- It creates real sessions and **urgent hand-offs** on staging, one per business.
- A re-run within 60 s fails, because the last run's client window is still open. The hourly key
  rotation can also reset a window mid-run (a false FAIL: run it again after a minute).
- It **refuses production by a rule in code** (the plan's ledger N9, built 2026-12-17): the
  smoke runs only on local, test, ci and staging, and `--environment production` stops with
  exit 2 and a fixed line naming ledger N9, before any request and whether or not
  `deploy/env/production.env` exists. Before that change it refused production only because no
  production template existed. Running it on production needs that ledger row changed first.
- It needs at least two businesses, and every business must be a health business while H1 is
  pending (a non-health business hands off at `high`, not `urgent`, so the check fails).

**zara's recommendations for the exit codes and the smoke [recommendation, not decided]:**
- exit 2 stops and alerts, without a rollback, and is recorded as "smoke: cannot run", never as
  "verified";
- a production promotion needs a staging run with exit 0 on the same SHA;
- (withdrawn by zara, 2026-12-17: "staging's smoke hand-offs are purged after each deploy".) The
  smoke's hand-offs hold only the committed platform phrase, carry no personal data and need no
  purge for R11;
- production refuses the smoke until shesha decides (it would queue fake urgent hand-offs for
  real staff and use up real customers' windows);
- no baseline for `leaks.deploy-smoke` until a real staging run;
- keep the 5 s `/readyz` cache.

> After PR 14: the GitHub Deployments record (environment, SHA, digest, alembic head, time,
> actor) and the run summary. This is the deploy ledger: never a bot commit, never an artifact
> that expires.

### 4.4 Roll back

> After PR 14: the rollback command (the plan names `make rollback ENV=… TO=<sha>`, which runs the
> workflow with `mode=rollback`; not built yet), and how it finds the target digest (from the
> Deployments record only, never from a SHA tag or an expiring artifact).

What rollback mode will do, as the plan designs it (sofia B1, R4; planned, not built):
- If the database's revision is newer than the target image knows, **no `upgrade` will run**. It
  will check that every migration since the target's head was marked "safe with the previous
  release: yes", then run only preflight (`--mode rollback`, which exists today: the database
  must be at or ahead of the image's head) and provisioning.
- It will never run `alembic downgrade`.
- A rollback across a migration not marked safe will be refused. Then the way out is a fix
  forward (a new release), not a downgrade.
- Both apps will roll back together.
- Whether the platform re-runs its pre-deploy job on a rollback is [to verify].

**Before a rollback, or a deploy of an older SHA: the database CA pin** (ledger N17, zara's S3 on
N11; for PR 14). The pin lives in the committed template, so an older SHA can carry an older
pin, or an empty one. Compare the two before rolling back:

```sh
git show <target sha>:deploy/env/staging.env | grep '^VECTAPILOT_DATABASE_CA_SHA256='
git show origin/main:deploy/env/staging.env | grep '^VECTAPILOT_DATABASE_CA_SHA256='
```

If they differ, the rolled-back stack refuses every database connection (an old or empty pin
against today's CA file) unless the rollback renders the pin from `main`'s template, as N6 does
for `kb reindex` [proposal for PR 14: N17 decides which; until then, stop and ask shesha]. A
target SHA from before N11 has no pin at all and so cannot connect to a deployed database:
roll forward instead.

**Before a rollback, or a deploy of an older SHA, while any M11 window is open** (zara B3): the
retention file's hold lives in the image (section 8.3), so an older image can close a window by
accident. Since ledger N10 (migration 0020) the binding hold lives in the database too, and an
older image's purge fails for a held business there (`SQLSTATE VP011`) instead of deleting its
rows. **Keep the steps below anyway** until PR 17's rollback drill has shown the database hold
stopping an older image on staging (shesha 2026-12-22, Q-N10-6 (a)); then they become a warning.
0. Every open window must be open in the database too. For each configured business:

   ```sh
   uv run python -m vectapilot_api.owner m11-hold status --business <id>
   ```

   It prints `database hold open since <date> (<n> days)` or `closed`, then the retention file at
   HEAD. A line `held by the retention file only` means the database hold was never opened: run
   `owner m11-hold open --business <id>` (section 6) **before** the rollback.
1. For each business, compare the target SHA's retention file with the deployed one:

   ```sh
   git show <target sha>:data/retention/businesses/<id>.json
   git show <deployed sha>:data/retention/businesses/<id>.json
   ```

2. If the target says `"m11_window_open": false` where the deployed one says `true`, **suspend
   the purge schedule first**. (A target with no file at all for a configured business makes the
   purge refuse, which fails closed.) Then roll back, and resume the schedule only once
   a deploy with the window open is live again.

> After PR 14: how to suspend and resume the purge schedule; the plan adds "a rollback that closes
> an open window" to PR 14's refusal table [proposal]. That refusal stays until PR 17's drill has
> proved the database hold on staging (Q-N10-6 (a)), then it becomes a warning.

**The rollback drill** (PR 17, D20): deploy N+1 with an expand-only migration, then roll back to
N, on staging. Time it and record the date, commit and platform in the M10 note. It is a plumbing
measurement on one platform, and is labelled so. It also proves the database hold (ledger N10)
[proposal]: with N+1 carrying 0020, `owner m11-hold open` for one synthetic business, roll back
to N, run the purge job once by hand as the purge role: the held business must read
`failed, rolled back: ... (SQLSTATE VP011)`, the other `purged`, the held business's row counts
unchanged (section 10.5); then roll forward and `owner m11-hold close`.

### 4.5 Migrations and locks at M11's size

- Migrations are forward-only and expand/contract (R4). Each migration PR states "safe with the
  previous release: yes/no". The statement covers the shape of `pending_actions.arguments` and
  any `tools.json` change too, because an action proposed under release N may be confirmed
  under N+1.
- A data migration (backfill) must run per business or refuse. Under FORCE row-level security a
  NOBYPASSRLS owner sees no rows without a business set, so a plain `UPDATE` changes nothing and
  says nothing (migration 0005's notes; `tests/test_migrations.py`).
- **Locks (ledger A13).** 0004 builds a unique index and 0005 rewrites `chunks` under an
  exclusive lock. Both notes say "fine at pilot size; revisit for a live deployment". 0019 (ledger
  N5) adds a nullable column (no rewrite) whose CHECK Postgres verifies over every existing row
  (a scan) under `handoffs`' ACCESS EXCLUSIVE lock, then builds one index for the queue's
  arrival-order fallback (`handoffs_queue_arrival`, N5's cost redesign; not `CONCURRENTLY`).
  **That lock is held until the migration commits, through the index build, so reads block too**
  (zara's re-review N5): the staff queue, the widget's polls and every hand-off store wait for
  the whole migration, and a hand-off stored past `handoff_store_timeout_seconds` (2 s) is
  `queued: false` with no row (the customer still sees the guidance; zara N4). 0019 waits at
  most 2 s for that lock (`SET LOCAL lock_timeout`, [proposal]) and fails instead, rolling the
  whole run back (all steps are one transaction): run it again when the table is quiet, rather
  than queue every reader behind a long one. A fresh staging database has no rows to lock, so
  M10 changes nothing. Before M11's real data: review each new migration for a table rewrite or
  an index build, and decide then how long a write block is acceptable [proposal: an M11
  decision].
- 0020 (ledger N10) waits at most 2 s for **every** lock it takes (`SET LOCAL lock_timeout =
  '2s'` for the whole upgrade, zara S1): first its three triggers on each of the purge's eight
  tables (each CREATE TRIGGER locks its table against writes), then `owner_audit`'s CHECK, and
  last the two columns on `business_switches` (a constant default: no rewrite) with two CHECKs
  that scan its rows (one per business) under its ACCESS EXCLUSIVE lock. Taking that lock last
  keeps the confirm's and the budget's reads of `business_switches` blocked only from there to
  the commit. Every lock is held until the commit. A timeout rolls the whole run back: run it
  again when the tables are quiet. The triggers' locks are another reason never to migrate
  during a purge.
- **Never migrate while the scheduled purge runs** (8.2; zara's re-review N5). The purge writes
  `handoffs` in one transaction per business, holding its table lock until that commits; a
  migration's ACCESS EXCLUSIVE lock waits behind it (0019 fails after 2 s), and while it waits
  every later reader and writer of the table waits behind the migration. Check that no purge run is in progress
  (the schedule, and its last log line) before the release task migrates.

## 5. Deploys and in-flight work

What happens to work in flight when a deploy replaces the app's processes (leo m2; ADR 0016's W5
and W9):
- **A customer turn cut by SIGTERM** hands off or fails for that one request. Each route fails
  closed per request with typed errors. The widget's turn is bounded by
  `widget_turn_bound_seconds` (60 s by default), which must stay below the platform's request
  timeout [to verify: DigitalOcean documents none; community threads report 100 s].
- **A confirm cut before COMMIT** writes nothing. **A confirm cut after COMMIT** answers
  `outcome_unknown`, and a retry returns the stored result (W9). Idempotency lives in Postgres,
  so it holds across instances.
- **An action proposed under release N may be confirmed under N+1** within its lifetime
  (`action_lifetime_seconds`, 900 by default). It is validated again (W5), which is why R4's
  "safe with the previous release" covers the arguments' shape.
- **The UI ships with the API** (ADR 0019). A widget page loaded before the deploy talks to the
  new API afterwards.
- **Reload open dashboard tabs after a deploy or a rollback that changes the queue's cursor**
  (zara N5 on ledger N5; 0019 moved it from `v2` to `v3`). A tab from the other version cannot
  read any page with a `next_cursor` (more than 50 items: exactly during a flood) until it is
  reloaded: its cursor is the typed 422, and the reload starts again from page 1.
- **Sessions survive** (they are rows in Postgres), and so do staff idle windows (Redis).
- **The limiter's client windows reset**: their key is random per process, so new processes start
  fresh windows.
- In M10 on staging, tools and confirm are unreachable: both sample businesses are health
  businesses and the router is off, so every turn hands off as `safety_floor_off` before any
  tool.

**From the spec (PR 14b; [proposal] values, not measurements):** `drain_seconds` 15 (new
requests drain away before SIGTERM), `UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN` 65 (the widget's 60 s
turn bound plus its 5 s client margin, so a turn in flight at SIGTERM can still answer), and
`grace_period_seconds` 90 (65 plus a 10 s reserve for the app's own shutdown must fit under it;
the plan checks both). How many instances the platform replaces at a time is [to verify on the
day]. During a rolling deploy old and new instances overlap. The app role's `CONNECTION LIMIT` (the budget
> plus 2, PR 6) then refuses the extra connections before the server's `max_connections` is
> reached.

## 6. Owner commands per environment (D11)

Run them from section 3's terminal, in `apps/api/`. Each owner command writes one
`owner_audit` row (append-only). Exit codes, unless a row says otherwise: 0 done · 1 refused or
failed · 2 invalid arguments. A refusal names settings, never values (R7).

| Command | local, test, ci | staging | production | Role |
|---|---|---|---|---|
| `owner business register` | yes | yes | yes | owner |
| `owner paid-calls\|tool-writes enable\|disable --business <id>` | yes | yes | yes | owner |
| `owner paid-calls\|tool-writes disable --all-configured` (the global stop: every business of the corpus manifests, a row each; exit 0 every business stopped and at least one registered · 1 refused, any not stopped (`INCOMPLETE`) or none registered (`NOTHING STOPPED`) · 2 invalid arguments, `enable --all-configured` included) | yes | yes | yes | owner (section 7) |
| `owner m11-hold open\|close` (`close` refused, before any connection and with no `owner_audit` row, while HEAD's retention file says open or is missing); `status` (read-only, no row, no actor needed) | yes | yes | yes | owner (section 8.3) |
| `staff add`, `staff disable` | yes | yes | yes | owner |
| `staff issue-link` | yes | refused until PR 14 commits the staff origin | refused (no template yet) | owner |
| `kb ingest`, `kb reindex` | yes (fake embedder) | yes (the template's fake embedder) | refused until PR 14 commits a template; then paid, shesha's alone | app role |
| `tools sandbox reset` | yes | yes (`SANDBOX_RESET_ENVIRONMENTS`) | **never** (refused and audited) | owner |
| `opsreport report` | yes | yes | yes | app role (refuses an owner URL) |
| `rowcount count` (read-only, no `owner_audit` row; exit 0 equal · 1 differ or refused · 2 cannot run) | yes | yes | yes | owner (section 10.5) |
| `retention purge` | yes | yes | yes | purge role (section 8) |
| `staff export-candidates`, `staff purge-handoffs` | yes | **refused** (audited) | **refused** | owner |
| `trace purge` | yes | refused | refused | owner |
| eval CLIs, `convoeval`, `redteam`, `vectapilot-llm`, `tooleval` | yes | never | never | — |

The command lines (each checked against its argument parser):

```sh
# Register a configured business (its manifest must say "synthetic": true). Insert only.
uv run python -m vectapilot_api.owner business register --business <id> [--corpus-dir DIR]

# The M11 hold in the database (ledger N10; section 8.3)
uv run python -m vectapilot_api.owner m11-hold open --business <id>
uv run python -m vectapilot_api.owner m11-hold close --business <id>
uv run python -m vectapilot_api.owner m11-hold status --business <id>

# Staff (display names are synthetic while Q4c is open)
uv run python -m vectapilot_api.staff add --business <id> --name "<synthetic name>" --role reviewer|admin
uv run python -m vectapilot_api.staff issue-link --business <id> --staff <staff uuid>
uv run python -m vectapilot_api.staff disable --business <id> --staff <staff uuid>

# Knowledge base: the app URL, not the owner's
read -rs "PW?app password (paste): "; echo
export VECTAPILOT_DATABASE_URL="postgresql+asyncpg://vectapilot_app:${PW}@<host>:<port>/vectapilot?ssl=verify-full"
unset PW; pbcopy < /dev/null
uv run python -m vectapilot_api.kb ingest --business <id> [--source <source_id>] [--corpus-dir DIR]
uv run python -m vectapilot_api.kb reindex --business <id>

# The sandbox (staging only among the deployed environments)
uv run python -m vectapilot_api.tools sandbox reset --business <id> [--config-dir DIR]

# Latency and cost report (app URL; output into the git-ignored evals/reports/tmp/opsreport/)
uv run python -m vectapilot_api.opsreport report --business <id> --since <ISO 8601 with offset>
```

Notes:
- **Order on a fresh staging database** (PR 17): `business register`, then `kb ingest`, then
  `staff add`, then the smoke. `kb ingest` refuses an unregistered business.
- **`staff issue-link`** prints a one-time link, valid 15 minutes, usable once. The token sits in
  the URL fragment, so it never reaches a server log. The link never leaves your terminal: the
  database keeps only its SHA-256. On a deployed environment the shell's
  `VECTAPILOT_PUBLIC_ORIGIN` must equal the committed template's `VECTAPILOT_STAFF_PUBLIC_ORIGIN`,
  and no template sets that yet.
- **`staff disable`** acts on the member's next request and revokes every live session of theirs.
- **`kb ingest` on a deployed environment** reads only files inside the repository that are
  byte-identical to HEAD, so a deployed stack serves only reviewed, committed files. It takes the
  embedder from HEAD's `deploy/env/<environment>.env`, never from your `.env`. It is idempotent,
  so a re-run after a stop is safe. It writes no audit row (the app role has no grant); the stored
  documents are its record. A paid template needs `--max-usd X` (at most `MAX_USD_CEILING`), your
  own Voyage key and the cap typed again. That is shesha's alone, and never in M10.
- **`opsreport report`**: its "confirms without an audit row" line is the tool-safety check on a
  deployed stack.

> After PR 14: `deploy/env/staging.env` gains `VECTAPILOT_STAFF_PUBLIC_ORIGIN` (the staff app's
> real origin), which unlocks `staff issue-link` on staging, and `deploy/env/production.env`
> exists.

## 7. The spend switches and the global stop

Three switches: `paid_calls` per business (7.1), set for every business at once by the global
stop below; `tool_writes` per business (7.2); and key deactivation (7.4).
`api_allow_paid_llm` is a boot-time setting, not a switch (7.3; ledger E5, Q-E5-7 (a), shesha
2026-12-23). All are built and **off** in M10 (D17 (a)). Nothing in M10 makes a paid call, so in
M10 they act on nothing. They matter from M11.

**The stop ladder**, in this order: the global stop below, then 7.4 (the keys, from the
providers' consoles), then the platform.

### Stop everything: the global stop (ledger E5)

Run it from section 3's terminal, in `apps/api/`, from a clean, up-to-date checkout of `main`:
`git status --short data/sample` must print nothing (zara's S4). Its coverage is the manifests it
is run with; the switch rows it writes hold across deploys and rollbacks (every image since
PR 10 reads them). So (Q-S1 (a), shesha 2026-12-23):

- Run both commands from `main`.
- When the deployed SHA differs from `main`, and **always during or after a rollback**, run both
  again with `--corpus-dir <checkout at the deployed SHA>/data/sample` (for example a worktree:
  `git worktree add <folder> <deployed SHA>`). The businesses stopped are the union of the two
  runs' lists. Keep all four printouts.
- **Known gap** (as 10.5's): a business registered in the database but named by neither
  checkout's manifests is not stopped, and no owner command can list it (FORCE RLS hides
  `businesses` from the owner). If you suspect one, go to 7.4.

```sh
uv run python -m vectapilot_api.owner paid-calls disable --all-configured [--corpus-dir DIR]
uv run python -m vectapilot_api.owner tool-writes disable --all-configured [--corpus-dir DIR]
```

1. **What each does.** It sets its switch to `disabled` for every business of the corpus
   manifests (`--corpus-dir`, else `VECTAPILOT_CORPUS_DIR`, else the nearest `data/sample`), never
   from the `businesses` table. It works one business at a time: one owner transaction and one
   `owner_audit` row each, the single command's `paid-calls-disable` or `tool-writes-disable`. A
   business that fails is reported, and the next one still runs. There is no prompt, because it
   acts in the safe direction. It needs what every owner command needs (section 3: the
   environment, the actor, the owner URL) and refuses before any connection without them, or
   without a readable corpus folder. **Bounded** [proposals, Q-S2 (a)]: each connection attempt
   within 5 s and each statement within 10 s on the client, and each business's transaction sets
   `lock_timeout` 2 s and `statement_timeout` 5 s, so a database out of reach or a locked row
   fails that business in seconds and the loop goes on.
2. **What it prints.** First, how many businesses it read and from which folder (relative to its
   checkout, with the checkout's folder name). Then each business's line **as it finishes**:
   `now disabled`, `already disabled, nothing changed`, `not registered: it cannot serve, nothing
   to stop`, `failed: <type> (a re-run shows its state)`, or `not attempted` (after a refusal for
   the wrong database). Then when the change acts, the database's time after the last commit,
   the **resume block**, and the verdict as the last line. **If nothing appears after the first
   line for 30 s, start 7.4 in parallel** and let the command finish.
3. **Keep every printout** outside the repository (they hold business ids only). A resume block
   lists exactly what *that run* changed.
4. **Read the last line.**
   - `global stop: <switch> disabled for every configured business (…)` (exit 0): every
     configured business is stopped. A business that is not registered cannot serve, so it
     counts as stopped; on staging and production the line names it.
   - `global stop: INCOMPLETE: …` (exit 1) says how many are not: re-run the command (it is
     idempotent); if paid calls are still not stopped, go to 7.4 now.
   - `global stop: NOTHING STOPPED: …` (exit 1, zara's B1, Q-B1 (a)): no configured business is
     registered in that database, so the folder (a fixture folder?) or the database is the
     wrong one. Check both and re-run; else 7.4.
   - A refusal (exit 1, `… refused: …`): fix what the refusal names (the environment, the actor,
     the owner URL, the corpus folder), then re-run; else 7.4. It wrote nothing, unless a `now
     disabled` line is above it.
   - **An unreadable manifest** refuses the whole stop before any connection (S4 (a)): run
     `paid-calls disable --business <folder>` and `tool-writes disable --business <folder>` for
     each folder of the corpus, then 7.4.
5. **Tell staff:** while paid calls are off, every message of a health business lands in the
   urgent queue (the 2026-12-16 rule, 7.1). 7.5's grouping keeps a real emergency findable.
6. **How fast it acts** (arithmetic, not measured; the CLI prints the same sentence): each API
   process may use a cached `enabled` for up to `paid_calls_cache_seconds` after the stop's
   commit, and a turn that read `enabled` may go on making paid calls until its
   `widget_turn_bound_seconds` is up. With the defaults (30 s [proposal] and 60 s; the deployed
   template sets neither, zara's N6) a paid call can **start** up to about 90 s after the printed
   database time, and every call already sent is billed. A red-flag message never reads the
   switch. A confirm that read `enabled` may still commit within 5 s (7.2). The drill measures the
   cache's part (16.1, 16.2).
7. **While stopped, do not run `owner business register`** (Q-E5-4 (a)): a newly registered
   business has no switch row, so it starts enabled. If one must be registered, run both stop
   commands again right after, from a checkout that holds its manifest. **Do not run `kb
   ingest|reindex` while stopped** either (zara's N7): they make paid calls with shesha's own key,
   outside the switch.
8. **Resume one business at a time** (Q-E5-3 (a)), from the **first** run's printout: one
   `paid-calls enable --business <id>` (and one `tool-writes enable --business <id>`) for each
   business you mean to resume. There is no `enable --all-configured` (it is refused, exit 2).
   A business the first printout lists as already disabled stays off, whatever a later run says
   (zara's S3): a re-run reports the first run's businesses as `already disabled` too. If a
   printout is lost, a business's last `ok` `paid-calls-*` or `tool-writes-*` row in
   `owner_audit` before the stop gives that switch's state before it (no row: enabled). No owner
   command prints those rows: reading them needs `psql` as the owner, which needs a yes first.
   **If unsure, leave it off.**
9. **Resume `tool_writes` last, and no sooner than the printed database time + 90 s +
   `action_lifetime_seconds`** (900 s by default: about 17 minutes in all; zara's S6): an action
   proposed by a turn still running after the stop stays confirmable that long. It matters once
   tools reach production (D34).

**What it does not stop** (as 7.1): extraction (the fake provider on deployed stacks),
`kb ingest|reindex` (shesha's own key and cap) and any later paid path that skips the budget
(16.2, N11). **What keeps working:** sessions, hand-offs with each business's guidance, the
red-flag screen, "talk to a person", the staff dashboard, `/healthz`, `/readyz` and the scheduled
purge. A restore to a point before the stop brings the old values back (10.4, step 2).

### 7.1 Per business: `paid_calls`

```sh
uv run python -m vectapilot_api.owner paid-calls disable --business <id>
uv run python -m vectapilot_api.owner paid-calls enable --business <id>
```

- **What it acts on:** every budgeted model call (`BudgetedGateway`) and every budgeted embedding
  (the router's embedding, the `rag` search, the agent's answer step). The switch is read before
  every budget question. `disabled` means hand-off only, with the business's guidance, before any
  provider call.
- **When:** each API process acts on it within `paid_calls_cache_seconds` (30 s [proposal]) of its
  last read. The CLI prints that sentence.
- **What it does not stop:** the confirm route (it calls no model), extraction (always the fake
  provider on a deployed stack today), and `kb ingest|reindex` (shesha's own key and `--max-usd`
  cap). See section 16, N11.
- A red flag with paid calls off is still an urgent `safety` hand-off with the guidance.
- For a health business while the router is on, a `paid_calls_off` or `budget` hand-off is
  **urgent** (shesha, 2026-12-16). So while a health business's paid calls are off, every message
  lands in the urgent queue, and a real emergency can be buried in staff attention. Since ledger
  N5 (migration 0019) the queue lists each network's first urgent item before any network's
  second, and the page carries burst numbers: section 7.5.
- No row means `enabled`. A failed read fails closed (a `guard_error` hand-off).

### 7.2 Per business: `tool_writes`

```sh
uv run python -m vectapilot_api.owner tool-writes disable --business <id>
```

- Model switches do not stop a confirm, because a confirm calls no model. An action proposed
  before the switch stays confirmable for up to `action_lifetime_seconds` (900 s by default).
  `tool_writes` closes that gap.
- **The 5 s window:** the switch is read once, inside the confirm transaction, after the action
  lock, and never cached. A confirm that read `enabled` before your change may still commit within
  the confirm transaction's budget (`WRITE_TIMEOUT_S`, 5 s [proposal]). Every confirm that reads
  after your change writes nothing, fails as `writes_disabled` and writes a `tool_audit` row.
- In M10 tools are unreachable on staging and refused in production, so this switch is for M11.

### 7.3 Not a switch: `api_allow_paid_llm` (a boot-time setting)

- `VECTAPILOT_API_ALLOW_PAID_LLM=false` makes `create_app` refuse every paid provider at startup.
  It is a boot-time setting, not a switch (ledger E5, Q-E5-7 (a), shesha 2026-12-23).
- **Staging:** it must already be false (PR 5).
- **Production (M11): never use it to stop production.** Production refuses a fake provider. So
  production with this set to false **does not start at all**: no widget, not even a guided
  hand-off. And if the platform keeps the old instances when new ones fail their health check
  [to verify], the old, paid instances keep serving. To stop paid calls, use the global stop
  (top of section 7), then 7.4.

Since PR 14b: it would be a `VECTAPILOT_API_ALLOW_PAID_LLM` line in the environment's template,
rendered into both services. No template may hold that name yet (`envtemplate.ALLOWED_NAMES`,
and `appspec.TEMPLATE_ROUTES` routes none), so the spec cannot set it (unset is false);
production's first paid boot (M11) adds the name on purpose.

### 7.4 Global: deactivate the key

- **Anthropic:** set the key's status to `inactive` in the Console or through the Admin API
  (`status` accepts `"active"`, `"archived"` or `"inactive"`: a quote in the plan; [to verify on
  the day]). The dedicated workspace's spend limit is the real cap (D4). A reached limit returns
  a 400 the gateway never retries, which becomes a `paid_calls_off` hand-off.
- **Voyage:** deactivating the server's Voyage key belongs with the Anthropic key's (ananya M3).
  How: [to verify on the day, from Voyage's docs or dashboard]. shesha's own ingest key is
  separate (PR 8), so deactivating the server key does not block a reindex.
- What a customer sees right after a key is deactivated has not been drilled [to verify in M11].
- Deactivating a key is shesha's alone, in the provider's console, never through an agent.

### 7.5 An urgent-queue flood (ledger N5)

Not a switch: what staff and shesha do when the urgent queue fills faster than it is worked (a
planted red-flag flood, or every health message while H1 is a stub or paid calls are off).

**What the queue already does** (migration 0019, Q-N5-1 to Q-N5-6):
- Within each rank, each network's oldest unresolved item comes before any network's second
  (`group_position`). A network is one IPv4 address or IPv6 /48, as a keyed hash under the
  limiter's hourly in-memory key. So a real urgent item from another network is on page 1 while
  fewer than 50 networks are ahead of it, however many items each holds. A network counts once
  per hour in which it created rows that are still open (a raise keeps a row's creation time).
- **The cost, accepted by shesha 2026-12-18 (zara S1):** a network's second item sorts behind
  every newer network's first. Two patients on one clinic Wi-Fi hand off at 09:00 and 09:05, then
  60 other networks one item each: the 09:05 item is 62nd, on page 2 (before N5 it was 2nd). Its
  network's first item stays on page 1 with "1 more from the same network": step 1 opens it.
- Every row is kept, counted (`urgent_open`) and marked. Nothing is merged, hidden or dropped.
- Each page also carries `urgent_groups` (how many networks the open urgent items come from) and
  `urgent_recent` (open urgent items that became urgent, created so or raised, in the last 10
  minutes [proposal]). The dashboard's counts line adds them, as in "40 urgent not resolved from
  3 networks, 0 unscreened not resolved.", while there are fewer networks than items, and while
  `urgent_recent` is 10 or more [proposal] it shows the burst line "Many urgent hand-offs in the
  last 10 minutes. Each is still listed and counted." (both outside the sections, so they are
  seen on the review page too).
- **Arrival order:** a page past the fair read's budget is in arrival order (below, "The cost").
  The dashboard then shows the banner "The server could not group the queue by network in time,
  so some pages are read in arrival order for now. …" and keeps it up while reads flip between
  the orders, until 3 fair reads in a row [proposal] with no arrival page shown; then it says
  "The queue is grouped by network again: …". The list can be **mixed**: a fair page 1 with
  arrival pages loaded after it (or the other way round). Pages read in arrival order have no
  group lines and no Show all; within each priority they are oldest first, so **a new real
  hand-off sorts last in its priority there**: rely on the urgent alert, the counts line and the
  burst line, not on its place, and while `urgent_groups` is high go to step 3.
- Claim and resolve stay per item (Q-N5-4 (a)): there is no bulk action.

**What to do:**
1. **Work page 1 from the top.** Each network's first item is there. On every item that says
   "n − 1 more from the same network", press "Show all n" before moving on (it lists that
   network's hand-offs in place, under the item): that network's later items sort behind every
   newer network's first (the cost above), so a second real customer on one Wi-Fi is found there,
   not further down the page. An open Show all list is read again by itself when the queue shows
   its network changed (a new member, one claimed or resolved by someone else).
   **"Load more" while others resolve:** in the fair order a resolve moves that network's later
   items one place earlier, so a page read after it can skip one. After **your own** resolve the
   next "Load more" reads page 1 again and says so ("… the queue starts again at the first page:
   none is skipped."). When **someone else's** resolve or an expiry lowers a count, the pages stay
   and a note says one may have been skipped, with a "Reload from the first page" button: press
   it, or open that network's Show all, which still lists the skipped item. In arrival order
   nothing moves, so "Load more" just goes on. **While the arrival-order banner shows**, pages
   read in arrival order have no groups: work them oldest first; Show all comes back with the
   fair order.
2. **One network's items:** "Show all" (`GET /v1/staff/handoffs?group_of=<id>`) lists that item's
   network's unresolved items of its rank. Read each one before resolving it. Resolve as
   `not_needed` only after reading: a real customer behind the same carrier address or /48 is in
   the same group.
3. **Many networks** (`urgent_groups` 50 or more, on its own: one network flooding unworked for
   50 hours makes 50 groups too, one per hour): grouping no longer keeps a new network's item on
   page 1. **Lowering the business's `session_limit_business_per_minute` (a redeploy) is
   shesha's call during an incident** [proposal], and it has a cost (zara S4):
   - real customers' new sessions are refused too: a 429 with S16's cached guidance and the
     contact fallback, so their messages never reach the queue ("found late" becomes "never in
     the queue");
   - that cached guidance exists only for health businesses;
   - it does nothing against sessions opened before the change (a red flag skips the limiter,
     and S17's raise needs no new session: zara S3).
   A global stop is a separate proposal (ledger E5, a drilled global stop), not this lever.
4. **A flood of `paid_calls_off` or `budget` hand-offs** (a health business with the router on):
   see 7.1. Turning paid calls back on is shesha's decision.
5. **Record** the time and the three numbers (`urgent_open`, `urgent_groups`, `urgent_recent`)
   in the incident note. Never an address, a key or a message.

**Known limits:**
- Behind an untrusted proxy every request has **one client per proxy address** (PR 9's
  `FORWARDED_ALLOW_IPS`; a platform has several), so items fold into a few keys and the order is
  close to the previous one (rank, then age). How to tell (zara N3): under normal traffic
  `urgent_groups` stays at 1 to a few whatever `urgent_open` is. Check the setting first.
- A network gets a new key each hour and on every restart: more groups, never fewer.
- The key is never shown, logged, traced, exported or counted in a metric. Both purges blank it
  with the text at expiry (8.2). The group fields still tell staff that two open hand-offs came
  from one network within one hour (accepted by shesha 2026-12-18; ADR 0019's amendment).
- **The cost, measured (N5's cost redesign, 2026-12-20; local stack, PostgreSQL 18.6 in Docker
  on an arm64 Mac with macOS 15.6, this tree on `main` 34cbfcd; open urgent rows planted
  uncommitted as zara S6's were, a tenth resolved; median and max of 5 runs, in ms, each read the
  whole route's statements: page, marks and the three counts).** Every fair read sorts all of a
  business's open hand-offs, so its cost grows with them; the previous order (the base, 62c2305's
  statements on the same rows) reads a page by index. As served (the fair read's budget is 1 s
  of the 2 s bound):

  | Open urgent rows | Keys | Page 1 | Show all (`group_of`) | `status=resolved` | Base page 1 |
  |---|---|---|---|---|---|
  | 86,400 | one | 268 / 298 | 271 / 280 | 366 / 463 | 93 / 96 |
  | 86,400 | one per row | 230 / 271 | 227 / 228 | 241 / 248 | 81 / 81 |
  | 172,800 | one | 551 / 605 | 555 / 564 | 520 / 535 | 106 / 107 |
  | 172,800 | one per row | 444 / 474 | 431 / 457 | 480 / 507 | 109 / 117 |
  | 259,200 | one | 779 / 912 | 871 / 1,020 | 800 / 859 | 149 / 153 |
  | 259,200 | one per row | 654 / 666 | 667 / 673 | 697 / 775 | 214 / 216 |

  Every read was served in the fair order. **Under 1 s up to 172,800 open rows (two days of an
  unworked flood at the session cap) in both layouts; at 259,200 under one key, Show all's max
  was 1,020 ms.** Past the fair read's budget the page and its marks are served in arrival
  order (the order before N5: 194 / 216 ms at 259,200 under one key) and say `order: "arrival"`,
  so **the grouping is never the reason for a 503 within the reserve** (zara's re-review S2,
  shesha 2026-12-20). The fair read's budget is 1 s of the 2 s bound, but never past the
  route's deadline less a reserve of 0.5 s [proposal] for the arrival page and the counts (they
  took at most 329 ms together at 259,200 open rows), and never looser than the role's own
  `statement_timeout`; with less than the reserve left nothing fair is read. Once a page falls
  back, the next pages of that walk stay in arrival order (an arrival walk stays arrival).
- **The horizon, accepted by shesha 2026-12-20:** the fair order stays within the bound for two
  to three days of an unworked flood at the session cap (the crossover with the 2 s bound lay
  between 172,800 and 259,200 open urgent rows before the redesign). These are **laptop
  numbers**; PR 17 re-measures them on staging's managed Postgres before M11, and if the
  crossover comes too early the stored round (ledger N16) is the fix to decide.
- **Past the reserve (zara's scenario B; her arithmetic, not measured):** the arrival page and
  the counts also grow linearly with the open rows, so at around a million open urgent rows even
  the fallback reaches the 2 s bound and the queue is a 503. Resolve, or lower the cap (step 3),
  well before then.
- **The trigger:** each page request that falls back logs one warning, `staff_queue_fair_fallback`
  (no id, key, count or value; the next pages of an arrival walk log nothing). Its first
  appearance for a business means the flood has reached the fair read's budget: open the queue,
  record the three numbers (step 5), and decide on step 3. Several a minute means staff are
  working the queue in arrival order. On an arrival page the fair order's guarantee (a real item from
  another network on page 1 while fewer than 50 networks are ahead) does not hold: items are
  oldest first within each rank, as before N5, and the dashboard says so [sofia's UI PR].
  Resolve, or lower the cap (step 3), well before such volumes. A cheaper stored position is
  ledgered, not decided (ledger N16; the plan's N5 section, the cost redesign's (b)).
- Committed, vacuumed rows at 259,200 (the same day, as served): one key, page 1 965 / 1,156,
  Show all 808 / 971, `status=resolved` 771 / 793; a key per row 732 / 786, 633 / 648 and
  690 / 788; base page 1 147 / 169 and 214 / 277. All fair. The same read varies from run to run
  on this machine (page 1 under one key, same rows and run: 779 ms median without a budget, 965
  ms at it), so at 259,200 open rows a max can pass 1 s; the budget is what keeps a slow read
  from becoming a 503.

## 8. Retention, purges and the scheduled purge

### 8.1 What is kept, and for how long

| Data | Kept for | Set in |
|---|---|---|
| trace spans | `span_retention_days` (14 [placeholder]) | `data/retention/businesses/<id>.json` |
| LLM calls, embedding calls, stored drops | `call_retention_days` (90 [placeholder]) | same file |
| hand-offs' text | `handoff_retention_days` (30 [placeholder]) | `data/widget/businesses/<id>.json` |
| extractions (fields and review decisions go with them) | `retention_days` (30 [placeholder]) | `data/extraction/businesses/<id>.json` |
| turns and ratings | 90-day column default (open question) | the database |
| `tool_audit`, `owner_audit`, `business_switches` (the switches and the M11 hold) | never purged | — |
| pending actions and sandbox bookings and tickets | not purged, unmasked (ledger E3, M11 with Q4c) | — |

Rows are hidden from the app at expiry; a purge then removes them. A changed day count applies
only to rows written after the API restarts.

### 8.2 The scheduled purge

```sh
uv run python -m vectapilot_api.retention purge [--dry-run]
```

- **Daily** [proposal] (zara Q5), as the narrow `vectapilot_purge` role, never the owner.
- One business per transaction. The businesses come from the corpus manifests, because
  `businesses` is under FORCE row-level security and the role may read no registry.
- **It deletes** each business's expired spans, LLM and embedding calls, stored drops, expired
  turns and their ratings, and expired extractions (their fields and review decisions go by
  cascade).
- **It blanks, never deletes, expired hand-offs' text** (E3b, migration 0018): `message_masked`,
  `guidance_shown`, `reply` and `replied_at` become NULL; status, label, priority and resolver
  stay. Since ledger N5 (migration 0019) it also NULLs the network key (`client_group`). It
  reaches only expired hand-offs that still hold text or a key, so a second run changes nothing.
  The previous release's purge (before 0019) still runs on a database at 0019: it blanks the text
  and leaves the key, which this release's purge NULLs after the roll-forward (R4, kept by shesha
  2026-12-18 on zara's review; the contract step is ledger N15). **During such a rollback the old
  purge reports the same key-only rows again on every run** (it reaches them and changes nothing
  it knows of; zara N4): expected, not a fault, until the roll-forward.
- **It never touches** `tool_audit`, `owner_audit`, `business_switches`, any unexpired row, or any
  table off its closed list. It reads three columns of its own business's `business_switches`
  row (the M11 hold, migration 0020) and writes none.
- **A held business** (section 8.3) sends nothing and reads
  `<id>: held, an M11 window is open (<source>): nothing sent`, where the source is
  `retention file`, `database hold, <n> days` or `database hold, <n> days, and retention file`;
  past 30 days the line adds `open longer than 30 days: review it (runbook 8.3)`. On staging and
  production a hold by the **retention file only** reads
  `<id>: held by the retention file only: not rollback-safe; run owner m11-hold open --business <id>: nothing sent`
  and makes the run exit 1 until the database hold is opened (shesha 2026-12-22, Q-N10-3 (a)).
- Exit 0 every business purged, held or dry-run · 1 refused, a business failed, or (staging,
  production) a business held by its retention file only · 2 invalid arguments. Output is counts
  and fixed text only.
- On a deployed environment it refuses to run if its environment also holds the owner's or the
  app's URL (any letter case).
- **Alert on exit 1** (zara N5 on E3b). A business whose hand-off blank keeps failing rolls back
  that business's deletes too (one transaction). A silent failure would let retention over-run for
  every listed table, not only hand-offs. **D-i (b), decided 2026-12-24 by shesha:** App
  Platform's alert rules name no failed job, so on staging shesha checks the purge job's runs by
  hand **once a week** (below); before production an automatic alert is required and is decided
  then (an option on the table: zara's heartbeat, each passed run recording its time and an
  outside check alerting when the last one is more than a day old). `make plan-deploy` refuses
  production until it is.

**The weekly check on staging (D-i (b)):** in DigitalOcean's console, open the widget app, the
`purge` job, and its runs of the past seven days [to verify on the day: where the job's runs and
logs are shown, and how long they are kept]. For each day the stack was up there is one run,
which exited 0 and printed `retention purge (as vectapilot_purge): <n> configured business(es)`
followed by one line per business, `<id>: expired rows deleted: …` or `<id>: held, …`. Any exit
1, a `retention purge refused:` line, a `<id>: failed, rolled back:` line, a `held by the
retention file only` line or a missing day: stop and read the log before anything else (section
8.3 for holds), and record the week's result (date, runs seen, outcome) in the M10 note.

**The schedule entry (built in PR 14b):** the widget app's SCHEDULED job `purge`, daily at
`0 3 * * *` `Asia/Kolkata` [proposal, accepted 2026-12-24], running the deploy image's `python -P -m
vectapilot_api.retention purge` with `VECTAPILOT_ENVIRONMENT`, the `VECTAPILOT_PURGE_DATABASE_URL`
slot (`ssl=verify-full`), `VECTAPILOT_CORPUS_DIR=/app/data/sample`,
`VECTAPILOT_RETENTION_CONFIG_DIR=/app/data/retention`, the CA pin and `PGSSLROOTCERT`; never the
owner's or the app's URL (a static check refuses them). DigitalOcean's OpenAPI document does not
list the `SCHEDULED` kind or `schedule` (its app spec reference and jobs page do) [to verify on
the day]. **The alert on exit 1 (D-i (b)):** the golden holds a marked note saying so; on staging
the weekly check above, and an automatic alert before production (the plan refuses production
without it). Where its log is read: [to verify on the day].

### 8.3 The M11 hold

- A business whose retention file says `"m11_window_open": true` is skipped and reported `held`.
  Its expired rows and its expired hand-offs' text are kept (still hidden from the app) until the
  window closes. Nobody purges across an open M11 window.
- **The hold starts at the deploy, not at the merge** (zara N8). The scheduled job reads the
  retention files baked into the deployed image (`/app/data/retention`). So a window opens only
  once the deploy carrying `m11_window_open: true` is live, and closes only once the deploy
  carrying `false` is live. Merging the change does nothing on its own.
- **The binding hold lives in the database** (ledger N10, migration 0020; shesha 2026-12-22).
  `business_switches` carries `m11_hold` (`open` or `closed`) and `m11_hold_since`, set only by
  `owner m11-hold open|close` (section 6, an `owner_audit` row each). Three triggers on each of
  the purge's eight tables refuse any change by the purge role in a business whose database
  hold is open (`SQLSTATE VP011`), whatever image sends it: one before each statement, and two
  after it (zara B1, shesha 2026-12-23) that also refuse a statement whose rows belong to
  another business than the one set when it ends, so switching the business inside one SQL
  statement (someone holding the purge role's password; our purges never do) cannot reach a
  held business either. An older image's purge reports that business
  `failed, rolled back: ... (SQLSTATE VP011)`, purges the others and exits 1. The owner and the
  app role are not bound (a fence against mistakes, as `owner_audit`'s); the purge role can read
  whether any business is held, and since when, nothing more (zara N3, accepted).
- **A business is held if its retention file or its database hold says so**, and the report
  names which (section 8.2). The file still travels with the image (zara B3), so section 4.4's
  check stays until PR 17's drill proves the database hold on staging.
- **Opening a window: the database first**, then the file's PR and deploy:
  `owner m11-hold open --business <id>`, check with `owner m11-hold status`, then merge and
  deploy `"m11_window_open": true`. Until that deploy, a deployed purge reports
  `database hold, <n> days` and exits 0. **Then confirm the next scheduled run reports the
  business `held`** (its log line, section 8.2) before relying on the hold (zara N4).
- **Closing a window: the file first**, then the database: merge and deploy
  `"m11_window_open": false`, then `owner m11-hold close --business <id>` from a checkout of
  that merged HEAD. The command refuses while HEAD's retention file still says `true` (or is
  missing or unreadable), before any connection, and writes no `owner_audit` row. Between the
  deploy and the close the purge still holds the business (database hold).
- **A business with no retention file at HEAD** (removed from the manifests, section 8.4) can
  never be closed by the command (zara N5). The way out is by hand, as the owner, through 10.5's
  manual fallback (`psql`, which needs shesha's yes to install), one transaction that closes the
  hold and writes the audit row the command would have [proposal, not tested]:

  ```sql
  BEGIN;
  SELECT set_config('app.business_id', '<business id>', true);
  UPDATE business_switches SET m11_hold = 'closed', m11_hold_since = NULL, updated_at = now()
   WHERE business_id = '<business id>' AND m11_hold = 'open';
  INSERT INTO owner_audit (business_id, actor, command, outcome)
   VALUES ('<business id>', '<your actor name>', 'm11-hold-close', 'ok');
  COMMIT;
  ```

  The UPDATE must report `UPDATE 1`; otherwise `ROLLBACK` (the hold was not open).
- **Review any hold older than 30 days** [proposal: the 30] (shesha 2026-12-22, Q-N10-5 (a)): no
  hold lapses by itself. The purge's line and `owner m11-hold status` show its age and say
  `review it` past 30 days; shesha decides then whether the window still needs the extra
  retention.
- The hold fails closed: the job needs a retention file for every configured business, so a
  missing file can never hide an open window.
- If a long hold builds a backlog, the first purge after it may hit the role's 60 s statement
  timeout [proposal]. Batched deletes are not built.

### 8.4 A business removed from the manifests (N7)

- The scheduled purge never purges a business that is no longer in the corpus manifests. Its
  rows stay.
- The plan says they wait for "an owner purge". But the owner's purges (`trace purge`,
  `staff purge-handoffs`) run only in local, test and ci. **On a deployed stack no command purges
  a removed business's rows today** (open question in section 18; the plan proposes E3c, an
  owner-run, audited erasure per departed business, M11 with Q4c).
- Until that is decided [proposal]: do not remove a business from the manifests of a deployed
  stack until its longest retention has passed and a scheduled purge has run. Remove its
  retention file in the same change, because the API refuses a retention file for a business no
  manifest configures.

### 8.5 The first `--dry-run` on staging

The purge role's limits are proposals: `statement_timeout` 60 s,
`idle_in_transaction_session_timeout` 30 s, 2 connections. Measure them on staging before you
trust them:

1. From section 3's terminal, but **without** the owner's or the app's URL in the shell
   (`unset VECTAPILOT_MIGRATION_DATABASE_URL VECTAPILOT_DATABASE_URL`):

   ```sh
   read -rs "PW?purge password (paste): "; echo
   export VECTAPILOT_PURGE_DATABASE_URL="postgresql+asyncpg://vectapilot_purge:${PW}@<host>:<port>/vectapilot?ssl=verify-full"
   unset PW; pbcopy < /dev/null
   export VECTAPILOT_CORPUS_DIR=../../data/sample
   export VECTAPILOT_RETENTION_CONFIG_DIR=../../data/retention
   time uv run python -m vectapilot_api.retention purge --dry-run
   ```

2. Record the date, the commit, the duration and the counts per table in the PR. Note whether any
   business failed with SQLSTATE 57014 (a statement timeout). A dry run sends the same statements
   and rolls each transaction back.
3. Run it from a checkout of the deployed commit, so the retention files match the image's.
4. The same command **without** `--dry-run` is the by-hand purge to run right after a restore
   is serving (section 10.4, step 7).

## 9. Rotation: "rotate first"

After any doubt about a secret, rotate it **first**, then investigate (M0's lesson). A secret in
git history stays there forever: rotating is the only fix. **A suspected leak and a routine
rotation follow different orders** (zara B2).

### 9.1 A suspected leak: stop the damage first

1. **Revoke the platform token first** (in the DigitalOcean console). Deploys can wait. The token
   reaches every app in its team [to verify on the day], so whoever holds it could deploy a spec
   or an image of their own.
2. **Rotate every runtime secret the apps can read**: the app and purge passwords (9.3, the
   emergency way), the Valkey password, and from M11 the model keys. For a model key, deactivate
   the old key first (7.4), then create the new one. Secrets in the platform "can be visible to
   other team members who can access the application's console" (a quote in the plan, facts (C)).
3. **Check each app's deployment history** for a spec or an image you did not deploy (compare
   with the GitHub Deployments record).
4. Then create a new platform token (9.2's scopes), put it in the GitHub Environment, and deploy
   the commit you trust.

### 9.2 Routine rotation: create, replace, revoke

| Secret | Where it lives | Routine order |
|---|---|---|
| **Anthropic key** (shesha's live runs now; a server key from M11) | shesha's terminal; from M11 the platform's secret store, pasted by shesha | create a new key in the dedicated workspace, put it in the secret store, redeploy, then deactivate the old key (7.4). In M10 no key is on any server. In a leak: 9.1 (deactivate first) |
| **Voyage key** (the server's, from M11; shesha's own ingest key) | as above | the same order; how to create and deactivate: [to verify on the day] |
| **Platform token** (the DigitalOcean API token the deploy uses) | a GitHub Environment secret, never a repository secret | create a new token in the VectaPilot-only team with the smallest scope set that can deploy (`app:read`, `app:update`, registry scopes only if DOCR; no `app:access_console`, no `database:*`) [to verify on the day], replace the Environment secret, revoke the old token, check the next deploy. It reaches every app in its team [to verify on the day], so the team holds nothing else. In a leak: 9.1 (revoke first) |
| **App role password** | the platform's secret store (the app URL) | `vectapilot-db-provision` sets the role's password from the app URL, and running it again rotates it. Generate a new password (at least 32 characters, URL-safe [proposal]) in the secret store, then deploy: the release task provisions it. In a leak: 9.3 |
| **Purge role password** | the secret store (the purge URL) | the same way; it must differ from the app's and the owner's |
| **Owner password** | the secret store, and shesha's terminal | [to verify: how the provider's admin user resets it] |
| **Valkey password** | the secret store (the Redis URLs) | [to verify: whether DigitalOcean can reset the default user's password] |
| **A staff login link** | shesha's terminal only | it expires in 15 minutes and works once; if in doubt, `staff disable` revokes the member's sessions |

GHCR needs no push secret: CI pushes with the workflow's own `GITHUB_TOKEN` on `main` only.

**Where each secret sits in the spec (PR 14b, D-d (a)):** as a slot, `type: SECRET` with no
value, which shesha fills once in DigitalOcean's console and PR 14d keeps by copying the live
spec's encrypted value on every update (the repository never holds a value):

| Component | Slots |
|---|---|
| widget app, `api` service; staff app, `api` service | `VECTAPILOT_DATABASE_URL`, `VECTAPILOT_REDIS_URL` |
| widget app, `release` job (PRE_DEPLOY) | `VECTAPILOT_MIGRATION_DATABASE_URL`, `VECTAPILOT_DATABASE_URL`, `VECTAPILOT_PURGE_DATABASE_URL` |
| widget app, `purge` job (SCHEDULED) | `VECTAPILOT_PURGE_DATABASE_URL` |

So the app's URL is entered three times (both services and the release job) and the purge URL
twice: a routine change updates every copy in one deploy. Whether `app:read` returns the
encrypted values for PR 14d to copy is [to verify on the day] (D-d (b), GitHub Environment
secrets, is the fallback).

**The slot contract PR 14d follows** (zara's S7, written into `appspec.py`): a slot is filled only
from the live spec's **same app, same component and same key**, never copied across components
or apps; PR 14d **refuses** to deploy when the live spec holds a SECRET anywhere that is not one
of the table's slots, an app-level one included. So never type a secret into the console at app
level: an app-level variable reaches every component, and an owner URL there would reach both
services. Whether an encrypted value is bound to its app (a value copied to the other app would
not decrypt) is [to verify on the day]. PR 14d also runs the spec's static checks again on
exactly the body it sends (every slot filled, the real digest).

> After PR 14: the order for a routine database password change: whether the release task's new
> verifier and the instances' new URL change in one deploy, and what customers see while old
> instances still hold the old password (new connections fail until they are replaced).

### 9.3 Emergency database password rotation (no green deploy needed)

A leaked app or purge password must not wait for a deploy that may be red (zara S5):

1. Generate the new password in the platform's secret store.
2. From section 3's terminal, build the app and purge URLs with the new passwords (both are
   required on a deployed database; an unchanged one is set again to the same value), then run
   provisioning by hand, as in section 4.2:

   ```sh
   uv run vectapilot-db-provision        # must end "; database marked"
   ```

   The role now accepts only the new password. The running API's **new** connections fail until
   it gets the new URL: accept that outage in a leak.
3. **End the role's existing connections**, which keep working after a password change:
   `SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'vectapilot_app';`
   [to verify: which role may terminate them on the managed database].
4. Redeploy, so the instances read the new URL from the secret store.
5. Check the database's trusted sources: only the apps and, for the moment, your own address.

## 10. Backups, the restore drill, and what restoring does to purged rows

### 10.1 What the platform keeps

Managed daily backups and point-in-time recovery, "limited to the last 7 days", restored "to a
new node" (quotes in the plan, facts (C); [to verify on the day]). Where backups are stored, and
for how long daily backups are kept: [to verify].

### 10.2 What restoring does to purged rows

- **A restore brings purged rows back.** A backup taken before a purge still holds the rows that
  purge deleted, and the text it blanked.
- So **the real retention promise is row retention plus backup retention.** A hand-off's text
  kept 30 days is really "30 days, then gone from the live database, then gone from backups after
  the backup retention" (up to 7 more days of point-in-time recovery, plus the daily backups'
  retention [to verify]).
- After a restore, the returned rows are already past their expiry. The app does not show them.
  Run one purge by hand right away (10.4, step 7) rather than waiting for the schedule: it
  deletes them again and **blanks the hand-offs' text again**.
- **The new cluster's backups now hold the reappeared text too**, for another backup retention
  period, even after that purge.
- **A restore rolls back every business together** (D20). There is no per-business restore.
- Roles are cluster-wide. A whole-cluster restore should bring back the roles' passwords as they
  were at the restore point [to verify on the managed service]. 10.4 provisions again.

### 10.3 The restore drill (D20; PR 17)

Once on staging in M10, timed and recorded (date, commit, platform) in the M10 note.

1. **Keep staging idle** for the drill: no demo, no smoke, and **no purge** (suspend the
   schedule; > After PR 14: how). Otherwise the counts move between the two readings.
2. **Record the row counts per business** on the source and the time **T** (10.5, one node,
   with `--summary`).
3. **Restore to a new node at T** (in the console; shesha's).
4. **Compare row counts per business** (10.5, two nodes) as soon as the restored node is
   reachable, before 10.4's step 2 (its re-applied disables write `owner_audit` rows there) and
   before any purge on it [proposal; zara S1, S3]:
   - the last line must read `row counts: equal`;
   - every table row, in both columns, must match step 2's file (otherwise staging was not idle);
   - only `handoffs: expired, text held` may have grown since step 2's file, never shrunk: the
     comparison counts expiry as of a later instant, which sees more hand-offs expired.

   If the restored node carries no deployment marker yet, the command refuses it (an unmarked
   database is local, test or ci only; whether a point-in-time restore keeps the database's
   comment is [to verify], section 17): then compare after 10.4's step 5 provisioning, and read
   `owner_audit`'s difference knowing that step 2's re-applied commands added rows.
5. Follow 10.4 on the restored node.
6. **After 10.4's step 7 purge**, if it runs, count the restored node alone (10.5, one node):
   `handoffs: expired, text held` must read 0 for every business (the re-blank). If it does not,
   run the purge by hand again, then count again: it must then read 0.
7. Record the duration from the start of the restore to a passing preflight, and the command's
   own run time (the timeouts in 10.5 are proposals until then).
8. **Destroy the drill node the same day** (zara S3). Its backups and its copy of every purged
   row go with it (whether a destroyed cluster's backups survive, and for how long: [to verify]).

> After PR 14: the mechanics of pointing the stack at a restored node (new host, so new URLs in
> the secret store, then a deploy), and of destroying the drill node.

### 10.4 After any restore: the checklist (zara S1)

A restore to time T silently undoes every change made after T. Before you discard the old node:

1. **Read the old node's `owner_audit` rows after T** (per business, as the owner), before step 2:
   its re-applied commands write new `owner_audit` rows on the restored node. First compare both
   nodes (10.5, two nodes; it writes no `owner_audit` row itself, being a read): the
   `owner_audit` difference is how many rows after T the restored node lacks. Reading the rows
   themselves needs 10.5's manual fallback, as does the whole step if the restored node carries
   no deployment marker yet (the command refuses it; section 17). They say which owner commands
   to repeat. They, and `tool_audit`'s rows after T, are **lost** on the restored node; keep the
   old node until you have read them.
2. **Re-apply each change made after T:** every `owner paid-calls|tool-writes disable` and every
   `staff disable` (section 6). Staff sessions revoked after T **come back** on the restored node:
   `staff disable` revokes them again. A global stop in force (section 7; in step 1 it shows as
   a `paid-calls-disable` and a `tool-writes-disable` row for every configured business, one
   business after another, and no `enable` row since) is re-applied **after** the per-business
   disables, by running both stop commands again (section 7's checkouts), before the restored
   node serves. Its resume still follows the **first** run's printout, from before the restore
   (zara's S3): a business it lists as already disabled stays off.
3. **Re-rotate the owner password** (the restored cluster holds the old one).
4. **Check the trusted sources** on the new node [to verify: whether a restore copies them].
5. **Provision, then the preflight's second pass** (section 4.2's by-hand commands), from a
   checkout of the deployed SHA, with the template's embedding settings exported:

   ```sh
   export VECTAPILOT_EMBEDDINGS_PROVIDER=<template value> VECTAPILOT_EMBEDDINGS_MODEL=<template value>
   export VECTAPILOT_EMBEDDINGS_DIMENSION=<template value> VECTAPILOT_CORPUS_DIR=../../data/sample
   uv run vectapilot-db-provision                                     # must end "; database marked"
   uv run python -m vectapilot_api.deploy preflight --after-migrate   # must say "preflight passed"
   ```

   Then check the text-search probe: if it changed, or `datcollversion` differs from
   `pg_database_collation_actual_version()`, rebuild `tsv` before serving (section 13).
6. **Check the M11 holds before any purge** (ledger N10): a restore to a point before a hold was
   opened brings it back `closed`. For each configured business, run
   `owner m11-hold status --business <id>` (section 6) and compare with the old node's
   `owner_audit` rows after T (step 1): re-open every hold opened after T
   (`owner m11-hold open`) before step 7. The deploy preflight's INFO line counts open holds.
7. **Once the restored node is serving, run one purge by hand, not a dry run** (section 8.5's
   terminal, without `--dry-run`). It deletes the reappeared expired rows and blanks the
   hand-offs' text again.

### 10.5 Row counts per business (ledger N7)

`python -m vectapilot_api.rowcount count` counts, per configured business, the rows of every
business table (the canary suite's list, found in the database's catalog, so a table missing on
one node shows as `absent`) and the hand-offs that have expired and still hold text, as the
owner and read-only: one `REPEATABLE READ READ ONLY` transaction per business, the business set
for that transaction only. Counts only, never a value; it writes nothing, `owner_audit` included.

- **Business ids come from configuration**: the corpus manifests of a checkout of the deployed
  SHA, as 10.4 step 5 (`--corpus-dir`, else `VECTAPILOT_CORPUS_DIR`, else the checkout's
  `data/sample`), never from the database. With no business set, FORCE row-level security shows
  a deployed owner zero rows, which would look like an empty database.
  **Known gap** (zara S5): a business registered on the deployed database but missing from those
  manifests is invisible here (a deployed owner cannot list `businesses` under FORCE RLS), and
  its rows are neither counted nor compared.
- **A configured business that is not registered** on a node counts zeros everywhere, so two
  empty databases would read equal. The report names it (`<business>: not registered on the
  <source|restored> node`); on staging and production the last line is then `UNREGISTERED`, exit
  1 [proposal for shesha; zara S4]; locally it is a warning line only.
- **One node** (`VECTAPILOT_MIGRATION_DATABASE_URL` alone, section 3): the counts, for the reading
  at time T. **Two nodes** (also `VECTAPILOT_RESTORED_DATABASE_URL`, the restored or new node's
  owner URL, built the same way): both columns and `restored - source`. Both URLs must be the
  owner's, `ssl=verify-full`, and both databases must carry this environment's marker.
- **The same database twice is refused** (zara B1): before connecting when the two URLs spell one
  database (the host without case or a trailing dot, the port, the database name or, when none
  is given, the user's); after connecting when both reach the same server and database by two
  paths (a private VPC alias, a connection pool in front): the same `current_database()` and
  server start time. The identity is compared, never printed. During a drill, when
  `VECTAPILOT_MIGRATION_DATABASE_URL` is re-pointed, this is what stops a false `equal`.
- **Expiry is counted as of the source server's `now()`** (the purge's own clock, never this
  machine's), and the restored node as of that same instant: the header's "expired as of".

From section 3's terminal, in `apps/api/`:

```sh
# One node: the reading at T. --summary writes a new file only (never overwrites one).
mkdir -p ../../evals/reports/tmp                                   # git-ignored
uv run python -m vectapilot_api.rowcount count --summary ../../evals/reports/tmp/rowcounts-T.txt

# Two nodes: section 3's URL is the source; the restored node's owner password pasted, never typed
read -rs "PW?restored node's owner password (paste): "; echo
export VECTAPILOT_RESTORED_DATABASE_URL="postgresql+asyncpg://vectapilot:${PW}@<restored host>:<port>/vectapilot?ssl=verify-full"
unset PW
pbcopy < /dev/null                                                 # clear the clipboard
uv run python -m vectapilot_api.rowcount count
unset VECTAPILOT_RESTORED_DATABASE_URL
```

**Reading it.** A block per business, a row per table, `handoffs: expired, text held` last
("expired as of" one instant, printed in the header, the same for both nodes), then any
`not registered` lines. With two nodes a cell that differs is marked `<- differs`. The last line
decides:

| Last line | Exit | Meaning |
|---|---|---|
| `row counts: equal (<n> businesses, <m> tables)` | 0 | two nodes, every cell counted and equal |
| `row counts: counted (<n> businesses, <m> tables; one node, nothing compared)` | 0 | one node, every cell counted |
| `row counts: DIFFER (<k> cells)` | 1 | after a restore to T: rows written after T are missing (`-`); a table `absent` on one node is a schema difference: stop |
| `row counts: INCOMPLETE (<k> cells not counted…)` | 1 | a cell shows `not counted (SQLSTATE …)` (57014: a statement timeout); never read as equal |
| `row counts: UNREGISTERED (<k> businesses not registered on a node)` | 1 | staging or production: every cell counted (and equal), but a configured business has no registry row on a node |

Refused (exit 1, `row counts refused: …`) before any connection: no `VECTAPILOT_ENVIRONMENT`, no
owner URL, a URL of the app or purge role, the same database twice by its spelling, a URL without
`verify-full` or a set `SSLKEYLOGFILE`, no usable corpus folder, a `--summary` file that exists.
Refused after connecting: a database marked for another environment, or the same database
reached twice. Exit 2: invalid arguments; it cannot run (`row counts failed on the <node> node,
nothing changed: <error type> (SQLSTATE …)`, a timeout, or any other error by its type only; a
failure on the restored node adds "re-run the command": the source's counts are not kept); or
the `--summary` file could not be written (`--summary not written`; the report is printed first,
and a file that appeared meanwhile is never overwritten). Nothing printed names a URL or a host.
The timeouts (30 s per statement, 300 s per node) are proposals: the drill records the run time.

**Manual fallback** (only to read rows the command does not show, such as 10.4 step 1's
`owner_audit` rows after T, or if the command cannot run) [proposal, not tested]: `psql` is not
installed on shesha's machine, and installing it is a global install, which needs shesha's yes
first (rule 1). Never a psql URL with a password in it: connect through its own variables and let
it prompt for the password (pasted from the secret store):

```sh
export PGHOST=<host> PGPORT=<port> PGUSER=vectapilot PGDATABASE=vectapilot
export PGSSLMODE=verify-full PGSSLROOTCERT=<path to the provider's CA file>
psql
```

then, per business, in one read-only transaction:

```sql
BEGIN READ ONLY;
SELECT set_config('app.business_id', '<business id>', true);
SELECT command, outcome, created_at FROM owner_audit WHERE created_at > '<T>' ORDER BY created_at;
COMMIT;
```

## 11. Creating the database (first time; ananya M1, D10 (a))

The provider's admin user does only three things, once [whether it can: to verify on the day]:

1. Create the owner role `vectapilot`: LOGIN, NOSUPERUSER, CREATEROLE, NOBYPASSRLS.
2. Create the database explicitly, not the provider's default database:
   `CREATE DATABASE vectapilot TEMPLATE template0 ENCODING 'UTF8' LOCALE '<explicit locale>'
   OWNER vectapilot;`. Which locale: [to decide on the day]. The preflight records it, and the
   text-search probe decides whether it works.
3. Create the `vector` extension in that database, if the owner cannot (migration 0001 runs
   `CREATE EXTENSION IF NOT EXISTS vector`).

Why it matters:
- The owner must **own the database**. Provisioning writes the marker with `COMMENT ON DATABASE`,
  which only the database's owner may do. Since PostgreSQL 15 `public` belongs to
  `pg_database_owner` too.
- The owner must **not** have BYPASSRLS. FORCE row-level security then binds it too, and the
  preflight checks `rolbypassrls`.
- A NOSUPERUSER owner needs CREATEROLE, and must have created the app role, to set its password
  (PR 5's S1 finding).
- If the admin user cannot do these steps, D10 and D1 return to shesha.

## 12. Major Postgres upgrades: dump and restore only (ananya M2, ADR 0014)

No major upgrade happens in M10. When one is due:

- **Never the console's in-place major upgrade.** `pg_upgrade` refuses 0005's `regconfig` column
  ("reg* data types in user tables"). 0005's own route (downgrade, upgrade, re-upgrade) fails
  under a NOBYPASSRLS owner: the backfill sees no rows, and `SET NOT NULL` stops with 23502 as
  soon as a chunk exists. Whether the console uses `pg_upgrade`: [to verify].
- **Upgrade by dump and restore** to a new cluster. `pg_dump` writes `ts_config` by name and
  leaves `tsv` out, so the restore recomputes `tsv` under the new server's library.
- **The role that runs the dump must be able to read FORCE row-level-security tables**: a
  superuser or a BYPASSRLS role (D10's criterion). The owner `vectapilot` cannot. DigitalOcean
  gives no superuser [to verify; a quote in the plan says "users cannot access the `superuser`
  role"]; whether its admin user has BYPASSRLS is [to verify] (only an unofficial community post
  says so). **Name the role here once it is verified.** If no role can, D10 and D1 reopen.
- **Never `--enable-row-security`.** Without it, `pg_dump` turns row-level security off for its
  session, and a role that would be filtered gets an error, which is what you want. With it, the
  policies apply: with no `app.business_id` set the business policy matches no row, so **every
  table is written empty, with no error**. Worse, `PGOPTIONS='-c app.business_id=<id>'` makes a
  dump of **one business that looks complete**. `COPY FROM` into a table with row-level security
  is refused too, so the restore needs the same kind of role. (PostgreSQL behaviours to confirm on
  18: [to verify].)

**The procedure** [proposal; zara S4]:
1. Create the new cluster and database as in section 11.
2. **Create the roles before restoring**: the owner `vectapilot`, and `vectapilot_app` and
   `vectapilot_purge` with the same attributes as migrations 0002 and 0017 (NOLOGIN; provisioning
   gives them their logins). Roles are cluster-wide, so `pg_dump` does not carry them, and the
   dump's grants and policies name them.
3. **Stream, never store**: `pg_dump -Fc` from the old cluster piped straight into `pg_restore
   --exit-on-error --single-transaction` on the new one, so no dump file is ever at rest. Run it
   only on a machine where no agent runs, with both connections built as in 10.5's manual
   fallback (no password in a URL).
4. **Check ownership**: every table's `tableowner` in `pg_tables` is `vectapilot` [to verify that
   the restore preserves it].
5. **Compare `pg_policies` counts** between the old and the new cluster.
6. Provision (passwords and the marker; whether the database comment survives the dump: [to
   verify]), then `preflight --after-migrate` (section 4.2).
7. **Compare row counts per business** between the old (source) and the new cluster (restored)
   with 10.5's command, two nodes. Business ids
   come from configuration.

## 13. Rebuilding `tsv` (ananya M2, m1)

`tsv` is computed when a chunk is written, with the database's text library at that time. After
a glibc, ICU or locale change, or a restore onto a newer library, stored values can differ from
what the server would compute now.

- **Trigger:** the preflight's text-search probe changes, or `datcollversion` differs from
  `pg_database_collation_actual_version()`.
- **Options** [proposal; to verify on PostgreSQL 18], each inside a migration:
  - `ALTER TABLE chunks ALTER COLUMN tsv SET EXPRESSION AS (to_tsvector(ts_config, content))`,
    a physical rewrite, so row-level security does not apply;
  - or a `NO FORCE … FORCE` pair around the rebuild inside one migration transaction.
- Rebuild before the stack serves again. It is a table rewrite under a lock (section 4.5).

## 14. Changing the embedding model (ananya M4)

Search refuses mixed models (`require_one_model` raises `ReindexRequired`). The widget turns that
into a hand-off, never an error, so a mismatch is safe but **silent**.

1. Commit the new model to the environment's template (`deploy/env/<environment>.env`) on `main`.
2. **Reindex first**, per business, from section 3's terminal (paid templates need `--max-usd`;
   shesha's alone):

   ```sh
   uv run python -m vectapilot_api.kb reindex --business <id> [--max-usd X]
   ```

   It re-embeds every chunk whose model is not the template's and switches them all in one
   transaction.
3. **Then deploy** the API with the new model. The release task carries the same embedding
   settings as the API, so the preflight's model check now passes.
4. **The window:** between step 2 and step 3, the running API still uses the old model, so every
   `rag` turn of that business hands off. Keep the window short. In M10 every turn hands off
   anyway (the router is off).

If you deploy first instead, production's preflight fails (a chunk under another model) and
staging's warns.

> After PR 14: whether `kb reindex` may run from a `main` commit that is newer than the deployed
> one. PR 8's follow-up N2 would pin HEAD to the deployed commit, which makes step 2 impossible
> before step 3. zara's proposal (a ledger row in the plan; section 18): `kb reindex` alone may
> read a newer `main` template, because it re-embeds stored chunks and reads no corpus file;
> `kb ingest` stays pinned to the deployed commit.

## 15. Staging's life cycle (R11, D5 (a))

1. **Start** it only for a demo or a drill.
   > After PR 14: how to resume or create the two apps and the databases, and what a fresh
   > deploy needs.
2. **Prepare** a fresh database: register the businesses, ingest their documents with the fake
   embedder, add staff (section 6). Then run the smoke.
3. **Demo or drill.** The pages say it is a synthetic, hand-off-only demo, with the "do not enter
   personal information" banner.
4. **Purge** its hand-offs and extractions after each demo or drill (R11). Today:
   - the scheduled purge blanks hand-offs' text only once they have expired
     (`handoff_retention_days`, at least 1 day; 30 in the sample files [placeholder]);
   - **nothing on a deployed stack blanks an unexpired hand-off** (`staff purge-handoffs` is
     refused there);
   - extractions: the admin upload answers 503 until M7's H1, so staging holds none yet.
5. **Destroy it; pausing is not enough for R11** (zara S9). A paused stack keeps every hand-off's
   text for up to 30 days [placeholder] plus the backup retention. **Destroying staging is the
   purge.** Whether App Platform apps and the managed databases can be paused, whether a paused database
   still bills, and whether a destroyed cluster's backups survive (and for how long): [to verify
   on the day].

**Open question for shesha (E3b; recorded here, not decided):** how should staging's unexpired
hand-offs be cleared after a demo? zara's view: neither a blanket `handoff_retention_days = 1`
nor a "blank now" command in M10. `retention_days` is copied from the shared widget file when a
hand-off is created, so a staging value needs a committed staging widget folder. **Destroying
staging after a demo is the real purge.** A request-based erasure command belongs with E3 in M11
(the plan proposes E3c), and never to the purge role.

## 16. First runs: what to check and record

### 16.1 The first staging deploy (PR 17)

- The preflight's recorded lines: server major, pgvector version, the text-search probe and the
  locale fields, role attributes (the owner's `rolbypassrls` included), FORCE on every
  `business_id` table, the marker.
- A `local` command pointed at staging's database refuses (the marker).
- The digest deployed equals the one CI pushed for that SHA on `main`.
- The smoke's output, with its "screen fails closed" line.
- The container memory used, against the plan size (ledger A14). A plumbing measurement.
- The first scheduled purge's `--dry-run` (section 8.5).
- **The global stop, part 1 of its drill** (ledger E5, Q-E5-6 (a); the plan's E5 section, §7):
  the first time a non-superuser owner writes `business_switches` on a real stack. `rowcount
  count` (10.5) before; `paid-calls disable --business` for one business (record its state
  before); both stop commands (one business changed, one already disabled); both again (both
  already); the smoke during the stop (it must pass: its red-flag turn never reads the switch);
  `/readyz` 200, and one hand-off claimed and resolved on the dashboard; the resume block's one
  line; `rowcount count` after (`owner_audit` up by the rows written); the drill business's own
  switches put back. Record the command's printed database time and the widget app's instance
  count. Part 2 (the API's half: probes every 5 s [proposal] across the stop and the resume)
  waits for M7's H1, since until then the red-flag screen hands every message off before the
  switch is read.

### 16.2 The first live (paid) run, M11 (zara's PR 10 review)

- **N9, Voyage's billed tokens:** compare the tokens Voyage bills with the bound the budgeted
  embedder reserves for (`embedding_reservation_micro_usd`). A bill above the bound means the
  reservation undercounts, and it must change before real traffic.
- **N10, `tool_writes` at proposal time:** today the switch stops the write at confirm, so a
  customer can still be shown a card that will fail. Hiding the proposal while writes are off is
  a UX follow-up, not a safety gap (nothing is written).
- **N11, every paid path through the budget and the switch:** extraction, knowledge-base
  ingestion and any later paid path must call the budgeted gateway or the budgeted embedder, so
  `paid_calls` and the per-business cap stop them too. Until then the global stop (section 7)
  does not reach them: they stay behind the boot-time `api_allow_paid_llm` and key
  deactivation (7.4).
- **The global stop, part 3 of its drill** (ledger E5, Q-E5-6 (a)): with only a synthetic
  business enabled and before any real one, a few paid messages, both stop commands, probes as in
  part 2 (16.1), then `opsreport report --business <id> --since <the printed database time + 90
  s>` showing no paid call [proposal: the 90 s, section 7's arithmetic], with the provider's
  usage page as a second view [to verify how fast it updates]; then resume from the resume
  block. Optional [proposal]: set the key `inactive` and back once, to see what a customer gets
  (7.4's "not drilled"). Part 2 on staging comes first.
- **Before production's first paid boot** (D4 (a)): Q4c answered; `guard_routes = on` with M7's H1
  matcher; the budgeted embedder; M5's and M4's H1s and the router; a dedicated Anthropic
  workspace with its spend limit; a dedicated Voyage key with a verified spend limit, or a written
  statement that none exists and the budget is the only cap; a non-synthetic spend file whose daily
  caps × 31 fit `provider_monthly_limit_usd`.

## 17. Facts to verify on the day

Each one is [to verify]. Read it from the provider's own docs or console, date it, and record it.
If one fails, D1 returns to shesha.

**DigitalOcean: App Platform and edge**
- [ ] The request timeout (community threads, unofficial, say 100 s). It must stay above
  `widget_turn_bound_seconds` + 5 s. Write it as `platform.request_timeout_seconds` in
  `deploy/spec/staging.facts.toml` (empty until then; the plan refuses).
- [ ] Whether a rollback re-runs the pre-deploy (release) job.
- [ ] Whether a failed pre-deploy job blocks the deploy (the plan quotes "blocks deployment").
- [ ] Whether a new deployment whose health check fails leaves the old instances serving (7.3).
- [ ] The health-check `timeout_seconds`, drain and SIGTERM grace, and how many instances are
  replaced at a time.
- [ ] The CDN's cache-status header name and values (`cf-cache-status`? `hit`, `stale`,
  `updating`, `revalidated`?) (zara's answer 8).
- [ ] Which client-address header the platform sets and trusts (`do-connecting-ip`?) (zara's
  answer 8).
- [ ] The platform proxy's addresses or networks, for `FORWARDED_ALLOW_IPS` (zara's answer 8),
  written as `process.FORWARDED_ALLOW_IPS` in the facts file (proxy.py's rules check it).
- [ ] That App Platform accepts a GHCR image by digest (its deploy-from-container-images page
  documents `digest` with a `sha256:` prefix and "AMD64" images only, read 2026-12-24), that a
  personal account's name works as GHCR's `registry`, and that the image is public.
- [ ] (PR 14b) That `POST /v2/apps/propose` accepts `deploy/spec/staging.spec.json`'s specs as
  written: the `SCHEDULED` job kind and `schedule` (missing from the OpenAPI job schema), a
  SECRET variable without a value on first create, the app-level `alerts`
  (`DEPLOYMENT_FAILED`) and where their notifications go (alert destinations: e-mail or other;
  none is set in the spec yet), `run_command` on the image's two jobs (and whether it runs
  through a shell: the services carry none since Q3 (a)), and the purge's `time_zone` as an IANA
  name (the facts file checks it against this machine's tz database).
- [ ] (PR 14b) The database's backend connection count for the node created (the facts file says
  22) and how many of them the provider reserves for itself: the app role's limit plus 3 (the
  purge role's 2 and one owner connection) must fit (zara's N1).
- [ ] (PR 14b) That `${APP_URL}` resolves to exactly `https://<the app's host>` (no path, no
  trailing slash), or each API refuses to start; then commit the staff app's value as
  `VECTAPILOT_STAFF_PUBLIC_ORIGIN`.
- [ ] Whether a scheduled job can alert on failure (8.2).
- [ ] Whether apps can be paused, and what a paused stack bills (15).
- [ ] How App Platform decides cutover: does traffic move once `/healthz` passes (4.3)?
- [ ] Log retention, and where logs, backups and the registry are stored.
- [ ] The release job's cost.

**DigitalOcean: accounts and tokens**
- [ ] The smallest token scope set that can deploy (no `database:*`, no `app:access_console`), and
  whether `app:read` returns environment values.
- [ ] A short-lived trusted-source entry for shesha's address on the managed database.
- [ ] That the token reaches every app in its team (the plan reads no per-project scope).

**DigitalOcean: Managed PostgreSQL**
- [ ] The installed `vector` version (the preflight needs at least 0.8.2), and whether the quoted
  1 GiB node belongs to the product line whose page lists `vector`.
- [ ] Whether the admin user `doadmin` has BYPASSRLS.
- [ ] Whether the admin user can create the owner role, the database explicitly (`TEMPLATE
  template0`, `ENCODING 'UTF8'`, an explicit locale, `OWNER vectapilot`) and the `vector`
  extension.
- [ ] Which role can dump and restore the FORCE row-level-security tables.
- [ ] Whether the console's in-place major upgrade uses `pg_upgrade`.
- [ ] Point-in-time recovery's 7 days, restore to a new node, on-demand backups, daily backup
  retention.
- [ ] The backend connections of the chosen node (the plan quotes 22 on 1 GiB).
- [ ] Where to download the CA certificate, and that `verify-full` works with it.
- [ ] (ledger N11, shesha) The CA's SHA-256 fingerprint: once the database exists, compute it
  from the downloaded file (section 3's `openssl x509` line; 64 lowercase hex digits) and commit
  it as `VECTAPILOT_DATABASE_CA_SHA256=` in `deploy/env/staging.env` (and in `production.env`
  when PR 14 adds it) by a pull request. Until then the value is empty, marked
  `[to verify on the day; shesha]`, and so: every deployed command and a deployed API refuse to
  connect (`db.require_tls`, Settings); `evalgate release --environment <env>` blocks at `demo`
  and `pilot` with that environment's template reason (only the target's: zara's S2); the deploy
  smoke refuses (exit 2). Never invent a value to get past this. Before committing it,
  cross-check the CA through a **second channel** (zara's N4): fetch the CA certificate once
  from the console and once from the API (`doctl databases get-ca <database id>` [to verify on
  the day: the command and its output format]) and compare both fingerprints; one download
  alone could be a planted file.
- [ ] (ledger N17, zara's S3) Whether DigitalOcean's managed Postgres CA is **per project or per
  cluster** (one pin for staging and production, or one each; and whether a restore to a new
  node, 10.3, brings a new CA and so a new pin).
- [ ] (PR 14) The CA file is mounted or baked into the API's, the release task's and every job's
  container as a **regular file** at an absolute path (no symbolic link, at most 64 KiB, PEM
  certificates only, and writable by neither its group, others nor the app user: the check
  refuses `g+w` and `o+w`, zara's N5), `PGSSLROOTCERT` names it, and
  `VECTAPILOT_DATABASE_CA_SHA256` is rendered from the committed template, never typed into the
  spec by hand. App Platform has no file mounts [to verify on the day], so PR 14 either bakes
  the CA into the image (a `COPY` with `--chmod=0444`, then a rebuild when the CA rotates) or
  writes it at start from a non-secret variable; either way the pin, not the file, is the check.
  asyncpg re-reads the file at every new connection while the check runs when an engine is
  built: a file that can change after start-up is outside the check (N11's TOCTOU note; ledger
  N17's `cadata` proposal closes it).
- [ ] (PR 14) The deploy workflow passes `--environment` to `evalgate release` (required since
  zara's S2), and the rollback mode renders the pin as N17 decides.
- [ ] How the owner's password is reset.
- [ ] That "users cannot access the `superuser` role" still holds (12).
- [ ] Whether a restore copies the trusted sources (10.4), and whether the restored cluster
  brings back the roles' passwords as of the restore point (10.2).
- [ ] Whether a point-in-time restore keeps the database's comment, the deployment marker
  (10.3 step 4, 10.4 step 1): without it the row-count command refuses the restored node until
  provisioning marks it.
- [ ] Whether a destroyed cluster's backups survive, and for how long (10.3, 15).
- [ ] Which role may end another role's connections (`pg_terminate_backend`) (9.3).

- [ ] That the platform sets none of `OPENSSL_CONF`, `SSL_CERT_FILE`, `SSL_CERT_DIR`,
  `SSLKEYLOGFILE` or `PGSSL*` in the apps' or the jobs' environment: a deployed API and every
  command refuse them (ledger N8), so one set by the platform stops startup. Nor may it mount
  anything at the app user's `~/.postgresql/root.crl` (the image creates no home directory;
  ledger N13 refuses the file the same way).
- [ ] (PR 14) That the app spec never sets `HOME` to a writable directory in the image: asyncpg
  reads `~/.postgresql/root.crl` on every new connection, while N13's check runs at start-up.

**DigitalOcean: Managed Valkey**
- [ ] Whether it persists data, and its eviction policy (budget and limit keys need
  `noeviction`).
- [ ] Whether its certificate chains to a public CA (if not, PR 14 adds a CA-file setting).
- [ ] Whether the default user's password can be reset.

**PostgreSQL 18 behaviours**
- [ ] `pg_dump` errors on FORCE row-level-security tables for a role without BYPASSRLS; with
  `--enable-row-security` it writes silently empty tables; `COPY FROM` into a table with
  row-level security is refused.
- [ ] Whether a database comment survives a dump and restore.
- [ ] Whether `pg_restore` keeps `tableowner = 'vectapilot'` when run as the admin role (12).
- [ ] The two `tsv` rebuild options (section 13).

**GitHub**
- [ ] Whether required reviewers on Environments are available for this repository's plan.
- [ ] The GraphQL mutation that approves a pending deployment (`approveDeployments`?) in
  GitHub's GraphQL reference (section 1).
- [ ] DigitalOcean's deploy action: its name, publisher and commit SHA, checked with `gh api`,
  then proposed under rule 11.

**Anthropic and Voyage** (shesha, from their docs or dashboards)
- [ ] Anthropic: the Admin API key `status` values, the workspace spend-limit error (both quoted
  in the plan; re-read).
- [ ] Voyage: API region and data residency, whether a provider spend limit exists, whether the
  training opt-out is done, Hindi and Telugu support, how to deactivate a key, and how billed
  tokens are reported (16.2, N9).

## 18. Open questions for shesha

Each one is a question, not a decision. The recommendation comes first: zara's view from her
review of this runbook (2026-12-17), unless it says otherwise. The plan records each as a
proposal for shesha.

1. **A global stop for production** (7.3). **Decided by shesha 2026-12-23 (ledger E5, Q-E5-1 to
   Q-E5-8, each as recommended) and built the same day** (`m10/global-stop`): `owner
   paid-calls|tool-writes disable --all-configured`, section 7's "Stop everything". zara's
   review applied the same day (shesha: Q-B1, Q-S1, Q-S2, each (a)): `NOTHING STOPPED` when no
   configured business is registered, time limits and each line as it finishes, and a second
   run from the deployed SHA's checkout when it differs from `main`.
   `api_allow_paid_llm` is a boot-time setting, never a way to stop production (7.3). Still to
   do: the three-part drill (16.1 part 1 in PR 17; part 2 once M7's H1 exists; 16.2 part 3 at
   production's first paid boot).
2. **Staging's unexpired hand-offs** (E3b, section 15). Recommendation: destroy staging after each
   demo. Pausing does not satisfy R11.
3. **Erasure on a deployed stack** (8.4, 10.2): a business removed from the manifests, and a
   request to erase one person's data, have no path today. Recommendation: E3c, an owner-run,
   audited erasure per request and per departed business, never the purge role, in M11 with Q4c.
   Until then, the interim rule in 8.4.
4. **Reindex before deploy versus HEAD pinned to the deployed commit** (section 14).
   Recommendation: `kb reindex` alone may read a newer `main` template, because it re-embeds
   stored chunks and reads no corpus file; `kb ingest` stays pinned.
5. **A per-business row-count command** (10.5). **Built 2026-12-18** (ledger N7, shesha's
   choice to build it before PR 17): `python -m vectapilot_api.rowcount count`, to zara's
   requirements and her review of it. Still open [proposals for shesha]: 10.3 step 4's order
   (compare as soon as the restored node is reachable, before 10.4's re-applied commands and any
   purge), and an `UNREGISTERED` verdict that blocks on staging and production (10.5). Not
   planned: comparing with a recorded file (`--against`); the drill's idle source is enough.
6. **zara's smoke recommendations** (4.3): five stay undecided; she withdrew the one about
   purging the smoke's hand-offs.
7. **D35 (b) before the DigitalOcean token** (section 1). **Decided 2026-12-23** (shesha, D-l):
   the separate agent token exists before shesha stores the DigitalOcean token as an Environment
   secret; zara's seven extra deny patterns were added the same day. It no longer blocks PR 14's
   merges. Open: only the token itself (shesha's).
8. **An explicit smoke environment allowlist** (4.3). **Built 2026-12-17** (ledger N9, shesha's
   choice to build it before PR 14): production is refused by a rule in code, not by a missing
   file. What stays open: whether the smoke should ever run on production, and in what form
   (it queues urgent hand-offs for real staff); until shesha decides, it is refused.
9. **Refuse `SSLKEYLOGFILE` in code** (section 3). Built for the database on 2026-12-17 and for
   Redis on 2026-12-18 (ledger N8): outside the plain environments `require_tls` refuses a set
   `SSLKEYLOGFILE`, `PGSSLCRL`, `PGSSLMINPROTOCOLVERSION`, `PGSSLMAXPROTOCOLVERSION` or
   `OPENSSL_CONF`, and the API's Settings and `cache purge` refuse `SSLKEYLOGFILE`,
   `SSL_CERT_FILE`, `SSL_CERT_DIR` or `OPENSSL_CONF` for Redis. So, outside local, test and ci,
   for the variables named, a TLS key log can never record an owner session and no planted CA,
   OpenSSL configuration or version setting reaches either TLS client. Built 2026-12-18 too
   (ledger N13, N14): `~/.postgresql/root.crl` is refused while `PGSSLCRL` is unset, and local,
   test and ci accept only local Redis URLs. Built 2026-12-21 (ledger N11, N12, shesha's
   choice to build them before PR 14): `PGSSLROOTCERT` is required, absolute and pinned by
   `VECTAPILOT_DATABASE_CA_SHA256` (the template's value stays empty until shesha fills it on the
   day, section 17), and the deploy smoke refuses `SSL_CERT_FILE`, `SSL_CERT_DIR` and
   `OPENSSL_CONF` outside local, test and ci. zara's review (2026-12-21) added: a database URL
   must name a network host (no Unix socket), the CA file may not be group- or world-writable,
   and `evalgate release` checks only its `--environment`'s pin. Still open [proposals for
   shesha]: whether owner commands should read the pin from HEAD's template themselves instead
   of the shell (today the shell's value is checked against the file, and section 3 takes it
   from the template); ledger N17 (a) the CA's scope and (d) a CA-rotation step [to verify on
   the day], and (c) one `SSLContext` per engine from the checked bytes (recommended before the
   first deploy). Decided 2026-12-23 (shesha): N17 (b), a rollback uses the target SHA's pin and
   is refused when it differs from `main`'s, with the CA baked into the image (D-h (b)(i)); and
   PR 14 runs the smoke as `python -I -m …` (D-j (a), ledger N12). Keep the `unset` in section 3
   either way.
10. **A hold that does not travel with the image** (4.4, 8.3). **Built 2026-12-23** (ledger N10,
    migration 0020, decided by shesha 2026-12-22): the binding hold lives in the database
    (`owner m11-hold`), so an older image's purge fails for a held business. Open: section 4.4's
    check and PR 14e's refusal stay until PR 17's drill proves the hold on staging (Q-N10-6
    (a)).

## 19. Placeholders left for PR 14

1. 4.1: the repository-only dry run and its report (`make plan-deploy`, built in PR 14a; the
   rendered platform spec built in PR 14b).
2. 4.2: the deploy command, its inputs, the Environment approval and the app order.
3. 4.3: where the smoke runs, and how its exit 1 turns the run red and prints the `make
   rollback` line for shesha (D-j (a), 2026-12-23: no automatic rollback until two green runs by
   hand; exit 2 alerts without a rollback).
4. 4.3: the GitHub Deployments record and the run summary.
5. 4.4: the rollback command and how it resolves the target digest.
6. 4.4: suspending and resuming the purge schedule; refusing a rollback that closes an open
   window.
7. 5: instances replaced at a time (graceful shutdown and drain: PR 14b).
8. 6: `VECTAPILOT_STAFF_PUBLIC_ORIGIN` in `staging.env`, and `production.env`.
9. 7.3: done in PR 14b (the template; staging cannot set it).
10. 8.2: the purge's automatic alert on exit 1 before production (D-i (b), decided 2026-12-24:
    staging's weekly check is written in 8.2; the schedule entry: PR 14b) and where its log is
    read.
11. 9.2: the order for a routine database password change (where each secret sits: PR 14b).
12. 10.3: pointing the stack at a restored node, and destroying the drill node.
13. 14: whether `kb reindex` may run ahead of the deployed commit.
14. 15: starting, resuming, pausing and destroying staging in platform terms.
