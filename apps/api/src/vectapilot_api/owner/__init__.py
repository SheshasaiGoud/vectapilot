"""The owner's commands on a deployed stack and their audit (M10 PR 8; ADR 0021 D11 (a)).

- `audit.py` — `owner_audit` (migration 0015): one metadata-only row per owner command, a success
  row in the command's transaction, a refusal or failure row in its own after the rollback.
- `business.py` — `business register`: the registry row of one configured business, insert only.
- `corpus.py` — one business's corpus manifest (a configured, synthetic business only).
- `cli.py` — `python -m vectapilot_api.owner business register --business <id>`.
"""
