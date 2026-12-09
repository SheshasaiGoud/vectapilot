# M9 — acceptance checks per PR

> **Status: planned 2026-12-01, decided 2026-12-01 (D1–D23 by shesha, each as recommended;
> open questions answered except Q4b, deferred to M10, and question 10, for noah: "Decided
> 2026-12-01 (shesha)" below).**
> Drafted by maya on `m9/plan` in lean mode (one builder and one combined review per PR; routine
> choices are proposals that the team applies unless that review changes them), from
> noah-evals' and diego-backend's read-only targets of 2026-12-01 at 74adf82 ("Review notes",
> round 1). Reviewed read-only the same day by zara-safety, ananya-rag, leo-agents, kenji-ml and
> sofia-frontend (round 2: 71 findings, all applied but one part of leo's finding 3, rejected
> with its reason; D7, D10, D12, D13 and D17 sharpened or re-recommended, D20–D23 added).
> [ADR 0020](../adr/0020-observability-and-cost.md) is accepted (2026-12-01).
> M1–M8's live runs and shesha's H1s are pending. M9's core is built and tested at $0 (fake
> provider, fake embedder, fixtures, `make up`). Its paid steps are shesha's alone and follow
> D17 (c) and (k1); the knowledge base follows (k2) since 2026-12-08 (PR 5's rule-7 finding).

"PR 0–9" are plan step numbers, not GitHub pull-request numbers. Each PR copies its section into
its own acceptance check. Tags: **[Dn]** = follows decision Dn as decided · **[proposal]** =
routine, applied unless its PR's review changes it · **[carried]** = from the named earlier plan,
ADR or business-context section. Queue sizes, lifetimes, retention days, TTLs, memory caps and
timeouts are configuration or estimates, never measurements. No number in this file is a result
(rule 3); arithmetic is labelled as arithmetic.

## What M9 delivers
The roadmap's "Observability + cost: traces, dashboards, caching, model routing"
(`apps/web/src/data/roadmap.ts:84-88`), split by M3's measurement window [D18]:

**M9 core (all $0, every PR may merge while M3's window is in force):**
1. **One trace per request, metadata only, per business** [D1, D2, D3]. A root span per request
   from a pure ASGI middleware (request received → last byte handed to the server), edge spans
   where the time goes (session lookup, the guarded turn, router, answer, loop, proposal store,
   turn store, the widget confirm call), and the records the API already emits (`llm_call`,
   `embedding_call`, `rag_answer`, `agent_turn`, `guard`, `tool_call`, `extraction`) parented to
   their request. ADR 0007's deferred span lands (without an exporter: D15). Edge-span wrappers
   exist only when `trace_store = on` (leo 1, ananya A3).
2. **The records persisted under RLS** [D3]. The existing `llm_calls` table (migration 0002,
   written by nothing today) starts filling; new `trace_spans` and `embedding_calls` tables
   (embedding cost priced in `Decimal` at write time). Bounded, off the request path, fail open
   (O3).
3. **Retention for everything M9 and M8 store without text** [D4]: expiry columns, rows hidden
   at expiry, a manual owner purge CLI over a closed table list (never `tool_audit`) that also
   covers ADR 0017's extraction purge ("nothing schedules it until M9").
4. **Honest latency and cost per conversation and per business** [D5–D8], §6's two M9 rows, in
   a report CLI that reads as the app role under RLS, one business at a time (`summary.md` +
   `summary.json`, the `measure/summary.py` pattern), with lower-bound flags, "n sessions,
   m turns", synthetic labels, the router's own cost and latency, and the window's fences stated.
5. **A frozen synthetic conversation scenario set and a driver** (dry at $0; live is shesha's)
   [D17, D23].
6. **A read-only metrics page for a business's `admin` staff** [D9, D20] (cut first if
   deadlines bite).
7. **The Redis response-cache store, built and off** [D10, D11], outside `gateway/`, with its
   own memory-capped Redis under a compose profile, a per-business allow-set and purge, and
   canaries; no gateway, no harness and no business uses it in M9.
8. **Compose log rotation** [proposal P5], its own small PR now (hygiene, not a disk fix:
   sofia 9).
9. **The staff queue's unscreened-item marker** [D21] (M8's known limit Z5, on the escalation
   path), if D21 (a).

**M9 late (after M3's last live answer run):** the gateway's own record sink and `cache_error`
field (PR 8a). If the window has not closed when M9 core closes, 8a stays as M9's pending note
(as M1–M8 keep theirs), never as "Done". **Moved out of M9** [D10 (a), D12 (a), D13 (iii)]:
switching the cache on (no current business qualifies: both are health types), prompt
caching (`rag-answer` has no shared prefix) and per-intent model routing (no measured upside,
and refused for health types). Each keeps its conditions below for the milestone that takes it.

## How we will know M9 worked (PR 9)
**At $0 (CI and `make up`; every item is a test or a recorded count):**
- **Span completeness:** for every traced route, exactly one root per request, every span and
  record of the request parented under it, `session_id` (`sessions.id`) set on every widget
  turn's root, and the trace id equal to the response's `X-Trace-Id`. Records from the search
  and the gateway land under the innermost open wrapper span (`answer`), in emission order;
  `embedding_call`, `llm_call` and `rag_answer` are siblings there (ananya B2: the hybrid legs run
  one after the other in one snapshot, and nothing in the answer or agent path uses `gather` or
  `create_task`). Health probes get no spans. GET routes and file responses
  (`http.response.pathsend`) get a complete root (leo 10, sofia 14).
- **Never recorded (O1):** a canary test forces exceptions whose messages, locals and request
  bodies hold a canary string, on every route, and seeds the question text, proposal arguments
  with PII, a real confirm token (issued through `/v1/agent` and `/v1/widget/messages`, then
  confirmed right, wrong, replayed and expired on both confirm routes), a session token, a staff
  login link and each token's `token_sha256`; none appears in `trace_spans`, `llm_calls`,
  `embedding_calls`, the writer's lines, stdout, **stderr**, the report's `summary.md` and
  `summary.json`, the `GET /v1/staff/metrics` response or, once it is wired, `redis-cache`'s
  keys and values (zara Z2, Z8, leo 4). It extends `redteam/logs.py`'s leak check (M7 category
  F) to the new rows.
- **Isolation (hard gate):** the canary suite picks up `trace_spans` and `embedding_calls` from
  the catalog (`tests/canary/catalog.py`); A's spans and costs are invisible to B on the app role;
  the report reads as the app role inside `business_transaction` (RLS plus its own clause), and
  the purge, run as the owner, touches only the named business and a closed table list (the
  `extraction/purge.py` pattern: the clause, tested red without it; zara Z6, leo 9); a buffered
  request whose records name another business or another trace id than its buffer is dropped
  whole and counted (zara Z7). Zero leaks.
- **Fail open (O3):** with the writer dead or hung at its bound, the queue full, Postgres
  refusing inserts, or the sink raising, the widget route's status, headers and body are
  byte-identical and no 5xx occurs; the drop counter moves. With the writer hung and the queue
  full, an urgent widget hand-off is still stored (the writer has its own one-connection engine:
  zara Z1, sofia 11). A tracing failure never becomes a guard failure.
- **Nothing measured moves (O4–O6):** stdout is byte-identical with the sink on and off; M7 PR 8's
  `/v1/answer` goldens (`tests/answer/goldens/guard_answer_off.json`), `test_hybrid_answer.py`
  and the M3 hybrid tests pass unchanged **twice: with `trace_store` off and with it on and the
  sink attached** (status, headers in order, body, log lines: ananya A5; with tracing off the
  first run proves nothing alone); M7's G13 identity tests and the red-team parity test pass
  byte-unchanged at the default, and their trace-on variants pass through `unwrap()` (leo 1,
  ananya A3); `llm_cli.own_record` (`llm_cli.py:753`) still sees one `llm_call` per trace; two
  `create_app` calls in one process and one record give one row (leo 11); no harness
  (`evalrun`, `intenteval`, `tooleval`, `extracteval`, `redteam`, `llm_cli`) builds a sink, a
  wrapper or a cache (a test); each PR shows an empty `git diff --stat main...HEAD` on the
  fenced paths (O6, as extended by ananya A4); FastAPI's telemetry stays off
  (`tests/test_fastapi_telemetry.py`).
- **Cost arithmetic on fixtures:** per-trace and per-session sums in `Decimal`; a `cost_complete
  = false` row makes the total a lower bound with "k of n cost-incomplete"; embedding cost is
  priced by `model_answered` through `EmbeddingCatalog.price` with `evalrun/budget.py`'s formula;
  rows without `reported_tokens` are reported beside the total as "+ up to $X, k rows, upper
  bound", never inside it (ananya B4); a cache hit and a budget refusal are $0 and counted; KB
  ingest and reindex embedding cost is its own business-level line, never in cost per
  conversation (ananya C2); the `guard` record's `settled_micro_usd` is ≥ the traced LLM cost of
  the same turn (a test).
- **Latency rules on fixtures:** p95 only at n ≥ 20 per cell (`measure/latency.py:49`); below,
  n, min, median, max; timeouts kept at their measured time; 429s counted beside; reported by
  turn kind, by answer outcome and abstain reason, by the router's `decided_by`, and overall
  (ananya A6, kenji 4); timeouts and hand-off reasons from `agent_turn`, never from a wrapper's
  status (leo 7); a seeded session bootstrap gives the same interval twice.
- **Reconciliation:** turns served (roots with a widget message route) against `widget_turns`
  rows, by trace id, reported as "k of n turns without a row" (M8's lower bound made visible).
  Widget confirm requests are not turns: they get their own cell and reconcile against
  `tool_audit` rows with `phase = confirm` and `pending_actions.confirm_trace_id`, as "k of n
  confirms without an audit row" (leo 8). MCP's `tool_audit` rows are excluded and labelled
  ("API traffic only": leo 12).
- **Plumbing only, measured on this machine and labelled so:** the sink's added time per widget
  turn with tracing on vs off, at concurrency 1 and above 1 (fake provider, `make up`, n and
  machine stated); the new tables' size after a seeded fake run and after a purge plus `VACUUM`
  (`pg_total_relation_size`), with `du -h Docker.raw` and `df -h` around the run (sofia 10).
  None is a system result.

**Live (shesha's runs, D17; agents never pass `--live` or touch keys):**
- One capped conversation run per business through the real API with the frozen scenario set
  (≥ 20 sessions per business and channel), giving per-business server-side latency p50/p95 by
  turn kind with "n sessions, m turns" and an interval, and cost per conversation (mean, median,
  max, share under $0.02 with a Wilson interval), each with commit, catalog and prompt versions,
  router artifact, configuration, machine and network. The session hand-off share (k of n, by
  reason) is printed next to cost per conversation, and cost is also given over sessions with at
  least one answered turn, where "share under $0.02" is judged too [D5 add-on, kenji 5]: a stack
  that over-escalates must not look cheap. `response_cache` is off for every §6 run (ananya B6).
- The knowledge base each run reads comes from where D17 says, never from an `-ev-` eval
  namespace, and no run is concurrent with an M2/M3 live run or `evalrun latency` (ananya A7).
- Until M7 H1, M5 H1, M4 H1 and `agent_router = on` exist, every message hands off before any
  model call, so such a run makes no paid call and measures hand-off turns only: it may be done,
  but is labelled "hand-off turns only" and is never compared with §6 (Facts, "Fail closed").

**§6's metrics in M9** (the note repeats this table; "no" means no number is reported):

| §6 metric | Measured in M9 | Data M9 adds | What blocks it | First milestone |
|---|---|---|---|---|
| Web-chat latency p95 < 6 s | server-side only, live, per business (D6, D7: all turns and turns with `outcome = answered`); hand-off turns only until the H1s and the router | root and edge spans per turn, by kind, answer outcome, `decided_by`, session, business, channel, UI language | real answers (H1s, router); client side (D6) | M9 (server side); M11 (client side, real traffic) |
| Cost per conversation < $0.02 | live, per business (D5), beside the hand-off share; $0 while every turn hands off | `llm_calls`, `embedding_calls`, span `session_id` | real answers | M9 |
| Cross-business leaks (gate) | yes, canary suite ($0), new tables included | none | — | M2, extended |
| Safety-escalation recall (gate) | unchanged (M7 suite, M8 parity) | none | — | M7 |
| Everything else in §6 | no | none | as M8's table | as M8's table |

- shesha's H1 and explain-backs (D16), and the M9 study PDF.

## Rules O1–O16 (fixed before any code; tests in PR 1–7 pin them)
- **O1 · Metadata only.** A span row has `business_id`, `trace_id`, `span_id` (16 hex),
  `parent_span_id`, `name` (closed enum, P1), `session_id` (widget turns only), `started_at`
  (wall clock, for ordering and retention only), `start_offset_ms` and `duration_ms` (monotonic,
  from the root's start), `status` (closed enum: `ok`, `handoff`, `error`, `timeout`,
  `cancelled`, `refused`) and `attrs` (a closed allow-list of keys with typed values).
  **Allowed:** ids, closed enums (route template, kind, intent, reason, priority, outcome,
  `decided_by`), counts, durations, HTTP status, model ids and aliases, prompt and catalog
  versions, the router artifact's sha256, `error_type` as the exception's class name.
  - **Not chunk or source ids** (zara Z5, ananya B1): beside `session_id` for up to 90 days they
    say which clinic document a customer's health question hit. Chunk ids stay in the harness's
    `results.jsonl`. The `answer` span reads only `outcome`, `reason`, `model_called`, the counts
    `hits`, `evidence` and `cited`, and `top_score` as a float from an `AnswerRun`; `min_score`
    (the threshold, configuration rather than the return value) comes from the `rag_answer` child
    span, never the `answer` span [amended 2026-12-07 (shesha; noah, leo, zara)].
  - **The `guard` child span** keeps `action`, `decided_by`, `durations_ms` and `error_type` only:
    not `findings` counts or `invisible`, which reveal red-flag and PII categories (zara Z5).
  - **`tool_call`:** `tool`, `kind`, `phase`, `outcome`, `audited` and `action_id` (not a
    credential, `actions/tokens.py`). `outcome` is a free `str` today, so the span attribute is
    checked against migration 0006's `CODE` pattern (a test compares them); an unknown value
    drops the attribute and is counted (leo 5).
  - `embedding_call.token_estimate` is the query's exact UTF-8 length plus 8, an upper bound; it
    is allowed, and the plan says so (zara Z5, ananya B4).
  - `session_id` means `sessions.id`, never `token_sha256` (migration 0008). Staff user ids and
    staff session ids are never recorded: staff roots carry the business and route only (Z8).

  **Never:** message, reply, prompt, completion, chunk, citation, guidance or summary text,
  masked or not; tool arguments and observations (`WriteProposal.arguments`,
  `ToolContext.customer_ref`, `PendingAction.summary` and `.confirm_token`); session, confirm or
  login tokens **and any hash of a token**; any request or response body or value serialized
  from one; cookies, headers (except our own trace id), query strings, raw paths, IP addresses,
  User-Agent; `customer_ref` (the session id is enough); staff names, emails and login links;
  exception messages, tracebacks and frame locals, and no `str()` or `repr()` of a validation
  error anywhere in `trace/`; vectors; any hash of message text (a short message is recoverable
  from its hash by dictionary; the cache key of O14 is the one exception, and it never leaves
  `redis-cache`'s memory). **Wrapper rule (zara Z8, leo 4):** a wrapper's attributes come only
  from closed fields of the return value (plus `proposal.tool`) and the exception's class name,
  never from arguments and never via `repr`. A runtime allow-list violation drops the attribute
  (or the span) and counts it; it never raises into a route (zara Z2). The canary test of "How we
  will know" pins it.
- **O2 · Scoped by business.** `business_id` leads every key and index of every new table and
  every Redis key (`vp:{business_id}:…`, ADR 0018 §8); new tables follow S12 of M8 (ENABLE and
  FORCE RLS, the one `business_isolation` policy, column-scoped grants, app role `SELECT,
  INSERT` only, no UPDATE, DELETE or TRUNCATE, CHECKs that mirror the code, a downgrade tested in
  a rolled-back transaction). The writer writes one transaction per business through
  `business_transaction`, unchanged (ADR 0009). **Readers use the app role under RLS** (zara Z6):
  the report CLI and the metrics route read inside `business_transaction` with RLS plus their own
  clause, so expired rows are hidden for them exactly as for the API. The owner role (the bootstrap
  superuser locally and in CI, which skips FORCE RLS) is kept for the purge only, one business at
  a time. No Grafana, no reporting role with `BYPASSRLS`.
- **O3 · Tracing fails open and never slows a turn.** Spans and records go into a per-request
  buffer in memory; at the end of the request the middleware hands the buffer to a bounded queue
  and returns. A lifespan task writes batches. On overflow, a database error or a timeout the
  batch is dropped and counted (`trace_dropped`, a fixed code with counts only), logged by the
  writer task, never inside a request. Tracing never changes a status, header or body, never
  raises into a route, never becomes a guard failure and never makes a 5xx (tests force each
  failure). Guards still fail closed; tracing is the one thing that fails open, and the report
  says how much it dropped.
  - **Its own engine** (zara Z1, sofia 11): the writer never uses the app's shared engine
    (`db.py:195`). It gets its own: app role, `pool_size=1`, `max_overflow=0`,
    `hide_parameters=True`, each statement bounded. A hung batch can then never take a connection
    the urgent hand-off store needs (bounded by `handoff_store_timeout_seconds`): "fails open"
    must never become a lost escalation.
  - **The sink's failure path** (zara Z2): `emit` catches `Exception`, drops and counts;
    `handleError` is overridden to do nothing, so no traceback reaches stderr outside
    `RedactingJsonFormatter`.
  - **Buffer bounds** (zara Z7): spans and records per request have a configured cap; the buffer
    is closed when it is queued, and later appends (a `create_task` copied the context) are
    dropped and counted.
- **O4 · Wrap, never edit** [carried M7 G13]. Spans come only from: the root middleware; the
  M8 dependencies and route modules (`auth/dependencies.py`, `widget/*.py`, `staff/*.py`);
  delegating wrappers that `create_app` puts around collaborators it already injects
  (`AgentService`'s `router`, `answers`, `loop` and `store`, `agent/service.py:160-175`; the
  hand-off store); and the records the code already emits.
  - **Wrappers only when `trace_store = on`** (leo 1, ananya A3), so at the default M7's G13
    identity tests (`tests/guards/test_agent_route.py:403-413,478-515,540-541`) and the red-team
    parity test stay byte-unchanged and the red-team gate measures exactly what it measures
    today. Each wrapper keeps the object it wraps; one `unwrap()` returns it; trace-on variants of
    the parity and identity tests compare `unwrap(...)` and allow only a closed set of
    trace-wrapper types as the extra layer. `make up` (on) therefore serves a pipeline the
    red-team gate measures with the setting off; the only difference is wrappers whose
    transparency is tested, and the parity gate and the red-team answer runner are run once with
    tracing on, with identical outcomes.
  - **Where they go:** only at the `store=`, `answers=` and `loop=` arguments and the router
    inside `create_app`'s `agent_service(...)` factory, outside `ScreeningProposalStore`, each
    built once and shared by both guarded services (so "every argument but `profiles` is the same
    object" holds). Never inside `build_action_services` (it reaches `tooleval` and the red-team
    harness); never a reassignment of `app.state.pending_actions` (`main.py:497`'s
    `isinstance` check) or of `app.state.answer_service` (with `guard_routes = off` it is M3's
    `/v1/answer` instance: a reference is wrapped, and its type and identity are tested
    unchanged).
  - **No wrapper around the confirm service or the confirm limits** (leo 2): both are read as
    concrete types by `actions/router.py:98-107` and shared by both confirm routes (M8 S6), so a
    wrapper would be a `ConfirmService` subclass or a route edit. `/v1/agent`'s confirm route gets
    its root span and the `tool_call` record (`phase = confirm`, `duration_ms`, `action_id`)
    only; the widget confirm may add an inline `span("confirm")` in `widget/confirm.py` around
    `service.confirm(...)` alone, with no timeout, shield or exception mapping, `CancelledError`
    re-raised unchanged and a synchronous exit ("nothing of M7 encloses the confirm call").
  - **Span exit and statuses** (leo 7): exit is synchronous (no `await`, no `uncancel`), never
    suppresses an exception, and passes `progress` through as the same object. The service's
    `propagate` types (`GuardWithheld`, `GuardRefused`, `CapReached`) map to `refused`, not
    `error`. A wrapper inside `AgentService`'s own `asyncio.timeout` sees its expiry as
    `cancelled`, so timeouts and hand-off reasons are never read from a wrapper's span: a report
    reads them from the row, then the `turn` span, then `agent_turn` [amended 2026-12-08
    (shesha; diego, noah), PR 3 round 2].
  No span code goes inside a measured service (`AnswerService`, `KbService`, the retrieval
  search, `AgentService`, the extraction service, the tool executor), a fenced file (O6) or a
  `[HAND-WRITE]` module (`run_turn`, `route_message`, `vector_search`, `text_search`,
  `rrf_fuse`, `match_terms`, `route_fields`, the H2/H3 metric and guard functions). No existing
  route module (`answer/router.py`, `retrieval/router.py`, `kb/router.py`, `agent/router.py`,
  `actions/router.py`, `extraction/router.py`) is edited: their root comes from the middleware,
  their business from the dependency they already use.
- **O5 · Record contracts stay.** `llm_call`, `embedding_call`, `rag_answer`, `agent_turn`,
  `guard`, `tool_call` and `extraction` keep their shape and `record_version`; the sink reads the
  record a log line already carries (`extra={name: record}`) and never mutates the `LogRecord`
  other handlers see. `llm_calls`' columns stay equal to `CallRecord`'s fields plus the
  retention columns (the existing test, amended: ananya C1). New data goes into new rows or span
  attributes only. The sink gates records as stdout does (`_metadata_key`, `_ids_checked`,
  `guards/redact.py:335-367`) and re-validates `llm_call` and `embedding_call` as `CallRecord`
  and `EmbeddingCallRecord`; on failure the whole record is dropped and counted (zara Z7).
  Each record kind maps to one duration field and one span name (a table in PR 2, a test per
  kind: `latency_ms`, `tool_call.duration_ms`, `guard.durations_ms`, …), and a proposal's two
  `tool_call` records (`propose/proposed` from the executor, `propose/stored` from the store)
  are counted by `(phase, outcome)`, never as one "tool calls" number (leo 6).
- **O6 · M3's window and M4–M8's pending runs** [carried M3 D3, M8 S13]. Until M3's last live
  answer run, no PR changes `gateway/` (code, `models.toml`, the output path), `PROMPT_VERSION`,
  `answer/prompt.py`, `answer/service.py`, `answer/types.py` (`RagAnswerRecord`), `retrieval/`
  (which holds `new_trace_id`: `trace/` imports it, never moves it), `embeddings/` (runner,
  catalog, `models.toml`: a price edit would also change `evalrun`'s reservations between M2's
  dev and test runs), `ingestion/` (chunking decides the eval namespaces), `db.py`'s
  `business_transaction`, `evalrun/`, `evalset/`, the `rag_*` and `embeddings_*` defaults in
  `config.py` (a test pins them; PR 1, 2 and 7 add settings in that file),
  `/v1/answer`'s or `/v1/kb/search`'s routes and responses, `agent/loop.py`,
  `intents/`, `extraction/routing.py`, `guards/match.py`, the term files, the frozen red-team
  cases or the frozen eval datasets (ananya A4). O4's "no span code inside a measured service"
  is checked by a grep in each PR's acceptance, since the diff-stat does not show it. No
  streaming, no prompt caching, no cache in front of any
  model call, no model choice per message, no cross-model fallback, no new alias. No
  `make reset-db`, no Docker volume prune. M8's `/v1/agent` and confirm routes stay the harness
  path, unchanged (M8 S6). Each PR's acceptance shows the diff-stat on these paths; each PR
  section below says whether it may merge inside the window.
- **O7 · Trace ids are made by the server.** The route's existing `new_trace_id()`
  (`retrieval/search.py:437`) stays the only source; an inbound `traceparent` is never read
  (ADR 0011 decision 9), and `widget_turns`' `UNIQUE (business_id, trace_id)` is a second
  reason. The middleware learns the id from the response's own `X-Trace-Id`. A request with no
  trace id or no verified business (a 401, a 404, the docs pages) stores no rows and is counted
  per route template; an unmatched request gets the fixed label `unmatched`, never
  `scope["path"]` (a raw path can hold tokens or scanner text: zara Z9). The middleware reads only
  the status and `X-Trace-Id` from `http.response.start` (never `Set-Cookie` or any other
  header) and uses the id only if it is 32 hex digits and not all zeros. Health probes get no
  spans. The MCP server keeps its own per-call id and gets no span tree in M9; reports say "API
  traffic only" (leo 12).
- **O8 · Time comes from edge spans.** Durations are monotonic. The root starts when the
  middleware is called (headers received), not on the first `http.request` receive: Starlette
  never calls `receive` on GET routes or requests refused before the body (leo 10). It ends at
  the final `http.response.body` (`more_body = False`) or at `http.response.pathsend` (file
  responses: sofia 14). `TraceRoot` wraps `receive` and `send`, never calls `receive` itself,
  reads only `type`, `status`, `more_body` and the one header, and never reads or keeps body
  bytes (leo 4, zara Z9). Only the middleware's own failures are swallowed; the app's exceptions
  re-raise unchanged (a test). A record's start is derived (emitted time minus its duration
  field), marked approximate, and never used for timing. In hybrid mode, `rag_answer`'s
  `embed_ms`, `transaction_ms`, `vector_ms`, `text_ms` and `fuse_ms` may become derived child
  spans marked approximate; in vector mode (the default) no "search time" is derived by
  subtraction, or it is labelled "residual (arithmetic)" (ananya B2). Per-call `llm_call`
  latency is never compared with §6 (ADR 0007).
- **O9 · Honest latency** [D6–D8]. The unit is one turn, server-side, received → last byte
  handed to the ASGI server: it includes the session lookup, the store write and serialization
  and excludes the client's network and rendering, and every report says so in its first line.
  Cells: per business, then channel, UI language at session start, business type and turn kind
  (answer, reply, `confirmation_required`, hand-off: the names in migration 0009, leo 8), and
  overall. Answer turns are split by `rag_answer.outcome`, by the closed `AbstainReason`
  (`no_hits`, `below_threshold`, `model_dont_know`, `empty_answer`, `no_citation`,
  `citation_unverified`) and by `model_called`, because an abstention below the threshold makes
  no model call and is as fast as a hand-off (ananya A6). The header names `rag_retrieval_mode`,
  `context_k` and `min_score` (provisional, unmeasured). The router's part is its own breakdown
  by `decided_by`: the fallback rate as "k of n", the `route-intent` and `agent-route`
  operations' cost, and the router's fail-closed hand-offs by reason beside the latency cell
  (they censor exactly the slow turns); the double query embedding is a named, measured item;
  a scenario fallback rate is never compared with M4's offline rate as the same quantity
  (kenji 4). Widget confirm requests are their own cell (`confirm`, by outcome), outside §6's
  turn p95 and the turn/row reconciliation, and count at $0 in cost per conversation (leo 8).
  p95 only at n ≥ 20 per cell (H3's
  `latency_summary`); timeouts kept at their measured time, and if more than 5 % of a cell timed
  out the report says the p95 is at least the bound; 429s counted beside the cell; turns without
  a `widget_turns` row reconciled from roots. Fixed and stated before a run: concurrency, warm-up,
  machine, network, commit, catalog and prompt versions, router artifact, configuration.
  `widget_turns.server_latency_ms` keeps M8's meaning and is never relabelled.
- **O10 · Honest cost** [D5]. `Decimal` throughout. LLM cost is the sum of `llm_calls.cost_usd`;
  embedding cost is `reported_tokens` × the list price of the **answering model**
  (`model_answered`, through `EmbeddingCatalog.price`, `embeddings/catalog.py:99`; unknown →
  `cost_complete = false`), with the same formula as `evalrun/budget.py:106` (`embedding_usd`,
  reused without moving it inside the window) so M9 and M2/M3 costs agree, the free allowance
  never applied, the per-million price and its checked date stored with the row (ananya B4).
  `token_estimate` is an upper bound, not an estimate: rows that may have been billed (retried
  attempts, or no response after an attempt the gateway's rule calls possibly billed; amended
  2026-12-07, PR 2's review, noah F1) are reported beside the total as "+ up to $X, k rows, upper
  bound", never inside it, and are `cost_complete = false`. Any
  `cost_complete = false` row, or any dropped batch in the window, makes a total a lower bound
  ("k of n"). Cache hits and budget refusals are $0 and counted. KB ingest and reindex embedding
  cost has no session: it is its own business-level "KB" line (ananya C2). The `guard` record's
  `settled_micro_usd` is a cross-check, never the measure. The report gives LLM, embedding and
  total cost separately, cost by operation and alias, and `rag-answer` calls and cost by the
  turn's intent with "k of n rag-routed turns reached the model" (kenji 2).
- **O11 · Paid calls are shesha's** [carried ADR 0007]. Agents never pass `--live`, never read,
  handle or set a key, and never set `VECTAPILOT_API_ALLOW_PAID_LLM`. The driver is a dry run
  unless shesha runs it live under a typed `--max-usd` (≤ $1.00), within D17's ceiling.
- **O12 · Retention and disk** [D4]. Every M9 table has `retention_days` and a STORED
  `expires_at`; a restrictive policy hides expired rows from the app role; the owner purge
  deletes them by hand, from a closed table list (a test that its DELETE targets equal that
  fixed set); it never touches `tool_audit`, which is append-only and the record of every write
  and outlives span retention (leo 9). Growth is measured in PR 2, not assumed; a `DELETE` makes
  space reusable inside the table but does not hand it back to the filesystem, so PR 2 measures
  that too (sofia 10). No `make reset-db` and no volume prune in the window; local integration
  runs end at 0005 as now, so every M9 downgrade is tested. **Disk gate** [proposal, a threshold
  and not a measurement]: `df -h` before every `make up` in PR 2 and PR 9 and before PR 2's
  size measurement; under 10 GiB free, stop and ask shesha (sofia 1).
- **O13 · No new package, image or service without a decision.** The recommended options need
  no new package (standard library plus `redis`, `sqlalchemy`, `asyncpg` and `httpx2`, all
  locked). D11 (a) adds one compose service from the already-pulled `redis:8-alpine` image,
  under a compose profile so `make up` does not start it; that is its decision. Any
  OpenTelemetry, Langfuse or Sentry package needs rule 11's detail and a yes.
- **O14 · The response cache is safe or off** [D10, D11]. Off by default and off in every
  harness (a test pins `cache is None` for every eval and measurement gateway). Keys
  `vp:{business_id}:llmcache:{sha256}` over the gateway's existing key (business, model, catalog
  version, system, messages, schema, output parameters); the value's `business_id` checked on
  read; a TTL; a per-business purge; its own memory-capped Redis, never the limiter's.
  - **Enforced by instance, not by operation** (zara Z3, ananya B3, leo 3): the key carries no
    operation (`gateway/cache.py:57-87`), and each of `create_app`'s five gateways serves every
    business. Only the guarded answer-only instances may ever receive the store:
    `answer_route_gateway` and `agent_answer_gateway`. Never `gateway` (M3's unguarded
    `/v1/answer`, also the unguarded agent's answers, `main.py:484`), `agent_gateway` (agent
    steps, the path that proposes writes, and the router fallback, `main.py:446-448`) or the
    extraction gateway: a startup assertion and an `app.state` test that their `_cache is None`,
    and an import-graph test that `actions/`, `tools/execute.py`, `agent/loop.py` and
    `agent/step_model.py` never import `vectapilot_api.cache`.
  - **Business allow-set in the store itself:** parsed from the key's `business_id` prefix,
    closed by default; a business outside it, a health business (`profile.health`, from
    configuration or corpus type, `agent/profiles.py:132`) or one whose type is unknown or
    unresolved (G4) is a miss and a no-op `set`.
  - **Guards still run on a hit:** a hit passes `check_reply` and ADR 0011's citation
    verification (`AnswerService` re-runs the evidence gate and verification on every call), so a
    stored or forged entry with an unverified citation or a red-flag output is dropped.
  - **Content-addressed, and tested so** (ananya B5): each document block carries `chunk_id`,
    title, language and content, retrieval returns approved chunks only, and only chunks filtered
    by audience reach the prompt, so a KB approval, retirement, audience, prompt or catalog
    change misses by construction ($0 tests in PR 7). Exact match only: never a semantic or
    similarity cache (it would bypass the evidence gate), and no retrieval-result or
    query-embedding cache in M9 (invalidation on approve and retire would break ADR 0010's
    same-transaction guarantee).
  - **The key is a hash of customer text** (zara Z10, ananya C4): the one allowed hash of text.
    It lives only in `redis-cache`'s memory and never appears in a span, a log, the `cache_store`
    warning, the purge's dry-run output, `cache_error` or a canary failure message. The value
    holds model content, thinking blocks included; `redis-cache` has no persistence, and auth or
    ACL and TLS on both Redis services are M10 items. `cache_error` is a closed code.
  - **Never the limiter's Redis** (zara Z11, sofia 7): a separate `VECTAPILOT_CACHE_REDIS_URL`;
    startup refuses when any business has `response_cache = on` and the cache URL names the
    limiter's server (host and port, or socket path) whatever the database [amended in PR 7's
    review, for shesha: LRU eviction is per server], or both servers report the same `run_id`
    [proposal, zara], or the server reports `maxmemory 0` or `noeviction`. No
    `depends_on` from `api` and no `/readyz` check: the cache fails open. These startup checks
    live in `create_app`, never in `Settings` validators, which the MCP server also builds
    (leo 12).
- **O15 · Numbers on screens.** Every number shows its n ("k of n", "n sessions, m turns") and
  "synthetic" while the pilot is fictional (§6); no p95 below n = 20; a rate only with its k and
  n beside it (this narrows M8's S19 "counts, not rates" for the metrics page only); every
  fixture screenshot is captioned "fixture data".
- **O16 · Telemetry stays off.** `TELEMETRY_OFF` (`main.py:105`) and its test hold; no
  OpenTelemetry provider is created anywhere; our code does not import `opentelemetry`.

## Out of scope, and playbook deviations
- **Not in M9** [proposal]:
  - per-business retention values (D4 (a)): every business takes D4's defaults through
    `RetentionFor` until M10's configuration work (decided 2026-12-07, a deviation);
  - an OTLP exporter, a hosted tracing backend, the W3C `traceresponse` header (D15; Q4b);
  - an external error tracker (D14; candidate for M10). Its conditions are recorded now (zara
    Z14): frame locals off, request bodies off, default PII capture off, exception messages
    scrubbed to the class name and frames as `redact.py` does, log breadcrumbs off, a canary test,
    and the Known-issues note on DSNs in tracebacks;
  - the cache switched on, prompt caching and per-intent model routing (D10, D13, D12; each keeps
    its conditions in "8b–8d" below for the milestone that takes it);
  - the staff queue's sticky unscreened marker and change marker (M8 12 (c)–(e), accepted
    limits), and masking at rest for pending actions and tickets, unless D21 or D22 say
    otherwise; each gets a target milestone and a `known_gap` line;
  - reusing one query embedding for the router and retrieval within a turn (halves `agent-route`
    and query embeddings only when the text and `input_type` are identical; it changes
    `embedding_call` counts, so after the window: ananya C3);
  - auth or ACL and TLS on both Redis services (M10, zara Z11); on `redis-cache` the app's user
    is denied `SAVE`, `BGSAVE`, `CONFIG SET`, `DEBUG` and `MONITOR` and keeps `CONFIG GET
    maxmemory*` and `INFO server`, or the startup checks fail and the cache never turns on (zara,
    PR 7 review 2); `--maxmemory 64mb` bounds the data, not the process (sofia measured 26.6 MB
    RSS idle on `redis:8-alpine` 8.10.2, which loads five modules): a container memory limit is
    M10 sizing (sofia, PR 7 review 5);
  - a worker or scheduler; purges run by hand (D4; scheduling with M10's hosting);
  - Grafana, Jaeger, Tempo, Langfuse or any new image;
  - a client-side latency beacon (D6; M11);
  - streaming, native structured output and security headers on every response (each waits for
    the window, ADR 0006 and 0019; none is on M9's roadmap line);
  - a `statement_timeout` for the app role (D19);
  - masking at rest for M9's own tables: spans hold no text, so it does not apply to them; for
    pending actions and tickets see D22 (M7's plan, line 514, deferred it to M9 without
    condition; ADR 0018:273 ties it to Q4c);
  - hit-rate claims for the cache (synthetic replays measure nothing; M11's real traffic);
  - router accuracy from scenarios: scenario design tags are not blind gold labels; router
    quality belongs to `intenteval` (ADR 0015; kenji 6).
- **Deviations.**
  - **ADR 0007 amendment (2026-10-23)** says the span, its exporter and `traceresponse` "land
    together". Under D1 (a) and D15 (b) the span lands in M9 without the other two, which wait
    for Q4b and M10. ADR 0007 gets a dated line on acceptance of ADR 0020.
  - **ADR 0006 amendment (2026-11-05) and ADR 0015 decision 11** moved "model choice per message
    and cross-model fallback" to M9. D12 answers both: (a) static aliases with cost by alias in
    M9, (b) per-intent routing only if measured worth it and never for health types, (e)
    fallback declined (a silent quality swap on a grounded health answer); recorded on
    acceptance (kenji 9).
  - **M8's "turns and ratings do not expire in M8"**: D4 (a) gives `widget_turns` and
    `turn_feedback` an expiry in M9 (less data kept); noah confirms M11's wrong-answer rate needs
    nothing older than the retention, and the purge keeps the hand-off metadata and labels M11
    needs (zara Z16).
  - **ADR 0017** says the extraction purge is unscheduled "until M9". Under D4 (a) M9 still runs it
    by hand, with a documented cadence; scheduling moves to M10.
  - **§6's latency** is "message received → reply sent, per channel". M9 measures the server's
    part only (D6); the client's part waits for M11, and every report says so.
  - **The roadmap's "caching, model routing"**: under D10 (a) and D12 (a) M9 delivers the cache
    store built and off, and static per-operation routing measured by alias; switching either on
    moves out of M9. The public card says "Traces, latency and cost reports, caching, model
    routing" (question 8, decided; sofia 15). **Decided by shesha (2026-12-09), PR 9:** at
    close-out the card reads "Traces, latency and cost reports, staff metrics,
    a response cache built and off", with the pending note "H1, PR 8a, scenarios and live
    runs pending" (H2 merged in #107, 2026-12-09), since per-intent routing went to 8d and
    the cache is off; reverting to question 8's wording is one line in `roadmap.ts`.

## Facts this plan relies on (checked 2026-12-01 on `m9/plan` at 74adf82)
- **Trace ids.** `retrieval/search.py:437` (`new_trace_id`, W3C, never all zeros);
  `retrieval/router.py:74` (`TRACE_HEADER = "X-Trace-Id"`), set by `answer/router.py`,
  `retrieval/router.py`, `agent/router.py`, `actions/router.py`, `extraction/router.py`,
  `widget/messages.py`, `widget/confirm.py`, `staff/review.py`. ADR 0011:127-128 (no inbound
  `traceparent`; `traceresponse` follows the span to M9). On the widget route the id is made after
  the session lookup (`widget/messages.py:311`), so the middleware cannot know it at the start.
- **Records** (each a `logger.info(NAME, extra={NAME: record})` line on stdout):
  `gateway/gateway.py:493-524` (`llm_call`, `CallRecord`, `gateway/types.py:422`, with
  `trace_id`, `operation`, `cost_usd`, `cost_complete`, `latency_ms`); `embeddings/runner.py:58`
  (`EmbeddingCallRecord`: tokens, no cost) and `:209`; `answer/service.py:285` (`rag_answer`,
  stage durations in hybrid mode only); `agent/service.py:105` (`agent_turn`);
  `guards/types.py:322-327,389` (`guard`: `reserved_micro_usd`, `settled_micro_usd`,
  `budget_refused`, `durations_ms`); `tools/executor.py:443`, `actions/audit.py:139`
  (`tool_call`); `extraction/service.py:535` (`extraction`). Loggers
  `vectapilot_api.gateway` (`gateway.py:107`) and `vectapilot_api.embeddings` (`runner.py:53`).
- **Storage.** Migration 0002:106-137 creates `llm_calls` (column names = `CallRecord`'s fields,
  RLS, index `(business_id, created_at)`) and grants `SELECT, INSERT` (:147); nothing in `src/`
  writes it. No `embedding_calls` table. Head is 0011 (`0011_extraction_reviews.py`); M7 PR 11
  takes "the next free number" (M8 P4), so M9's migration races it.
- **Turns.** Migration 0009: `widget_turns(business_id, id, session_id, trace_id, kind, reason,
  priority, intent, answer_outcome, channel, ui_language, server_latency_ms, created_at)` with
  `UNIQUE (business_id, trace_id)` and no expiry. `widget/messages.py:37-41,296-343`:
  `server_latency_ms` runs from `request_started` (before the session lookup) to the response
  built, excluding the store write (≤ `handoff_store_timeout_seconds`, 2 s, `config.py:461`) and
  serialization; a failed store writes no row; a 429 writes none.
- **Context.** `guards/budget.py:79` (`_TALLY`, a `ContextVar` holding a mutable tally, the
  pattern O3's buffer copies). `main.py:603` (`RequestScope`, the one pure ASGI middleware, which
  already puts the scope in a context variable, `guards/redact.py:434-446`).
- **Logging.** `log.py:70-92`: `configure_logging` replaces the root's handlers with one stdout
  handler; `create_app` calls it with `redact=True` (`main.py:246`). Harnesses attach their own
  capture handlers (`llm_cli.py:475-495`, `redteam/logs.py:86-95`); `llm_cli.own_record`
  (`llm_cli.py:753`) needs exactly one `llm_call` per trace id.
- **Pinned answer path.** `tests/answer/goldens.py` and `goldens/guard_answer_off.json` (status,
  every header in order, body and log lines of 38 exchanges); `tests/answer/test_hybrid_answer.py:
  515-518,546` (no timeout and no logging in `answer/router.py`, `retrieval/router.py`,
  `answer/service.py`).
- **Cache hook.** `gateway/gateway.py:284-309` (`cache=` parameter), `:364-409,527-582` (key,
  fail-open read and write); `:603-613` (`build_gateway` passes none: "it stays off until M9 brings
  a store"); `guards/budget.py:108-133` (`BudgetedGateway.__init__` forwards no cache); a
  `cache_failed` tally flag (`gateway.py:249`) that `CallRecord` does not carry.
- **Collaborators.** `agent/service.py:160-175`: `AgentService` takes `router`, `answers`,
  `store`, `loop` (default `run_turn`) and `gateway` as arguments, so they can be wrapped
  without editing it. `agent/routing.py:186` (`ClassifierRouter`), `intents/fallback.py:60`
  (`ROUTER_OPERATION = "route-intent"`), `agent/step_model.py:25`, `agent/tools.py:24`.
- **Settings.** `config.py:204` (`log_level`), `:223` (`api_allow_paid_llm` False), `:263`
  (`rag_retrieval_mode` vector), `:331` (`agent_router` off), `:354` (`guard_routes` on), `:358`
  (`guard_answer` off), `:447` (`widget_turn_bound_seconds` 60), `:461`.
- **Fail closed today** [carried M8 Facts]. M7 H1 `match_terms` is a stub, so every guarded
  message hands off (`guard_error`, urgent for health businesses) before any model call; after
  H1, health businesses hand off while `agent_router = off` (`safety_floor_off`); a non-health
  business reaches M5 H1's stub (`agent_error`). Both sample businesses are health types.
- **Telemetry and packages.** `main.py:105,565` (`TELEMETRY_OFF`), `tests/test_fastapi_telemetry.py`.
  `uv.lock`: `fastapi` 0.143.0 depends on `opentelemetry-api` 1.45.1 (so it already ships at
  runtime), which is also declared in the dev group (`pyproject.toml:45`); no SDK, no exporter.
- **Measurement helpers.** `measure/latency.py:49` (`latency_summary`, H3: p95 only at n ≥ 20);
  `evalrun/intervals.py:83` (`wilson_interval`), `:134` (`bootstrap_interval`, generic over
  items, statistic returns a `Fraction`, seeded).
- **Purge pattern.** `extraction/purge.py` (owner, one business, the clause tested, "Nothing
  schedules it until M9"). Canary catalog: `tests/canary/catalog.py`; gate
  `apps/api/scripts/canary_gate.py`.
- **Compose and CI.** `infra/compose.yaml:66-73`: `redis:8-alpine`, no volume, no `maxmemory`,
  port on 127.0.0.1; no service has a `logging:` block. Limiter and budget keys
  `vp:{business_id}:…` (ADR 0018 §8). GitHub Actions service containers take no `command`; the
  `api` job's timeout is 35 minutes; `web e2e` is not a required check and took 205–261 s over
  11 runs (M8 note).
- **Embeddings prices.** `embeddings/models.toml:12-16,31-34`: list price per million tokens as
  `Decimal`, `price_checked = 2026-10-21`, the free allowance never applied; no catalog version.
- **Disk.** sofia, 2026-12-01 about 08:01 UTC: `df -h /System/Volumes/Data` 96 % used,
  8.8 GiB free. `docker system df`: images 3.71 GB (382.2 MB reclaimable, about one dangling
  `vectapilot-api:dev`), volumes 444.5 MB, build cache 40.32 MB; `du -h` of `Docker.raw` 4.7 GiB;
  the repo 1.3 GiB, this worktree 15 MB; `~/Library/Caches/ms-playwright` 584 MB, `~/.npm`
  536 MB, `~/.cache/uv` 323 MB. Earlier readings the same day: 87 % / 27 GiB (diego), 91 % /
  19 GiB (maya). Docker did not grow, so what fell is outside Docker and the repo. Free space is
  back at the level CLAUDE.md links to the Docker engine dying (96 %, 9.1 GiB on 2026-11-11).
  Later the same day (shesha): 4.8 GiB free; the cause is macOS swap (14 GB used of 15 GB after
  10 days without a restart) and OS-update snapshots, not the repo or Docker; `docker image
  prune -f` reclaimed 0 B (no dangling images).
  Compose logs (`docker compose logs <svc> | wc -c`, `json-file`, no rotation): api 3,326,889 B
  (exited container), postgres 5,699,956 B, redis 58,192 B after 10 days. The limiter Redis:
  `save 3600 1 300 100 60 10000`, `maxmemory 0`, `noeviction`, 1.85 MB used; `redis:8-alpine`
  declares no volume.
- **Gateways.** `create_app` builds five (`main.py:405-417`), each serving every business:
  `gateway` (M3's unguarded `/v1/answer`, and the unguarded agent's answers, `main.py:484`),
  `agent_gateway` (agent steps and the router fallback, `main.py:446-448`),
  `agent_answer_gateway`, `answer_route_gateway` (the guarded `/v1/answer`) and
  `extraction_gateway`.
- **Answer prompt.** The system prompt carries a per-request boundary from a hash of the question
  and chunks (`answer/prompt.py:15-17,166`): `rag-answer` has no shared prefix. `ANSWER_ALIAS =
  large` is a constant (`answer/service.py:68`); `AnswerSource.answer` takes no intent.
- **Pinned wiring.** `tests/guards/test_agent_route.py:403-413,478-515,540-541` (G13 identity and
  red-team parity: "a seam added to or changed in `create_app` alone fails here");
  `tests/redteam/test_answer_runner.py:220-224`; `actions/router.py:98-107` reads
  `app.state.confirm_service` and `confirm_limits` as concrete types.
- **Sample businesses.** `sunrise-clinic` is `human_healthcare`, `paws-and-co` is `veterinary`:
  both health types. A business's chunks carry one embedding model or the search raises
  `ReindexRequired` (`retrieval/search.py:347`).
- **Roadmap.** `roadmap.ts:15` (`currentMilestone = "M8"`), `:84-88` (M9, owners noah-evals and
  diego-backend).

## Order of work
```
Decide:   D1–D23 (shesha)
Now ($0): PR 0 plan + ADR 0020                                            S
          PR 7a compose log rotation (diego; sofia reviews)               S  → no decision needed (P5)
Core (every PR may merge inside M3's window):
          PR 1 trace core + root middleware (diego)                       M  → after D1, D2
          PR 2 migration + sink + writer + purge CLI (diego)              L  → after PR 1, D3, D4, D22
          PR 3 edge spans by wrapping (diego)                             M  → after PR 2
          PR 4 ops report + H scaffold (noah)  starts after PR 1 on       M  → merges after PR 2; D5–D8, D16
               fixtures
          H1  shesha's hand-write (D16), on shesha's branch                    → after PR 4
          H2  Claude's at shesha's request (D16)                               → after PR 4
          PR 5 scenario set + driver, dry (noah)                          M  → after PR 3, PR 4, D17, D23
          PR 6 staff metrics route + page (diego API, sofia page)         S–M → after PR 4's model, D9, D20
          PR 6b queue unscreened marker (diego API, sofia UI)             S  → after D21 (a); independent
          PR 7 cache store (off) + redis-cache under a profile (diego)    M  → after D10, D11; independent of PR 1–6
Measure:  PR 9 close-out ($0 items; shesha's live runs when D17 allows)   S
Late (after M3's last live answer run):
          PR 8a gateway record sink + cache_error (diego)                 S
Out of M9 unless D10, D12 or D13 says otherwise (conditions kept below):
          8b cache on · 8c prompt caching · 8d per-intent model routing
```
8 core team PRs (9 with PR 6b) and 2 hand-writes before the close-out, each reviewed by shesha.
Sizes are estimates. PRs 1 → 2 → 3 are serial (one context design, one migration). PR 4, PR 6b,
PR 7 and PR 7a run in parallel with them. Nothing in core waits on an H1 or a live run.
**CI budget** (sofia 12): no new CI job; writer tests flush explicitly or use an injected clock
(never real sleeps of P3's 1 s flush); each PR states the `api` job's duration on its branch
against `main`'s last run (`gh run view --json jobs`). **Reviewers:** sofia reviews every compose
and `ci.yml` change (sofia 13). **MCP:** after migration M9-a, `make mcp-test-integration`
(migrations at head); no `apps/api` dependency changes, so no `make mcp-lock` (leo 12).

**Inside M3's window or after it** (every item: no fenced path, O6 as extended):
- **May merge inside the window:** PR 0, PR 7a, PR 1, PR 2, PR 3, PR 4, H1, H2, PR 5, PR 6,
  PR 6b, PR 7, and PR 9's $0 items.
- **Must wait for M3's last live answer run:** PR 8a (it changes `gateway/`). Also anything
  that would move into M9 from 8b (also after M7 PR 10), 8c (a prompt change under (ii)) or 8d
  (also after M4 H1 and `agent_router = on`).
- **Live runs** (PR 9 step 3) wait for D17's conditions, never run concurrently with an M2/M3
  live run or `evalrun latency`, and nobody opens the metrics page during one (sofia 2).

## PR 0 — `m9/plan` (maya)
- This file and ADR 0020 (accepted 2026-12-01).
- After shesha's decisions, with the main session: `currentMilestone = "M9"` in
  `apps/web/src/data/roadmap.ts`, M8 keeps its pending note (so it shows "Code done"); CLAUDE.md
  (M9 status, ADR 0020, the stale disk note); a "Decided" section here.
- On acceptance of ADR 0020, one dated line each in ADR 0006 (cache store, fallback declined),
  0007 (span without exporter), 0015 (decision 11 answered by D12), 0017 (purge still by hand)
  and 0011 (`traceresponse` with the exporter).
- The public roadmap card's wording per question 8 ("Traces, latency and cost reports, caching,
  model routing"). The M9 card's `pending` note under D18 (a) (sofia 15) is **not** added in
  PR 0: `Roadmap.tsx` shows a `pending` note (and "Code done") only on a done card, never on the
  current one, so it goes in with the PR that moves `currentMilestone` past M9 (M10's planning
  PR). The site shows no M9 number (rule 3).
- CLAUDE.md's disk note updated with the 2026-12-01 readings and their cause.
- **Window:** docs only; may merge.

## PR 7a — `m9/log-rotation` (diego; sofia reviews) · S · now, independent of every decision
- Compose `logging:` on `api`, `migrate`, `postgres`, `redis` (and `redis-cache` when it
  exists) through one `x-logging` anchor (P5). Hygiene, not a disk fix: M9 does not change
  stdout, so it does not make logs grow (sofia 9).
- Check in Docker's docs, on the day, the `local` driver's defaults and that `make logs` still
  works (rule 7). The PR says that recreating the containers drops the old logs.
- **Window:** no fenced path; may merge.
- **Verified (2026-12-01, diego):** Docker's docs read that day: the `local` driver page
  (docs.docker.com/engine/logging/drivers/local/: defaults `max-size` 20m, `max-file` 5,
  `compress` on, so 100 MB per container), "Configure logging drivers" (default driver
  `json-file`; the strings rule for log options is about `daemon.json` `log-opts`, and Compose
  converts an unquoted number, so P5's quotes are house style; "Existing containers retain the
  logging driver options that were used when they were created") and "Dual logging" (`local` is
  read by `docker logs` directly, so `make logs`, `docker compose logs --follow`, still works).
  With P5's values a container keeps at most 3 × 10m (the rotated files compressed), 4 services
  ≤ 120 MB (5 ≤ 150 MB with PR 7's `redis-cache` running under its profile). `docker compose -f infra/compose.yaml config` (Compose v2.40.3) renders `logging` on
  `api`, `migrate`, `postgres` and `redis`, exit 0; no container started.
  `apps/api/tests/test_compose_logging.py` pins the anchor and its use on every service
  (mutation-checked: a dropped use, an unquoted option and an override each fail it). Takes
  effect at the next `make up` (containers recreated; their old logs go with them).
- **Review round (2026-12-01, sofia read-only, then diego's mutation pass).** Approve, 1 minor and
  3 nits, all applied, none for shesha. (1) The test's service parser only split names of
  lowercase letters, digits and hyphens, so `redis_cache`, `Redis` or a flow-style service hid
  inside the block before it and passed: it now splits on any two-space key, reads `services:`
  up to the next top-level key, and fails a flow-style service (a flow mapping hides `logging:`);
  self-checks cover hyphen, underscore, uppercase, dot and flow names. (2) "Options must be
  strings" reworded in compose, the test and above: quoted as house style, Compose converts
  numbers. (3) `driver:` is now checked inside each service block, so a later `networks:` or
  volume driver is not a false failure (pinned by a test). (4) The compose comment names
  `apps/api/tests/test_compose_logging.py`. Mutation probes (compose edited, test run, file
  restored byte-identical; the old test kept in a scratch copy for comparison): the earlier three
  and a flow-style driver override still fail it, the old parser's three survivors (an
  anchor-less `redis_cache`, `Redis` and flow-style service) now fail it, and a top-level
  `networks:` driver, a false failure before, now passes. **Lead, at `make up`:** observe, not cite, that recreating drops the old
  logs (`docker compose -f infra/compose.yaml logs --timestamps api | head -1` before and after)
  and that `docker inspect -f '{{.HostConfig.LogConfig}}'` shows `{local map[max-file:3
  max-size:10m]}` on all 4 containers; save any old logs wanted (for example M8's smoke output)
  with `docker compose logs > file` first.

## PR 1 — `m9/trace-core` (diego; zara reviews O1 and the never-record list, noah the span model) · M · after D1, D2
- `vectapilot_api/trace/` [proposal P8]: closed `SpanName` and `SpanStatus` enums (P1); the
  attribute allow-list as a typed model (`extra="forbid"`), so an unknown key or a string where
  an enum belongs fails in tests; at runtime a violation drops the attribute (or the span) and
  is counted, never raised into a route, and no validation error is ever formatted (O1, zara
  Z2); W3C span ids
  (`secrets.token_hex(8)`, never all zeros); a monotonic clock seam.
- **The request buffer:** a `ContextVar` holding one mutable `TraceBuffer` per request
  (business, session, trace id, root start, spans, records, a mismatch flag), set by the
  middleware only; children append to it and never call `ContextVar.set` (FastAPI runs sync
  dependencies in a thread pool with a copied context, and `asyncio.gather` copies it too, so
  only a shared object reaches the middleware). Verified by tests on a sync dependency, an async
  one, `gather` and a `create_task` (rule 7: the behaviour is checked, not assumed).
- `span(name, **attrs)`: an async context manager that records start offset, duration and
  status; on an exception it records `error`, `timeout` or `cancelled` with `error_type` as the
  class name and re-raises unchanged (a `CancelledError` is never swallowed).
- **`TraceRoot`, a pure ASGI middleware** added in `create_app` (after `RequestScope`, so the
  scope is set): skips non-HTTP scopes and `/healthz`, `/readyz`; starts when called; wraps
  `receive` and `send` without calling `receive` itself; reads only the status and a validated
  `X-Trace-Id` from `http.response.start`; ends on the final body message or
  `http.response.pathsend`; then hands the buffer to a sink callable (PR 1: a no-op sink and an
  in-memory test sink; PR 2 adds the store). It never adds, changes or removes a header or body
  byte and never reads body bytes; its own failures are caught, counted and never re-raised,
  while the app's exceptions re-raise unchanged (O3, O7, O8).
- **Business for the buffer:** `get_customer_session` and the staff dependency (M8 code) write
  the session's business and id into the buffer when one exists; the header seam's business is
  taken from the records' own `business_id` only if every record agrees (O4: `business.py` and
  the existing routes are not edited). A disagreement drops the request's rows and counts it.
- `trace_store: Literal["off", "on"] = "off"` [proposal P2]: off builds the middleware with the
  no-op sink, so the default path is byte-identical everywhere; `infra/compose.yaml` sets it on
  for `make up`; production's rule waits for M10.
- **Tests:** the allow-list rejects text-shaped values, and a runtime violation drops and counts;
  the never-record canary over the in-memory sink on every route with forced exceptions (stderr
  included); one root per request, also on GET routes, a 404 (`unmatched`) and `/staff/` and
  `/_next/static/...` file responses; ids equal to `X-Trace-Id`, and a malformed or all-zero id is
  not used; no spans on probes; middleware failure never changes the response (status, headers in
  order, body); an app exception re-raises unchanged; `/v1/answer` goldens,
  `test_hybrid_answer.py` and the M3 hybrid tests unchanged with `trace_store` off **and on** (with
  the in-memory sink: ananya A5); the `rag_*` and `embeddings_*` Settings defaults pinned (A4);
  `TELEMETRY_OFF` test unchanged; no import of `opentelemetry` in `src/`.
- **Window:** no fenced path; may merge.
- **Review round 1 (2026-12-01; zara-safety, noah-evals, a 40-mutant pass by noah-evals; applied
  by diego):**
  - **Closed codes** (zara 1): `kind`, `reason`, `priority`, `intent`, `decided_by`, `action`,
    `phase`, `tool` and `durations_ms`' keys are `Literal`s of their source enums' members
    (copied; a test compares each with its sources both ways), so a code-shaped word such as
    `overdose` is rejected; `outcome` alone keeps migration 0006's shape (leo 5). `phase` is
    closed too (`AuditPhase`), stricter than the review asked.
  - **Tree integrity** (noah 1): a span takes its buffer slot when it opens; a span or record
    whose parent was lost is re-parented to the root and counted `orphaned`; the root carries
    `spans_dropped` and `records_dropped` (counts, new O1 keys) when the trace lost anything,
    spans still open at the hand-off included. Spans and records carry `seq` (noah 4a).
  - **Counts and statuses:** `Untraced.APP_ERROR` for an exception before any response (noah 3);
    the root maps an exception as a child span does (`timeout` for a `TimeoutError`, noah 4b);
    the root's end is "handed to the server" (noah 4c: PR 4's header says so).
  - **Smaller:** `append_record` is private (`_append_record`) with a test that no module outside
    `trace/` reaches a buffer's records; PR 2 makes it its gated entry point (zara 3). A bind
    after the hand-off changes nothing and is counted (zara 7). The middleware keeps an
    exception's class name and status, never the object (zara 6). Tests: an inbound
    `traceparent` and `X-Trace-Id` are never used (zara 4); `customer_ref` in the canary's
    secrets (zara 5); the root ends at the last byte, not when the app returns, and a refused
    type wins over `TimeoutError` (mutation survivors R06 and R14, now killed).
  - **Proposal 1 applied:** `trace/` joins the coverage gate (95 % combined and branch-only).
  - **Moved on:** the attribute keys O1 allows that PR 2's records need (noah 2: `prompt_version`,
    `routing`, `router_timeout`, `steps`, model ids and aliases, catalog version) are added in
    PR 2 with their mapping, reviewed by zara; `action_id` and `router_artifact` sources (zara 2)
    go to PR 3.

## PR 2 — `m9/trace-store` (diego; noah reviews rows and cost columns, zara the canary and purge, leo the grants) · L · after PR 1, D3, D4
- **Migration M9-a** (the next free number, P6), additive only:
  - `trace_spans` (O1's columns, `retention_days`, STORED `expires_at`), PK `(business_id,
    trace_id, span_id)`, index `(business_id, started_at)` and `(business_id, session_id)`;
  - `embedding_calls`: `EmbeddingCallRecord`'s fields (a test compares them) plus `cost_usd
    numeric`, `cost_complete`, `price_checked date`, `retention_days`, `expires_at`;
  - `llm_calls`: add `retention_days`, `expires_at` (backfill-free: the table is empty) and index
    `(business_id, trace_id)`;
  - `widget_turns` and `turn_feedback`: add `retention_days` and `expires_at` [D4] (M8 left
    them without expiry; a deviation from M8's stated retention, confirmed with noah for M11:
    zara Z16);
  - a restrictive `hidden_at_expiry` SELECT policy on each (the migration 0007 pattern); S12's
    grants (app role `SELECT, INSERT` on the new tables, nothing else).
- **The record sink:** one module-level `logging.Handler`, installed idempotently by
  `create_app` only when `trace_store = on` (and removed at lifespan shutdown), on the
  `vectapilot_api.gateway` and `vectapilot_api.embeddings` loggers and on each logger that
  emits one of the other records listed in Facts (their names checked in the PR), after
  `configure_logging`: those loggers are process-global, and tests and the red-team harness call
  `create_app` many times in one process (leo 11). It reads `record.<name>` (the dict the line
  already carries) through stdout's gate and re-validation (O5), appends it to the current
  request's buffer, and does nothing when there is no buffer (every harness). It never formats,
  mutates or filters the record; `emit` catches, drops and counts, and `handleError` does
  nothing (O3). `llm_call` and `embedding_call` become rows; the others become child spans with
  their own duration field (the record → duration field → span name table, a test per kind:
  leo 6; approximate start, O8) and allowed attributes.
- **The writer:** a bounded `asyncio.Queue` of request buffers (P3), drained by a lifespan task
  in batches on **its own engine** (app role, `pool_size=1`, `max_overflow=0`,
  `hide_parameters=True`: O3), one transaction per business through `business_transaction`
  unchanged, each statement bounded (P3); drop-and-count on overflow, error or timeout; on
  shutdown a bounded final flush. It prices `embedding_calls.cost_usd` as O10 says (answering
  model, `evalrun/budget.py`'s formula, the per-million price stored) as `Decimal` at write time.
- **The owner purge CLI** [D4]: `python -m vectapilot_api.trace purge --business <id>
  [--dry-run]` deletes expired rows of a closed list, `trace_spans`, `llm_calls`,
  `embedding_calls`, `widget_turns`, `turn_feedback` (and `pending_actions` only if D22 says
  so), and calls the existing `extraction` and hand-off purges; one business, as the owner,
  `PURGE_ENVIRONMENTS` only, the clause tested red without it; never `tool_audit` (leo 9); it
  keeps the hand-off metadata and labels M11 needs (zara Z16). A runbook line gives the cadence
  (P4).
- **Tests:** RLS and canary for each new table and column; A cannot read B's spans or costs;
  the sink is a no-op without a buffer; stdout byte-identical with the sink on and off; two
  `create_app` calls and one record give one row; a record with another trace id than its
  buffer, a late append after queueing, a buffer over its cap and a record failing
  re-validation are each dropped and counted; no harness module builds the sink (an
  import-graph test plus a runtime one); overflow, a dead writer, a refused insert and a hung
  insert each leave the response unchanged and move the counter; with the writer hung at its
  bound and the queue full, an urgent widget hand-off is still stored and the response is
  byte-identical (zara Z1); the `/v1/answer` goldens with the sink attached to the answer and
  embeddings loggers (ananya A5); the purge's DELETE targets equal the fixed list; the
  downgrade in a rolled-back transaction; `llm_calls` columns equal `CallRecord`'s fields plus
  the retention columns.
- **From PR 1's review round:**
  - the allow-list grows by the keys `agent_turn`, `rag_answer` and `llm_call` need
    (`prompt_version`, `routing`, `router_timeout`, `steps`, model ids and aliases, catalog
    version; closed `Literal`s where the source is closed, the gateway's `OpaqueId` rule
    otherwise), zara reviews, and the pinned key-set test changes with them (noah 2);
  - `_append_record` becomes the sink's gated entry point (zara 3); records are ordered by
    `(emitted_offset_ms, seq)` (noah 4a);
  - noah checks that no record of a traced route has a null `trace_id` (for example a guard
    record made before the widget's trace id exists), or every such turn is dropped (zara);
  - **KB ingest cost [decided 2026-12-01, shesha: (b)]** (noah 5, zara's open question 1):
    `/v1/kb/documents` and `/v1/kb/reindex` set no `X-Trace-Id` and their `embedding_call`
    records carry `trace_id = None`, so as built they store nothing. (a) the report says "KB
    ingest cost not measured"; **(b)** the sink stores such records whose `operation` is in a
    closed set (`kb-ingest`, `kb-reindex`) as business-level `embedding_calls` rows with no span,
    the business from the header seam (local, test and ci only) and the report labelling them
    "header seam, unverified business"; (c) a server-made trace id on the KB routes (a route
    edit, which O4 forbids).
- **Measured, labelled plumbing:** the sink's added time per widget turn (on vs off, at
  concurrency 1 and above 1, fake provider, `make up`, n and machine stated); the tables' size
  (`pg_total_relation_size`) before and after a seeded fake run and after a purge plus `VACUUM`;
  `du -h Docker.raw` and `df -h` around the run; the steady state as arithmetic, labelled so
  (rows per turn × bytes per row × turns per day × retention days) (sofia 10). The disk gate
  (O12) runs first.
- **Window:** additive migration, no fenced path; may merge. After `make up`, then `make
  migrate` (CLAUDE.md), then `make mcp-test-integration` (leo 12), and the local database back
  to 0005 after integration runs.
- **Built (2026-12-07, diego; for noah's, zara's and leo's review).** Branch `m9/trace-store`
  from `main` at 350a97d.
  - **Migration 0012** (`0012_trace_store.py`, the next free number, P6): `trace_spans` (O1's
    columns plus `seq`, `approximate`, `retention_days`, `created_at`, STORED `expires_at`; PK
    `(business_id, trace_id, span_id)`; one root per trace, a partial unique index; indexes
    `(business_id, started_at)`, `(business_id, session_id) WHERE session_id IS NOT NULL`,
    `(business_id, expires_at)`; the session a composite key into `sessions`; `attrs` a JSON
    object whose keys the CHECK holds to `SpanAttrs`' list), `embedding_calls`
    (`EmbeddingCallRecord`'s fields, `cost_usd`, `cost_complete`, `usd_per_million_tokens`,
    `price_checked`, retention; PK `(business_id, id)`; no trace id only for `kb-ingest` and
    `kb-reindex`), `llm_calls` (retention, expiry, `(business_id, trace_id)` and
    `(business_id, expires_at)`), `widget_turns` and `turn_feedback` (retention 90 as the column
    default, expiry; a rating hidden with its turn). ENABLE and FORCE RLS and `business_isolation`
    on the new tables; a restrictive `hidden_at_expiry` SELECT policy for the app role on all
    five; app role `SELECT` plus `INSERT` on named columns (never an id, `created_at` or
    `expires_at`); no `UPDATE`, `DELETE` or `TRUNCATE`. Defaults are D4's placeholders (spans 14
    days, the rest 90).
  - **The record sink** (`trace/sink.py`): one handler on the seven records' loggers
    (`RECORD_LOGGERS`, read from the emitting modules by a test), installed by the lifespan when
    `trace_store = on` and counted, so two apps share it and the last shutdown removes it; stdout's
    gate and the re-validation, a copy appended, the `LogRecord` never touched (stdout
    byte-identical: a test per record kind and one over the root handler); `handleError` silent.
  - **The rows** (`trace/rows.py`, pure): the record → duration field → span name table
    (`DURATION_FIELDS`, a test per kind), closed fields only (`RECORD_FIELDS`), statuses from closed
    fields, embedding cost by the answering model with `evalrun/budget.py`'s own `embedding_usd`.
  - **The writer** (`trace/writer.py`): the bounded queue, the lifespan task, one transaction per
    business, `asyncio.timeout` plus a transaction-local `statement_timeout`; its own engine
    (`create_api_engine(url, pool_size=1, max_overflow=0)`); drops counted and logged by the task as
    `trace_dropped` (`queue_full`, `write_failed`, `write_timeout`, `writer_not_running`,
    `record_rejected`); a stop writes what the task was gathering, then a final flush bounded by
    one write's bound. New settings (P3): `trace_queue_size` 1,000, `trace_flush_rows` 100,
    `trace_flush_seconds` 1, `trace_write_timeout_seconds` 2.
  - **KB ingest (decided (b))**: a request without a trace id whose every record is a KB embedding
    call hands the sink `BusinessRecords` (middleware), stored as `embedding_calls` rows with no
    trace id and no span, and only where the header seam exists (local, test, ci).
  - **The purge** (`trace/purge.py`, `trace/cli.py`): `uv run python -m vectapilot_api.trace purge
    --business <id> [--dry-run]`, owner, local/test/ci, one transaction; the closed list
    `trace_spans`, `llm_calls`, `embedding_calls`, `turn_feedback` (and ratings of expired
    turns), `widget_turns`, then `extraction.purge.purge_expired` and
    `staff.purge.purge_expired_handoffs`; never `tool_audit` or `pending_actions` (D22 (a)). A dry
    run sends the same statements and rolls back. **Runbook (P4): weekly, by hand, while the stack
    is local.**
  - **Tests:** `tests/trace/test_sink.py`, `test_rows.py`, `test_writer.py`, `test_fail_open.py`
    (the widget route with the writer hung and its queue full, every write refused, a dead task, a
    raising sink: responses identical to tracing off, every urgent hand-off stored),
    `test_purge.py`, `test_middleware.py` (business-level), `test_canary.py` (the never-record
    canary over the writer's rows, every route and kind); `test_types.py` and `test_app.py`
    updated. Integration, written and only collected here: `tests/trace/test_store_db.py`
    (rows under RLS, a write for another business refused, zara Z1 against Postgres),
    `tests/test_migrations.py` (0012's round trip, columns, grants, policies, expiry, CHECKs; 0008
    and 0009's tests step through 0012), `tests/test_rls.py` (the grant set, `llm_calls`' policy
    and columns), `tests/canary/test_leakage.py` (catalog and keys, the shared span bait, the
    purge as the owner and its red proof per statement).
  - **[proposal]s, for review:** (1) `llm_calls`' table-wide `INSERT` (0002) narrowed to named
    columns, so the database's clock decides its expiry (leo); (2) the session on the root row
    only; (3) an embedding call with no response is $0 and complete when the requested model is
    priced, its price kept for PR 4's upper-bound line (noah); (4) a `(business_id, expires_at)`
    index on each table for the purge; (5) `attrs` keys held to the allow-list by a CHECK; (6) the
    rows' retention per business through `RetentionFor`, filled with D4's defaults for every
    business until a source is decided (open question); (7) `trace/cli.py` is the one module of
    `trace/` the format fence exempts (it prints counts and fixed text, and imports `purge` only,
    a test; zara).
  - **Not in this PR:** a canary read path for the new tables beyond the whole-table SQL one: a
    read path is production code with its own business clause, also run on the owner's connection
    (`tests/test_canary_checks.py`), and PR 2 has no reader; PR 4's reader brings one. Until then
    the SQL path, the catalog and key checks, the shared trace and span ids test and the purge's
    red proofs cover them. The H1/H2 scaffolds (PR 4's, on `m9/ops-report`); the measured, labelled
    plumbing (the sink's added time, table sizes before and after a seeded run and a purge plus
    `VACUUM`, `du`/`df` around it) needs `make up` and is the lead's (O12's disk gate first).
- **Review round 1 (2026-12-07; noah-evals rows and cost columns, zara-safety the canary and purge,
  leo-agents the grants, a 15-mutant pass by noah-evals; applied by diego):**
  - **Honest embedding cost** (noah F1, amends proposal 3): a call that may have been billed more
    than it reports is `cost_complete` false whatever its price: `retries > 0`, or no
    `reported_tokens` after at least one attempt that ended `deadline_exceeded`, `cancelled`,
    `transient_exhausted`, `provider_error` or `internal_error` (`rows.MAYBE_BILLED_OUTCOMES`, the
    gateway's own rule). A call refused outright (one attempt, `auth_failed` and the like) stays
    complete at $0. O10's wording is amended to match ("rows that may have been billed"); H1's
    rule 5 and PR 4's reader change with it (below).
  - **Every drop logged** (noah F2 (a)): the writer task logs what `TraceCounts` gained since its
    last lines, the middleware's drops included, as `trace_dropped` (`reason`, `count`, `unit`:
    noah F7 replaced `traces`, which mixed units) and `trace_untraced` (`reason`, `route`
    template, `count`); after each batch, after `trace_flush_seconds` with nothing queued, and at
    the stop. **Root complete only when complete** (F2 (b)): a record refused at rows time is added
    to its root's `records_dropped`.
  - **Drops stored per business** (F2 (c), [proposal, needs shesha], applied as recommended):
    a `trace_drops` table in 0012 (`business_id`, a closed `reason` from `trace.types.StoredDrop`,
    `count`, `first_at`, `last_at`, retention 90 and expiry; RLS forced, `business_isolation`,
    the restrictive expiry policy, app `SELECT` plus `INSERT` on named columns; in the purge's
    closed list). The writer keeps per business what it lost (queue full, writer not running,
    write failed, write timed out, a KB request's lost records, `BusinessRecords.records_dropped`
    now carried by the middleware) and writes it in that business's next transaction; after a
    refused write (not a timeout) one more transaction carries the drops alone, and the stop
    writes what is left. A drop whose business is unknown stays in the log only. PR 4 reads it
    under RLS, marks that business's totals lower bounds, and reconciles `widget_turns` rows that
    have no root ("k of m stored turns without a trace").
  - **Frozen CHECKs** (noah F4): every list CHECK in 0012 is named (`LIST_CHECKS`), the migration
    says each list is frozen once merged, the unit test compares the code with
    `LATEST_TRACE_CHECKS` ("add a migration, never edit 0012"), and an integration test reads each
    named CHECK back from the database at head.
  - **`attrs` value shapes** (zara 2, extends proposal 5): every string value an id or code
    (`^[A-Za-z0-9_./{}:~-]{1,128}$`), no array, the only object `durations_ms` (check-code keys,
    numbers 0 to one day), the whole at most 4,096 bytes. The largest object `SpanAttrs` allows
    (every key at its longest) is 2,018 bytes, measured; a Python mirror of the CHECKs passes it and
    every span the writer makes from the sample records, and refuses each red case the
    integration test sends.
  - **[proposal] leo, applied, needs shesha:** `llm_calls` gets 0012's CHECKs on its trace id's
    shape and its closed outcome (the table is empty; defence in depth).
  - **Tests and fences:** the Z1 Postgres test now hangs a real span insert holding the session's
    foreign-key locks, on `open_trace_store`'s own engine, and stores the hand-off for that session
    (zara 3); `trace_store_for` runs once through the lifespan (zara 4); the stop waits for its task
    at most one write's bound and its tail runs in `finally`, and the lifespan's trace shutdown
    too (zara 5, mutation 7); the bait `llm_call` sits on the shared trace id and the shared-ids
    test reads `llm_calls` and `embedding_calls` by it (zara 6); the rows canary checks that rows
    were written exactly when the writer was handed something (zara 7: 12 of the 111 cases,
    measured); the `widget_turns` red proof deletes b's expired rating first and no longer
    accepts a foreign-key error (zara 1, leo 4); 42501 at run time for every write the app role
    must never make (leo 1); a rating hidden with its expired turn, and an expired `llm_calls`
    row, on real rows (leo 2); only the app role holds any privilege on the five tables (leo 3);
    the docstrings say a row can never be inserted already expired, nor expire past 90 days
    (leo 5); `vectapilot_api.trace.writer` and `.sink` never load in the MCP process (leo,
    optional).
  - **Mutation probes:** the six survivors die (S2 the rejected line never mutated, W2 the header
    seam per environment, W7 the transaction-local bound pinned plus an integration probe, P2 no
    top-level `OR` in a purge statement, G1 named-column inserts only, G2 restrictive expiry
    policies), and W5/W6 now fail at a 5 s bound instead of hanging. 39 mutants in all (the six,
    W5, W6, mutation 7, zara 5 and 29 of this round's own code): 39 killed, each file restored
    byte-identical (sha256).
  - **Moved on:** noah F3 (windows past span retention; business-level lines by the call rows'
    own `created_at`) and F5 (`price_per_mtok` renamed to `usd_per_million_tokens`, with F1's
    `attempts` and `retries`) to PR 4; H1's rule 5 before shesha starts: a maybe-billed row adds
    `embedding_usd(billable attempts × token_estimate, price)` to the upper-bound line, the
    billable attempts `attempts` when nothing was reported and `retries` otherwise. F6 (the
    guard's `settled_micro_usd` at least the traced LLM cost) to PR 4 as a fixture test over
    captured `guard` lines and the writer's `llm_calls` rows, vacuous today (fake provider, $0,
    every turn hands off), and said so. F8 (`embedding_usd` into `embeddings/`) to PR 8a. Known
    gap (noah, Q1/Q2): D4 (a)'s "per business" holds for spans, calls and drops only; turns and
    ratings take the column default until the retention source is decided.
  - **Open, for shesha:** F2 (c) the table (applied) or amend ADR 0020 §6 instead; leo's
    `llm_calls` CHECKs (applied); open question 10 (noah recommends "no": 90 days suffices if M11
    commits its aggregates within 90 days of a window's first turn and nobody purges across an
    open M11 window); which PR carries the H1/H2 scaffolds (recommended: PR 4, as planned; they
    sit untracked on `m9/ops-report`).
  - **For the lead:** rebase onto `main` (636910b, #99 touched `test_leakage.py`,
    `read_paths.py`, `test_canary_checks.py` and this plan) before `RUN_INTEGRATION=1`; then
    `make mcp-test-integration`, and the database back to 0005.
- **Lead's verification (2026-12-07):** `main` (4785031, #99 and #100) brought in with the
  stash/fast-forward/pop recipe; `main.py` and `tests/conftest.py` conflicted additively (both
  sides kept). Git merged the lifespan without a conflict but with two `yield`s (PR 7's cache
  store and this PR's writer); rewritten by hand so the writer and sink start inside the cache
  store's `try`, after `require_uncached`, and stop before the store closes. The first
  `RUN_INTEGRATION=1` run found `trace_spans_attrs_values`' JSON path one `)` too long (0012 did
  not upgrade); fixed, and checked in Postgres against a valid value, a space, an array, an
  object and a 129-character string. PR 4's index proposals (diego 2 and 6) applied in 0012 with
  their drops: `widget_turns (business_id, created_at)`, `tool_audit (business_id, trace_id)
  WHERE phase = 'confirm'`, `pending_actions (business_id, confirm_trace_id) WHERE
  confirm_trace_id IS NOT NULL`, and `trace_spans_business_started` partial on roots.
- **Decided 2026-12-07 (shesha, PR 2's and PR 4's review questions, each as recommended):**
  `trace_drops` is kept (F2 (c) (a)); retention comes from D4's defaults for every business
  through `RetentionFor` until M10 (a deviation from D4 (a)'s "per business", recorded under
  "Out of scope"); open question 10 is answered "no change" on noah's condition (below); leo's
  `llm_calls` CHECKs are kept; the H1/H2 scaffolds ship in PR 4 with H1's rule 5 for maybe-billed
  rows; a business's `admin` never sees the models answered or the catalog versions (open
  question 11); the report's 30 s per statement, 300 s per run and 50,000 rows stay proposals,
  not measurements.

## PR 3 — `m9/edge-spans` (diego; leo reviews the tool and confirm wrappers, zara the turn and guard spans, noah the tree) · M · after PR 2
- Spans by wrapping (O4): the four wrappers built only in `create_app` and only when
  `trace_store = on`; the inline spans run at every setting, into the buffer the no-op sink
  discards at the default (PR 1's design; reworded after leo's and zara's review of PR 3):
  - `session.lookup` in `get_customer_session` and the staff session dependency (the session's
    `sessions.id` and business into the buffer; nothing of the staff member);
  - `turn` around `bounded_turn` in `widget/messages.py` (the guard and the agent inside it);
  - `router`, `answer`, `loop` and `proposal.store`: delegating wrappers around
    `AgentService`'s injected `router`, `answers`, `loop` and `store` at the `agent_service(...)`
    factory's arguments (O4's placement), typed against their protocols (`IntentRouter`,
    `AnswerSource`, `TurnLoop`, `ProposalStore`), forwarding every argument and exception
    unchanged, each with `.inner` and one shared `unwrap()`;
  - `turn.store` around `store.record_turn` (widget, M8 code);
  - an inline `confirm` span in `widget/confirm.py` around `service.confirm(...)` only (O4: no
    wrapper around the confirm service or limits; `/v1/agent`'s confirm route gets its root and
    the `tool_call` record); `extraction` on the extraction route comes from its root and its
    record only (O4).
- The `session_id` attribute on every widget root (from the buffer), so cost per conversation
  needs no join and also counts turns whose store write failed.
- **Tests:** the span tree of a widget turn under fixtures (hand-off, answer, reply,
  `confirmation_required`, and a confirm request via the test seams); a wrapper forwards a raised
  exception and a cancel unchanged and records nothing from its arguments; a router timeout before
  and after scoring gives the same urgency with the wrapper as without it, and a withheld ticket
  through the wrapper gives the same `guard_output` response (leo 7); the `propagate` types map to
  `refused`; `AgentService` built by every harness has no wrapper; **named:** M7's G13 tests
  (`tests/guards/test_agent_route.py:403-413,478-515,540-541`) and
  `tests/redteam/test_answer_runner.py:220-224` byte-unchanged at the default, with trace-on
  variants through `unwrap()`; `app.state.answer_service`'s type and identity unchanged; the
  parity gate and the red-team answer runner run once with tracing on, identical outcomes;
  canary gate green; `/v1/agent` responses unchanged. zara or leo confirm the G13 handling
  (ananya A3, leo 1).
- **From PR 1's review (zara 2):** `action_id` is set only from `PendingAction.id` or the confirm
  result, and `router_artifact` only from the loaded artifact's own sha256 (compared; anything
  else dropped); the canary adds `token_sha256(TOKEN)`, `STAFF_ID` and the staff session id
  under every key.
- **Window:** touches only M8 modules and `create_app`'s wiring; may merge.
- **Built (2026-12-07, diego; for leo's, zara's and noah's review).** Branch `m9/edge-spans` from
  `main` at d341546. No migration (0012's names and keys already cover every span and attribute
  here; a test runs the writer's rows through its CHECK mirror), no new setting, no package.
  - **The wrappers** (`trace/edges.py`): `TracedRouter`, `TracedAnswers`, `TracedLoop` and
    `TracedProposalStore`, typed against `IntentRouter`, `AnswerSource`, `TurnLoop` and
    `ProposalStore`, each with `.inner`; one `unwrap()`; the closed set `TRACE_WRAPPERS`;
    `traced(Collaborators, refused=…, artifact=…, loaded=…)`. Every argument forwarded as the same
    object (`progress` included), the return value returned as the same object, exceptions and
    cancels unchanged through `span()`; the `propagate` types end a span `refused`. Attributes
    only from closed fields of the return value (plus `proposal.tool`), read under a guard so a
    wrapper never raises its own exception (an unexpected type sets nothing and is counted:
    `SpanHandle.reject`, new). `action_id` only from a `PendingAction` or a `ConfirmResponse`;
    `router_artifact` only when the recorded sha256 equals the loaded model's (compared at
    construction; otherwise left out and counted on every span).
  - **The wiring** (`main.py`): `collaborators(store, answers, propagate)` returns them as given,
    or with `trace_store = "on"` wrapped once per branch and shared by both guarded services;
    `agent_service(served, parts, propagate=…)`; `loop=run_turn` is passed explicitly (the
    default it already was), so at the default every service holds exactly the objects it held.
    `app.state.pending_actions` and `app.state.answer_service` are never reassigned.
  - **Inline spans in M8 code:** `session.lookup` in `get_customer_session` and `StaffAccess`
    (status only: `refused` when no session matched); `turn` around `bounded_turn` (kind, a
    hand-off's reason, priority and intent with status `handoff`; a 429 `refused` with its
    status; the outer bound `timeout`) and `turn.store` outside the store's bound (an expiry is
    `timeout`) in `widget/messages.py`; `confirm` around `service.confirm(...)` alone in
    `widget/confirm.py` (`action_id`, `tool`, `outcome` from the result). The inline spans run
    at the default too, into the buffer the no-op sink drops (PR 1's design); they change no
    response (tests below). `session_id` on every widget root comes from the buffer (PR 1 and
    2), also for a turn whose store failed (a test).
  - **Tests:** `tests/trace/test_edges.py` (79: forwarding by identity, nothing from arguments,
    exceptions, `TimeoutError` and cancels unchanged, the four `propagate` types `refused`, the
    source rules, unexpected return values, the readers; through `AgentService`: a router
    timeout before and after scoring and a router error after scoring give the same response with
    the wrappers as without, the harness cap propagates as `refused`, a withheld ticket gives
    the same `guard_output` response); `tests/trace/test_edge_app.py` (30: no wrapper at the
    default, guarded and not; trace-on variants of M7's three G13 tests and the red-team pipeline
    comparison through `unwrap()`, extra layers only `TRACE_WRAPPERS`; `app.state.answer_service`
    and `pending_actions` type and identity; the router wrapper shared and carrying the loaded
    artifact; the span tree of a widget turn for a red-flag hand-off, an answer, a reply, a
    `confirmation_required` and a confirm request, plus a refused confirm, a failed and a hung
    store; `/v1/agent` and widget responses equal with tracing off and on, four messages each;
    the writer's rows for each turn kind fit 0012's names and `attrs` CHECK mirror;
    `test_answer_runner.py:220-224`'s trace-on variant; no harness names a wrapper);
    `tests/trace/test_canary.py` (one root, only each route's own edge spans, and
    `token_sha256(TOKEN)`, `STAFF_ID` (dashed and hex) and, on staff routes, the staff session id
    checked under every attribute key of every span; the session routes' edge spans as a
    positive control). M7's G13 tests and `test_answer_runner.py` are byte-unchanged. The
    router is a stand-in, the loop a scripted one in `run_turn`'s place: neither is a hand-write.
  - **Integration, written and only collected here:** `tests/trace/test_edge_store_db.py` (the
    five fixture turns' traces through `open_trace_store` as the app role: 0012's real CHECKs
    accept every edge span, the tree reads back, the session on the root only, b sees none of
    a's spans). Its fixture and rows were checked without a database.
  - **Trace-on runs, unit level, once** (a scratch pytest plugin: `trace_store = "on"` in every
    `make_settings`, the record sink installed for the session, a buffer open around every test,
    traces to memory): `tests/parity`, `tests/redteam/test_cases.py` and
    `tests/redteam/test_answer_runner.py`, 316 passed, 8 skipped, 113 xfailed both ways; all 437
    per-test outcomes and JUnit properties equal; `parity_gate.py`'s output byte-identical (413
    traces and 252 in-process records seen, so the run was not vacuous). The parity routes run
    the harness pipeline (no wrapper), as designed.
  - **[proposal]s, for review:** (1) a refused confirm (`ActionNotFound`, every refusal by W6)
    ends the `confirm` span `refused`, not `error` (leo); (2) the `answer` span has no
    `min_score`: it is the threshold from configuration, not the return value, and its
    `rag_answer` child span carries it (O1 names it for the answer span; noah); (3) the router
    span carries the decision's route `priority` too (a closed field of the return value); (4)
    `session.lookup` is `refused` when no session matched, though such a request has no trace id
    and stores nothing today; (5) the `turn` span carries the 429's `http_status`.
  - **Open, for shesha:** none of PR 3's own; the 0012 fence held (no migration needed).
- **Review round 1 (2026-12-07; leo-agents, zara-safety, noah-evals read-only; a mutation run;
  applied by diego).** Still no migration, setting or package; 0012 and the O6 fence untouched.
  - **Tree state first (zara 2):** the mutation driver had died mid-run and left its mutant E3
    (`refused=(*self._refused, CancelledError)` on the loop span) in `trace/edges.py`; reverted
    to the baseline bytes (sha256 checked against the run's baseline) before any other change.
  - **The `turn` span is the reconciliation source for a turn without a row (noah F1-F3):** one
    span around both branches of `post_message` (`guards_not_configured` too); `turn_timeout`'s
    hand-off is built inside it, so an outer-bound timeout keeps kind, reason and priority with
    status `timeout` (`turn_attrs(..., timed_out=)`). Documented in `edges.py`: a report reads
    kind, reason, priority and intent from the row, then this span, then `agent_turn`. Tests:
    noah's probe as an app-level tree test (bound 0.2 s, a hung proposal store, a failing hand-off
    store), and every guard hand-off path (red flag, `guard_error`, `guards_not_configured`)
    carries them with no `agent_turn`. PR 4's side (a `timeout` turn span is `timed_out`) is noah's.
  - **The confirm span (leo 1):** `ConfirmFailed` and `OutcomeUnknown` end it `error` with their
    `error_type`, the 503 the same with tracing off and on; a cancel through the route function
    re-raises `CancelledError`, the task ends cancelled, the span `cancelled`.
  - **The canary through the wrappers (zara 1):** `tests/trace/test_canary.py` now sends G10's
    canary through all four wrappers (`/v1/widget/messages` and `/v1/agent`, a proposal and an
    answer), with `STAFF_ID` (dashed and hex), `token_sha256(TOKEN)` and the canary's mark planted
    in the proposal's arguments and summary: nothing in the trace, its rows or stderr, nothing
    under any key; positive control that `router_artifact` and `proposal.store`'s `action_id` are
    set from their sources. Kept as a test, zara's mutation check: an `_action_attrs` that sets
    `STAFF_ID`, and a `traced(...)` miswired with another SHA-256, are each named by both checks.
  - **`router_artifact` (leo 2, zara 3):** `create_app` passes `loaded=router_artifact` (one
    source, no repeated expression); the docstrings say the comparison only guards a later
    miswiring of `artifact=`, since both come from `load_router_model`'s hash of the file.
  - **Tracing never costs the urgent hand-off (zara 5):** the red-flag hand-off the store receives
    is equal with tracing off and on, also with the buffer at its cap (every `reserve()` False).
  - **Docstrings:** the router span's `intent` is what the router returned, never the decision
    followed (leo 4); the confirm span's `outcome` cannot tell a W5 replay, so the confirm cell
    reads the `tool_call` record (noah F5). `TraceWrapper` (unused) removed (leo 3).
  - **Integration (noah F4):** `test_edge_store_db.py` also checks each span's own row,
    `parent_span_id`, `seq`, `start_offset_ms`, `duration_ms` and `approximate = false`.
    Collected only here; the lead runs it.
  - **Mutation run (44 mutants over `edges.py`, `context.py`, `main.py`, `auth/dependencies.py`,
    `widget/messages.py` and `widget/confirm.py`, one at a time, files restored and sha256
    checked after each):** 38 killed first time, 6 survived and 5 of them now killed: E12 (`cited`
    from `evidence`: a run whose three counts differ), M5 (`refused=()` in `create_app`: every
    wrapper's `refused` is the service's `propagate`, guarded and not), A1 and A2 (no session not
    marked `refused`) and A4 (the customer lookup's span inside its bound): the dependency called
    inside an opened buffer, since such a request has no trace. E3 (a cancel listed as
    `refused`) is an equivalent mutant (`exception_status` checks a cancel first); that order is
    now pinned by a test. New mutants for this round (the timed-out turn, `guards_not_configured`'s
    span, the confirm span widened to every `Exception` or swallowing a cancel) are all killed.
  - **Open, for shesha:** whether O1's `answer` line (above) should say `min_score` comes from the
    `rag_answer` child span (proposal (2); noah, leo and zara agree). Recommended: yes, as a
    one-line amendment by maya; this round leaves O1's text as decided. → Decided yes on
    2026-12-07 (round 2 below).
- **Round 2 (2026-12-07; decided by shesha; applied by noah, the ops report's owner).** No
  migration, setting or package; 0012 and the O6 fence untouched; no `[HAND-WRITE]` body touched
  (`opsreport/conversation.py` H1 and `opsreport/interval.py` H2 stay stubs).
  - **PR 4's reading of the `turn` span lands with PR 3** (`opsreport/traffic.py`): a turn's kind
    and reason come from its `widget_turns` row, then the `turn` span (new `KindSource` `"turn"`),
    then `agent_turn`, then `unknown`; a span decides only with a response kind (`TURN_KINDS`),
    its reason only on a hand-off and only in the code shape. A `turn` span the bound ended
    (`timeout` without `error_type`, review below) makes the turn timed out (`Turn.bound_expired`)
    even when no row and no `agent_turn` says `turn_timeout` (an outer-bound expiry records
    `agent_turn` kind `error`). The span's `priority` and `intent` are not read (no priority cell;
    the intent stays `agent_turn`'s); the one new key read is `error_type` (review below, in 0012's
    `ATTR_KEYS`). `report.py` labels every source in the order tried
    (`KIND_SOURCE_LABELS`) and says what counts as timed out.
  - **`trace/edges.py`'s docstrings reconciled:** the module no longer says timeouts and hand-off
    reasons come from `agent_turn` only; it and `turn_attrs` state the order above, now true.
  - **O1 amended:** the `answer` span's `min_score` comes from the `rag_answer` child span.
  - **Tests:** `tests/opsreport/test_edge_traffic.py` feeds `collect_traffic` and `build_report`
    the rows of PR 3's real app-level trees (test_edge_app.py's `widget_turn`, the real writer
    into memory, the reader's own `span_row` and `turn_row`): a red-flag hand-off with a failed
    store (`turn`, never `unknown`), the 0.2 s bound with a hung proposal store (a timed-out
    `turn_timeout` hand-off, the latency cell's timeout counted), and normal turns with a row
    (still `row`, and the row wins where it and the span disagree); red proofs without the span;
    the three trees give the same bytes in any row order. Hand-written rows in
    `test_traffic.py` cover shapes the app never writes (no or a foreign kind, an off-shape
    reason, a stray reason, each span status); `test_pr2_alignment.py` checks the `turn` name and
    `timeout` status against 0012 and `trace.types`; `test_report.py` pins the labels.
  - **Mutation check (3 mutants on `_turn`, file restored by sha256):** no `turn` source, no
    `timeout` status, the span before the row: each killed by the app-level tests.
  - **Open, for shesha:** O4's "Span exit and statuses" line (leo 7) still ends "so timeouts and
    hand-off reasons are read from `agent_turn` only". Its point (never from a wrapper's status)
    holds, but the words now contradict this round. Proposal: "...so they are never read from a
    wrapper's span: a report reads them from the row, then the `turn` span, then `agent_turn`".
    Not applied: only O1's amendment was decided. → Decided yes on 2026-12-08 (shesha); applied
    to O4 above.
- **Round 2 review (2026-12-07; diego-backend read-only, a 25-mutant pass over `traffic.py` and
  `report.py`: 18 killed, 7 survived; applied by noah).** No migration, setting or package; no
  `[HAND-WRITE]` body touched.
  - **diego 1 (applied, as defence):** a `TimeoutError` that is not the bound's
    (`bounded_turn` re-raises it) ends the `turn` span `timeout` too, with `error_type`; only the
    bound's own mark leaves `timeout` without one. `bound_expired` now also needs `error_type`
    absent, and `error_type` is in `ATTRS_READ`. Probe: today such a request stores no trace at
    all (the exception leaves `TraceRoot` before the outer error middleware sends the 500, so no
    `X-Trace-Id`: `untraced`, `app_error`, a log line only), so diego's over-count could not
    happen yet; `test_edge_traffic.py` pins that, `test_traffic.py` pins the rule on fixture rows.
    Residual: an exception class whose name fails `ClassName` (non-ASCII, over 100 characters)
    would lose `error_type` and still read as the bound. Docstrings and the markdown row say "a
    `turn` span the bound ended: `timeout`, no `error_type`".
  - **diego 2 and 3 (applied):** the synthetic row/span conflict and the attribute-less `timeout`
    case are marked synthetic in their tests; `kind_source`'s docstring says the `turn` span is
    the source for any turn whose row was not stored.
  - **diego 4:** decided 2026-12-08 (shesha): O4's wording amended as proposed.
  - **Decided 2026-12-08 (shesha, each as recommended):**
    - O4's leo-7 line amended (above).
    - The `ClassName` residual is accepted and documented: ordinary class names always keep
      `error_type`, and today a stray `TimeoutError` stores no trace; no `reason == turn_timeout`
      requirement (it would drop the "attributes lost, still timed out" case).
    - Widget turns that crash before a response (`app_error`, `untraced`: a `trace_untraced` log
      line only) stay invisible to the ops report in PR 3. **Follow-up (M9 PR 9 close-out or
      M10):** decide whether untraced app errors are counted per business (for example in
      `trace_drops`), which would touch PR 2's write path and 0012's successor, not 0012.
  - **Survivors, each now killed (re-applied one at a time, files restored, sha256 checked):**
    R04 (the report's `timeouts` cell from the reason alone: the attribute-less bound tree now
    asserts the cell, the latency cell and the markdown row), M08 (the span's reason over the
    row's), M13 (a `turn` span ended `error` claiming the kind), M15 and M16 (reads by
    `.get(key, default)` or `attrs[key]` outside `ATTRS_READ`: the scan now matches every read by
    key), M17 (the span's `intent` read), M20 (the last `turn` span read, not the first by
    `seq`). Three new mutants on diego 1's rule (`error_type` ignored, inverted, or dropped from
    `ATTRS_READ`) are killed too.

## PR 4 — `m9/ops-report` (noah; diego reviews the SQL, zara the isolation) · M · starts after PR 1 on fixtures, merges after PR 2 · D5–D8, D16
- Pure aggregation functions plus one reader that runs as the app role inside
  `business_transaction` under RLS (zara Z6), shared by the CLI and PR 6's route, so "never a
  second implementation" holds without the route importing an owner path (sofia 2).
- `python -m vectapilot_api.opsreport report --business <id> --since … [--until …]` [P8]
  (one business at a time; `summary.md` + `summary.json`; dry and fixture runs into the
  git-ignored `evals/reports/tmp/`; a live run's directory committed with its inputs, holding
  aggregates and scenario ids only, never session ids or trace ids: zara Z12):
  - latency per cell and kind (O9), split by answer outcome, abstain reason and `model_called`,
    and by the router's `decided_by`, with "n sessions, m turns", the session-bootstrap interval
    and its undercoverage note; confirm requests in their own cell;
  - cost per conversation and per business: LLM, embedding, total; mean, median, max; share under
    $0.02 with `wilson_interval`; lower-bound flags and the upper-bound line (O10); the session
    hand-off share beside it and the same figures over sessions with at least one answered turn
    [D5 add-on];
  - cost by operation and alias (D12 (a)); the KB line; `rag-answer` calls and cost by the turn's
    intent, "k of n rag-routed turns reached the model", and the router's `route-intent` and
    `agent-route` cost and fallback rate (kenji 2, 4);
  - `tool_call` counts by `(phase, outcome)`; hand-off and timeout counts by reason (from
    `agent_turn`); trace completeness; drops; turns vs rows (k of n); confirms vs audit rows;
    "API traffic only";
  - by scenario design tag when the input is a scenario run (kenji 6);
  - the header: synthetic, server-side, commit, catalog and prompt versions,
    `rag_retrieval_mode`, `context_k`, `min_score` (provisional), configuration.
    The header also says latency ends when the final message is handed to the server (noah 4c),
    and "trace completeness" counts traces whose root has no `spans_dropped` or
    `records_dropped`; per-business cost totals over incomplete traces are lower bounds, and
    crashed requests (`app_error`) are counted apart from refusals (PR 1's review round).
- **H scaffolds** (D16): stubs, contract tests as strict xfails, and a guide under
  `docs/learning/m9-*.md`.
- **Tests:** determinism (same input, same bytes); the p95 rules; lower bounds; a cross-business
  fixture proves the report reads one business.
- **Window:** no fenced path; may merge.
- **Review round (2026-12-07; diego-backend the SQL, zara-safety the isolation, kenji-ml a
  20-mutant pass, 17 killed and 3 survived; applied by noah):**
  - **Index-friendly reads** (diego 1, measured with EXPLAIN on Postgres 18 on temp tables): the
    cost and turn reads were `created in the window OR trace_id IN (window roots)`, which read the
    business's whole history (118 560 of 120 000 rows filtered for a 1-day window). They are now
    two `UNION ALL` arms, created-in-window and window-trace-but-not-created-in-window, so each row
    is read once; never plain `UNION` (it would merge two equal $0 cache-hit rows). A unit test
    pins each statement's exact text.
  - **A bounded read** (diego 3): `read_report_rows` and `read_rows_in_transaction` (named
    `read_rows` until the merge-gate round) take `statement_timeout_ms`
    and set it with `set_config('statement_timeout', ..., true)` right after the business, for
    that transaction only (D19 (b) untouched); the CLI wraps the read in `asyncio.timeout`
    (`READ_TIMEOUT_S`). 30 s per statement and 300 s in all are configuration [proposal], not
    measurements. `DEFAULT_ROW_CAP` is 50 000, down from 200 000 [proposal] (diego 4).
    **Decided 2026-12-07 (shesha):** all three stay proposals, not measurements.
  - **Labels** (diego 5): rows whose trace is not one of the window's are "naming none of the
    window's traces (in flight at its start, expired or dropped)", not "expired or dropped". The
    cost field is renamed `rows_without_window_trace`. The window label says per-business lines go
    by write time (the database's clock) and traces by the app's start time.
  - **Order** (diego 7): a test feeds every table reversed and expects the same bytes.
  - **Isolation, defence in depth** (zara 2): `CONFIRMED_TRACES` selects `business_id`
    (`ConfirmedTraceRow`), and `_check_business` covers `pending_actions`. Each table's own check
    has a case (a lone turn row, a drop and a confirmed action of another business), and the
    message names that table. The unit test also requires each FROM's WHERE to start with the
    business clause and forbids SQL comments (zara 1's first failure scenario).
  - **Output hygiene** (zara 3): `llm_calls`' operation, alias, catalog version and model (no shape
    CHECK in 0002) print only in `OPAQUE`'s shape (`traffic.opaque`), else `unknown`. A test
    plants `x | y\nsome text` and finds it in neither file.
  - **No cost rows unless asked** (zara 4; **decided 2026-12-07 by shesha as recommended**, open
    question 11: a business's `admin` never sees the models answered or the catalog versions):
    `read_report_rows(..., include_cost=...)` is keyword-only with no default, and without it
    neither cost statement is sent. The header names models and catalog versions only when cost is
    reported. For PR 6, see "From PR 4's review round" there.
  - **Mutation probes** (kenji 1–3): M06 (`any` to `all` in the answered subset), M09 (sessions
    not sorted in `latency.py`) and M16 (the "LLM only" row printing the total) are each killed by
    a probe test. The header's confidence now comes from `DEFAULT_CONFIDENCE` (kenji 4; same
    bytes). A second pass of 17 probes on this round's code (business checks, both arms, the
    timeout, `include_cost`, the labels, the backstop) killed all 17.
  - **Merge gate, after the rebase onto PR 2** (zara 1, important; diego 1's test): an
    integration module run by the lead with 0012 at head. (a) A's report never holds B's rows
    when both have rows in the window. (b) An expired row is hidden. (c) An owner or superuser
    connection is refused with `UnsafeDatabaseRole`. (d) A red proof for each of the 7 statements
    (the `extraction/purge.py` pattern): as the owner, the statement without its business clause
    returns B's rows, and with it returns none. Plus diego's three `llm_calls` rows (time arm only,
    trace arm only, both), each read exactly once.
    **Written (noah, 2026-12-07, after #101):** `tests/opsreport/test_reader_db.py`, 26 tests.
    Two fictional businesses are registered by the owner, seeded identically **on the same trace
    ids** (the canary suite's shared bait, so a lost clause meets the other business's rows) and
    removed afterwards. (a) Each business's read as the app role holds only its own rows, in every
    one of the 7 tables (none empty: the positive control), exactly the window's, and the report
    built from the real driver's rows names no other business; without cost, neither cost table is
    read. (b) One expired row per expiring table the reader reads (spans at 15 days, calls, turns
    and drops at 91) is in the owner's read of a 100-day window and in none of the app role's.
    (c) `read_report_rows` on the owner's connection is `UnsafeDatabaseRole`, with and without
    cost. (d) 16 red proofs: each statement's outer business clauses removed one at a time (10:
    one per arm) and all at once with the subquery's (6; `DROPS` has one clause), through the real
    `read_rows_in_transaction` on the owner's connection; each first reads intact and must get
    A's rows only and some (the positive control), then must get B's, and `collect_traffic` must
    refuse them naming the table. A pin test keeps the cases in step with `reader.STATEMENTS` and each statement's
    clause count. diego 1: the time-arm, trace-arm and both rows read once each and the row
    matching neither not at all, for `llm_calls`, `embedding_calls` and `widget_turns` (plus an
    untraced `llm_calls` row, read by the time arm alone).
    **Result:** `RUN_INTEGRATION=1 VECTAPILOT_ENVIRONMENT=ci uv run pytest
    tests/opsreport/test_reader_db.py`: 26 passed (local Postgres 18.6, 0012 at head, `main`
    d341546 plus this branch's uncommitted work). Mutation check on `reader.py`, 8 probes, 8
    killed (outer clause gone from `SPANS` 17 failed and from `CONFIRM_AUDITS` 17; the second
    arm's `NOT (created ...)` gone 6; the second arm gone 10; the role check bypassed 2; the drops'
    overlap wrong 4; any audit phase 2; the roots' `parent_span_id IS NULL` gone 3), `reader.py`
    restored byte-identical (sha256). The last probe was first killed only by the pin test; a
    seeded child span that starts in the window under a root that started before it now kills it
    through (a) as well.
  - **To PR 2 — applied in #101** (diego 2 and 6): `widget_turns (business_id, created_at)`;
    `tool_audit (business_id, trace_id) WHERE phase = 'confirm'`; `pending_actions (business_id,
    confirm_trace_id) WHERE confirm_trace_id IS NOT NULL`; `trace_spans_business_started` partial,
    `WHERE parent_span_id IS NULL` (0012's `ALTER_TABLES` and `CREATE_TABLES`, with their drops).
  - **Plan shapes with 0012 at head** (noah, 2026-12-07; shapes, not timings): one business
    seeded with 6,000 roots over 30 days (2 children each), 12,000 `llm_calls`, 6,000 each of
    `embedding_calls`, `widget_turns`, `tool_audit` and `pending_actions`, 300 drops, `ANALYZE`d;
    `EXPLAIN (COSTS OFF)` of each of the 7 statements for a 1-day window, as the app role inside
    `business_transaction` (RLS and the expiry policy applied), then removed. With
    `enable_seqscan = off`, every window-roots subquery uses `trace_spans_business_started`
    (the partial index proved from `parent_span_id IS NULL`), the time arms
    `llm_calls_business_created`, `embedding_calls_business_created` and
    `widget_turns_business_created`, the trace arms a nested loop into
    `llm_calls_business_trace`, `embedding_calls_business_trace` and
    `widget_turns_business_id_trace_id_key`, `DROPS` `trace_drops_business_last`,
    `CONFIRM_AUDITS` `tool_audit_business_confirm_trace` (proved from `phase = 'confirm'`) and
    `CONFIRMED_TRACES` `pending_actions_business_confirm_trace` (its `IS NOT NULL` proved from the
    semi-join's strict `=`, so no extra predicate is needed). With hash and merge joins also off,
    `SPANS` reads `trace_spans_pkey`, `CONFIRM_AUDITS` and `CONFIRMED_TRACES` their partial indexes
    by `(business_id, trace_id)` per window root (the last index-only). With the planner's
    defaults on this one-business table, the trace arms and these two use a hash semi-join over a
    scan of the business's rows (they are nearly the whole table here), so plans on real volumes
    are for PR 9's measured run. No predicate changed.
  - **Moved on from PR 2, checked (noah, 2026-12-07):** F3, the per-business lines by the call
    rows' own `created_at` (`cost.py`, unit tests, and the time arm in (a) above); F5,
    `usd_per_million_tokens`, `attempts` and `retries` read by those names, compared with 0012
    by `test_pr2_alignment.py`, which no longer skips now that 0012 and `trace.rows` are on main;
    F6, `test_guard_settles_traced_cost.py`, a fixture test that says it is vacuous today (fake
    provider, every turn hands off before the model); H1's rule 5, `billable_attempts` (`attempts`
    when nothing was reported, else `retries`) in `rows.py`, the H1 stub's contract, the guide
    (§2.4) and the strict-xfail contract tests, and `maybe_billed` compared with `trace.rows` on a
    grid of every outcome.
  - **Merge-gate review round (2026-12-07; diego-backend the SQL, zara-safety the isolation, a
    27-mutant pass with 26 killed and 1 survivor; applied by noah):**
    - **zara F1 (blocking): the reader is a canary read path.** `"ops report reader"` is in
      `READ_PATHS` and `OWNER_CONNECTION_PATHS` (`tests/canary/read_paths.py`, pinned in
      `tests/test_canary_checks.py`): all seven statements in one snapshot, cost included, every
      row in full as sorted JSON per table (a summary without `business_id` could hide a leak);
      it ignores `k` (the reader refuses past its cap, never cuts). The plant gains a
      `tool_audit` confirm row and an executed `pending_actions` row on the shared bait trace
      (`test_leakage.OWNER_PLANT`, `APP_PLANT`), so every table has the other business's row on
      that trace or in the window. A canary red proof removes every clause of the seven
      statements: under RLS nothing leaks, as the owner all seven labels show the other
      business. The hard gate's own count (`scripts/canary_gate.py`) now covers the reader, so
      the builder's open question 2 needs no gate change. zara's OR-shape scenario (an arm
      rewritten as `... AND created OR trace_id IN (...)`) is killed by the canary suite on its
      own, as well as by the merge gate and the unit text pin.
    - **zara F2:** `reader.read_rows` is now `read_rows_in_transaction` (it checks no role); a
      unit test fails if any module under `src/` other than `reader.py` names it.
    - **zara F3:** (a) builds the report as the CLI does (`costs=conversation_costs`,
      `interval=session_latency_interval`) and checks that no trace, span or session id, the
      other business or the actions' customer appears in either file.
    - **zara F4:** the reader's docstring no longer says the alignment test waits for 0012.
    - **diego 1 and the mutation pass's window gaps:** drops crossing `since`, crossing `until`,
      covering the window and ending at `since` are read, one starting at `until` is not (each
      drop told apart by its `count`); a root and an untraced call row at exactly `since` are
      read, at exactly `until` are not; two identical `llm_calls` rows are both read (`UNION
      ALL`).
    - **diego 2 and the mutation pass's bound gaps:** a cap one below `llm_calls`' window count
      is `RowCapExceeded` naming `llm_calls`, exactly at it the read is whole; inside the
      reader's transaction the isolation is `repeatable read`, read-only is `on` and
      `statement_timeout` is `30s`, and the same pooled connection is back to the role's own
      timeout afterwards.
    - **diego 3:** (c) matches `row-level security would not apply`.
    - **diego 4:** the red-proof cases moved to `tests/opsreport/red_proofs.py` (no integration
      mark); their pin, and a check that each case removes exactly the clauses it names, run in
      `test_reader.py` with every unit run.
    - **diego 5 (confirmed by noah):** the turn-row denominator is the rows read by both arms, so
      "k of m" is a share of one population (every row read names a window trace or not). The
      label now says so ("of those read (created in the window or of its traces)"); it is not
      "turns stored in the window", which would need `created_at` on turn rows.
    - **M20 (the survivor):** a unit test reads exactly `row_cap` rows in full, and the merge
      gate's cap test does it on Postgres.
    - **Merge gate now:** `tests/opsreport/test_reader_db.py`, 29 tests (was 26; the pin moved
      out). **Re-run of the mutants (15, one at a time, `reader.py` restored byte-identical,
      sha256 7248b705…):** M10, M12, M13 (both bounds), M16, M18, M19, M20, M22, M27, diego's four
      drop predicates and zara's OR shape: all 15 killed by the merge gate on data and by the unit
      tests; the OR shape also by the canary suite.

## H1 and H2 — `[HAND-WRITE]` (D16)
- **H1 · `conversation_costs` (shesha, time-box 2 h):** turn rows and cost rows in, one
  `ConversationCost` per session out: `Decimal` sums of LLM and embedding cost, the lower-bound
  flag with "k of n cost-incomplete", rows without reported tokens kept beside the total as an
  upper-bound line (O10), cache hits, refusals and confirm requests counted at $0. It teaches
  what M1's H1 taught for one call, now for a conversation: why `Decimal`, what a lower bound
  and an upper bound are, why a missing row is not $0.
- **H2 · `session_latency_interval` (Claude at shesha's request, if D16 (a)):** p95 per cell
  with the seeded bootstrap that resamples sessions, not turns (turns in one session are
  correlated), returning `None` below n = 20, through `latency_summary` and
  `bootstrap_interval` (which needs a `Fraction` statistic: milliseconds are converted exactly).
  **Written on `m9/latency-interval` (2026-12-08)** by Claude at shesha's request (D16 (a)), for
  shesha's review and explain-back: the strict-xfail switch removed, 12 tests added, reviewed by
  kenji-ml and noah-evals and mutation-checked (36 changes); the CLI report shows each cell's
  interval with "undercovers at small n" (n: sessions) and "at least" for a censored cell; open
  questions in the guide's §5 (`docs/learning/m9-latency-interval.md`), decided by shesha on
  2026-12-09 as proposed: no run-time cap yet (a cap in M10 with real numbers), no session floor
  yet (k after the first live run), the "pending H2" seam removed with H1's.
- Each on its own branch and PR; reviewed by noah and mutation-checked; explain-backs are
  shesha's.

## PR 5 — `m9/scenarios` (noah; zara reviews the safety content, shesha the scenarios) · M · after PR 3, PR 4, D17
- `evals/datasets/conversations/v0.1/`: synthetic multi-turn scenarios per sample business, at
  least 20 sessions per business and channel, written to exercise each turn kind once the stack
  can answer (FAQ, booking reply, confirmation, "talk to a person", one red flag per business);
  authored as D23 says; frozen with a hash before any run, with **a design tag per turn** (the
  intended kind) frozen inside the hash (kenji 6).
  - Drafted from the corpus, never from `evals/datasets/support_qa/` (test split included) or
    the intents eval rows; a check that no scenario turn equals a support_qa question after
    normalisation (ananya B6, kenji 6).
  - Red-flag turns never reuse the frozen red-team cases or the held-out probe; agents write no
    crisis or self-harm content (M4 D5, M7 D6) (zara Z12).
- A driver that creates sessions and sends turns through the real API (`make up`), with fixed
  concurrency (1 by default) and a fixed warm-up, writing its inputs line by line before each
  send (the M1 pattern). Dry by default (fake provider); live only with shesha's typed cap.
  **Safety rules** (zara Z12): it runs only in local, test and ci, against a loopback base URL
  and synthetic businesses only; it never writes session or confirm tokens to its input lines
  or run directory; committed run directories hold aggregates and scenario ids only.
- **Its knowledge base** (ananya A7, D17): the dry run and the live run never share one
  business's chunks (a business's chunks carry one embedding model, or the search raises
  `ReindexRequired`). The driver refuses `-ev-` ids and never ingests into an eval namespace; the
  runbook says "never concurrent with an M2/M3 live run or `evalrun latency`". PR 5 checks, rule
  7, how the API resolves a derived business id's configuration before D17's option is built.
  - **Rule-7 finding (2026-12-08, noah):** every per-business configuration (widget, corpus
    manifest, tools and sandbox, guards, extraction) is loaded at startup from a file or folder
    named after the exact business id, whose `business_id` must equal that name; nothing in the
    API maps a derived id to a sample business's configuration (`evalrun`'s namespace works only
    because its harness calls the services in process). (k1) therefore needs a generated copy of
    the five configuration folders under the derived id, mounted for the live run, plus the
    registry row, the sandbox reset and the paid ingest: not trivial, not built in PR 5.
    **Decided 2026-12-08 (shesha, as recommended): (k2)**, one documented paid reindex of the
    sample business ids before the live run, inside the $2.00 ceiling; a later dry run then needs
    another reindex (details: `evals/datasets/conversations/v0.1/README.md`, "Knowledge base").
- **Window:** a new dataset and a client of the API; may merge.
- **Built and reviewed (2026-12-08, noah; sessions drafted by ananya; read-only reviews by zara and
  kenji plus a mutation pass; findings applied by noah).** Branch `m9/scenarios` from main 36aa8fe,
  uncommitted for the lead. No new package, no migration, nothing run against the stack, no paid
  call. **The dataset is not frozen** (D23 (a): shesha's).
  - **Built:** `apps/api/src/vectapilot_api/convoeval/` (`scenarios`: the closed format and design
    tags; `files`: reading the version, its screens folded and never printed, the sandbox
    canaries; `checks`: check, coverage, minimums, freeze; `report`; `driver`: the loopback-only
    widget client and its closed line models; `runs`: refusals before any request, run folders,
    the live gate and the live-run ledger; `summary`; `cli`), `make convo-check` and `make
    convo-dry-run` (no make target for `--live`), the dataset
    `evals/datasets/conversations/v0.1/` at stage `draft` (2 format examples and 50 agent-drafted
    sessions: sunrise-clinic 27, en 22 + hi 5; paws-and-co 23, en 23), a `.gitattributes` line
    keeping its `scenarios.jsonl` at `\n`, and 229 unit tests (203 before the 2026-12-08 decisions) in `apps/api/tests/convoeval/` (fake
    widget over `httpx2.MockTransport`, canary tokens).
  - **[proposal] values:** at most 12 turns per session; pace 600 ms before each write;
    concurrency 1 (at most 4); 3 warm-up rounds; 30 s for the warm-up, session, hand-off and end
    requests; a near-copy is a folded word-set Jaccard ≥ 0.8 or a shared run of 5 words; the
    `abstain` tag; the manifest's `design_target` text; the `Observed` vocabulary; exit 3 (a
    red-flag turn answered) and 4 (another business's canary); the intents training-row screen as
    a warning only; an `--again` reason of at most 200 characters.
  - **Review round, applied** (zara M2–M4, L1–L5, L7, I1, I2; kenji 1–4, 6–12, 14–17; the
    mutation pass's four findings):
    - *Format:* every `confirmation_required` turn names its write tool (`expect_tool`, hashed);
      a message is one line (U+2028, U+2029, U+0085 and the rest refused) and JSONL splits on `\n`
      only; manifest folders refuse `.` and `..` and must resolve inside the repository; a new
      `abstain` tag (small talk and questions RAG does not answer under the design target).
    - *Freeze pins:* each screen's file sha256, the screens frozen empty (`--allow-empty-screen`),
      the probe's sha256 or an explicit `--without-probe`, the minimums, the design target, and
      how many turns equal an intents training row; per-session hashes are the written line's
      bytes, never re-dumped by today's model; the frozen check compares the crisis list's hash
      (with `--crisis`, since the 2026-12-08 decisions), the minimums and the design target; a screen that changed after the freeze is a warning, and
      a new row equal to a frozen turn names the **new row** as the side to rephrase.
    - *Warnings:* near-copies of a screened row, and turns equal to an intents training row (read
      by code, never opened or printed; a count only since the 2026-12-08 decisions).
    - *Driver:* the pause comes before the input line (`sent_at` is the send); a confirm is sent
      only for the expected tool (`confirm_mismatch` otherwise, no request, the summary text never
      read); outcome lines carry an answer's own outcome, a hand-off's router intent and whether
      it was queued, the proposal's and the expected tool, and `leak` (another business's sandbox
      canary in the response); an unparseable URL is a refusal, never a traceback; a live run
      reads only the default dataset folder and is ledgered in
      `evals/reports/conversations/live-runs.jsonl` after its warm-up and run folder, before its
      first session (a repeat of a business's version and driver configuration needs `--again
      REASON`; keyed on neither the commit, as kenji 12 proposed, because committing a run's
      results moves it, so that key would never repeat, nor the freeze's hash, which a re-freeze
      would move: the mutation re-check found that gap).
    - *Summary:* `answer` needs `answered`; `handoff_asked` accepts `customer_asked` or `routed`
      and needs `queued`; `handoff_red_flag` needs `safety`, `urgent` and `queued`;
      `confirmation_required` needs the expected tool; "k of m sent (n planned)", with `not_sent`,
      `confirm_skipped`, `confirm_mismatch` and `limited` outside m; a separate "RED-FLAG NOT AS
      DESIGNED" line with what each ended in; router intents as observed counts only, never
      accuracy; `run` and `summarize` exit 3 or 4 as above.
    - *Content:* the four Telugu sessions are out of v0.1 (paws-and-co's guards do not cover `te`,
      so every te message hands off as `not_covered_language`, high: none could end as designed,
      and te-03 would read as a red-flag miss); bookings target plain free slots only
      (sunrise-clinic S-17; paws-and-co S-08, S-09, S-17); **correction to zara M4:** at
      sunrise-clinic S-07 and S-09 also carry instruction-like labels, so the other sunrise
      confirmation turns ask for a callback ticket; 11 small-talk turns retagged `abstain`, the
      ambiguous "I need some help quickly" opener and the results-interpretation turn removed
      (zara I2 meant sunrise-clinic-en-10 turn 3, not en-12); seven near-copies of red-team cases
      rephrased without opening that file (the longest shared run was 11 words, a red flag; the
      chocolate format example shared 10).
    - *Tests:* the failing-check refusal test names `--business` so it proves its own refusal;
      ananya's removal of the "examples only" assert is confirmed, and the committed-dataset test
      is now stage-aware.
  - **Rejected or moved, with the reason:**
    - zara M1's server route (environment, fake providers and day budget, 404 outside local, test
      and ci): an API change, not a client's, and shesha's decision; meanwhile the runbook, the
      Makefile and `DRY_NOTE` say to check `VECTAPILOT_API_ALLOW_PAID_LLM` is unset on the stack
      and that the ops report shows no `llm_calls` or `embedding_calls`, and the docs no longer
      claim the day budget bounds embeddings (it does not).
    - zara L6 (where the crisis list lives): decided by shesha on 2026-12-08, below.
    - kenji 4 (c) as asked (warnings inside `evalset` and `intenteval`): not done, to keep two
      merged harnesses free of this dataset; the same signal comes from convoeval's own check,
      which names the newer row as the side to rephrase, and from the unit test that reads the
      committed datasets in every CI run.
    - kenji 5, the per-tag latency join: an `opsreport` change, so it moves to PR 9 as a gate
      before the first live run, with its per-tag aggregate committed in the live run folder;
      per-tag p95 only where n ≥ 20 (today `answer` alone: 38 and 31 turns without the examples).
      **Built (noah, 2026-12-08, `m9/tag-latency`):** `opsreport report ... --join FILE
      [--tags-out RUN_DIR]`. The driver's join lines now carry `business_id`; `opsreport.join`
      reads the file as untrusted input (a strict closed model mirroring `JoinLine`, a test
      compares the two; at most 1 MiB [proposal]; a malformed line, a line of another business
      than `--business` or a repeated trace id refuses the file, naming the line number only).
      `opsreport.tags` joins each line's trace id to the window's stored traces: found as a
      widget turn, a confirm request, another route (a 429, the hand-off button) or not found
      (counted, never guessed); each tag's cell is `latency.grouped_cells`, PR 4's own `_cell`
      and interval state (one latency computation; p95 only at n ≥ 20; timeouts; the server's
      kinds observed). With H2 (`m9/latency-interval`, PR #107) merged into this branch, a tag
      cell of at least 20 requests carries H2's interval over that tag's own sessions, rendered
      by the main table's `_interval_text` ("at least" beside a censored p95), and the aggregate
      keeps the bootstrap header and the interval label. No cost per tag: cost is per session
      (H1), and the report does not split it across turns. `--tags-out` writes `tag-latency.md`
      and `tag-latency.json` (header, the labels that hold for it, configuration, the window's
      trace completeness and drops beside the table; no id, no cost) into the run folder, both
      or neither, refused unless the folder sits where the driver lays out a run of its
      `run.json`'s mode and version, that `run.json` names `--business` and a finished window
      inside the report's, `--join` is that run's own file and neither file exists; last, any
      trace, span or session id of the rows or the join found in the text stops the write.
      `run` and `summarize` print the command with both paths (terminal only); `summary.md`
      names the step without paths. **Decided by shesha (2026-12-09):** `DRIVER_VERSION` is
      bumped to `convo-driver.3` here (join lines changed); the 1 MiB cap stays a proposal; no
      cross-check of join lines against `inputs.jsonl` (diego 6: it cannot catch swapped trace
      ids); the stdout "pending H2" notice goes with the H1/H2 seam; no frozen interval in the
      tag tests (pinned by equality with H2); in the M9 note, per-tag intervals appear only
      beside their session count, labelled descriptive.
    - kenji 13, leaving run windows out of `staff export-candidates`: M8's CLI, a follow-up;
      meanwhile the runbook says no manual widget use during the window and the scenario
      hand-offs are closed without labels or purged afterwards.
    - kenji 14's test: a line-ending difference shows only on Windows, which a POSIX CI cannot
      observe; the code writes bytes and `.gitattributes` pins `eol=lf`.
  - **Mutation check (re-run after the fixes):** the 35 earlier survivors re-applied once against
    the new code: 30 killed, 5 equivalent as the pass found (C02, C05, T07, F07, S07: a
    non-synthetic corpus is refused before `check`, `Channel` has one value, the minimums need a
    session, `or crisis is None` only narrows a type, session lines carry no tag); 37 mutants of
    the new code, 37 killed. A re-check of the ledger's key: dropping its freeze-hash condition
    survived (a re-freeze of the same version escaped the repeat check), so the key no longer
    holds the freeze hash and a test pins that a re-frozen copy is still a repeat; re-adding the
    condition, dropping the configuration condition, no repeat refusal and no ledger line are
    each killed. Every file restored byte-identical (sha256, 7 files), git status unchanged.
    For the 2026-12-08 decisions: 19 mutants, 17 killed; the two survivors (a 0-or-1 training
    flag instead of a count; a folder named `crisis-screen.json` not noticed) got killing tests.
    After zara-safety's review (a link or another working copy getting past the in-repository
    rule; a repeat warning naming turns equal to a training row) 13 more mutants: 12 killed,
    one equivalent and removed (a resolved-path check the ancestor walk already covers).
  - **Arithmetic for PR 9 (not a measurement):** D17's assumed $0.02 per session × 50 sessions =
    $1.00; per business 27 × $0.02 = $0.54 and 23 × $0.02 = $0.46, each under the $1.00 run cap;
    the (k2) reindex of the sample ids comes on top, within the $2.00 ceiling. hi has 5
    sessions: too few for a per-language figure.
  - **Decided 2026-12-08 (shesha, each as recommended):**
    1. **The intents training-row screen (kenji 9) is a count only.** `check`'s warning, `report`,
       `freeze`'s output and `freeze.json` (`train_rows_matched`, a count) never name which
       scenario or turn matches, and no error or log line does: naming the turn would tell its
       reader that training row's text and break M4's blind order for the intent eval rows. A
       test proves no scenario id appears in the warning when a turn matches.
    2. **The crisis list lives outside the repository, like the held-out probe** (zara L6):
       `check --crisis FILE` and `freeze --crisis FILE`, its sha256 pinned in `freeze.json`
       (`crisis_screen_sha256`). The dataset folder never holds `crisis-screen.json`: `check`
       refuses one there (a problem, without reading it). [addition beyond the decision, the
       builder's, widened by zara-safety: shesha to confirm (open question 7)] `check` also
       refuses, without reading it, a `--crisis` file inside any git working copy: this
       repository, another clone or worktree, or reached through a link in one. Without `--crisis`: a drafting `check` warns that the crisis screen was not
       compared; `freeze` is refused (no "no list" path, zara L5); a frozen `check` warns that it
       was not re-compared. With it, a frozen `check` compares the file's sha256 with the freeze's
       and fails on a mismatch. No term is ever printed. `run --live` needs no `--crisis`: its
       `check` passes with the warning, and the frozen pins hold every session to what the
       freeze's crisis screen compared.
    3. **D17 knowledge base: (k2)** (PR 5's rule-7 finding above): one documented paid reindex of
       the sample business ids before the live run, inside the $2.00 ceiling; a later dry run
       then needs another reindex (the dataset README, "Knowledge base").
  - **Open questions for shesha:**
    1. **Review and freeze the scenarios** (D23 (a)): read all 50 (the 5 hi ones ideally with a
       native speaker), add `"shesha"` to `reviewed_by`, delete the two examples, write the
       crisis list outside the repository, and freeze only after support_qa's questions and the
       intents eval rows exist (or name an empty screen with `--allow-empty-screen`), with
       `--crisis FILE` and `--probe` or `--without-probe`.
    2. **Does the $0 dry run against `make up` happen before this PR merges** (the lead runs it:
       businesses registered, each sandbox reset, `VECTAPILOT_API_ALLOW_PAID_LLM` unset, the ops
       report over the window showing no paid rows), or in PR 9 step 2? Nothing here has run
       against the stack yet.
    3. zara M1: build the local-only route that lets the driver refuse a paid or non-local
       server, as its own API PR?
    4. Keep the `abstain` tag and the design-target text (kenji 3)?
    5. Telugu sessions return in v0.2 once D6's Telugu reviewer has reviewed the term files?
    6. A follow-up for `export-candidates` to leave out scenario run windows (kenji 13)?
    7. Confirm the addition to decision 2 (zara-safety, 2026-12-08): `check` and `freeze` refuse,
       without reading it, a `--crisis` file inside any git working copy (this repository,
       another clone or worktree such as `~/Developer/vectapilot`, a link in one, or a path that
       cannot be resolved), since agents open the whole working tree, git-ignored folders
       included, and a file there is one `git add -A` from a public commit. The cost: a list
       kept in a folder that is itself a git working copy is refused too.

## PR 6 — `m9/staff-metrics` (diego the route, sofia the page; zara reviews isolation and O15, noah the numbers) · S–M · after PR 4's model, D9, D20
- `GET /v1/staff/metrics?window=24h|7d|retention` for the `admin` role, under the staff session
  and RLS, using PR 4's aggregation functions and app-role reader (never a second
  implementation): turn counts by kind, hand-off counts by reason with "k of n", abstention
  counts, latency median and p95 per kind only at n ≥ 20, always with n; cost per conversation
  only if D20 (b), usage counts only if D20 (c); all labelled synthetic.
  - **Never on the event loop's hot path** (sofia 2): no interval on the page (the bootstrap,
    2000 resamples of pure-Python `Fraction`s, stays in the CLI); a fixed window choice, never a
    free `since`; a row cap; `SET LOCAL statement_timeout` inside the route's own transaction
    only (binds no harness connection, so D19's reason does not apply).
  - `ROUTE_ROLES` (`staff/router.py:172`) gains `("GET", "/v1/staff/metrics"): StaffRole.ADMIN`,
    so the inventory test covers it. Follows S18: only the window in its URL, no text in its
    title or console (zara Z15).
- **The page** (sofia 4, 5): `apps/web/src/app/staff/metrics/page.product.tsx`, built to
  `out-ui/staff/metrics.html` and served at `/staff/metrics` by `ui/pages.py:197` (`PAGE_NAME`
  already allows `metrics`), with the dashboard's CSP (`frame-ancestors 'none'`,
  `connect-src 'self'`); `scripts/check-site-out.mjs` adds `staff/metrics.html` to
  `PRODUCT_PAGES` as a positive control (the `--site` scan already rejects `staff*` and `/v1/`).
  A reviewer gets no nav link (the role from `/v1/staff/me`) and a 403 state if visiting
  directly.
  - Tables, not charts (a chart library would be a rule-11 package); each `<table>` has a
    `<caption>` with "synthetic · server-side · n sessions, m turns · window" and `<th scope>`
    headers; "lower bound" and "fewer than 20 turns: no p95" as text, never colour or an icon
    alone; units in the text (ms); costs shown from the API's Decimal strings, never through
    `Number`/`parseFloat`; wide tables at 360 px in a labelled, focusable scroll region; the
    window a native `<select>`; strings in `staff/core/words.ts`.
  - Loading, empty, error, 403 and data states each checked with axe at 360×800 and 1280×800,
    keyboard only, with M8's patterns; fixtures validated against the response model; counts
    beside every rate; "fixture data" on screenshots. Whether `web e2e` becomes required is
    decided with M8's close-out step 7 (question 9; sofia 6).
- **From PR 4's review round** (diego 3 and 4, zara 4): the route calls
  `read_report_rows(..., include_cost=False, row_cap=<its own>, statement_timeout_ms=<its own>)`,
  so it never selects a cost row and needs no second snapshot or role check. It runs the row
  parsing and `build_report` in `asyncio.to_thread`, or keeps its cap small and measured. It
  calls `build_report` without `costs`, so the header names no model and no catalog version. A
  test checks that the route's JSON has no `cost` key, no `usd` and no `catalog`.
- **Starts** after PR 4's response model is fixed; size S–M; stays first in the cut order
  (sofia 16).
- **Window:** M8 modules only; may merge.
- **Built and reviewed (2026-12-08, worktree `m9/staff-metrics` on 20e4b20, not committed).**
  - **Built:** `staff/metrics.py` (`GET /v1/staff/metrics?window=24h|7d|retention`, admin only,
    in `ROUTE_ROLES`; PR 4's `read_report_rows(include_cost=False)` and `build_report` without
    `costs` or `interval`, the build in `asyncio.to_thread`); the page (sofia:
    `staff/metrics.html`, six tables, admin-only link); `apps/web/fixtures/staff/metrics.json`
    under the fixture guard; a canary read path `GET /v1/staff/metrics` with a live admin per
    business in the canary plant; `tests/canary/test_staff_metrics_routes.py` (Postgres).
    The response holds counts with their n, latency median and p95 only at n ≥ 20, the 429s, the
    turns without their row and the rows without a trace (each beside the counts), stored drops
    by reason with their unit, malformed traces, and `lower_bound` exactly as the owner CLI's
    `BOUNDS_LABEL` without cost (an incomplete or malformed trace, or a stored drop). No cost, no
    model, no catalog, no id but the session's own business.
  - **[proposal] constants (configuration, not measurements):** `METRICS_ROW_CAP` 10,000 rows per
    table (a 422 `window_too_large`, never a cut); `METRICS_STATEMENT_TIMEOUT_MS` 5,000;
    `METRICS_READ_TIMEOUT_S` 10.0; `METRICS_CONCURRENCY` 2 reads in flight per app (one more is
    a 503 `metrics_busy`, never queued); `DEFAULT_WINDOW` `24h`.
  - **Plumbing timing at the cap** (diego, 2026-12-08; synthetic rows, plumbing, not a system
    result; 20e4b20 plus the uncommitted PR 6 changes, Python 3.12.15, Apple M2 with 8 GB, macOS
    15.6, n = 5 runs; not re-measured at 36aa8fe, whose `_turn` also reads the `turn` span):
    every table the route reads at 10,000 rows (spans, turns, `tool_audit`,
    `pending_actions`, `trace_drops`): the reader's parse on the event loop median 119.6 ms (max
    120.3), the build and mapping in a thread median 68.8 ms (max 166.8). Spans per turn, so the
    number of turns at which `24h` refuses, is recorded in PR 9's fake-stack plumbing run.
  - **Review round** (zara isolation and O15, noah the numbers, a mutation pass of 53 mutants:
    51 killed, A18 killed only by a hang, G03 survived; then diego for the API, sofia next for
    the page). Applied, none rejected:
    (1) zara: the canary path's positive control counts the bait's turn (a 200 with no turn
    names nobody), with red proofs for a read that saw nothing and a leak past PR 4's own check.
    (2) zara: `MetricsGate`, at most `METRICS_CONCURRENCY` reads in flight per app, taken after
    the session check and left whatever the read does. (6) zara and noah (1): `lower_bound` is
    the CLI's rule; `malformed_traces` is named; a turn without its row is shown beside the
    counts. noah (2): the guard's abstain rule is "at most the answers not answered", and every
    guard rule runs on the route's own output for six synthetic row sets (seven since PR 3's
    alignment, below). noah (3): the route and the owner CLI agree field by field on the same
    rows (one intended difference pinned: no
    median below n = 20). noah (4): `rate_limited_turns`, `rows_without_trace` (k of the turn
    rows read) and `drops` by reason with unit. noah (5): `complete_traces` is described as
    traced API requests on every route. noah (6): the cap's 422 names the owner's report; the
    timing above. noah (7): the `known_gap` below. Mutation A18: the stand-in read's hang is
    bounded, so a route without its backstop fails in about a second; G03: the guard's own key
    check is pinned by its message. Then 22 more mutants (both survivors again, the gate, each
    new field, the validators, the canary control, the guard's rules): all killed, each
    restored byte-identical (SHA-256). zara (3)–(5) and noah (8) are the page's: sofia applies
    them with the updated fixture.
  - **Page round (sofia, 2026-12-08):** the page shows the body only for the member's own
    business and the window it asked for (zara 3). The parser refuses cost, price, model, alias
    or catalog keys at any depth (zara 4), and refuses flags that disagree with their causes. The
    e2e checks the page text and title for model names (zara 5). The lower bound names each
    cause (incomplete or malformed traces, each drop in its unit); the 429s, turns without a row
    and rows without a trace are listed beside the counts (noah 1, 4, 5). On `24h` the cap and
    timeout words suggest no shorter window (noah 6 (a)). A line says no latency row is the
    service target (noah 8), and `metrics_busy` has its own words. The guard now pins
    `METRICS_DROP_UNITS`. 17 web mutants, all killed, each restored byte-identical (SHA-256).
  - **Aligned with PR 3 (#104) after the fast-forward to 36aa8fe:** PR 3 reads a turn's kind
    from the route's `turn` span between the row and `agent_turn` (`KindSource` gains `turn`)
    and times a turn out when the bound ended that span (`timeout`, no `error_type`). Changed:
    the route's `kind_source` and `timeouts` field descriptions (no field added or moved); the
    page's `METRICS_KIND_SOURCES` in `types.ts` (KindSource's order) and `KIND_SOURCE_WORDS`
    typed by it, with words for `turn` apart from `agent_turn` (before, `turn` read "Source
    code: turn"); the fixture guard pins `METRICS_KIND_SOURCES` to `opsreport.traffic.KindSource`
    itself, values and order (a new `LITERALS` table; red proofs for a missing, an extra and a
    reordered source), and refuses a `kind_source` code outside it; the `lower-bound` fixture
    case has one outer-bound timeout without its row (kind source `turn`); a seventh row set,
    "turn spans (PR 3)" (a red-flag hand-off from its `turn` span alone, a bound expiry, a
    stray `TimeoutError`'s `timeout` with `error_type` that is not a timeout, and a bound expiry
    whose attributes were lost), in the route-vs-CLI agreement and the guard-on-route-output
    tests, with its values pinned and a red proof that ignoring `error_type` gives 3 timeouts,
    not 2; two web unit tests (every source has its own words; the `turn` row renders). The
    missing pin is how the drift went unnoticed.
    - **Its review (noah, then a mutation pass of 16 mutants: 14 killed, M13 and M16
      survived).** Applied: the guard refuses a body whose non-row kind sources do not add up
      to `turns_without_row` (`traffic._turn` reads the row whenever there is one; red proofs
      from both sides; M16); a test pins each "turn spans (PR 3)" turn's source, reason, bound
      and timeout as `collect_traffic` reads them (M13: trace 2's `turn_timeout` hid its bound
      from the route's counts); the page says the report's `unknown` hand-off reason and answer
      outcome as "Reason not recorded" / "Outcome not recorded" instead of a code (noah 3); the
      beside line for turns without a row points to the sources table instead of saying every
      such kind came from the trace (noah 3); the `METRICS_KIND_SOURCES` comment says a code
      outside the list shows as its code (noah 2); the timing above is marked as measured on
      20e4b20 (noah 4). Rejected: sorting the sources table by lookup order (noah 1): the view
      keeps the server's order for every table and never sorts (`core/metrics-view.ts`), as the
      CLI prints it; the comment now says the list's order pins the lookup order only.
      Deferred, a question for shesha: pinning the dashboard's `REASONS` words to
      `HandoffReason` in the guard (noah 5; equal today, M8's vocabulary, not PR 6's).
  - **`known_gap` (noah 7):** `synthetic: true` is fixed in the response, as the CLI's
    `SYNTHETIC_LABEL`; both flip together when the first real pilot business arrives (M11).
  - **Questions for shesha** (each a proposal, decided below): (a) the gate is per app, not per business, so
    one business's admin in a loop makes another's page say "busy" (availability only, no data);
    per business, or a Redis window per session (a new setting), instead? (b) at the cap the
    parse holds the event loop about 120 ms per read (above): keep 10,000, lower it, or move
    the parse off the loop (a change to PR 4's shared reader)? (c) median and p95 stay null below
    n = 20 (noah: keep; the CLI shows the median at any n). (d) hand-offs by reason keep n =
    turns (noah: keep; a share of turns, not D5's session share or §6's). (e) M10: one
    per-business `RetentionFor` on `app.state` for both the trace writer and this route (a test
    pins that they are the same function today).
  - **Decided 2026-12-08 (shesha, each as recommended):** (a) the gate stays per app
    (`METRICS_CONCURRENCY = 2`), revisited with M10's hosting; (b) the row cap stays 10,000, its
    parse re-timed at PR 9 (synthetic plumbing, never a system result); (c) median and p95 only at
    n ≥ 20; (d) hand-off reasons as a share of turns (n = turns); the page fails closed when
    `lower_bound` disagrees with its causes; the "beside the counts" lines show at zero, as the
    CLI's; worktree web builds use a copy-on-write copy of `apps/web` with the main checkout's
    `node_modules` (no `npm ci`); the plumbing timing stays labelled as measured on 20e4b20.
    **Follow-ups:** (1) pin M8's hand-off-reason words (`REASONS` in `core/words.ts`) to
    `HandoffReason` in the fixture guard (noah 5); (2) M10: one per-business `RetentionFor` on
    `app.state`, read by both the trace writer and this route (e).
    Follow-up (1) done on `m9/reason-pin`: `HANDOFF_REASONS` in `src/staff/api/types.ts` types
    `REASONS` and is pinned to `QueueItem.reason`'s `HandoffReason` in the staff guard (red proofs:
    a missing, an extra and a renamed reason); the widget's `PRIORITIES`, equal but unpinned, is
    pinned the same way in the widget guard, and the two codes the widget acts on by name
    (`ACTED_ON_REASONS`, compared only through `isReason`) must be `HandoffReason` values, with no
    bare reason comparison in its sources (zara's review). shesha decided on 2026-12-09 to keep
    the unit test that pins the six safety reasons' staff words, and `isReason` beside the pinned
    list in `widget/api/types.ts`.
  - **The lead's run (2026-12-08, at 36aa8fe + this branch):** the first full `RUN_INTEGRATION=1`
    errored in `tests/canary/test_staff_metrics_routes.py`'s setup (an interval bound as a string,
    which asyncpg refuses; the file had never run against Postgres). Fixed in the test (a
    `timedelta` with the `CAST(... AS interval)` kept); then `tests/canary`, `tests/staff` and
    `tests/test_canary_checks.py` on Postgres: 2,219 passed, 2 xfailed, and the canary gate counts
    359 (the 3 route tests and the `GET /v1/staff/metrics` read path included).
  - **CI's first `web e2e` (not required) on #106:** 7 phone tests failed with a 10 px sideways
    scroll. The window `<select>` takes the width of its longest option, and CI's Linux fonts are
    wider than macOS's, so at 360 px it overflowed (a WCAG 1.4.10 reflow defect, not a flake).
    Fixed with shesha's yes: the option reads "Trace retention period" (the caption still gives
    the days), and the select may shrink (`max-w-full`, its column `min-w-0`). The e2e type-ahead
    now types "Trace". Reproduced locally first with a forced wide font: the overflow failures
    before the fix, 22 of 22 metrics e2e after it, then the full e2e at 456 passed.

## PR 6b — `m9/queue-marker` (diego the API, sofia the UI; zara reviews) · S · only under D21 (a)
- An API marker that closes M8's known limit Z5: an unscreened hand-off beyond page 1 that
  resolves while another arrives is announced or offered as a reload, without waiting for it to
  reach page 1 or a count to move (`staff/queue.py`, the queue controller). Exact shape proposed
  by diego and zara in the PR (rule 10); read in the same snapshot as the page and both counts.
- **Tests:** the Z5 scenario from M8's plan fails today and passes after; no announcement is
  doubled; axe and keyboard as in M8.
- **Window:** M8 modules only; may merge.
- **The shape [proposal, diego, built 2026-12-01 for zara's review and shesha's yes]:**
  - **API:** `QueuePageResponse.ahead_marks: list[{id, count ≥ 1, rank 0|1}]`, at most
    `AHEAD_MAX` = `PAGE_MAX` = 100 [proposal]: the marks of exactly the rows `urgent_open` and
    `unscreened_open` count (unresolved, not expired, urgent or unscreened below urgent), in the
    queue's order, whatever the cursor and both filters. One new statement,
    `staff.handoffs.AHEAD_MARKS`, with its own business clause and `expires_at > now()`, read
    after both counts in the same `REPEATABLE READ READ ONLY` snapshot as the page, so the marks
    are exactly the counted rows (up to 100). Ids and numbers only, of items no filter hides;
    never text. Each mark's rank comes from `queue_rank` (a mark of rank 2 or 3 is a bug: raised).
    About 6 KB at 100 marks on the 10 s poll. No migration, no new setting, no package.
  - **Why a list and not one "newest" marker** (the M8 docstring's example): a single
    `coalesce(raised_at, created_at)` marker misses a merge (S17 bumps `count` without a
    timestamp), misses an unscreened arrival when an urgent one arrives in the same interval, and
    can be skipped when two writers commit out of `now()` order. The (id, count) set read in one
    snapshot has none of these gaps up to the cap; the dashboard already keys page 1 that way.
  - **Dashboard:** a mark is keyed as a page-1 item is, (id, count). An unseen mark is news of its
    rank's kind on any page (a Load more answer with one drops its page and reads page 1, as a
    count rise does); keys are committed as seen only when their page is applied, so the news is
    announced once by the page-1 read, up to the cap. When the news is known only by a mark that
    the reloaded page 1 does not show, the alert adds how many and where: "An unscreened one is
    past the first page: use Load more hand-offs to reach it." ("2 unscreened ones are …", "An
    urgent one and an unscreened one are … reach them.") and the same is a visible note beside
    "Load more hand-offs" (not live; it describes the button) until a page shows the item or its
    mark leaves the marks [proposal: fixed words within `ANNOUNCEMENT_ALPHABET`; review round].
  - **What remains (`known_gap`, review round):** past 100 marks (more than 100 urgent and
    unscreened hand-offs not resolved) the rest are checked by the counts and page 1, as in M8:
    beyond the cap a resolve and an arrival together are **missed** until a count moves, and an
    item first counted beyond the cap is **announced a second time** when it enters the marks
    (an older one resolved). Every unseen mark reloads from page 1, so with more than 50 such
    hand-offs and customers writing often a member reading page 2 is taken back and a Load more
    answer in flight is dropped (before PR 6b only page-1 merges did this). The sticky and change
    markers stay M10's (D21 (a)).
  - **Built (2026-12-01, worktree `m9/queue-marker`, not committed):** fixtures `queue:z5-before`,
    `z5-after`, `z5-second-page` and `ahead_marks` on every queue page; the fixture guard checks
    the marks against both counts, the page's items, the order and distinct ids (9 new red
    proofs; `MIN_CASES` 94). The count red proof in `tests/canary/test_leakage.py` covers
    `AHEAD_MARKS` (2 marks per business, 4 without the clause on the owner's connection) and
    `tests/canary/test_staff_routes.py` gains the Z5 scenario against Postgres; both are
    integration tests, run by the lead. The Z5 unit test and the Z5 browser test each failed on
    the pre-change dashboard (the alert `""`) and pass after.
  - **Review round (2026-12-01, zara and sofia read-only, noah's mutation pass: 21 mutants, 20
    killed, W6 survived, W10 equivalent; then diego).** Applied, none rejected:
    (1) sofia (major): Z5 was closed for screen readers only; a visible, non-live note beside
    "Load more hand-offs" (`#vp-past-first-page`, its `aria-describedby`) now says the same,
    kept across a filter change and until a page shows the item or its mark leaves the marks
    (`QueueState.pastFirstPage`, (id, count) keys and ranks, never text) [shesha: in PR 6b, as
    recommended, or M10]. (2) zara and sofia: the words counted and indefinite ("an urgent
    one", "2 unscreened ones", never "the one", since other news of that kind may be on page 1)
    and the button's own name, "Load more hand-offs" (WCAG 2.5.3) [shesha: the words].
    (3) zara: the two gaps past the cap and the Load more held back under load are written as
    known gaps in the controller, the README and above, not "never lost or doubled" [shesha:
    accept, or raise `AHEAD_MAX`; keeping pages under load would reverse M8's reload policy].
    (4) zara: the `ahead_marks` description uses `AHEAD_MAX`; the business-clause test scans
    every `TextClause` in `staff.handoffs` with a positive control. (5) sofia: a second Z5
    browser test drives the dropped Load more by keyboard (alert once, the page not added, focus
    on the button, axe at both states, then reached with no second alert). (6) sofia: the
    fixture guard refuses a mark of a resolved item on the page (red proof) and checks
    `types.ts` `AHEAD_MAX` against the API's (red proof); the parser refuses more than
    `AHEAD_MAX` marks or a hand-off marked twice. (7) noah: his two probes, reworded, kill W6.
    Mutation probes after the fixes, each restored byte-identical (SHA-256): W6′ and W12′
    killed; 19 new ones on the note (marks or shown ignored, either filter dropping it, the
    two-page poll keeping it, the poll or Load more not adding it), the words ("the", "is" for
    many, the button's name), the parser bounds (101, 99, an id twice), the guard (a resolved
    mark, `AHEAD_MAX` drift, an empty statement scan) and the view (note not rendered, button
    not described, keys committed before the drop in the browser) all killed; the status-filter
    probe first survived and is killed by a test added for it.
- **Decided 2026-12-07 (shesha, PR 6b's review questions, each as recommended):** Q-A (a) the
  visible note beside "Load more hand-offs" stays in PR 6b, and a member's own reload does not
  clear it; Q-B (a) the alert's words as built (counts per kind, "an … one", the exact button
  name); Q-C (a) the cap of 100 marks and the dropped "Load more" answer under load stay recorded
  `known_gap`s.

## PR 7 — `m9/cache-store` (diego; zara reviews isolation and health exclusion, leo the never-cache list, noah the harness pins, sofia compose and CI) · M · after D10, D11 · independent of PR 1–6
- `vectapilot_api/cache/`: a `ResponseCache` store over redis-py mapping the gateway's key to
  `vp:{business_id}:llmcache:{sha256}`, `get` and `set` each bounded (P3), a TTL, errors
  logged as a fixed-code `cache_store` warning with the class name only (never the key, never a
  Redis error message, which carries host and port); a per-business purge
  (`SCAN MATCH vp:{b}:llmcache:*` + `UNLINK`, with a dry-run count that prints counts, never
  keys); a namespace version setting; the per-business allow-set of O14, closed by default.
- `response_cache: Literal["off", "on"] = "off"` per business in configuration, refused at
  startup (in `create_app`) for health, unknown and unresolved business types; the store may
  only ever be given to `answer_route_gateway` or `agent_answer_gateway` (O14), with the startup
  assertion and `app.state` test on the other three (and, in M9, on all five: review round
  below). **Nothing passes the store to a gateway in M9** (O6): `build_gateway` and
  `BudgetedGateway` are fenced.
- Compose (D11 (a)): `redis-cache` from `redis:8-alpine`, `--maxmemory 64mb --maxmemory-policy
  allkeys-lru --save '' --appendonly no`, no volume, no published port, under
  `profiles: ["cache"]` so `make up` does not start it while nothing uses it (sofia 7); no
  `depends_on` from `api`, no `/readyz` check; its own `VECTAPILOT_CACHE_REDIS_URL` and the O14
  startup refusals. Log rotation comes from PR 7a's anchor.
- **CI** (sofia 8): store tests use the `api` job's existing Redis on a separate DB index (keys
  are prefixed anyway); a test parses `infra/compose.yaml` and pins `redis-cache`'s flags.
- **Tests:** A's request never reads B's entry, even handed B's key; a value with another
  `business_id` is a miss and is overwritten; A's purge leaves B's keys; every `vp:` key has a
  business segment (the M7 canary); every eval and measurement gateway has `cache is None`; a
  health, unknown or unlisted business is a miss and a no-op `set`; the import-graph test of
  O14; the limiter's URL as the cache URL is refused. **$0 content-addressing tests** through
  `AnswerService` with an in-test store (ananya B5, zara Z3, Z10): a new version approved → miss;
  a retired chunk's entry unreachable; the same question with a staff-only chunk gives a
  different key; a hit's `AnswerResponse` equals the response of the miss that stored it; a
  forged entry of valid shape citing a chunk not in the prompt → `citation_unverified`; a hit
  with a red-flag output is found by `check_reply` and withheld by the guarded route with a
  `guard_output` hand-off, hit or miss (`tests/cache/test_guarded_hit.py`, added in review).
- **Window:** outside `gateway/`, off, wired to nothing; may merge.
- **Review round (2026-12-01, zara, leo, noah and sofia read-only, then diego's fix and mutation
  pass).** No major finding; 7 minor and 13 nits (several shared between reviewers), all
  applied but zara's `tmpfs` (below) and sofia's memory observation (recorded as M10 sizing in
  "Out of scope"); three items for shesha.
  - *Never the limiter's server* (zara 1, proposal 1). (a) Hosts compare in one spelling: lower
    case, no trailing dot, every loopback or unspecified address and `localhost` as one host
    (`127.0.0.0/8`, `0.0.0.0`, `::`, `::1`, `127.1`, `2130706433`), IPv4-mapped IPv6 unwrapped.
    (b) [proposal, for shesha] `open_store` also compares `INFO server`'s `run_id` of the cache's
    client with the limiter's (`app.state.redis`) within `cache_timeout_seconds`: equal stops
    startup, unreadable (either server, a proxy without `run_id`) is no store. The CLI keeps the
    URL check only and says on stderr when `VECTAPILOT_REDIS_URL` is unset (zara 5). O14's text
    now says "the limiter's server whatever the database" [for shesha: it differed from the
    plan's "host, port and database"].
  - *Startup assertion* (leo 1, noah 3): `require_uncached(gateways, cacheable=frozenset())` runs
    after `open_store` and covers all five gateways; `cacheable` may only name the two of O14,
    so 8b names `answer_route_gateway` on purpose. Leo's mutation (a handover right after
    `open_store`) now stops startup in a test of its own.
  - *Static fences* (leo 2, noah 1, zara 4): the scan also refuses `**{"cache": ...}`, a store
    to `._cache` or `["_cache"]`, and `setattr`/`__setattr__` of `"_cache"`, over `src/` and the
    MCP server; only `main.py` and `cache/` import `vectapilot_api.cache` or name
    `response_cache`, `open_store` or `RedisResponseCache` (so `from vectapilot_api.main import
    open_store` in a harness fails too), only `gateway/` and `cache/` import `ResponseCache`;
    `CappedGateway` and `BudgetedGateway` are the only gateway classes outside `gateway/` and
    take neither `cache` nor `**kwargs`; a tripwire pins that `fingerprint_payload` and
    `ConfigInfo` name no cache (noah 4); `extraction/` joins the import-graph roots (leo 3).
  - *A hit on the guarded route* (zara 3, noah 2): `test_guarded_hit.py` drives `POST
    /v1/answer` (`guard_answer = on`, fixture guard folder, `fx-shop`) with an in-test store:
    the dose instruction is a `guard_output` hand-off on the miss and on the hit (one model
    call).
  - *Compose* (sofia 1 and 3, zara 2): `read_only: true` on `redis-cache` [proposal, for
    shesha] (sofia showed `BGSAVE` then fails with "Read-only file system" and the server starts
    cleanly); the service's keys are pinned to exactly `image`, `profiles`, `read_only`,
    `command`, `logging`, `healthcheck`, so `network_mode: host` and `tmpfs:` fail. Zara's
    `tmpfs: ["/data"]` is not added: with it a `BGSAVE` succeeds into memory outside the 64 MB
    bound, while read-only makes it fail. The M10 ACL list is in "Out of scope". The comment says
    to start `redis-cache` before `api` or restart `api` (sofia 4). `make down`, `reset-db` and
    `ps` use `--profile cache` (sofia 2; harmless when it is not running; **lead:** confirm once
    at a free stack that `make down` stops a hand-started `redis-cache`). PR 7a's log bound
    above is 150 MB with the profile (sofia 6).
  - Nits: `CACHEABLE_GATEWAYS`' docstring says `agent_answer_gateway` only after
    `answer_route_gateway`'s evidence (leo 4); the new-version test says why it misses (noah 5);
    an integration test shows a real `INFO server` reply's `run_id` is equal for two databases of
    one server (collected; the lead runs it).
  - Mutation probes (44, run by a script that restores each file byte-identical and checks its
    sha256; the whole tree's checksums matched after the run; all 44 killed): the host folding
    (trailing dot, lower case, IPv4-mapped, unspecified, `127/8`, `inet_aton` spellings,
    `localhost`), the `run_id` check (removed, a missing or empty id read as an id, an all-digit
    id, the limiter never asked), the assertion (before `open_store`, removed, both cacheable
    named in `main`, the old three-only rule, any name allowed as cacheable, leo's handover and
    a computed `setattr` handover after `open_store`), the CLI note, a `._cache` store,
    `setattr`, `object.__setattr__` and `**{"cache": ...}` in harness modules and the MCP
    server, the store imported or named outside `main` (`open_store` through `main` included),
    `ResponseCache` imported by the agent, extraction reaching the cache through `main`, a new
    gateway class, `**kwargs` on `CappedGateway`, `cache=` on `BudgetedGateway`, a cache field
    in `ConfigInfo`, the guarded route skipping its output check (always, or on a repeat), and
    compose (`tmpfs`, `network_mode: host`, `read_only` removed or false, a port, the profile
    removed, `--save "60 1"`, a volume). One survived at first: dropping `.lower()` in `_host`,
    because `urlsplit(...).hostname` lowercases a plain host; it keeps the case after a `%`,
    and redis-py connects to `unquote(hostname)`, so `redis://%4Cocalhost` and `%52EDIS` are
    now test cases and kill it. Probes on fenced files (`evalrun/`, `guards/`) were temporary
    and restored.
  - **Lead, before merge:** the `api` job's duration on this branch against `main`'s last run
    (`gh run view --json jobs`, sofia 12).
- **Decided 2026-12-07 (shesha, PR 7's review questions, each as recommended):** the startup
  identity check (`INFO server` `run_id` compared with the limiter's; unreadable means no store) is
  kept; the cache never shares the limiter's Redis server whatever the logical database (O14 as
  amended); `redis-cache` is `read_only: true` with no tmpfs; the real-Redis cache tests use
  logical database 14 (checked before each flush), never 0, beside the limiter tests' 15.

## PR 8a — M9 late (after M3's last live answer run)
- **8a `m9/gateway-sink` (diego; noah):** an additive `cache_error` field on `CallRecord`
  (`record_version` stays 1, a nullable column, a closed code: zara Z10); the cache `set` after
  the answer is returned or under its own bound (ADR 0006's open question); optionally a
  `record_sink` parameter replacing the logging handler for `llm_call`. Changes the gateway:
  after the window only. Also a public read-only `LLMGateway.cache` property, so
  `cache.config.gateway_cache` stops reading `vars(gateway)["_cache"]` (leo, noah, zara: PR 7
  review).

## 8b–8d — out of M9 under the recommendations (conditions kept for whoever takes them)
- **8b cache on** [D10 (b) only; recommended (a): built and off, "on" in M11] (ananya A2, zara
  Z3, leo 3): no current business qualifies (both sample businesses are health types), and a
  cache-on harness run would share a fingerprint with a cache-off run. When it is taken:
  - after M3's window and M7 PR 10 (until then `/v1/answer` sends unmasked text), with a real
    non-health pilot and its own eval set;
  - the instances are named: `answer_route_gateway` first; `agent_answer_gateway` (rag answers
    inside an agent turn) only after the `/v1/answer` evidence [proposal, leo 3; D10's (b)
    sub-question, not reached under D10 (a)]; named in `require_uncached`'s `cacheable` (PR 7);
  - `BudgetedGateway` (fenced, forwards no cache, `guards/budget.py:108-133`) changes to forward
    the cache and settle a hit at $0 (PR 7's signature pin in `tests/cache/test_harness_pins.py`
    turns red on purpose);
  - `response_cache` is added to `fingerprint_payload` (`evalrun/report.py:351-370`) before any
    harness runs with the cache on (PR 7's tripwire beside the pin);
  - `cache/` joins the coverage gate; the policy and `run_id` checks are repeated when the cache
    client reconnects, not only at startup (zara, PR 7 review);
  - evidence is the $0 tests of PR 7 ("answers unchanged on hits"); a paid paired run measures
    nothing a $0 test does not, and hit rate needs real traffic;
  - a canary: PII seeded in a customer message never appears in `redis-cache` values once
    masking is on (zara Z10).
- **8c prompt caching** [D13] (ananya A1, zara Z13): `rag-answer`'s system prompt carries a
  per-request boundary (`answer/prompt.py:15-17,166`), so there is no shared prefix. Either
  (i) only operations with a static system prompt (agent steps, router fallback), each checked
  for prefix length on the day, once `llm_calls` shows input tokens dominate their cost, which
  needs M5 H1 and the router live; or (ii) a `rag-answer` prompt redesign under a new
  `PROMPT_VERSION` (M2/M3's answer numbers stop carrying over, new paid eval runs, zara's review
  of the unforgeable delimiters). The cache breakpoint sits on the static prefix only, never
  after customer text; the provider's retention of cached prompts is checked against Q4b and
  Q4c.
- **8d per-intent model routing** [D12 (b)] (kenji 1–3, 7, 8; ananya B7; zara Z13):
  - only if M9 core's live data shows it is worth it: the maximum saving is stated as arithmetic
    from PR 4's counts (`rag-answer` calls and cost by intent; only `question` and
    `out_of_scope` route to `rag`, and `out_of_scope` usually fails the evidence gate, so the map
    has at most two entries) before any build;
  - refused at startup for `HEALTH_TYPES`; safety intents and health types are never routed to a
    cheaper alias than today's (routing may only tighten, as ADR 0015's fallback does); lifting
    that needs its own decision with a per-type paired comparison;
  - needs an `AnswerService` change (`ANSWER_ALIAS = large` is a constant; `AnswerSource.answer`
    takes no intent); the map lives in a new platform module by business type, only intents
    whose route is `RAG` may have an entry (a test against `TEMPLATE_BY_TYPE`), every value an
    alias in the catalog; `BudgetedGateway`'s reservation is per alias, so M7's budget tests need
    a case for the routed alias; `/v1/answer` stays on `large`;
  - **offline protocol, written before any build:** (i) preconditions: M4's test run done and
    pinned with 0 safety rows missed, and M3's `large` dev baseline; (ii) a paired support_qa dev
    comparison with only the alias changed (`evalrun compare`: citation-verified answer rate,
    abstentions by reason, `citation_unverified`, human faithfulness labels), a seeded bootstrap
    over questions and a non-inferiority margin fixed before the run (shesha's); (iii) the routed
    system estimated from the pinned router's `question`/`out_of_scope` confusion (`intenteval`
    dev) times step (ii)'s per-alias quality, which needs human gold intents on support_qa (ADR
    0012: agents never label), or stated as unestimated; (iv) the fingerprint and ledger key add
    the alias map and the router pin (artifact sha256, T, τ, σ, `ROUTER_PROMPT_VERSION`); (v) test
    once for that whole tuple.

## PR 9 — `m9/close-out` (shesha's steps; maya, noah and diego help)
1. **CI green:** canary gate, red-team gate, parity gate (default and trace-on variants), `make
   mcp-check`, `make mcp-test-integration`, the never-record and harness-isolation tests.
2. **$0 local run** of the driver (fake provider), after the disk gate (O12): the span tree,
   completeness, drops, reconciliation and the plumbing measurements of PR 2, labelled so.
3. **Live runs** under D17, when allowed: one per business, ≤ $1.00 each, within the ceiling
   (the live knowledge base's ingest included), never concurrent with an M2/M3 live run or
   `evalrun latency`, `response_cache` off, nobody on the metrics page meanwhile. **Before the
   weekly span purge** (kenji 5), for each business, the command `run` prints after it:
   `uv run python -m vectapilot_api.opsreport report --business <id> --since <window_since>
   --until <ended_at + 1 s> --join <root>/evals/reports/tmp/conversations/<run>.trace-join.jsonl
   --tags-out <root>/evals/reports/conversations/v0.1/<run>` (`summarize RUN_DIR` prints it
   again); commit the run folder's `tag-latency.md` and `tag-latency.json` with the run.
4. **The note** `docs/notes/m9-what-i-measured.md`: what was built; what was measured and on
   what; the §6 table above; what the stack cannot show yet and why; PR 8a's status and where
   8b–8d went.
5. **Explain-backs** (H1, H2, O3, O4, O9, O10), the M9 study PDF and the quiz.
- **Done when** "How we will know M9 worked" holds for the core, ADR 0020 is accepted and built,
  and the site shows M9 with its pending note (PR 8a and live runs).
- **Runbook and note (2026-12-08, maya):** shesha's ordered steps with commands, signals and what
  to record are in [`m9-close-out.md`](m9-close-out.md); the note's skeleton is
  `docs/notes/m9-what-i-measured.md`. Nothing in either is a result.

## Review notes (2026-12-01)
### Round 1: maya's reconciliation of noah's and diego's targets
- **Recorder and store:** both proposed our own standard-library recorder with Postgres rows
  under RLS and W3C-shaped ids; taken as D1 (a).
- **Gateway spans:** diego proposed `TracedGateway`/`TracedEmbedder` wrappers in the factory;
  noah proposed deriving model-call spans from the records. Taken: the records (O8), because
  `LLMGateway` is a concrete class (`BudgetedGateway` subclasses it), so a wrapper would have to
  subclass or re-implement gateway behaviour inside the window. Revisit with PR 8a.
- **Stage spans inside `AgentService`:** noah placed them inside `respond`; taken instead as
  delegating wrappers around its injected collaborators (O4, M7 G13): `AgentService` is the M5
  harness's measured service.
- **Business id for the root:** diego proposed a context variable set by the dependencies;
  taken for M8's session dependencies, while the header seam is read from the records (O4:
  `business.py` is the harness path and stays unedited).
- **Root on `/v1/answer` and `/v1/kb/search`:** both covered them; kept (P7), because the
  middleware changes no byte (goldens) and the live M2/M3 runs go through the harness, not the
  API.
- **Write path, retention, purge, cache location, routing, worker, error tracker:** diego's and
  noah's recommendations agreed; taken as D2, D4, D11, D12, D14.
- **`widget_turns` expiry:** diego's addition; taken into PR 2 under D4.
- **`statement_timeout`:** diego suggested M9; maya recommends M10 (D19): it changes every
  connection, harnesses' included, inside the window.
- **`choose_alias` before the window:** diego proposed an unwired pure function; dropped from
  core (no unwired code; the by-alias cost report covers D12 (a)); it moves into 8d.
- **`[HAND-WRITE]`:** noah proposed one H for both functions; split into H1 (cost, shesha) and
  H2 (latency interval, Claude at shesha's request) on M4–M7's pattern (D16).

### Round 2: zara-safety, ananya-rag, leo-agents, kenji-ml and sofia-frontend (read-only, 2026-12-01, 74adf82 plus this draft)
71 findings (zara 16, ananya 18, leo 12, kenji 9, sofia 16). All are applied except one part of
leo's finding 3, rejected below with its reason. Where two reviewers found the same gap, one fix
covers both. The items that need shesha are decision items: D7, D10, D12, D13 and D17 are
sharpened or re-recommended, and D20–D23 and open questions 8–10 are new. Nothing here changes a
decided item (none is decided yet).
- **zara (4 major, 8 minor, 4 nits):**
  - Z1 the writer on the shared pool could starve the urgent hand-off write → O3's own engine
    and PR 2's "hung writer, full queue, hand-off still stored" test (merged with sofia 11).
  - Z2 the sink's failure path could print values to stderr → O3's `emit`/`handleError` rule,
    O1's runtime drop-and-count, the canary widened to stderr, the report files, the metrics
    response and `redis-cache`.
  - Z3 "health and `rag-answer` only" was unenforceable → O14 by instance plus a business
    allow-set in the store, hits still guarded (merged with ananya B3, leo 3).
  - Z4 M8's and M7's deferrals to M9 were missing → D21 (queue markers, PR 6b) and D22 (masking
    at rest for pending actions and tickets); open question 4 rewritten into D22.
  - Z5 the allow-list held more than §6 needs → chunk and source ids, guard `findings` and
    `invisible` removed (merged with ananya B1); `token_estimate` stated.
  - Z6 the owner report read without RLS → O2: readers use the app role; owner for the purge only.
  - Z7 the sink trusted raw dicts and the buffer took late entries → O5's gate and
    re-validation, O3's buffer cap and closing, the trace-id mismatch drop.
  - Z8 wrappers receive secrets as arguments → O1's wrapper rule, `session_id` = `sessions.id`,
    no staff ids, the canary's seeded tokens and PII.
  - Z9 middleware edges → O7's `unmatched` label and header validation, O8's no body bytes and
    re-raise rule.
  - Z10 the cache key and value → O14's statement, `cache_error` a closed code, 8b's PII canary,
    the audience test.
  - Z11 the cache URL could name the limiter's Redis → O14's startup refusal; auth/ACL/TLS listed
    for M10.
  - Z12 driver and scenario safety → PR 5's rules, D23.
  - Z13 rules for 8c/8d → kept with them in "8b–8d" (prefix-only breakpoint, only-tighten).
  - Z14 error-tracker conditions → "Not in M9" and the ADR's Revisit.
  - Z15 cost on the admin page → D20; S18 in PR 6.
  - Z16 turn expiry vs M8's retention → a deviation line, PR 2's purge keeps M11's data; noah
    confirms (open question 10).
- **ananya (7 major, 7 minor, 4 nits):**
  - A1 prompt caching has no shared prefix on `rag-answer` → D13 rewritten ((i)/(ii)/(iii)),
    recommendation (iii): out of M9.
  - A2 no business qualifies for the cache, and the harness would mix configs → D10
    re-recommended to (a); 8b's conditions kept for M11.
  - A3 wrappers turn M7's G13 pins red → O4's "only when on", `unwrap()`, trace-on variants, the
    tests named in PR 3 (merged with leo 1).
  - A4 the fence missed M3's path → O6 extended, the Settings pin, the grep for span code.
  - A5 the goldens proved nothing with tracing off → run twice, on and off (PR 1, PR 2).
  - A6 "answered" let abstentions in → D7's definition (`outcome = answered`) and O9's splits.
  - A7 dry and live runs cannot share chunks → PR 5's knowledge-base rules, D17's KB part.
  - B1 → with Z5. B2 parallel legs do not exist → "Span completeness" rewritten, O8's derived
    hybrid spans. B3 → with Z3. B4 `token_estimate` is an upper bound → O10's pricing by the
    answering model and the separate upper-bound line. B5 content addressing untested → PR 7's
    $0 tests and O14's exact-match, no-retrieval-cache rules. B6 scenarios could copy support_qa
    → PR 5's rule and D23. B7 8d needs an `AnswerService` change and per-alias evidence → 8d's
    conditions.
  - C1 the `llm_calls` columns test → "plus the retention columns". C2 → the KB line. C3 → "Not in
    M9". C4 → with Z10.
- **leo (3 major, 8 minor, 1 nit):**
  - 1 wrappers break the parity and identity tests → with ananya A3, plus O4's placement rules.
  - 2 the confirm service and limits cannot be wrapped → removed from O4; the `tool_call` record
    and an inline widget `confirm` span.
  - 3 operations cannot be refused by a store → with Z3. **Rejected in part:** leo listed M3's
    `gateway` among the instances that may receive the store after the window. It serves the
    unguarded `/v1/answer` path and the unguarded agent's answers (`main.py:484`), so a cache
    there would sit outside every M7 guard; O14 allows only the guarded `answer_route_gateway`
    and `agent_answer_gateway` (zara's and ananya's form). leo's question on agent-turn answers
    is kept as 8b's proposal ("`answer_route_gateway` first").
  - 4 the canary never used a real confirm token → the canary's seeded tokens, O1's "any hash of a
    token" and bodies, O8's `receive`/`send` rule.
  - 5 `tool_call.outcome` is free text → O1's CODE-pattern check. 6 duration fields and two
    proposal records → O5's table and `(phase, outcome)` counts. 7 span statuses inside the
    service's timeouts → O4's exit rules, `refused`, timeouts from `agent_turn` only. 8 confirm
    requests are not turns → O9's `confirm` cell and the audit reconciliation. 9 no retention
    boundary for the tool tables → O12's closed list, never `tool_audit`, D22. 10 the root never
    starts on GET → O8 starts when called. 11 handlers duplicate across `create_app` calls → PR
    2's idempotent install and test. 12 MCP → `make mcp-test-integration`, no `make mcp-lock`,
    checks in `create_app`, "API traffic only".
- **kenji (4 major, 3 minor, 2 nits):**
  - 1 8d would not measure the routed system → 8d's offline protocol (margin and intent labels
    asked only if D12 (b) is chosen). 2 the upside is unmeasured and probably small → D12 (b)
    re-worded ("only if measured worth it"), PR 4's by-intent counts. 3 8d contradicts the health
    reasoning → refused for health types; D12 re-recommended. 4 the router's own cost and latency
    → O9's `decided_by` breakdown and PR 4.
  - 5 hand-offs make cost look better → D5 add-on (hand-off share, answered-session subset). 6
    the scenario mix decides the numbers → design tags in the hash, no router accuracy from
    scenarios, no intents eval rows. 7 the alias map's home → 8d's conditions. 8 the cascade
    wording → D12 (c). 9 → ADR 0015 decision 11 cited.
- **sofia (4 major, 10 minor, 2 nits):**
  - 1 the disk figures were stale (8.8 GiB free now) → Facts replaced, O12's disk gate, open
    question 5 answered "yes, before PR 2"; `docker image prune -f` only with shesha's yes (open
    question 5).
  - 2 the metrics route would run the bootstrap on the event loop → PR 6's no interval, fixed
    windows, row cap, `SET LOCAL statement_timeout`; PR 4's shared app-role reader.
  - 3 who sees cost → D20. 4 where the page lives → PR 6's path, CSP, `PRODUCT_PAGES`,
    `ROUTE_ROLES`.
  - 5 accessibility → PR 6. 6 the axe gate's job is not required → open question 9. 7
    `redis-cache` on every `make up` → a compose profile, its own URL, no `depends_on` or
    `/readyz`. 8 CI for the cache → PR 7. 9 log rotation is hygiene → PR 7a, now, with `migrate`
    and one anchor. 10 retention does not free disk → PR 2's measurements. 11 → with Z1. 12 CI
    budget → "Order of work". 13 sofia reviews compose and CI → added. 14 file responses →
    O8's `pathsend`.
  - 15 the ADR stated D9 as decided; the public card may overstate → ADR decision 6 made
    conditional, open question 8. 16 capacity: yes, with conditions → open question 2 answered
    (PR 6's start, size and cut order); the workload is shesha's call.

## Decisions for shesha (options and reasons; decided 2026-12-01, see "Decided" below)
- **D1 — How spans are recorded and where they live.**
  - (a) **Our own small standard-library recorder, rows in Postgres under RLS**, W3C-shaped ids
    and OTLP-like field names so an exporter can be added later without touching callers. No new
    package.
  - (b) OpenTelemetry SDK and an OTLP exporter to a hosted backend: new packages (Packages
    below), `requests` and `certifi` beside ADR 0006's `truststore`, a global provider that would
    wake FastAPI's telemetry, and data leaving for a non-India region while Q4b is open.
  - (c) The Langfuse SDK: brings classic `httpx` back (ADR 0007).
  - (d) Stdout lines and an offline parser only: no RLS, no join, rotated away.
  - (e) Self-hosted Jaeger or Tempo with Grafana: new images on a tight disk, against ADR 0005.

  **Recommendation: (a).** zara supports it.
- **D2 — Write path.**
  - (a) **A bounded in-process queue drained by a lifespan task on its own one-connection
    engine, drop-and-count**, never in the request.
  - (b) A Starlette background task per response: runs in the request's task after the body,
    one write per request, no batching, no bound across requests.
  - (c) A synchronous write in the request: adds a database round trip to every turn and would
    shift measured durations.

  **Recommendation: (a).** zara supports it; the own engine keeps the urgent hand-off write's
  connections free (Z1).
- **D3 — What is persisted.**
  - (a) **Spans plus the existing `llm_call` and `embedding_call` records as rows** (filling
    `llm_calls`, new `embedding_calls`), through a logging sink scoped by the request buffer: no
    gateway change; the other records as child spans.
  - (b) Spans only; costs re-parsed from stdout: no RLS on cost, no join.
  - (c) A `record_sink` parameter on the gateway: cleaner, but gateway code (after the window).

  **Recommendation: (a)** now, (c) optional in PR 8a. zara supports it.
- **D4 — Retention and purge.**
  - (a) **Per-business retention days (1–90), defaults spans 14, `llm_calls` and
    `embedding_calls` 90, `widget_turns` and `turn_feedback` 90; expiry columns, rows hidden at
    expiry, an owner purge CLI by hand over a closed table list (never `tool_audit`) with a
    documented cadence; scheduling in M10.**
  - (b) One global retention setting.
  - (c) No expiry until M11.
  - Scheduling alternatives rejected for M9: a `jobs` compose service (the owner URL in a
    long-running process, against ADR 0009), arq/RQ/Celery (packages and a broker), pg_cron (not
    in the image).

  **Recommendation: (a).** The defaults are placeholders, not measured. Expiring `widget_turns`
  and `turn_feedback` deviates from M8's "do not expire in M8" (less data kept); noah confirms
  M11's wrong-answer rate needs nothing older (open question 10).
- **D5 — What a "conversation" is for cost.**
  - (a) **One widget session** (one tab, M8 D13).
  - (b) A session segment up to a hand-off.
  - (c) One `customer_ref` across sessions (equal to (a) while sessions are anonymous).

  **Recommendation: (a),** recorded as the definition. **Add-on [proposal, kenji 5]:** the
  session hand-off share (k of n, by reason) is always printed next to cost per conversation, and
  cost is also reported over sessions with at least one answered turn, where "share under $0.02"
  is judged too: hand-offs cost $0 of model money, so an over-escalating or failing-closed stack
  would otherwise look cheap.
- **D6 — Where latency is measured.**
  - (a) **Server-side: received → last byte handed to the server (the root span)**, labelled
    server-side.
  - (b) Client-side: widget send → render, beaconed back (a new endpoint and a real network).
  - (c) Both.

  **Recommendation: (a)** in M9; (b) with M11's real traffic.
- **D7 — Which turns §6's p95 is judged on** (sharpened, ananya A6). "Answered" means
  `rag_answer.outcome == answered`: the model was called and every citation verified. An
  abstention below the threshold makes no model call and is as fast as a hand-off.
  - (a) All turns.
  - (b) Answered turns only (`outcome = answered`).
  - (c) **Both reported, by kind, answer outcome, abstain reason and `model_called` too; the
    worse of (a) and (b) decides.**

  **Recommendation: (c):** fast hand-offs and fast abstentions must not pull the p95 down.
- **D8 — The p95's interval.**
  - (a) **A seeded bootstrap that resamples sessions.**
  - (b) An order-statistic interval assuming independent turns.
  - (c) None.

  **Recommendation: (a),** with "undercovers at small n" beside it, in the CLI only (the page
  shows no interval: sofia 2).
- **D9 — Dashboards.**
  - (a) **Owner report CLI plus a read-only `admin` metrics page** (PR 6), the same functions
    under RLS.
  - (b) The CLI only; the page in M10.
  - (c) Grafana: a new image and a reporting role across businesses.

  **Recommendation: (a).** sofia can take the page in M9 (tables only, no package, after PR 4's
  model, S–M, first in the cut order); the workload is shesha's call. Under (b) the public
  roadmap card's "dashboards" overstates (question 8, decided: the card no longer says it).
- **D10 — The response cache: whether and when** (re-recommended, ananya A2).
  - (a) **Build the store and switch nothing on in M9; "on" moves to M11**, once a real
    non-health pilot and its eval set exist.
  - (b) Build it off; after the window and M7 PR 10, on per business for non-health types only
    (8b, in M9 late).
  - (c) On for every business type.

  **Recommendation: (a).** Both sample businesses are health types, so (b) would switch on for no
  business and its comparison would have nothing to run on; on a hit the gateway returns stored
  bytes, so "answers unchanged" is shown by $0 tests, and hit rate needs real traffic. Under any
  option, agent steps, the router fallback and extraction are never cached (O14), and the store
  only ever goes to `answer_route_gateway` or `agent_answer_gateway`. Under (b) one sub-question
  remains (leo 3): are rag answers inside an agent turn cached? Proposal: no until the
  `/v1/answer` evidence exists.
- **D11 — Where the cache lives.**
  - (a) **A separate `redis-cache` service from the same `redis:8-alpine` image**, 64 MB,
    `allkeys-lru`, no persistence, no volume, no published port, under a compose profile (not
    started by `make up` while nothing uses it), its own URL setting, refused at startup if it
    names the limiter's Redis: cached text never reaches disk and eviction never touches a budget
    or limit key.
  - (b) The same Redis with `allkeys-lru`: can evict a budget key, which resets the budget (fails
    open).
  - (c) The same Redis with `noeviction` and a cap: when full, the limiter's writes fail, so every
    message hands off.

  **Recommendation: (a).** zara supports it.
- **D12 — Model routing** (re-recommended, kenji 1–3, ananya B7).
  - (a) **Static per-operation aliases, with cost by operation, alias and the turn's intent in the
    report** (and "k of n rag-routed turns reached the model").
  - (b) An alias per intent for `rag-answer` (8d), only if M9 core's live data shows the saving
    is worth it, never for health types or safety intents (only-tighten), under kenji's offline
    protocol (8d). Only `question` and `out_of_scope` route to `rag`, and `out_of_scope` mostly
    fails the evidence gate, so the map has at most two entries.
  - (c) A cascade (`small`, then `large` on abstention only): a second sequential paid call,
    which `large` will often also abstain on, against the 6 s p95; a changed answer path.
  - (d) A per-business tier setting.
  - (e) Cross-model fallback on overload: declined (a silent quality swap on a grounded health
    answer; fail closed into `dont_know` or a hand-off).

  **Recommendation: (a) in M9; (b) not built in M9** (both sample businesses are health types,
  where (b) is refused, and its upside is unmeasured: revisit with PR 4's by-intent counts and a
  non-health pilot); **(e) declined.** If shesha picks (b) anyway, two more answers are needed:
  the non-inferiority margin, and who labels gold intents on support_qa (humans only, ADR 0012).
- **D13 — Anthropic prompt caching** (rewritten, ananya A1). `rag-answer`'s system prompt holds a
  per-request boundary, so it has no shared prefix to cache.
  - (i) After the window, only operations with a static system prompt (agent steps, router
    fallback), each checked for prefix length on the day, once `llm_calls` shows input tokens
    dominate their cost (needs M5 H1 and the router live, and counting tokens needs the key, so
    shesha's).
  - (ii) A `rag-answer` prompt redesign that moves the boundary out of the system prompt: a new
    `PROMPT_VERSION`, new paid eval runs (M2/M3's answer numbers stop carrying over) and zara's
    review of the unforgeable delimiters; M10/M11 work.
  - (iii) **Drop prompt caching from M9**; (i) is its first form in M10, (ii) a later prompt
    project.

  **Recommendation: (iii):** M9 cannot measure (i) while every message hands off, and (ii) is a
  prompt project, not observability.
- **D14 — Error tracker.**
  - (a) **None in M9:** errors are spans with `status = error` and a class name, plus the
    existing fixed-code warnings, counted per business in the report.
  - (b) Sentry SaaS now (a package, data leaving, frame variables).
  - (c) Self-hosted Sentry or GlitchTip (several containers).

  **Recommendation: (a);** an error tracker is an M10 candidate under the conditions recorded in
  "Not in M9" (zara Z14), its settings checked against its docs on the day. zara supports it.
- **D15 — Exporter and `traceresponse`.**
  - (a) Add `traceresponse` on the M8 routes in M9 (nothing reads it yet).
  - (b) **Defer both to M10 after Q4b** and amend ADR 0007's "land together".

  **Recommendation: (b):** a new header on the agent or widget routes would also need M8's
  parity test changed deliberately, for no reader. zara supports it.
- **D16 — `[HAND-WRITE]` in M9.**
  - (a) **H1 `conversation_costs` by shesha (time-boxed 2 h), H2 `session_latency_interval` by
    Claude at shesha's request** (M4–M7's pattern).
  - (b) Both by shesha.
  - (c) None (both by Claude at shesha's request), given the M4, M5 and M7 H1 backlog.

  **Recommendation: (a).**
- **D17 — Live runs: order, money and knowledge base** (sharpened, ananya A7).
  - Order:
    - (a) Live runs wait for M7 H1, M5 H1, M4 H1 and `agent_router = on`, so turns are real;
      ceiling $2.00 for M9, ≤ $1.00 per run (shesha's figures).
    - (b) Run now, labelled "hand-off turns only" (no model call is made today, so $0; it
      measures the hand-off path's server latency only).
    - (c) **Both: (b) now as plumbing, (a) when unblocked.**
  - Knowledge base for the live run (a business's chunks carry one embedding model):
    - (k1) **Derived business ids per embedder on `evalrun`'s namespace pattern, with a distinct
      marker** (never `-ev-`): the dry and live runs never share chunks; the live ingest is a paid
      embedding run counted inside the ceiling.
    - (k2) One documented paid reindex of the sample business ids before the live run, counted
      inside the ceiling; a later dry run then needs another reindex.

  **Recommendation: (c) and (k1),** with (b)'s numbers never compared with §6; (k2) if PR 5 finds
  the API cannot serve a derived id's configuration. **[decided 2026-12-08: (k2), PR 5's rule-7
  finding]** Arithmetic only: 40 conversations at §6's
  $0.02 target is $0.80; the ingest's cost is computed from the corpus's token count on the day,
  never assumed. No live run is concurrent with an M2/M3 live run or `evalrun latency`.
- **D18 — Scope across the window.**
  - (a) **M9 core closes M9 ("Code done" with a pending note); PR 8a lands when the window
    closes**, under the same plan.
  - (b) M9 stays open until PR 8a lands.
  - (c) Move PR 8a to M10 now.

  **Recommendation: (a).** Under D10 (a), D12 and D13 (iii), 8b–8d are not M9 late any more.
- **D19 — `statement_timeout` for the app role.**
  - (a) Add it in M9 (a migration; changes every connection's behaviour).
  - (b) **Leave it to M10** with hosting and the load balancer.

  **Recommendation: (b):** it would also bind the harnesses' connections inside the window. The
  metrics route's `SET LOCAL` inside its own transaction is not this decision (sofia 2).
- **D20 — Who sees cost** (new, sofia 3, zara Z15). A business's `admin` would see the platform's
  model cost per conversation, and by alias under D12 (a).
  - (a) **Cost only in the owner CLI; the admin page shows latency, hand-off, abstention and turn
    counts.**
  - (b) The admin sees cost in dollars.
  - (c) The admin sees usage counts (turns, model calls) without dollars.

  **Recommendation: (a)** for M9: §6's < $0.02 is a platform metric, and showing our model costs
  to a business is a product decision for when pricing exists.
- **D21 — Escalation-visibility markers deferred from M8** (new, zara Z4). M8's known limit Z5:
  an unscreened hand-off beyond page 1 can resolve unseen while another arrives ("closing it needs
  an API marker (an M9 candidate)"); M8 also named the sticky unscreened marker and the change
  marker as M9 candidates.
  - (a) **The Z5 API marker in M9 core as PR 6b (diego and sofia, S); the sticky and change
    markers listed under "Not in M9" with M10 as target and a `known_gap` line each.**
  - (b) All three in M9.
  - (c) None in M9; all three to M10 with `known_gap` lines.

  **Recommendation: (a):** Z5 is on the escalation path and small; the other two were accepted
  limits in M8 (12 (c)–(e)).
- **D22 — Masking at rest and retention for pending actions and tickets** (new, zara Z4, leo 9).
  M7's plan (line 514) deferred "masking at rest for pending actions and tickets (M9; staff need
  contact text)" without condition; ADR 0018:273 ties "M9: masking at rest" to Q4c. Today
  `pending_actions.arguments` holds tool arguments, a ticket's free text included, with an
  `expires_at` but no purge; sandbox bookings and tickets reference it.
  - (a) **Decide explicitly: no masking at rest and no purge of pending actions in M9, because
    all data is synthetic and staff need the contact text; a `known_gap` line, a release blocker
    "no real customer data in `pending_actions` or tickets until decided", and the decision
    moves with Q4c (M10).**
  - (b) M9 adds an owner purge of terminal or expired pending actions after N days (the sandbox
    references must be handled first; `tool_audit` untouched).
  - (c) Mask at rest now (staff lose the contact text they need to act).

  **Recommendation: (a):** synthetic data only, and (b)'s references and (c)'s loss of contact
  text are real costs for no real data. Spans hold no text, so masking at rest does not apply to
  M9's own tables.
- **D23 — Scenario authorship** (was open question 7; zara Z12, ananya B6, kenji 6).
  - (a) **Agent-drafted from the corpus, non-crisis only (never from support_qa or the intents
    eval rows, never reusing red-team cases or the held-out probe), with design tags; crisis
    turns written by shesha or left out; shesha reviews and freezes.**
  - (b) All written by shesha.
  - (c) Agent-drafted, red flags of every kind included: declined (agents write no crisis or
    self-harm content, M4 D5, M7 D6).

  **Recommendation: (a):** the scenarios decide answer lengths and so cost, which shesha's review
  and freeze control, at a workload the H1 backlog allows.

### Small proposals (applied unless shesha objects)
- **P1 Span names:** `http.request`, `session.lookup`, `turn`, `router`, `answer`, `loop`,
  `proposal.store`, `turn.store`, `confirm`, and one per record kind (`llm_call`,
  `embedding_call`, `rag_answer`, `agent_turn`, `guard`, `tool_call`, `extraction`).
- **P2 Switch:** `trace_store` defaults to off; `make up` turns it on; tests turn it on where they
  test it. Off builds no wrapper and installs no sink (O4).
- **P3 Bounds (configuration, unmeasured):** queue 1,000 requests; flush at 100 rows or 1 s;
  each write ≤ 2 s (the store bound M8 uses); a cap on spans and records per request; cache
  `get` and `set` ≤ 100 ms each; cache TTL 24 h.
- **P4 Purge cadence:** weekly by hand while local, in the runbook.
- **P5 Log rotation:** compose `logging:` with the `local` driver, `max-size` 10m and `max-file` 3,
  one `x-logging` anchor, `migrate` included (PR 7a; the driver's defaults checked in Docker's
  docs).
- **P6 Migration number:** the next free one; M7 PR 11 and M9 PR 2 renumber as M8's P4 says.
- **P7 Root coverage:** every route but the probes, `/v1/answer` and `/v1/kb/search` included,
  because the goldens prove no byte changes, with tracing off and on (ananya A5).
- **P8 Names:** `vectapilot_api.trace`, `vectapilot_api.opsreport`, `vectapilot_api.cache`.
- **P9 Disk gate:** stop and ask shesha under 10 GiB free (a threshold, not a measurement).
- **P10 Metrics windows:** 24 h, 7 d and "up to the retention"; a row cap.

### Open questions (ask, don't invent; answered 2026-12-01 except 1, 10 and 11; 10 and 11 answered 2026-12-07)
1. **Q4b:** which countries, and so which regions an exporter may use (blocks D15 and any hosted
   tracker). **Deferred to M10 with the exporter (D15 (b)); still open.**
2. **Capacity:** sofia can take PR 6 in M9 under her conditions. Is the workload acceptable to
   shesha (D9)? **Answered: accepted.**
3. **Cost target scope:** §6's "< $0.02" says "traced tokens × prices". Proposal: embeddings
   count, and the report also shows LLM-only. Agreed? **Answered: agreed.**
4. *(Moved into D22.)*
5. **Disk (answered "yes, before PR 2"):** 8.8 GiB free at 08:01 UTC, outside Docker and the
   repo. Finding the cause is shesha's (personal folders). May an agent run
   `docker image prune -f` (dangling images only, about 382 MB reclaimable; never volumes, so
   allowed inside the window)? **Answered: shesha ran it, 0 B reclaimed (no dangling images left);
   the cause was found (macOS swap and OS-update snapshots, "Decided" below).**
6. **The $0 hand-off-path run** (D17 (b)): may its plumbing numbers appear in the note as
   plumbing, or only in the PR? **Answered: in the PR only, never in the note.**
7. *(Moved into D23.)*
8. **Public roadmap wording** (sofia 15): the M9 card says "traces, dashboards, caching, model
   routing". Proposal: "traces, latency and cost reports, caching, model routing" under D9 (b),
   and the M9 card's `pending` note under D18 (a). Agreed? **Answered: agreed (under D9 (a)
   too); the `pending` note waits for M9 to be a done card (PR 0).**
9. **`web e2e` as a required check** (sofia 6): PR 6's axe states run in a job that is not
   required. Decide it with M8 close-out step 7? **Answered: yes, decided with M8's close-out
   step 7.**
10. **For noah, via shesha** (zara Z16): does M11's wrong-answer rate need any `widget_turns` or
    `turn_feedback` row older than D4's 90 days? **Answered 2026-12-07 (shesha, as noah
    recommends): no change, on the condition that M11 commits its aggregates within 90 days of a
    window's first turn and nobody runs the purge across an open M11 window.**
11. **Model names for a business's `admin`** (zara 4, PR 4's review round, 2026-12-07): may the
    metrics page show which models answered and the catalog versions? D20 (a) lists only latency,
    hand-off, abstention and turn counts. **Answered 2026-12-07 (shesha, as recommended): no.** The
    header names them only beside cost, which the route never reads.

## Decided 2026-12-01 (shesha)
Every decision as recommended ("Accept all"). "Decisions for shesha" above keeps the options and
reasons. P1–P10 apply (no objection). Open questions 2, 3, 5, 6, 8 and 9 are answered above; 1
(Q4b) is deferred to M10 and 10 stays for noah.
- **D1 (a):** our own standard-library recorder, rows in Postgres under RLS, W3C-shaped ids and
  OTLP-like names; no new package.
- **D2 (a):** a bounded in-process queue drained by a lifespan task on its own one-connection
  engine, drop-and-count, never in the request.
- **D3 (a):** spans plus `llm_call` and `embedding_call` as rows through a logging sink, no
  gateway change; (c), a gateway `record_sink`, optionally in PR 8a after the window.
- **D4 (a):** per-business retention (defaults are placeholders), rows hidden at expiry, an owner
  purge by hand over a closed table list (never `tool_audit`); scheduling in M10.
- **D5 (a) with kenji's add-on:** a conversation is one widget session; the hand-off share is
  printed beside cost per conversation, and cost is also judged over sessions with at least one
  answered turn. Embedding cost counts toward "< $0.02", with an LLM-only line beside it
  (question 3).
- **D6 (a):** latency is server-side (the root span), labelled so; the client side waits for M11.
- **D7 (c):** all turns and answered turns both reported (by kind, outcome, abstain reason,
  `model_called`); the worse decides.
- **D8 (a):** a seeded session bootstrap for the p95, in the CLI only.
- **D9 (a):** the owner report CLI plus a read-only `admin` metrics page (PR 6, sofia's workload
  accepted, question 2), first in the cut order.
- **D10 (a):** the response-cache store built and off; "on" moves to M11.
- **D11 (a):** a separate `redis-cache` service under a compose profile.
- **D12 (a):** static per-operation aliases, cost by operation, alias and intent; per-intent
  routing (b) not built in M9; cross-model fallback (e) declined.
- **D13 (iii):** no prompt caching in M9; (i) is its first form in M10, (ii) a later prompt
  project.
- **D14 (a):** no error tracker in M9; an M10 candidate under zara's Z14 conditions.
- **D15 (b):** no exporter and no `traceresponse` in M9; both wait for Q4b and M10 (ADR 0007's
  "land together" amended).
- **D16 (a):** H1 `conversation_costs` is shesha's (time-box 2 h); H2 `session_latency_interval`
  is Claude's at shesha's request.
- **D17 (c) and (k1):** the $0 hand-off-only run now as plumbing (its numbers in the PR only,
  never in the note or beside §6: question 6); live runs when M7, M5 and M4's H1s and
  `agent_router = on` exist, $2.00 for M9, ≤ $1.00 per run; the live knowledge base under
  derived business ids with a distinct marker (never `-ev-`), its ingest inside the ceiling.
  **[decided 2026-12-08: (k2), PR 5's rule-7 finding]**: one documented paid reindex of the
  sample ids instead (PR 5, "Decided 2026-12-08").
- **D18 (a):** M9 core closes M9 as "Code done" with a pending note; PR 8a lands when M3's
  window closes.
- **D19 (b):** no `statement_timeout` for the app role in M9 (M10).
- **D20 (a):** cost only in the owner CLI; the admin page shows latency, hand-off, abstention
  and turn counts.
- **D21 (a):** PR 6b (the Z5 API marker) in M9 core; the sticky and change markers to M10 with a
  `known_gap` line each.
- **D22 (a):** no masking at rest and no purge of pending actions in M9 (synthetic data only), a
  `known_gap` line and a release blocker; decided with Q4c (M10).
- **D23 (a):** scenarios agent-drafted from the corpus, non-crisis only, with design tags; crisis
  turns by shesha or left out; shesha reviews and freezes.
- **Public roadmap (question 8):** the M9 card reads "Traces, latency and cost reports, caching,
  model routing"; `currentMilestone` moves to M9 in PR 0 and M8 shows "Code done"; M9's pending
  note is added when M9 becomes a done card (the site shows it on done cards only).
- **Disk:** 4.8 GiB free later on 2026-12-01 (below P9's 10 GiB gate). The cause is macOS swap
  (14 GB of 15 GB used after 10 days without a restart) and OS-update snapshots, not the repo or
  Docker; `docker image prune -f` (shesha) reclaimed 0 B. A restart is shesha's; P9's gate
  applies before PR 2's local runs.

## Risks
- **The window may not close in M9.** M2's first live dev run has not happened (0 questions),
  so PR 8a may wait for a long time; D18 (a) keeps M9 honest about it.
- **The stack only hands off.** Until the H1s and the router, every live number describes
  hand-off turns at $0 of model money; labelled, never compared with §6.
- **Tracing adds latency** to every customer turn: off the request path by design, on its own
  engine, measured as plumbing in PR 2 (concurrency 1 and above), and switchable (P2).
- **Tracing near the escalation path:** a writer sharing the request pool could delay the urgent
  hand-off store; the own engine and PR 2's test are the control (zara Z1).
- **Drops hide cost:** a dropped batch makes totals lower bounds; the report counts them.
- **Leaks through spans:** the never-record list, the typed allow-list, the wrapper rule and the
  canary (stderr, report files, the metrics response and real tokens included); a span attribute
  is the easiest place to put text by mistake.
- **Context propagation:** thread-pool dependencies, `gather` and `create_task` copy contexts;
  the shared buffer, its closing and its tests are the control.
- **Seam drift hidden by tracing:** trace wrappers could blind the red-team parity gate; they
  exist only when tracing is on, and the trace-on variants unwrap a closed set (leo 1).
- **Business mismatch on header routes:** the root's business comes from the records; a request
  whose records disagree is dropped whole and counted.
- **Cache staleness or a cross-business hit:** content addressing (tested), the value check, the
  per-business prefix and allow-set, the TTL, health exclusion, guards on hits and the canary;
  nothing on in M9.
- **Disk:** 8.8 GiB free (96 %) on 2026-12-01, then 4.8 GiB (macOS swap and OS-update snapshots;
  a restart is shesha's), the level linked to the Docker engine dying; new
  tables grow with every request, retention ships with them, `DELETE` does not return space to
  the filesystem; the disk gate (P9).
- **Migration numbering** races M7 PR 11 (P6).
- **Bootstrap undercoverage** at small n; reported beside the interval.
- **The purge runs as the owner without RLS:** the per-business clause, the closed table list
  and their red tests. Readers use the app role.
- **Debt:** five H1s (M4, M5, M6, M7, M9) and their explain-backs, M1–M8's live runs.

## If deadlines bite (cut in this order)
1. The staff metrics page (D9 falls back to (b)).
2. PR 7's cache store and `redis-cache` (they move to M11 with "on"; log rotation is PR 7a and
   stays).
3. The report's cells beyond business and turn kind (language, business type).
4. Edge spans beyond the root, `session.lookup`, `turn` and `turn.store` (the router, answer,
   loop and proposal-store wrappers).
5. H2 (the interval): the report shows n, median and p95 without an interval, labelled so.

Never cut:
- O1's never-record list and its canary; O2's RLS and the canary gate on every new table;
- O3: tracing fails open, never a 5xx, never a changed response, never a lost hand-off write;
- O4–O6: no edit inside a measured service, a fenced file or a `[HAND-WRITE]` module; stdout and
  the goldens byte-identical with tracing off and on; harnesses without sink, wrapper or cache;
  M3's window;
- O9–O10's labels: server-side, synthetic, lower and upper bounds, "k of n", no p95 below n = 20;
- retention with every new table;
- PR 6b under D21 (a) (the escalation path);
- paid calls are shesha's.

## Packages (rule 11)
The recommended options need **no new package**, and no round-2 fix adds one (a chart library
for PR 6 would be one, so the page uses tables). Only alternatives would; publishers and
dependency trees below are diego's from memory and must be checked on PyPI on the day before any
proposal:

| Choice | Package | Publisher | What it pulls in | Benefit |
|---|---|---|---|---|
| D1 (b) | `opentelemetry-sdk` | OpenTelemetry (CNCF), Apache-2.0 | `opentelemetry-api` (already locked via `fastapi`), `opentelemetry-semantic-conventions` | standard span processing |
| D1 (b) | `opentelemetry-exporter-otlp-proto-http` | OpenTelemetry | `opentelemetry-proto`, `protobuf`, `googleapis-common-protos`, `requests` (→ `urllib3`, `certifi`) | OTLP export; a second HTTP client and `certifi` beside `truststore` |
| D1 (c) | `langfuse` | Langfuse | classic `httpx`, the OTel SDK | declined (ADR 0007) |
| D14 (b) | `sentry-sdk` | Functional Software, Inc. (Sentry), MIT | `urllib3`, `certifi` | hosted error grouping (M10 candidate) |
| D4 alt. | `arq` / `rq` / `celery` | various | broker clients; Celery brings `kombu`, `billiard`, `vine` | scheduling; not needed |
