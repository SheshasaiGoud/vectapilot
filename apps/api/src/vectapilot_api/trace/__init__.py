"""Metadata-only traces, one per request, per business (M9; ADR 0020 decisions 1-4, D1 (a), D2 (a)).

Our own standard-library recorder (D1 (a)): no OpenTelemetry SDK, no exporter (D15 (b)). Field
names follow OTLP's (`trace_id`, `span_id`, `parent_span_id`, `name`, `status`, `attrs`) so an
exporter can be added in M10 without touching callers. PR 1 builds the core:

- `types`: the closed span names and statuses (P1), the typed attribute allow-list (O1), the span,
  record and finished-trace shapes, and the no-op sink.
- `context`: the per-request buffer behind one `ContextVar` (set by the middleware only), `span()`,
  and the calls M8's session dependencies use to name the request's business (and session).
- `middleware`: `TraceRoot`, the pure ASGI root span (O3, O7, O8), and the drop counters.

PR 2 adds the store (a logging sink for the existing records, a bounded queue and a writer on its
own engine) and the purge; PR 3 the edge spans by wrapping (O4). Nothing here formats a validation
error, keeps a body, a header but our trace id, a token or any text (O1).
"""
