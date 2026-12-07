"""The response-cache store (M9 PR 7; ADR 0020 decision 7, D10 (a), D11 (a); plan O14).

**Built and off.** A Redis store behind the gateway's `ResponseCache` hook (`gateway/cache.py`,
unchanged), its per-business configuration and its startup refusals. Nothing hands the store to a
gateway in M9: `create_app` builds it only when a business is allowed, keeps it at
`app.state.response_cache`, and asserts at startup that no gateway holds a cache
(`config.require_uncached`). Switching it on is M11's (plan 8b), for a non-health pilot.

- `store`: `RedisResponseCache` (bounded `get` and `set`, TTL, the per-business allow-set, the
  per-business purge) and the startup checks of the cache's own Redis (its policy, and a
  `run_id` other than the limiter's).
- `config`: the per-business files, the allow-set they resolve to, and the URL and gateway checks.
- `python -m vectapilot_api.cache purge --business <id> [--dry-run]`: the owner's purge (`cli`).

Imported only by `main` (and itself); never by `actions/`, `tools/execute.py`, `agent/loop.py`,
`agent/step_model.py` or `extraction/`, directly or through anything they import
(tests/cache/test_wiring.py): the path that proposes or executes writes never meets a cache.
"""
