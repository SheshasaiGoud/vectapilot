"""Metadata-only traces, one per request, per business (M9; ADR 0020 decisions 1-5, D1 (a), D2 (a),
D3 (a), D4 (a)).

Our own standard-library recorder (D1 (a)): no OpenTelemetry SDK, no exporter (D15 (b)). Field
names follow OTLP's (`trace_id`, `span_id`, `parent_span_id`, `name`, `status`, `attrs`) so an
exporter can be added in M10 without touching callers.

PR 1, the core:
- `types`: the closed span names and statuses (P1), the typed attribute allow-list (O1), the span,
  record and finished-trace shapes, and the no-op sink.
- `context`: the per-request buffer behind one `ContextVar` (set by the middleware only), `span()`,
  and the calls M8's session dependencies use to name the request's business (and session).
- `middleware`: `TraceRoot`, the pure ASGI root span (O3, O7, O8), and the drop counters.

PR 2, the store:
- `sink`: the record sink, one logging handler that appends the records the API already logs to
  the request's buffer, through stdout's gate, never changing what stdout writes (O5).
- `rows`: a finished request as `trace_spans`, `llm_calls` and `embedding_calls` rows, embedding
  cost priced at write time (O10), retention per business (D4 (a)). Pure.
- `writer`: the bounded queue and the lifespan task that writes it, one transaction per business,
  on its own one-connection engine (D2 (a), O3, zara Z1).
- `purge`, `cli`: the owner's purge of expired rows by hand, over a closed table list
  (`python -m vectapilot_api.trace purge`).

PR 3, the edge spans (O4):
- `edges`: the delegating wrappers `create_app` puts around `AgentService`'s router, answers, loop
  and store when `trace_store = "on"` (`traced`, `unwrap`), and the attribute readers of the M8
  route modules' inline spans (`session.lookup` in `auth/dependencies.py`, `turn` and
  `turn.store` in `widget/messages.py`, `confirm` in `widget/confirm.py`).

Nothing here formats a validation error, keeps a body, a header but our trace id, a token or any
text (O1).
"""
