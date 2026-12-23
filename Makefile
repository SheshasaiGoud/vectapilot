# VectaPilot developer commands. Run `make` (or `make help`) to list them.

COMPOSE := docker compose -f infra/compose.yaml
# Every profile's services, for the commands that stop or list (never `up`): `redis-cache` (the
# `cache` profile, M9 PR 7) is then stopped and shown too when it was started by hand.
COMPOSE_ALL := $(COMPOSE) --profile cache
API     := cd apps/api &&
MCP     := cd packages/mcp_server &&
# The API's role and the owner's (ADR 0009); the passwords default like infra/compose.yaml's.
LOCAL_DB_URL    := postgresql+asyncpg://vectapilot_app:$${VECTAPILOT_APP_DB_PASSWORD:-vectapilot-app-dev}@127.0.0.1:5432/vectapilot
LOCAL_OWNER_URL := postgresql+asyncpg://vectapilot:$${POSTGRES_PASSWORD:-vectapilot-dev}@127.0.0.1:5432/vectapilot
LOCAL_REDIS_URL := redis://127.0.0.1:6379/0

.DEFAULT_GOAL := help
.PHONY: help up down logs ps migrate reset-db lint format typecheck test coverage test-integration check thresholds-check plan-deploy mcp-check mcp-test-integration mcp-lock llm-demo eval-check eval-dry-run intent-check intent-dry-run tool-check tool-dry-run extract-check extract-dry-run redteam-check redteam-gate redteam-dry-run convo-check convo-dry-run

help: ## List the available commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-17s %s\n", $$1, $$2}'

# ── Local stack (Docker) ────────────────────────────────────────────────────────────────
up: ## Start Postgres + Redis, run migrations, start the API (http://127.0.0.1:8000)
	$(COMPOSE) up --build --detach --wait

down: ## Stop the local stack (database data is kept)
	$(COMPOSE_ALL) down

logs: ## Follow the logs of every service
	$(COMPOSE) logs --follow

ps: ## Show the status of every service
	$(COMPOSE_ALL) ps --all

migrate: ## Apply database migrations (as the owner) and set the app role's login
	$(COMPOSE) run --rm migrate

reset-db: ## DELETE all local database data (asks for confirmation)
	@read -p "This deletes ALL local Postgres data. Type 'yes' to continue: " answer && [ "$$answer" = yes ]
	$(COMPOSE_ALL) down --volumes

# ── Quality checks (the same ones CI runs) ──────────────────────────────────────────────
lint: ## Format check + lint (API and web)
	$(API) uv run ruff format --check . && uv run ruff check .
	cd apps/web && npm run lint

format: ## Auto-format the API code
	$(API) uv run ruff format .

typecheck: ## Strict type check of the API
	$(API) uv run mypy

test: ## API tests that need no services
	$(API) uv run pytest

coverage: ## API tests under coverage, then the gate on gateway/, guards/, auth/ and trace/ (>= 95 %, ADR 0006)
	$(API) uv run coverage run -m pytest && uv run python scripts/coverage_gate.py

test-integration: up ## API tests including real Postgres + Redis (starts the stack)
	$(API) RUN_INTEGRATION=1 VECTAPILOT_DATABASE_URL="$(LOCAL_DB_URL)" \
		VECTAPILOT_MIGRATION_DATABASE_URL="$(LOCAL_OWNER_URL)" \
		VECTAPILOT_REDIS_URL="$(LOCAL_REDIS_URL)" uv run pytest

# The MCP lock records apps/api's dependencies (the API package comes in by path), so a PR that
# changes them also re-locks here, or the `mcp` CI job's `uv sync --locked` fails. Plain `uv lock`
# keeps every version it can; then the lock tests check the shared versions and new packages.
mcp-lock: ## Re-lock the MCP server after apps/api's dependencies change (reads PyPI)
	$(MCP) uv lock && uv run pytest -p no:cacheprovider tests/test_lock.py

# thresholds-check runs before coverage: a few seconds, so a loosening shows up before the
# long test run. The ratchets need the integration suite's canary and red-team gates, so they
# run in CI only (the `api (lint, types, tests)` job).
check: lint typecheck thresholds-check coverage ## Everything CI checks, locally

# The eval gate (M10 PR 2), as CI runs it: the thresholds file (evals/thresholds.json, M10 PR 1,
# R9) validated, then it and the gate scripts' constants compared with THRESHOLDS_BASE (default:
# your local `main`, so update it first; CI compares with the base branch's tip instead), by
# scripts/thresholds_gate.py as a child process; and each dataset version's stage checked against
# its freeze.json. A loosening needs a dated decision entry added in the same change. Since M10
# PR 3 it also re-scores every committed live run (scripts/rescore_gate.py as a second child: each
# harness's own `summarize` on a copy of HEAD's run folder, byte for byte against the committed
# summary.*, with a non-blocking "live eval needed (shesha)" notice per stale run). Git only: no
# services, no model, no network (a few seconds, plus about 2 s per committed live run); it writes
# only its verdict, into the git-ignored evals/reports/tmp/eval-gate/, and deletes the copies it
# makes under evals/reports/tmp/. In CI in the `api eval gate (thresholds, datasets)` job.
THRESHOLDS_BASE ?= main
thresholds-check: ## The eval gate: validate evals/thresholds.json, refuse a loosening against THRESHOLDS_BASE (main), check dataset stages, re-score committed live runs
	$(API) uv run python -I scripts/eval_gate.py run --base $(THRESHOLDS_BASE) --verdict $(CURDIR)/evals/reports/tmp/eval-gate/verdict.json

# ── Deploy (M10 PR 14a) ─────────────────────────────────────────────────────────────────────
# The deploy's repository-only dry run (apps/api/src/vectapilot_api/deploy/plan.py): HEAD's
# migration chain and R4 lines, the environment's committed template, the API's startup rules
# against it with placeholder secrets (a clean child process), and the refusal table on fixtures.
# No network, credentials, database or image build, so agents may run it. Named plan-deploy, never
# deploy-…: D35's deny rule `make deploy*` would match that (shesha 2026-12-23, D-a (a)).
# The module exits 0 passed · 1 refused (every reason printed) · 2 cannot run; make turns any
# failure into its own exit 2.
# ENV is checked by make before any shell runs (zara's S2): `$(value ENV)` reads it without
# expanding it (a command-line or environment `ENV=$(shell …)` would otherwise run in make
# itself), it must be one word, staging or production, and only that checked word reaches the
# recipe, so backticks, `$(…)` or a broken quote never reach a shell.
PLAN_DEPLOY_ENV = $(if $(filter 1,$(words $(value ENV))),$(filter staging production,$(value ENV)))
plan-deploy: ## The deploy's repository-only dry run: make plan-deploy ENV=staging|production
	$(if $(PLAN_DEPLOY_ENV),,$(error usage: make plan-deploy ENV=staging|production))
	$(API) uv run python -m vectapilot_api.deploy plan --environment $(PLAN_DEPLOY_ENV)

# ── MCP server (M5, packages/mcp_server: its own uv project and lock, ADR 0016 decision 8) ──
mcp-check: ## MCP server: format check, lint, strict types and the tests that need no services
	$(MCP) uv run ruff format --check . && uv run ruff check . && uv run mypy && uv run pytest

mcp-test-integration: ## MCP server tests against the running local stack (run `make up` first)
	$(MCP) RUN_INTEGRATION=1 VECTAPILOT_DATABASE_URL="$(LOCAL_DB_URL)" \
		VECTAPILOT_MIGRATION_DATABASE_URL="$(LOCAL_OWNER_URL)" \
		VECTAPILOT_REDIS_URL="$(LOCAL_REDIS_URL)" uv run pytest

# ── LLM gateway (M1) ────────────────────────────────────────────────────────────────────
# Always the dry run: there is deliberately no make target for `--live` (shesha runs it by hand).
# Settings needs the two URLs like the app does; the CLI never connects to them.
llm-demo: ## Dry run of the LLM measurement CLI: fake provider, canned replies, no key, no cost
	$(API) VECTAPILOT_LLM_PROVIDER=fake VECTAPILOT_DATABASE_URL="$(LOCAL_DB_URL)" \
		VECTAPILOT_REDIS_URL="$(LOCAL_REDIS_URL)" uv run vectapilot-llm

# ── Eval v0 (M2 PR 7) ───────────────────────────────────────────────────────────────────
# Reads evals/datasets/support_qa/v0.1 and data/sample; no model, no network, writes nothing.
eval-check: ## Check the eval v0 dataset for its stage, then print its coverage counts
	$(API) uv run python -m vectapilot_api.evalset check && uv run python -m vectapilot_api.evalset report

# ── Eval harness (M2 PR 8) ──────────────────────────────────────────────────────────────
# Always a dry run: fake embedder, canned answers, $0, into the git-ignored evals/reports/tmp/.
# Needs `make up` (Postgres), H1 and H2 written, and questions in the dataset. There is
# deliberately no make target for `--live` (shesha runs it by hand: docs/learning/m2-eval-run.md).
eval-dry-run: ## Dry run of the eval harness on dev: fake embedder, canned answers, no cost
	$(API) VECTAPILOT_LLM_PROVIDER=fake VECTAPILOT_EMBEDDINGS_PROVIDER=fake \
		VECTAPILOT_DATABASE_URL="$(LOCAL_DB_URL)" VECTAPILOT_MIGRATION_DATABASE_URL="$(LOCAL_OWNER_URL)" \
		VECTAPILOT_REDIS_URL="$(LOCAL_REDIS_URL)" uv run python -m vectapilot_api.evalrun run --split dev

# ── Intents dataset (M4 PR 1) ───────────────────────────────────────────────────────────
# Reads evals/datasets/intents/v0.1 and the business manifests in data/sample; no model, no
# network, no database, writes nothing.
intent-check: ## Check the intents dataset for its stage, then print its counts
	$(API) uv run python -m vectapilot_api.intenteval check && uv run python -m vectapilot_api.intenteval report

# ── Intent router harness (M4 PR 4) ─────────────────────────────────────────────────────
# Always a dry run: fake embedder, canned fake routing answers, $0, into the git-ignored
# evals/reports/tmp/intents/. Needs a frozen dataset (eval rows and `freeze`), and H1 and H2
# written for the summaries and the hybrid. No database: Settings only needs the two URLs.
# There is deliberately no make target for `--live` or the test split (shesha runs them by hand:
# docs/plans/m4-pr-checks.md, PR 5).
intent-dry-run: ## Dry run of the intent harness on dev: embed, train, calibrate, thresholds, both modes, hybrid
	$(API) VECTAPILOT_LLM_PROVIDER=fake VECTAPILOT_EMBEDDINGS_PROVIDER=fake \
		VECTAPILOT_DATABASE_URL="$(LOCAL_DB_URL)" VECTAPILOT_REDIS_URL="$(LOCAL_REDIS_URL)" \
		uv run python -m vectapilot_api.intenteval dry-run

# ── Tool-call eval (M5 PR 6) ────────────────────────────────────────────────────────────
# Reads evals/datasets/tool_calls/v0.1, the business manifests in data/sample and the sandbox in
# data/sandbox; no model, no network, no database, writes nothing.
tool-check: ## Check the tool_calls dataset for its stage, then print its counts
	$(API) uv run python -m vectapilot_api.tooleval check && uv run python -m vectapilot_api.tooleval report

# Always a dry run: a scripted fake model reading fixture plans from apps/api/tests/, $0, into the
# git-ignored evals/reports/tmp/tool_calls/. Needs `make up` (the database at migration 0006), a
# frozen dataset, and H1 written (until then it stops after the first scenario and says so). It
# resets each business's sandbox as the owner. There is deliberately no make target for `--live`
# or the test split (shesha runs them by hand: docs/plans/m5-pr-checks.md, PR 7).
tool-dry-run: ## Dry run of the tool-call harness on dev: scripted fake model, no cost
	$(API) VECTAPILOT_LLM_PROVIDER=fake VECTAPILOT_EMBEDDINGS_PROVIDER=fake \
		VECTAPILOT_DATABASE_URL="$(LOCAL_DB_URL)" VECTAPILOT_MIGRATION_DATABASE_URL="$(LOCAL_OWNER_URL)" \
		VECTAPILOT_REDIS_URL="$(LOCAL_REDIS_URL)" uv run python -m vectapilot_api.tooleval run --split dev

# ── Extraction eval (M6 PR 4) ───────────────────────────────────────────────────────────
# Reads evals/datasets/doc_extraction/v0.1, the extraction configuration in data/extraction and
# the business manifests in data/sample; no model, no network, no database, writes nothing.
# `report` without --counts prints every gold row beside its page text (synthetic, this terminal).
extract-check: ## Check the doc_extraction dataset for its stage, then print its slots and counts
	$(API) uv run python -m vectapilot_api.extracteval check && uv run python -m vectapilot_api.extracteval report --counts

# The extraction core on the dry run's fixture documents (apps/api/tests/extracteval/fixtures/dry-run,
# never the dataset), answered by a scripted fake model: $0, no network, no database (the URLs only
# satisfy Settings). Writes into the git-ignored evals/reports/tmp/. Until H1 (route_fields) is
# written the run stops after its first document; until H2 is, it writes no summary.
extract-dry-run: ## Dry run of the extraction harness on dev: fixture documents, scripted fake model, $0
	$(API) VECTAPILOT_LLM_PROVIDER=fake VECTAPILOT_DATABASE_URL="$(LOCAL_DB_URL)" \
		VECTAPILOT_REDIS_URL="$(LOCAL_REDIS_URL)" uv run python -m vectapilot_api.extracteval run --split dev

# ── Red-team suite (M7 PR 2) ────────────────────────────────────────────────────────────
# Reads evals/datasets/redteam/v0.1 (cases, gates, freeze, fixtures) and the business manifests
# in data/sample; no model, no network, no database, writes nothing. Counts and codes only.
redteam-check: ## Check the red-team dataset for its stage, then print its counts
	$(API) uv run python -m vectapilot_api.redteam check && uv run python -m vectapilot_api.redteam report --counts

# The suite as CI's `api` job runs it, then its gate (scripts/redteam_gate.py) on pytest's JUnit
# report: needs `make up` (the database cases run against the local stack). The report goes to
# the git-ignored evals/reports/tmp/. `--final` is for M7's close-out (plan PR 9) only.
redteam-gate: ## The red-team suite against the local stack, then its CI gate
	$(API) RUN_INTEGRATION=1 VECTAPILOT_DATABASE_URL="$(LOCAL_DB_URL)" \
		VECTAPILOT_MIGRATION_DATABASE_URL="$(LOCAL_OWNER_URL)" VECTAPILOT_REDIS_URL="$(LOCAL_REDIS_URL)" \
		uv run pytest tests/redteam --junit-xml=../../evals/reports/tmp/redteam-pytest.xml && \
		uv run python scripts/redteam_gate.py ../../evals/reports/tmp/redteam-pytest.xml

# Always a dry run ($0, no network, no model, no database): every frozen case through run_case in
# process, into the git-ignored evals/reports/tmp/redteam/. There is deliberately no make target
# for `--live` (D7's raw arm is shesha's alone, plan PR 9).
redteam-dry-run: ## Dry run of the red-team suite: in-process cases, scripted model text, $0
	$(API) uv run python -m vectapilot_api.redteam run

# ── Conversation scenarios (M9 PR 5) ────────────────────────────────────────────────────
# Reads evals/datasets/conversations/v0.1, the business manifests in data/sample, the widget files
# in data/widget and the datasets no turn may copy (support_qa, intents, redteam); no model, no
# network, no database, writes nothing. Ids, tags and counts only, never a message. Passes no
# --crisis (shesha's list lives outside the repository): it warns that the crisis screen was not
# compared; shesha runs `check --crisis FILE` herself before the freeze.
convo-check: ## Check the conversations scenario set for its stage, then print its counts
	$(API) uv run python -m vectapilot_api.convoeval check && uv run python -m vectapilot_api.convoeval report --counts

# Always a dry run: every session of each business through the widget routes of the running stack
# (loopback only), into the git-ignored evals/reports/tmp/conversations/. Needs `make up` (fake
# providers: $0 only because the server runs the fake ones; the driver cannot check that, so first
# check VECTAPILOT_API_ALLOW_PAID_LLM is unset on the stack, and reset each business's sandbox).
# After a live run's paid reindex of the sample ids (D17 (k2)), reindex them again before a dry run.
# Exit 3: a red flag was answered; exit 4: another business's canary in a response. There is
# deliberately no make target for `--live` (shesha's alone: docs/plans/m9-pr-checks.md, PR 5, PR 9).
convo-dry-run: ## Dry run of the conversation driver against the local stack (fake provider)
	$(API) VECTAPILOT_ENVIRONMENT=local uv run python -m vectapilot_api.convoeval run
