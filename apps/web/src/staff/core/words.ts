/**
 * The dashboard's plain words for the API's codes (M8 PR 5): priorities (text and a shape, never
 * colour alone), hand-off reasons, intents, tools, extraction statuses and reasons. Platform
 * vocabulary only (closed enums of the API), never a business's text (rule 9): business data
 * (names, guidance, messages) always comes from the API and is shown verbatim.
 *
 * A code this file does not know is shown as itself ("Reason code: x"), never dropped: the API
 * may add a reason before the dashboard learns its words, and the item must still show.
 */

import type {
  ActionState,
  FieldStatus,
  HandoffReason,
  HandoffStatus,
  Level,
  MetricsKindSource,
  MetricsWindow,
  Priority,
  StaffLabel,
} from "../api/types.ts";

export interface PriorityWords {
  text: string;
  /** A shape that differs per priority (WCAG 1.4.1: never colour alone); hidden from readers,
   * because the text says the same. Plain characters, never an SVG or an image. */
  shape: string;
}

export const PRIORITY_WORDS: Readonly<Record<Priority, PriorityWords>> = {
  urgent: { text: "Urgent", shape: "▲" },
  high: { text: "High", shape: "◆" },
  normal: { text: "Normal", shape: "●" },
};

export const STATUS_WORDS: Readonly<Record<HandoffStatus, string>> = {
  open: "Open",
  claimed: "Claimed",
  resolved: "Resolved",
};

/** One entry per `HANDOFF_REASONS` value, no more (typed by it, and checked by the unit tests;
 * the fixture guard pins the list to the API's `HandoffReason`, m9/reason-pin). */
const REASONS: Readonly<Record<HandoffReason, string>> = {
  customer_asked: "The customer asked for a person",
  safety: "A safety screen flagged the message",
  other: "The assistant handed off for another reason",
  step_cap: "The assistant reached its step limit",
  tool_failure: "A tool failed",
  invalid_model_output: "The model's answer could not be used",
  model_unavailable: "The model was unavailable",
  turn_timeout: "The answer took too long",
  safety_floor_off: "The automatic safety step is off",
  agent_error: "The assistant failed",
  proposal_not_stored: "A proposed action could not be stored",
  not_configured: "Tools are not set up for this business",
  routed: "The router sent it to a person",
  router_failed: "The router failed",
  guard_error: "The safety check could not run",
  guard_output: "An output check withheld the reply",
  budget: "The day's model budget was used up",
  guards_not_configured: "No safety checks are configured",
  not_covered_language: "The safety check does not cover this language",
};

/** Every hand-off reason this file has words for (the tests walk them). */
export const REASON_CODES: readonly string[] = Object.keys(REASONS);

export function reasonWords(reason: string): string {
  // `Object.hasOwn`, never a plain lookup: a code such as `constructor` must read as a code.
  return Object.hasOwn(REASONS, reason)
    ? REASONS[reason as HandoffReason]
    : `Reason code: ${reason}`;
}

const INTENTS: Readonly<Record<string, string>> = {
  emergency: "Emergency",
  professional_judgement: "Needs professional judgement",
  complaint: "Complaint",
  refund_or_payment: "Refund or payment",
  human_request: "Asked for a person",
  action_request: "Asked for an action",
  question: "Question",
  out_of_scope: "Out of scope",
};

export function intentWords(intent: string | null): string {
  if (intent === null) return "Not classified";
  return INTENTS[intent] ?? `Intent code: ${intent}`;
}

export const ORIGIN_WORDS: Readonly<Record<string, string>> = {
  turn: "Handed off by the assistant",
  button: "The customer pressed \"Talk to a person\"",
};

const TOOLS: Readonly<Record<string, string>> = {
  book: "Book an appointment",
  check_slots: "Check free slots",
  create_ticket: "Send a message to staff",
  order_status: "Order status",
  reschedule: "Reschedule a booking",
};

export function toolWords(tool: string): string {
  return TOOLS[tool] ?? `Tool code: ${tool}`;
}

export const ACTION_STATE_WORDS: Readonly<Record<ActionState, string>> = {
  pending: "Waiting for the customer to confirm",
  expired: "Expired, not confirmed",
  executed: "Done",
  failed: "Confirmed, but nothing was written",
};

const FAILURES: Readonly<Record<string, string>> = {
  slot_unavailable: "The slot was no longer free",
  booking_changed: "The booking had changed",
  not_enabled: "The tool is not enabled",
  invalid_arguments: "The details no longer fit the tool",
  // M10 PR 10 (zara's Q8): the business's `tool_writes` switch was off at confirm time.
  writes_disabled: "Changes through the assistant were paused for this business",
};

/** The failure codes with words of their own (the API's `WriteFailure`, pinned in the test). */
export const FAILURE_CODES: readonly string[] = Object.keys(FAILURES);

export function failureWords(failure: string): string {
  // `Object.hasOwn`, never a plain lookup: a code such as `constructor` must read as a code.
  return Object.hasOwn(FAILURES, failure) ? FAILURES[failure] : `Failure code: ${failure}`;
}

/** The label's options: neutral and each defined, with no counterfactual about the assistant
 * (noah's PR 5 review). They are M11's labelling protocol, recorded in the plan's PR 5 entry. */
export const LABEL_WORDS: Readonly<Record<StaffLabel, string>> = {
  needed: "Needed: this hand-off needed a person",
  not_needed: "Not needed: no person was needed",
  unsure: "Unsure: I cannot tell",
};

/** Shown under the label's legend: the one-line definition every reviewer labels by. */
export const LABEL_DEFINITION =
  "Label the hand-off as it reached staff: did it need a person? Choose Unsure when you cannot tell; it is counted on its own, never as either.";

export const FIELD_STATUS_WORDS: Readonly<Record<FieldStatus, string>> = {
  accepted: "Accepted (no review needed)",
  review: "In review",
  absent: "Absent (no value found)",
};

export const LEVEL_WORDS: Readonly<Record<Level, string>> = {
  high: "High",
  medium: "Medium",
  low: "Low",
};

const EXTRACTION_REASONS: Readonly<Record<string, string>> = {
  quote_not_found: "The quote is not in the document's text",
  value_not_in_quote: "The value is not the quote's value",
  value_cut: "The quote stops before its line does",
  bad_date: "Not a valid date",
  bad_pattern: "Does not match the field's pattern",
  bad_enum: "Not one of the allowed values",
  too_long: "Too long",
  name_charset: "Unexpected characters for a name",
  quote_too_long: "The quote is too long",
  rule_failed: "A field rule failed",
  unsure: "The model was not sure",
  from_ocr: "Read by OCR",
  label_not_in_quote: "The field's label is not in the quote",
  shared_value: "Another field has the same value",
  conflicting_values: "The document has conflicting values",
  date_ambiguous: "The date is ambiguous",
  image_on_page: "The page has an image",
  always_review: "This field is always reviewed",
  not_found: "Required, but not found",
  label_present: "The field's label is in the document",
  image_page: "A page has an image: text on it may be unseen",
  missing_signal: "No check covered this field",
  model_unavailable: "The model was unavailable",
  invalid_output: "The model's output could not be used",
  truncated: "The model's output was cut off",
  timeout: "The extraction took too long",
  internal_error: "The extraction failed",
  routing_invariant: "A routing check failed",
};

export function extractionReasonWords(reason: string): string {
  return EXTRACTION_REASONS[reason] ?? `Reason code: ${reason}`;
}

export const DOCUMENT_STATUS_WORDS: Readonly<Record<string, string>> = {
  needs_review: "Needs review",
  complete: "Complete",
};

/** An instant as fixed text, in UTC (no locale or time-zone guessing): `2026-11-24 12:00 UTC`. */
export function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const pad = (value: number) => String(value).padStart(2, "0");
  return (
    `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())} ` +
    `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())} UTC`
  );
}

/** "1 item" / "2 items": counts, never rates (S19). */
export function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

// ── The metrics page (M9 PR 6; D20 (a), O15, S19) ─────────────────────────────────────────────
// Counts beside every share ("k of n"), never a percentage or a rate (S19); units in the text
// (ms); "lower bound" and "no p95" said in words, never by colour or an icon alone. No cost, no
// model name and no catalog version anywhere (D20 (a), question 11).

export const METRICS_TITLE = "Staff metrics";

/** The window's label in the `<select>` (the value sent is the API's own code). */
export const METRICS_WINDOW_WORDS: Readonly<Record<MetricsWindow, string>> = {
  "24h": "Last 24 hours",
  "7d": "Last 7 days",
  retention: "Trace retention period",
};

/** The window as a caption says it: "last 24 hours", or the retention period with its length
 * in whole days, read from the window's own bounds. */
export function windowPhrase(span: MetricsWindow, since: string, until: string): string {
  if (span === "24h") return "last 24 hours";
  if (span === "7d") return "last 7 days";
  const ms = Date.parse(until) - Date.parse(since);
  const days = ms / 86_400_000;
  return Number.isInteger(days) && days > 0
    ? `trace retention period (${plural(days, "day", "days")})`
    : "trace retention period";
}

/** What every table's caption carries (the plan's PR 6): "synthetic · server-side · n sessions,
 * m turns · window". */
export function metricsCaption(sessions: number, turns: number, phrase: string): string {
  return `synthetic · server-side · ${plural(sessions, "session", "sessions")}, ${plural(turns, "turn", "turns")} · ${phrase}`;
}

/** "k of n": both counts, always. */
export function kOfN(k: number, n: number): string {
  return `${k} of ${n}`;
}

/** Milliseconds as text with the unit: at most one decimal, no locale grouping. */
export function formatMs(ms: number): string {
  return `${Number.isInteger(ms) ? String(ms) : ms.toFixed(1)} ms`;
}

/** Shown in place of a median or a p95 below `minN` turns (O15: no p95 below 20). */
export function belowMinN(minN: number, what: "median" | "p95"): string {
  return `fewer than ${minN} turns: no ${what}`;
}

/** A p95 when more than 1 in 20 of its turns timed out (O9): the true value may be higher. */
export function p95AtLeast(ms: number): string {
  return `at least ${formatMs(ms)} (lower bound: more than 1 in 20 of these turns timed out)`;
}

const TURN_KINDS: Readonly<Record<string, string>> = {
  all: "All turns",
  answered: "Answered turns",
  answer: "Answer from the knowledge base",
  reply: "Reply from the assistant",
  confirmation_required: "Asked the customer to confirm an action",
  handoff: "Handed off to a person",
  error: "The assistant failed",
  unknown: "Kind not recorded",
};

export function turnKindWords(kind: string): string {
  return TURN_KINDS[kind] ?? `Kind code: ${kind}`;
}

/** One entry per `METRICS_KIND_SOURCES` value, no more (typed by it, and checked by the unit
 * tests): PR 3's `turn` span reads apart from the assistant's `agent_turn`. */
export const KIND_SOURCE_WORDS: Readonly<Record<MetricsKindSource, string>> = {
  row: "From the turn record",
  turn: "From the turn's trace (no turn record)",
  agent_turn: "From the assistant's trace (no turn record)",
  none: "Not known",
};

export function kindSourceWords(source: string): string {
  return Object.hasOwn(KIND_SOURCE_WORDS, source)
    ? KIND_SOURCE_WORDS[source as MetricsKindSource]
    : `Source code: ${source}`;
}

const OUTCOMES: Readonly<Record<string, string>> = {
  answered: "Answered with sources",
  dont_know: "Said it does not know",
  handoff: "Handed off to a person",
  error: "The answer failed",
};

export function outcomeWords(outcome: string): string {
  return OUTCOMES[outcome] ?? `Outcome code: ${outcome}`;
}

const ABSTAIN_REASONS: Readonly<Record<string, string>> = {
  no_hits: "No matching documents",
  below_threshold: "Documents matched too weakly",
  model_dont_know: "The model said it does not know",
  empty_answer: "The answer was empty",
  no_citation: "The answer cited no source",
  citation_unverified: "A citation could not be checked",
};

export function abstainWords(reason: string): string {
  return ABSTAIN_REASONS[reason] ?? `Reason code: ${reason}`;
}

export const METRICS_WORDS = {
  heading: "Staff metrics",
  synthetic:
    "Synthetic data: every business on this platform is fictional for now, so no number here describes real customers.",
  serverSide:
    "Latency is measured on the server, from a turn's arrival to its answer; the customer's own network adds to it. Counts come from the stored traces.",
  noTarget:
    "Each latency row stands alone: no row here, \"All turns\" and \"Answered turns\" included, is the service's latency target, and this page judges no target as met.",
  besideHeading: "Beside the counts",
  windowLabel: "Window",
  refresh: "Refresh the metrics",
  loading: "Loading the metrics…",
  empty: "No turns in this window.",
  backToDashboard: "Hand-offs and review",
  metricsLink: "Metrics",
  sectionsNav: "Dashboard sections",
  tables: {
    kinds: "Turns by kind",
    sources: "How each turn's kind was read",
    handoffs: "Hand-off turns by reason",
    outcomes: "Answer outcomes",
    abstain: "Why answers abstained",
    latency: "Server-side latency",
  },
  headers: {
    kind: "Kind",
    source: "Source",
    reason: "Reason",
    outcome: "Outcome",
    turns: "Turns (k of n)",
    answers: "Answer turns (k of n)",
    cell: "Turns",
    n: "Turns (n)",
    sessions: "Sessions",
    median: "Median",
    p95: "p95",
    timeouts: "Timed out",
  },
  /** The report's `unknown` in these two tables: a hand-off turn whose trace kept no reason, an
   * answer turn whose trace kept no outcome (never an API reason or outcome code). */
  reasonNotRecorded: "Reason not recorded",
  outcomeNotRecorded: "Outcome not recorded",
  noHandoffs: "No hand-offs in this window.",
  noAnswers: "No answer turns in this window.",
  noAbstain: "No answer abstained in this window.",
  scrollHint: "Scroll sideways to see every column.",
  refused:
    "Metrics are for admin staff only. Your role cannot open this page; ask the owner if you need them.",
  signedOut: {
    not_signed_in: "You are not logged in. Open the one-time login link the owner gave you.",
    expired: "Your session has ended. Log in again: open a new one-time login link from the owner.",
    logged_out: "You have logged out. To log in again, open a new one-time login link from the owner.",
  },
  tryAgain: "Try again",
  logOut: "Log out",
  loggingOut: "Logging out…",
} as const;

/** The window's bounds as text: "From 2026-12-07 12:00 UTC up to 2026-12-08 12:00 UTC (when the
 * page asked)." The end is excluded, as the API reads it. */
export function windowSpan(since: string, until: string): string {
  return `From ${formatTime(since)} up to ${formatTime(until)} (when the page asked).`;
}

/** The summary line: counts only. */
export function metricsSummary(sessions: number, turns: number, timeouts: number): string {
  return (
    `${plural(sessions, "session", "sessions")}, ${plural(turns, "turn", "turns")} served; ` +
    `${kOfN(timeouts, turns)} turns hit their time limit.`
  );
}

const DROP_REASONS: Readonly<Record<string, string>> = {
  queue_full: "the write queue was full",
  writer_not_running: "the trace writer was not running",
  write_failed: "a write failed",
  write_timeout: "a write timed out",
  records_dropped: "records were dropped inside a trace",
  app_error: "requests ended by an error before a response, server cancellations included",
};

/** One stored drop: its count in its own unit, and why ("lost 3 requests (the write queue was
 * full)"). A unit the API does not know is said as such, never guessed. */
export function dropWords(drop: { reason: string; count: number; unit: string }): string {
  const what =
    drop.unit === "requests"
      ? plural(drop.count, "request", "requests")
      : drop.unit === "records"
        ? plural(drop.count, "record", "records")
        : `${drop.count} (unit not known)`;
  const why = DROP_REASONS[drop.reason] ?? `reason code: ${drop.reason}`;
  return `The trace writer lost ${what} for this business during this window (${why}).`;
}

/** Why every count may be low (the response's own causes, the owner report's rule without
 * cost): an incomplete or malformed trace, or a stored drop, each with its counts. */
export function lowerBoundCauses(m: {
  completeTraces: { k: number; n: number };
  malformedTraces: number;
  drops: readonly { reason: string; count: number; unit: string }[];
}): string[] {
  const causes: string[] = [];
  if (m.completeTraces.k < m.completeTraces.n) {
    causes.push(`${kOfN(m.completeTraces.k, m.completeTraces.n)} traced API requests (all routes, not only turns) are complete.`);
  }
  if (m.malformedTraces > 0) {
    causes.push(
      `${plural(m.malformedTraces, "trace has", "traces have")} no single starting request and ${m.malformedTraces === 1 ? "is" : "are"} left out of every count.`,
    );
  }
  for (const drop of m.drops) causes.push(dropWords(drop));
  return causes;
}

/** Counts the owner report shows beside the turns (noah's review): never a lower-bound cause. */
export function besideCounts(m: {
  rateLimitedTurns: number;
  turnsWithoutRow: { k: number; n: number };
  rowsWithoutTrace: { k: number; n: number };
}): string[] {
  return [
    `${plural(m.rateLimitedTurns, "customer message was", "customer messages were")} refused by the message limit (429) and never served: not counted as turns.`,
    `${kOfN(m.turnsWithoutRow.k, m.turnsWithoutRow.n)} turns have no turn record; their kind was read from the trace where it was recorded (see ${METRICS_WORDS.tables.sources}).`,
    `${kOfN(m.rowsWithoutTrace.k, m.rowsWithoutTrace.n)} turn records name none of this window's traces (in flight at its start, expired or dropped).`,
  ];
}

export const LOWER_BOUND_LEAD = "Lower bound: every count on this page may be low.";
