"""Knowledge-base endpoints (M2 PR 5): ingest a business's documents and reindex its chunks.

- `types.py` — request metadata (`IngestParams`, `ContentKind`), results and typed errors.
- `store.py` — the `KbStore` protocol and its Postgres implementation (one business transaction
  per method, under row-level security).
- `service.py` — load → chunk → embed → store, idempotent per (source id, version); an approved
  upload retires the source's previous approved version (PR 5b, ADR 0010); reindex.
- `router.py` — the two routes: the file is the raw request body.
- `errors.py` — the handlers that turn typed errors (and 422s) into bodies that echo no input.
- `cli.py` — `python -m vectapilot_api.kb ingest|reindex` (M10 PR 8): the same service on the app
  role from shesha's machine, the embedder from the environment's committed template.
- `spend.py` — a paid command's `--max-usd` cap: every request reserved before it is sent.
"""
