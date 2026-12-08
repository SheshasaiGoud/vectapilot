"""The conversation scenario set and its driver (M9 PR 5; D17 (c) and (k2), D23 (a), zara Z12,
ananya A7 and B6, kenji 6).

Dataset commands (no model, no network, no database; `cli.py`, run as
`uv run python -m vectapilot_api.convoeval`):
- `scenarios` — the session format, the closed design-tag set, the manifest and `freeze.json`
- `files` — reading a version and the texts its screens compare against (folded, never printed)
- `checks` — `check`, the coverage counts and minimums, and `freeze` (shesha's, D23 (a))
- `report` — the counts tables

The driver (`run`, `summarize`):
- `driver` — the loopback-only HTTP client of the widget routes, and its line models (no token,
  message, session id or trace id in a committed folder)
- `runs` — the refusals before any request, run folders, `run.json`, the live gate
- `summary` — per-run aggregates by design tag; latency and cost are the ops report's

Scenarios are agent-drafted from the corpus (ananya-rag), non-crisis only, reviewed and frozen by
shesha (D23 (a)). The dataset is `evals/datasets/conversations/<version>/`; its README holds the
format, the safety rules and the runbook notes.
"""
