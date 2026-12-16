"""Retention per business and the scheduled purge under the narrow purge role (M10 PR 11; ADR 0021
D13 (a), ADR 0020's retention, rule 9).

- `config`: each business's retention from its own file (`data/retention/`), one `RetentionFor`
  on `app.state` that the trace writer and the staff metrics route both read.
- `purge`: the closed purge list, run one business per transaction as `vectapilot_purge`
  (migration 0017), the businesses enumerated from configuration, never across an open M11
  window.
- `cli`: `python -m vectapilot_api.retention purge [--dry-run]`, the command a platform schedule
  runs (PR 14 writes that entry as code).
"""
