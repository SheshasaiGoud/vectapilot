/**
 * The staff API's bodies as the dashboard reads them (M8 PR 5), in camelCase. The API's own
 * models are `vectapilot_api.staff.router.StaffMe`, `staff.models` (the queue) and `staff.review`
 * (extraction review); `fixtures/staff/` holds a case for each, checked against those models by
 * `scripts/test_staff_fixtures.py`.
 *
 * Every text here that a person wrote or a model produced (the masked message, the guidance as
 * sent, the reply, an action's summary, an extraction's values and spans, a display name) is
 * untrusted data, rendered as React text only (S9).
 */

export const PRIORITIES = ["urgent", "high", "normal"] as const;
export type Priority = (typeof PRIORITIES)[number];

export const HANDOFF_STATUSES = ["open", "claimed", "resolved"] as const;
export type HandoffStatus = (typeof HANDOFF_STATUSES)[number];

export const ORIGINS = ["turn", "button"] as const;
export type Origin = (typeof ORIGINS)[number];

export const LABELS = ["needed", "not_needed", "unsure"] as const;
export type StaffLabel = (typeof LABELS)[number];

export const ROLES = ["reviewer", "admin"] as const;
export type Role = (typeof ROLES)[number];

export interface StaffMe {
  businessId: string;
  staffId: string;
  role: Role;
  displayName: string;
}

export interface QueueItem {
  id: string;
  status: HandoffStatus;
  priority: Priority;
  /** `HandoffReason`'s value; shown in plain words (`core/words.ts`). */
  reason: string;
  origin: Origin;
  /** The system fell back and nobody decided (PR 3: excluded from M11's precision). */
  system: boolean;
  /** PR 3's fixed reading, shown instead of "system" wherever it is set (never hidden). */
  urgentNotice: string | null;
  takesLabel: boolean;
  takesReply: boolean;
  intent: string | null;
  count: number;
  uiLanguage: string;
  createdAt: string;
  raisedAt: string | null;
  pressedAt: string | null;
  claimedBy: string | null;
  claimedAt: string | null;
  resolvedAt: string | null;
  expiresAt: string;
}

/** The reasons whose message the red-flag screen may never have read (`staff.handoffs.
 * UNSCREENED_REASONS`, pinned by the fixture guard). Below urgent, an item with one of them is the
 * queue's rank 1: right after every urgent item, counted in `unscreened_open`, never hidden by a
 * filter while it is not resolved (m8/staff-unscreened). */
export const UNSCREENED_REASONS = ["guard_error", "guards_not_configured", "not_covered_language"] as const;

/** The queue's rank of an item (`staff.handoffs.queue_rank`): 0 urgent, 1 an unscreened reason
 * below urgent, 2 high, 3 normal. The dashboard never sorts by it (the order is the server's); it
 * only tells which items are "ahead" (rank 0 or 1), whose arrival is announced. */
export function queueRank(item: Pick<QueueItem, "priority" | "reason">): 0 | 1 | 2 | 3 {
  if (item.priority === "urgent") return 0;
  if ((UNSCREENED_REASONS as readonly string[]).includes(item.reason)) return 1;
  return item.priority === "high" ? 2 : 3;
}

/** The most marks a page carries (`staff.handoffs.AHEAD_MAX`, the max_length of
 * `QueuePageResponse.ahead_marks`; the staff fixture guard checks they are equal). */
export const AHEAD_MAX = 100;

/** One urgent or unscreened hand-off not resolved, as the API marks it beside every page (M9 PR
 * 6b, `staff.models.AheadMarkItem`): its id, its count (a merge or a raise changes it) and its
 * rank (0 urgent, 1 unscreened below urgent). Ids and numbers only, never text. */
export interface AheadMark {
  id: string;
  count: number;
  rank: 0 | 1;
}

export interface QueuePage {
  items: QueueItem[];
  nextCursor: string | null;
  /** The business's urgent hand-offs that are not resolved (open or claimed) and not expired,
   * whatever the cursor and filters (PR 3). */
  urgentOpen: number;
  /** The business's hand-offs below urgent with an unscreened reason, not resolved and not
   * expired, whatever the cursor and filters; never one `urgentOpen` counts (m8/staff-unscreened). */
  unscreenedOpen: number;
  /** The marks of every item the two counts count, in the queue's order, up to `AHEAD_MAX`, whatever the
   * cursor and filters, read in the same snapshot (M9 PR 6b: closes M8's known limit Z5). */
  aheadMarks: AheadMark[];
}

export const ACTION_STATES = ["pending", "expired", "executed", "failed"] as const;
export type ActionState = (typeof ACTION_STATES)[number];

export interface ActionItem {
  tool: string;
  state: ActionState;
  createdAt: string;
  expiresAt: string;
  confirmedAt: string | null;
  finishedAt: string | null;
  failureReason: string | null;
  /** An executed action's typed result: ids only (`book`, `reschedule`, `create_ticket`). */
  result: Record<string, string> | null;
  /** The tool's fixed English template, re-rendered by the API; null when it cannot be. */
  summary: string | null;
}

export interface HandoffDetail extends QueueItem {
  traceId: string;
  messageMasked: string | null;
  guidanceShown: string[];
  resolvedBy: string | null;
  staffLabel: StaffLabel | null;
  reply: string | null;
  repliedAt: string | null;
  actions: ActionItem[];
}

export const DOCUMENT_STATUSES = ["needs_review", "complete"] as const;
export type DocumentStatus = (typeof DOCUMENT_STATUSES)[number];

export interface ReviewItem {
  id: string;
  kind: string;
  templateVersion: number;
  status: DocumentStatus;
  failure: string | null;
  pages: number;
  createdAt: string;
  expiresAt: string;
  fields: number;
  inReview: number;
  decided: number;
}

export interface ReviewPage {
  items: ReviewItem[];
  nextCursor: string | null;
}

export const DECISIONS = ["confirmed", "corrected", "rejected", "withdrawn"] as const;
export type Decision = (typeof DECISIONS)[number];

export interface CurrentDecision {
  decision: Exclude<Decision, "withdrawn">;
  value: string | null;
  decidedBy: string;
  decidedAt: string;
}

export const FIELD_STATUSES = ["accepted", "review", "absent"] as const;
export type FieldStatus = (typeof FIELD_STATUSES)[number];

export const LEVELS = ["high", "medium", "low"] as const;
export type Level = (typeof LEVELS)[number];

export interface ReviewField {
  field: string;
  status: FieldStatus;
  level: Level | null;
  reasons: string[];
  value: string | null;
  span: string | null;
  page: number | null;
  decisions: number;
  decision: CurrentDecision | null;
}

export interface ExtractionDetail {
  id: string;
  kind: string;
  templateVersion: number;
  status: DocumentStatus;
  failure: string | null;
  pages: number;
  imagePages: number[];
  createdAt: string;
  expiresAt: string;
  fields: ReviewField[];
}
