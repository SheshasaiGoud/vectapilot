# data/spend — each business's day's budget (M10 PR 10)

> **Synthetic.** The two files are for the fictional businesses of
> [`data/sample/`](../sample/README.md). Their `$0.50` is the platform's placeholder, not a
> decision: shesha sets each business's real value, and the provider's monthly limit, before any
> paid boot (M11, after Q4c). Nothing in M10 makes a paid call.

The spend configuration folder (`VECTAPILOT_SPEND_CONFIG_DIR`; loader:
`apps/api/src/vectapilot_api/guards/spend.py`; ADR 0021 D4 (a) and D17 (a), rule 9). Optional:
without the setting every business gets `VECTAPILOT_GUARD_BUDGET_USD_PER_BUSINESS_PER_DAY`, as
before. Not mounted by `infra/compose.yaml` and not copied into the deploy image yet (PR 16's
runbook decides when it is switched on).

```
data/spend/
  README.md                      this file (ignored by the loader)
  businesses/<business_id>.json  one business's day's budget
```

**What a file holds:** `business_id`, `synthetic`, a `review` line, and `daily_budget_usd` as a
**string** of dollars with at most 6 decimal places (`"0.50"`), never a JSON number (a parser may
read a number as a float).

**What the budget covers:** every paid call of the guarded routes for that business in one UTC
day, kept in Redis as integer micro-USD: the agent's model steps, the router's fallback and its
query embedding, the guarded answers and their searches' embeddings. A call reserves its worst
case first; a refused reservation is a `budget` hand-off, never a call.

**The API refuses to start** (each has a test, `tests/guards/test_spend_controls.py`) when the
folder is set and:
- `VECTAPILOT_PROVIDER_MONTHLY_LIMIT_USD` is not (the two come as a pair);
- a value is zero, negative, a JSON number, has more than 6 decimal places, or exceeds
  `VECTAPILOT_GUARD_BUDGET_USD_PER_BUSINESS_PER_DAY` (now the platform's maximum per business);
- a file names another business than its file name, or the folder holds anything else;
- a business a guarded route or a widget serves has no file;
- the sum of every file's value x 31 exceeds `VECTAPILOT_PROVIDER_MONTHLY_LIMIT_USD`, the
  provider workspace's monthly spend limit as shesha set it in the provider's console. With the
  two files here: 2 x $0.50 x 31 = $31.00, so the limit must be at least $31.00.

**The kill switches are elsewhere:** a business's `paid_calls` and `tool_writes` switches live in
the database (`business_switches`, migration 0016), set by the owner:
`python -m vectapilot_api.owner paid-calls|tool-writes enable|disable --business <id>`.
