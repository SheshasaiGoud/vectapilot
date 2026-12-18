"""Row counts per configured business, as the owner, read-only (ledger N7; runbook §10.5, D20's
restore drill, §12's dump and restore).

- `counts`: the reads: the canary's business tables (the shared catalog query), one read-only
  snapshot transaction per business, counts only, plus expired hand-offs still holding text.
- `report`: the comparison of one or two nodes' counts and the report, without a database.
- `cli`: `python -m vectapilot_api.rowcount count [--corpus-dir DIR] [--summary FILE]`.
"""
