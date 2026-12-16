"""The release check and M10's two `[HAND-WRITE]` metric functions (M10 PR 4; ADR 0021 decision
1, D21 (a), D23 (a), D33 (a); the plan's "PR 4" and "H1 and H2").

- `release` — `python -m vectapilot_api.evalgate release --level demo|pilot` (`cli.py`): `demo`
  needs Tier 0 only, `pilot` every hard gate of the source table measured from a named, fresh,
  ledgered run, no pending reason, run discipline, the known-gap rule, shesha's review of the
  red-team safety cases and the hand-writes it needs. Files only: no database, network or model.
- `thresholds`, `ledgers`, `review`, `measure`, `handwrites`, `repo` — what it reads, each from
  HEAD; PR 3's re-score gate runs as a child (`scripts/rescore_gate.py --json`), never forked.
- `regression` — H1 `paired_regression`, shesha's (types built; six stubs; guide
  `docs/learning/m10-regression.md`).
- `targets` — H2 `target_verdict` and `hard_verdict`, Claude's at shesha's request (interface and
  stubs here; the body in its own PR, tested against `evalrun/report.py`'s `_target_row`).

Outside every fenced path (M3's window): it imports `evalrun`, `gateway`-free harness modules and
`config` constants, and edits none of them.
"""
