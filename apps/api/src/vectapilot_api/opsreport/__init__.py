"""Latency and cost per business and per conversation, from the stored traces (M9 PR 4; ADR 0020
decision 6; D5-D8, D16, D20 (a); O2, O9, O10, O15).

- `rows`, `reader`: the one seam to PR 2's tables. The reader runs as the app role inside
  `business_transaction`, under RLS, in one read-only snapshot, and is shared by the CLI and PR 6's
  metrics route (sofia 2). Aligned with PR 2's migration 0012 (not on main yet; compared by
  `tests/opsreport/test_pr2_alignment.py` once it is).
- `traffic`: stored traces to turns served, confirm requests and counts.
- `latency`: cells by kind, answer outcome, abstain reason, `model_called`, `decided_by`, channel
  and UI language, p95 only at n >= 20 (H3's `latency_summary`), D7 (c)'s judged p95.
- `cost`: cost per conversation (from H1) and per business (operation, alias, KB, intent,
  router). Owner CLI only (D20 (a)).
- `conversation`: H1, `conversation_costs` (`[HAND-WRITE]`, shesha's) and its types.
- `interval`: H2, `session_latency_interval` (`[HAND-WRITE]`, written by Claude at shesha's
  request on 2026-12-08) and its type.
- `report`: the model, `build_report` (shared) and the Markdown and JSON renderings, and the
  per-design-tag aggregate a run folder keeps (`tag_file`).
- `join`, `tags` (kenji 5, a PR 9 gate): the convoeval driver's `trace-join.jsonl`, read as
  untrusted input, and latency per scenario design tag through `latency.grouped_cells` (the same
  cell computation; CLI only).
- `cli`: `python -m vectapilot_api.opsreport report --business <id> --since ... [--until ...]
  [--join FILE [--tags-out RUN_DIR]]`.
"""
