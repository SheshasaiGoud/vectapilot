# ADR 0022 — The API tests in CI as 4 parallel shards behind one required check

- **Status:** accepted · 2026-12-10 (shesha, as written) · shesha decided the direction on 2026-12-09 ("Shard into 4 parallel jobs";
  keep "require branches to be up to date" on). This is PR A of M10's plan
  (`docs/plans/m10-pr-checks.md`) and follows its D24 (a) and D25 (a)
  (ADR 0021, deploy and CI evals). The details below are sofia-frontend's, reviewed read-only by
  diego-backend, noah-evals and zara-safety (findings applied); shesha accepted them on
  2026-12-10, with the artifact actions `actions/upload-artifact@v7` and
  `actions/download-artifact@v8` (rule 11). maya owns this record.

**Context.** CI's `api (lint, types, tests)` job ran lint, types and every test (about 14,600,
integration included, against Postgres and Redis service containers) under coverage, then four
gates on pytest's JUnit report and the coverage data. On 2026-12-09 the lead measured it on CI at
22-32 minutes per run, 21-31 of them in the tests, near its 35-minute limit; the other jobs take
under 6. Coverage (`branch = true`) costs about 4× locally. With strict branch protection every
pull request waits for this job after each update of `main`.

**Options.**
- (a) Keep one job, raise the timeout: no faster, and the limit keeps moving.
- (b) Run without coverage on pull requests: drops the ADR 0006/0018/0019/0020 coverage gates
  from the required check.
- (c) A test-parallelism package (pytest-xdist and similar): a new dependency, and per-worker
  databases would change how the integration tests isolate (ADR 0009).
- (d) Shard by file across parallel jobs, each with its own database, behind one combining job
  that keeps the old check name and every gate.

**Decision.** (d), with no new package.
- **Split** (`apps/api/tests/sharding.py`, hooked in `tests/conftest.py`):
  `VECTAPILOT_TEST_SHARD=k/N` keeps shard k's files and reports the rest as deselected; unset runs
  everything (local runs and `make check` unchanged). Whole files, weight = collected tests per
  file (no timing table to go stale), greedy heaviest-first, deterministic (sorting and integer
  sums only). Made before `-k`, `-m` and `--deselect`. A malformed value stops the run; an empty
  shard exits 5. Each report carries the suite property `vectapilot_test_shard`, written through
  pytest's private `_pytest.junitxml.xml_key` (the public fixture would not run in a shard whose
  tests all skip): it fails loudly on a rename, and a child-run test pins it.
- **Jobs** (`.github/workflows/ci.yml`): `api (lint, types)`; `api tests (shard k)` × 4
  (`fail-fast: false`, own Postgres with the pinned digest and Redis, migrations, app-role login,
  `RUN_INTEGRATION=1`, own coverage data and JUnit file, uploaded only after green tests); and
  `api (lint, types, tests)`, the combining job and the required check (D24 (a): the name stays,
  so branch protection needs no change), with `if: always()` (GitHub counts a skipped required
  check as passing), whose first step fails unless every needed job's result is `success`.
  M10's PR 2 adds its services-free eval-gate job to that `needs` list (D24 (a)).
- **Gates, in the combining job:** a full `pytest --collect-only` (it needs no database); the
  shard gate (`scripts/shard_gate.py`, the one owner of "every collected test exactly once":
  none missing, duplicated, unexpected or failed; N reports with the right property, none empty);
  the merge into one report; the canary, red-team and parity gates on it, unchanged; a check
  that all N coverage data files are readable with branch data (`scripts/coverage_inputs.py`:
  `coverage combine` only warns on a broken input); `coverage combine`; the coverage gate,
  unchanged.
- **Flakes** (D25 (a)): no automatic retry, no rerun plugin, no quarantine list.
- **Artifacts:** the repository is public, so the JUnit report and the coverage data are kept for
  1 day. No failure text (uploaded only after green tests) and no captured output
  (`junit_logging` keeps pytest's default "no"). Tests pin the upload step, the read-only token
  and the absence of `junit_logging`. They are same-run data: no `workflow_run` or
  `pull_request_target` workflow with a write token or secrets may ever read them.

**Consequences.** The required check's name and its guarantees are unchanged; branch protection
needs no change. Wall time: diego-backend estimated about 14-15 minutes in the slowest run seen
so far (an estimate, 2026-12-09); the PR measures every shard's and the combining job's wall
time over two consecutive green full runs (M10 plan, PR A). Five runners instead of one per run,
each paying setup (checkout, uv sync, migrations). The split is by count, not time: shard 3 holds
most of the slow database tests, so its timeout (30 minutes) stays generous until per-shard
times are measured. Each shard starts from a fresh database, so a test that silently depended on
another file's leftovers fails in CI only (that is a fix, not a flake, under D25 (a)). "Re-run
failed jobs" relies on the first attempt's artifacts; after their day expires, re-run all jobs
(it fails closed, never open). Gates still protect against accidents, not a malicious pull
request (the workflow and gates come from its head); human review covers that, as before.

**Open (shesha):** count weights, or an integration-aware weight (unit tests + K × integration
tests, K measured from CI's JUnit times) after three runs; the shard timeout after measurement;
1 or 2 days of retention; the plan's concurrency change for PR A (`cancel-in-progress` off on
`main`), kept out of this change for now.
