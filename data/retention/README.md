# data/retention — retention per business (M10 PR 11)

> **Synthetic.** The businesses are the fictional ones of [`data/sample/`](../sample/README.md).
> The day counts are M9 D4 (a)'s placeholders (spans 14 days, calls 90), not measurements and not
> a decision about any real business's data.

The retention configuration folder (`VECTAPILOT_RETENTION_CONFIG_DIR`; loader:
`apps/api/src/vectapilot_api/retention/config.py`; rule 9). `infra/compose.yaml` mounts it
read-only and the deploy image copies it to `/app/data/retention`.

```
data/retention/
  README.md                      this file (ignored by the loader)
  businesses/<business_id>.json  one business's retention
```

**What a file holds** (every key required, no other key):

| Key | Meaning |
|---|---|
| `business_id` | the business, equal to the file's name |
| `span_retention_days` | days a trace span is kept (`trace_spans`), 1–90 |
| `call_retention_days` | days an LLM call, an embedding call or a stored drop is kept (`llm_calls`, `embedding_calls`, `trace_drops`), 1–90 |
| `m11_window_open` | `true` while an M11 measurement window is open for the business: the scheduled purge then skips it (nobody purges across an open M11 window, M9 open question 10) |

**The database hold** (ledger N10, migration 0020). This file travels with the deployed image, so a
rollback to an older image could close a window by accident. The binding hold therefore also lives
in the database (`business_switches.m11_hold`, set only by
`python -m vectapilot_api.owner m11-hold open|close|status --business <id>`, audited), and
triggers refuse the purge role's writes for a held business whatever image runs the purge, even
a statement that switches the business mid-way. A
business is held if this file **or** the database says so; on staging and production a hold by
this file alone makes the purge exit 1 until the database hold is opened. Open a window in the
database first, then here; close it here first (merged and deployed), then in the database:
`close` refuses while this file at HEAD still says `true` (runbook §8.3).

**What a change does.** The API stamps each new row with its business's days at write time; the
database derives the row's expiry from them. A changed file therefore applies to rows written after
the API restarts, never to rows already stored. The staff metrics page's `retention` window reads
`span_retention_days`. Hand-offs keep the widget file's `handoff_retention_days` and extractions
the extraction file's `retention_days`; turns and ratings keep their 90-day column default.

**Where a file is required.** In local, test and ci the API gives a business without a file the
defaults above, and may run without the folder. On staging and production the API refuses to start
without the folder, or unless every business with a corpus manifest
(`data/sample/<business_id>/manifest.json`) has its file. **The purges fail closed everywhere:**
the scheduled purge needs the folder and a file for every configured business in every
environment, local included, so a missing file can never hide an open M11 window; with the folder
set, the owner's `trace purge` and `staff purge-handoffs` read it the same way and refuse a held
business.

**The API refuses to start** (and the scheduled purge refuses to run) on: a file not named after a
business id, a file naming a business that no corpus manifest configures, a `business_id` that
differs from the file's name, an unknown or missing key, a key twice, a day count outside 1–90 or not a whole
number, an `m11_window_open` that is not `true` or `false`, or any other entry in the folder.
Errors name the file and the location, never a value.

**The scheduled purge** (`python -m vectapilot_api.retention purge [--dry-run]`) runs as the narrow
`vectapilot_purge` role (migration 0017): it deletes each business's expired rows from a closed
list of tables (the trace store, expired turns and their ratings, expired extractions with their
fields and review decisions), one business per transaction. Since E3b (migration 0018) it also
blanks the text columns of expired hand-offs that still hold text (the row, its status and labels
stay). It never touches `tool_audit` or `owner_audit`.
