# ADR 0020 — Observability and cost: our own metadata-only traces in Postgres, measured around the gateway

- **Status:** accepted · 2026-12-01 (D1–D23 decided by shesha, each as recommended:
  `docs/plans/m9-pr-checks.md`, "Decided 2026-12-01 (shesha)"). Drafted the same day by
  maya-tech-lead from noah-evals' and diego-backend's read-only targets (74adf82); reviewed
  read-only by zara-safety, ananya-rag, leo-agents, kenji-ml and sofia-frontend (findings
  applied; the plan's "Review notes", round 2). Nothing is built yet. "Dn", "On" and "Pn" refer
  to that plan.

**Context.**
- **§6 gives M9 two rows:** latency p50/p95 "message received → reply sent, per channel" (web
  chat p95 < 6 s) and cost per conversation (< $0.02, "traced tokens × prices"), per business,
  never only on average (business-context §6).
- **What exists.** Every route makes a W3C trace id (`retrieval/search.py:437`) and returns it as
  `X-Trace-Id`. Seven metadata-only records carry it and `business_id` to stdout (`llm_call`,
  `embedding_call`, `rag_answer`, `agent_turn`, `guard`, `tool_call`, `extraction`). There is no
  parent/child structure and no stage timing outside `rag_answer`'s hybrid block. The
  `llm_calls` table (migration 0002, RLS) is written by nothing; there is no `embedding_calls`
  table and `EmbeddingCallRecord` has no cost. M8's `widget_turns` links a turn's trace id to its
  session, but is a lower bound of turns served and its `server_latency_ms` is not §6's span.
- **What was promised.** ADR 0007 deferred the trace span to M9 ("the span, its exporter and
  `traceresponse` land together"); ADR 0006 deferred the Redis cache store, prompt caching,
  model choice per message and cross-model fallback to M9; ADR 0017 left the purge unscheduled
  "until M9".
- **What must not move.** M3's measurement window freezes the gateway's code, catalog and output
  path, `PROMPT_VERSION`, `answer/prompt.py` and `/v1/answer`; M7 PR 8's goldens record every
  byte of `/v1/answer` and `/v1/kb/search`; harnesses rely on today's log lines
  (`llm_cli.own_record`: one `llm_call` per trace). M2's first live dev run has not happened, so
  the window may outlast M9.
- **Constraints.** No India region for Claude, Langfuse or (to verify) Sentry, and Q4b is open;
  FastAPI's telemetry is pinned off and would wake with any OpenTelemetry provider; the
  Langfuse SDK brings classic `httpx` back; the disk is 96 % used with 8.8 GiB free (sofia,
  2026-12-01, the level CLAUDE.md links to the Docker engine dying); the real stack hands off
  every message before any model call until M7, M5 and M4's H1s and the router; both sample
  businesses are health types; `rag-answer`'s system prompt carries a per-request boundary, so it
  has no shared prefix; M7's G13 tests pin `create_app`'s agent wiring by type and identity.

**Options.**
- Recorder and store (D1): our own standard-library recorder with rows in Postgres under RLS;
  the OpenTelemetry SDK with an OTLP exporter to a hosted backend; the Langfuse SDK; stdout lines
  with an offline parser; self-hosted Jaeger or Tempo with Grafana.
- Write path (D2): a bounded in-process queue with a lifespan writer; a background task per
  response; a synchronous write.
- What is persisted (D3): spans plus `llm_call` and `embedding_call` rows through a logging sink;
  spans only; a gateway `record_sink` parameter.
- Cache store (D10, D11): built and off with "on" in M11; on for non-health types after the
  window; on for all; in a separate memory-capped Redis, or in the limiter's Redis with either
  eviction policy.
- Model routing and prompt caching (D12, D13): static aliases measured by alias, per-intent
  aliases, a cascade, per-business tiers, cross-model fallback; prompt caching on static-prefix
  operations, a `rag-answer` prompt redesign, or neither in M9.

**Decision** (accepted 2026-12-01; D1–D4, D9, D10–D13, D15, D18, D20, D22 as recommended).
1. **Our own recorder, rows in Postgres** (D1 (a)). A `trace` package of standard-library code:
   closed span names, a typed attribute allow-list, W3C-shaped 16-hex span ids under the
   existing server-made trace id, monotonic durations, and field names close to OTLP so an
   exporter can be added later without touching callers. Spans and records are stored in
   `trace_spans`, `llm_calls` and a new `embedding_calls` (cost priced in `Decimal` from the
   embeddings catalog at write time), each with `business_id` first in every key, FORCE RLS, app
   role `SELECT, INSERT` only, and the canary suite over them. Readers (the report CLI, the
   metrics route) use the app role under RLS; the owner role is for the purge only. No new
   package.
2. **Metadata only** (O1). Ids, closed enums, counts, durations, versions and class names;
   never text of any kind, tokens or their hashes, bodies, cookies, headers but our trace id,
   raw paths, IPs, `customer_ref`, staff ids, chunk or source ids, guard finding categories,
   exception messages, vectors or hashes of text. Wrapper attributes come only from closed fields
   of return values and class names, never arguments. A violation at runtime drops and counts,
   never raises. A canary test with real tokens and seeded PII proves it on every route, stderr,
   the report files and the metrics response included.
3. **Wrap, never edit** (O4, M7 G13). A pure ASGI root middleware times request received
   (when it is called) → last byte or `pathsend`, never reading bodies; M8's dependencies and
   route modules and delegating wrappers that `create_app` puts around `AgentService`'s injected
   collaborators add edge spans, the wrappers only when `trace_store = on` and each unwrappable,
   so M7's identity and red-team parity tests stay byte-unchanged at the default; the confirm
   service and limits are never wrapped. The existing records become child spans through one
   idempotently installed logging handler that gates and re-validates the record a line already
   carries and never changes it. Nothing goes inside a measured service, a fenced file (O6,
   extended to M3's whole retrieval and answer path) or a `[HAND-WRITE]` module, no existing
   route module is edited, and no harness builds a sink, wrapper or cache.
4. **Fail open, off the request path** (D2 (a), O3). Each request's spans collect in memory and
   are handed to a bounded queue at the end; a lifespan task on its own one-connection engine
   writes one transaction per business, so it can never take a connection the urgent hand-off
   store needs. Overflow and errors drop and count; the sink's failures never reach stderr;
   tracing never changes a response, never makes a 5xx and never becomes a guard failure.
   Reports turn drops into lower bounds.
5. **Retention with every table** (D4 (a)). Per-business days, rows hidden at expiry, an owner
   purge by hand over a closed table list that also runs the extraction and hand-off purges and
   never touches `tool_audit`; `widget_turns` and `turn_feedback` gain an expiry; scheduling
   waits for M10's hosting. No worker. Pending actions and tickets keep their text, unmasked and
   unpurged, while all data is synthetic, decided with Q4c (D22 (a)).
6. **Honest numbers** (O9, O10). Latency is server-side (received → last byte), per business and
   turn kind, split by answer outcome and the router's `decided_by`, judged on all turns and on
   turns with `outcome = answered` (the worse decides), p95 only at n ≥ 20 with a session
   bootstrap; cost per conversation (one session) is LLM plus embedding cost in `Decimal`, the
   embedding priced by the answering model as `evalrun` does, a lower bound whenever a call is
   cost-incomplete or a batch was dropped, unreported embedding tokens shown beside it as an
   upper bound, and the hand-off share printed next to it. Embedding cost counts toward §6's
   "< $0.02", with an LLM-only line beside it. Both are labelled synthetic, with commit,
   versions and configuration. A report CLI computes them under RLS, and an `admin` page reads
   the same functions under RLS, without an interval and without cost (D9 (a), D20 (a)).
7. **The cache is built off** (D10 (a), D11 (a)). A Redis store outside `gateway/`, keyed
   `vp:{business_id}:llmcache:{sha256}` over the gateway's content-addressed key (exact match
   only; the key never leaves the cache's memory), bounded I/O, TTL, a per-business allow-set
   closed by default (health, unknown and unresolved types excluded), per-business purge, in its
   own `redis-cache` service from the existing image (64 MB, LRU, no persistence) under a compose
   profile, refused if it names the limiter's Redis. Enforced by gateway instance, because the
   key carries no operation: only the guarded answer-only instances may ever receive it, never
   M3's unguarded `gateway`, the agent-step and router-fallback gateway or extraction's. Hits
   still pass the output check and citation verification. Nothing is switched on in M9: no
   current business qualifies (both are health types), so "on" waits for M11's non-health pilot.
8. **Split by the window** (D18 (a)). Everything above may merge inside M3's window. The
   gateway's own sink and `cache_error` (PR 8a) wait for its close; M9 closes as "Code done" with
   it pending.
9. **Routing and prompt caching** (D12, D13). Static per-operation aliases, measured by
   operation, alias and intent. Per-intent routing is not built in M9 (unmeasured upside, refused
   for health types, only-tighten for safety intents). Prompt caching is not in M9: `rag-answer`
   has no shared prefix, and static-prefix operations make no paid call while every message hands
   off. Cross-model fallback on overload is declined (D12 (e)).
10. **No exporter, no `traceresponse`, no error tracker in M9** (D15 (b), D14 (a)). They wait for
    Q4b and M10.

**Consequences.**
- §6's two M9 rows become measurable per business, on the server side, once the stack can answer;
  until then the numbers describe hand-off turns and say so.
- Cost per conversation needs no join and survives a failed turn-store write (the span carries
  the session).
- One more thing to keep metadata-only: span attributes are the easiest place to leak text, so
  the allow-list is typed and the canary covers the new rows.
- We own a small tracer instead of a standard SDK: no vendor UI, no sampling, no exporter until
  M10; OTLP-like names keep that door open.
- New tables grow with traffic; retention and a manual purge are the control until M10
  schedules it. A second Redis process uses at most its configured memory.
- `ADR 0007`'s "land together" becomes "the span in M9, the exporter and `traceresponse` with
  M10 after Q4b"; ADR 0006's cross-model fallback is declined and ADR 0015 decision 11 is
  answered by D12; ADR 0017's purge stays manual.
- `make up` (tracing on) serves a pipeline with trace wrappers that the red-team gate measures
  with tracing off; the wrappers' transparency is tested, not assumed.
- The roadmap's "caching, model routing" become a store built and off and routing measured by
  alias; switching either on is later work.
- No new package, no new image; one new compose service from an image already on disk, not
  started by default.

**Revisit when:**
- Q4b is answered and M10 picks hosting: an OTLP exporter (`httpx2`, OTLP/JSON, the backend's
  support checked on the day) or the SDK under rule 11; `traceresponse`; scheduling of the purge;
  `statement_timeout`; auth or ACL and TLS on both Redis services; an error tracker with frame
  locals, request bodies, default PII capture and log breadcrumbs off, exception messages
  scrubbed to the class name and frames, a canary test, and the Known-issues note on DSNs in
  tracebacks.
- M3's last live answer run is done: PR 8a.
- M5 H1 and the router are live and `llm_calls` shows input tokens dominate a static-prefix
  operation's cost: prompt caching on that operation (D13 (i)).
- M4's router is live and PR 4's counts bound the saving: per-intent routing for non-health
  types, under the plan's offline protocol (D12 (b)).
- A real non-health pilot and its eval set exist (M11): the cache switched on; cache hit rates;
  the client-side latency beacon.
- Q4c is answered: masking at rest and retention for pending actions and tickets (D22).
- Any canary, never-record or byte-identity test fails: stop and fix it first.

**Amended 2026-12-09 (shesha, M10 plan D13, D15, D16, D27, D28; [ADR 0021](0021-deploy-and-ci-evals.md)).**
The purge is scheduled in M10 under a new narrow `vectapilot_purge` role (DELETE on the closed
table list only, the extraction tables included; never `tool_audit` or the new `owner_audit`).
`statement_timeout` is set by provision on deployed databases only (D16 (a)); Redis on deployed
stacks uses TLS and the default user's password with trusted sources (D15 (a′)). No external
error tracker in M10: untraced app errors are counted in-house per business (D28 (a)); the OTLP
exporter waits for Q4b, and `traceresponse` is declined (D27 (a)).

**Amended 2026-12-11 (M10 PR 12, D28 (a)).** The in-house count lives in `trace_drops`, not a new
table: a stored reason `app_error` and a nullable `error_type` (the class name only, O1), added by
migration 0013, so RLS, the expiry, the purge and the readers are the trace store's own. The
middleware hands the writer's sink the request's verified business and class name; the writer
counts it at once as that business's pending drop and wakes its task through the same bounded
queue (a full queue never loses the count), one wake-up per business at a time, with at most 32
class names pending per business (more are counted unnamed). A crash with no verified business
stays a log line. Until M11, a KB ingest or reindex that crashes with KB records in its buffer is
stored as its business-level records (`BusinessRecords`), with no `app_error` row and no
`trace_untraced app_error` log line.
