/**
 * Reading the staff API's bodies defensively (S9): a body that does not have the expected shape
 * is never half-used, and the parsers return `null` for it. A queue page with one item it cannot
 * read is unreadable as a whole, so the dashboard never shows a queue with an item silently left
 * out (an urgent one could be that item); it keeps the last page it could read and says so.
 * No schema library: plain type guards over `unknown` (as the widget, D8 names no new package).
 */

import { QUEUE_CURSOR_PATTERN, REVIEW_CURSOR_PATTERN, UUID_PATTERN } from "./routes.ts";
import {
  ACTION_STATES,
  AHEAD_MAX,
  DECISIONS,
  DOCUMENT_STATUSES,
  FIELD_STATUSES,
  HANDOFF_STATUSES,
  LABELS,
  LEVELS,
  ORIGINS,
  PRIORITIES,
  ROLES,
} from "./types.ts";
import type {
  ActionItem,
  AheadMark,
  CurrentDecision,
  ExtractionDetail,
  HandoffDetail,
  QueueItem,
  QueuePage,
  ReviewField,
  ReviewItem,
  ReviewPage,
  StaffMe,
} from "./types.ts";

type Json = Record<string, unknown>;

/** Thrown inside a parser and caught at its edge: never leaves this module. */
class Unreadable extends Error {}

function fail(): never {
  throw new Unreadable("unreadable");
}

function isObject(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function obj(value: unknown): Json {
  return isObject(value) ? value : fail();
}

function str(value: unknown): string {
  return typeof value === "string" ? value : fail();
}

function text(value: unknown): string {
  return typeof value === "string" && value.length > 0 ? value : fail();
}

function optText(value: unknown): string | null {
  return value === null ? null : text(value);
}

function bool(value: unknown): boolean {
  return typeof value === "boolean" ? value : fail();
}

function int(value: unknown, min = 0): number {
  return typeof value === "number" && Number.isInteger(value) && value >= min ? value : fail();
}

function optInt(value: unknown, min = 0): number | null {
  return value === null ? null : int(value, min);
}

function uuid(value: unknown): string {
  return typeof value === "string" && UUID_PATTERN.test(value) ? value : fail();
}

function optUuid(value: unknown): string | null {
  return value === null ? null : uuid(value);
}

/** An instant as the API writes it (ISO 8601 with its offset). */
function time(value: unknown): string {
  return typeof value === "string" && !Number.isNaN(Date.parse(value)) ? value : fail();
}

function optTime(value: unknown): string | null {
  return value === null ? null : time(value);
}

function oneOf<T extends string>(values: readonly T[], value: unknown): T {
  return typeof value === "string" && (values as readonly string[]).includes(value)
    ? (value as T)
    : fail();
}

function optOneOf<T extends string>(values: readonly T[], value: unknown): T | null {
  return value === null ? null : oneOf(values, value);
}

/** A code of the API's own vocabulary (a reason, a tool, an intent): lower snake case. */
function code(value: unknown): string {
  return typeof value === "string" && /^[a-z][a-z0-9_]{0,63}$/.test(value) ? value : fail();
}

function optCode(value: unknown): string | null {
  return value === null ? null : code(value);
}

function list<T>(value: unknown, read: (item: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(read) : fail();
}

function safely<T>(read: () => T): T | null {
  try {
    return read();
  } catch (error) {
    if (error instanceof Unreadable) return null;
    throw error;
  }
}

// ── Bodies ─────────────────────────────────────────────────────────────────────────────────────

function readMe(value: unknown): StaffMe {
  const body = obj(value);
  return {
    businessId: text(body.business_id),
    staffId: uuid(body.staff_id),
    role: oneOf(ROLES, body.role),
    displayName: text(body.display_name),
  };
}

function readItem(value: unknown): QueueItem {
  const body = obj(value);
  return {
    id: uuid(body.id),
    status: oneOf(HANDOFF_STATUSES, body.status),
    priority: oneOf(PRIORITIES, body.priority),
    reason: code(body.reason),
    origin: oneOf(ORIGINS, body.origin),
    system: bool(body.system),
    urgentNotice: optText(body.urgent_notice),
    takesLabel: bool(body.takes_label),
    takesReply: bool(body.takes_reply),
    intent: optCode(body.intent),
    count: int(body.count, 1),
    uiLanguage: text(body.ui_language),
    createdAt: time(body.created_at),
    raisedAt: optTime(body.raised_at),
    pressedAt: optTime(body.pressed_at),
    claimedBy: optUuid(body.claimed_by),
    claimedAt: optTime(body.claimed_at),
    resolvedAt: optTime(body.resolved_at),
    expiresAt: time(body.expires_at),
  };
}

function readCursor(value: unknown, pattern: RegExp): string | null {
  if (value === null) return null;
  return typeof value === "string" && pattern.test(value) ? value : fail();
}

/** One mark (M9 PR 6b): a rank other than 0 or 1 makes the page unreadable, as an unknown
 * priority does (its announcement would have no words). */
function readMark(value: unknown): AheadMark {
  const body = obj(value);
  const rank = body.rank === 0 || body.rank === 1 ? body.rank : fail();
  return { id: uuid(body.id), count: int(body.count, 1), rank };
}

/** The marks as the API bounds them (sofia's PR 6b review): at most `AHEAD_MAX`, one per
 * hand-off. More, or an id twice, is a contract drift: the page is unreadable, never wrong news. */
function readMarks(value: unknown): AheadMark[] {
  const marks = list(value, readMark);
  if (marks.length > AHEAD_MAX || new Set(marks.map((mark) => mark.id)).size !== marks.length) fail();
  return marks;
}

function readQueuePage(value: unknown): QueuePage {
  const body = obj(value);
  return {
    items: list(body.items, readItem),
    nextCursor: readCursor(body.next_cursor, QUEUE_CURSOR_PATTERN),
    urgentOpen: int(body.urgent_open),
    unscreenedOpen: int(body.unscreened_open),
    aheadMarks: readMarks(body.ahead_marks),
  };
}

function readResult(value: unknown): Record<string, string> | null {
  if (value === null) return null;
  const body = obj(value);
  const entries = Object.entries(body).map(([key, item]) => [code(key), text(item)] as const);
  return entries.length > 0 ? Object.fromEntries(entries) : fail();
}

function readAction(value: unknown): ActionItem {
  const body = obj(value);
  return {
    tool: code(body.tool),
    state: oneOf(ACTION_STATES, body.state),
    createdAt: time(body.created_at),
    expiresAt: time(body.expires_at),
    confirmedAt: optTime(body.confirmed_at),
    finishedAt: optTime(body.finished_at),
    failureReason: optCode(body.failure_reason),
    result: readResult(body.result),
    summary: optText(body.summary),
  };
}

function readDetail(value: unknown): HandoffDetail {
  const body = obj(value);
  return {
    ...readItem(body),
    traceId: typeof body.trace_id === "string" && /^[0-9a-f]{32}$/.test(body.trace_id) ? body.trace_id : fail(),
    messageMasked: optText(body.message_masked),
    guidanceShown: list(body.guidance_shown, str),
    resolvedBy: optUuid(body.resolved_by),
    staffLabel: optOneOf(LABELS, body.staff_label),
    reply: optText(body.reply),
    repliedAt: optTime(body.replied_at),
    actions: list(body.actions, readAction),
  };
}

function readReviewItem(value: unknown): ReviewItem {
  const body = obj(value);
  return {
    id: uuid(body.id),
    kind: code(body.kind),
    templateVersion: int(body.template_version, 1),
    status: oneOf(DOCUMENT_STATUSES, body.status),
    failure: optCode(body.failure),
    pages: int(body.pages),
    createdAt: time(body.created_at),
    expiresAt: time(body.expires_at),
    fields: int(body.fields),
    inReview: int(body.in_review),
    decided: int(body.decided),
  };
}

function readReviewPage(value: unknown): ReviewPage {
  const body = obj(value);
  return {
    items: list(body.items, readReviewItem),
    nextCursor: readCursor(body.next_cursor, REVIEW_CURSOR_PATTERN),
  };
}

function readCurrent(value: unknown): CurrentDecision | null {
  if (value === null) return null;
  const body = obj(value);
  const decision = oneOf(DECISIONS, body.decision);
  if (decision === "withdrawn") fail(); // a withdrawn field shows no decision (PR 3)
  const current: CurrentDecision = {
    decision,
    value: optText(body.value),
    decidedBy: uuid(body.decided_by),
    decidedAt: time(body.decided_at),
  };
  if ((current.value !== null) !== (decision === "corrected")) fail();
  return current;
}

function readField(value: unknown): ReviewField {
  const body = obj(value);
  return {
    field: code(body.field),
    status: oneOf(FIELD_STATUSES, body.status),
    level: optOneOf(LEVELS, body.level),
    reasons: list(body.reasons, code),
    value: optText(body.value),
    span: optText(body.span),
    page: optInt(body.page, 1),
    decisions: int(body.decisions),
    decision: readCurrent(body.decision),
  };
}

function readExtraction(value: unknown): ExtractionDetail {
  const body = obj(value);
  return {
    id: uuid(body.id),
    kind: code(body.kind),
    templateVersion: int(body.template_version, 1),
    status: oneOf(DOCUMENT_STATUSES, body.status),
    failure: optCode(body.failure),
    pages: int(body.pages),
    imagePages: list(body.image_pages, (page) => int(page, 1)),
    createdAt: time(body.created_at),
    expiresAt: time(body.expires_at),
    fields: list(body.fields, readField),
  };
}

// ── The parsers (null: the body cannot be read) ───────────────────────────────────────────────

export const parseMe = (body: unknown): StaffMe | null => safely(() => readMe(body));
export const parseQueueItem = (body: unknown): QueueItem | null => safely(() => readItem(body));
export const parseQueuePage = (body: unknown): QueuePage | null => safely(() => readQueuePage(body));
export const parseDetail = (body: unknown): HandoffDetail | null => safely(() => readDetail(body));
export const parseReviewPage = (body: unknown): ReviewPage | null => safely(() => readReviewPage(body));
export const parseExtraction = (body: unknown): ExtractionDetail | null =>
  safely(() => readExtraction(body));

/** A typed error's code (`{detail, error}`), or null when the body is not one. */
export function parseErrorCode(body: unknown): string | null {
  return isObject(body) && typeof body.error === "string" && /^[a-z][a-z_]*$/.test(body.error)
    ? body.error
    : null;
}

/** A closed 422's problem locations (`auth.http`: `problems: [{loc, type}]`), or null when the
 * body is not one. Only the locations: never an input (the API sends none). */
export function parseProblemLocations(body: unknown): string[][] | null {
  return safely(() =>
    list(obj(body).problems, (problem) => list(obj(problem).loc, (part) => (typeof part === "number" ? String(part) : str(part)))),
  );
}

/** A 201 decision: whether it is one, for this extraction, field and decision (the dashboard
 * reloads the extraction after it; ananya's PR 5 review). */
export function isDecision(body: unknown, extractionId: string, field: string, decision: string): boolean {
  return safely(() => {
    const value = obj(body);
    uuid(value.id);
    return (
      uuid(value.extraction_id) === extractionId &&
      code(value.field) === field &&
      oneOf(DECISIONS, value.decision) === decision
    );
  }) === true;
}
