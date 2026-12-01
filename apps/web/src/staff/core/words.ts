/**
 * The dashboard's plain words for the API's codes (M8 PR 5): priorities (text and a shape, never
 * colour alone), hand-off reasons, intents, tools, extraction statuses and reasons. Platform
 * vocabulary only (closed enums of the API), never a business's text (rule 9): business data
 * (names, guidance, messages) always comes from the API and is shown verbatim.
 *
 * A code this file does not know is shown as itself ("Reason code: x"), never dropped: the API
 * may add a reason before the dashboard learns its words, and the item must still show.
 */

import type { ActionState, FieldStatus, HandoffStatus, Level, Priority, StaffLabel } from "../api/types.ts";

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

const REASONS: Readonly<Record<string, string>> = {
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
  return REASONS[reason] ?? `Reason code: ${reason}`;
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
};

export function failureWords(failure: string): string {
  return FAILURES[failure] ?? `Failure code: ${failure}`;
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
