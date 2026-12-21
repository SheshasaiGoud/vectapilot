/**
 * The staff API's bodies as the dashboard reads them (M8 PR 5), in camelCase. The API's own
 * models are `vectapilot_api.staff.router.StaffMe`, `staff.models` (the queue) and `staff.review`
 * (extraction review); `fixtures/staff/` holds a case for each, checked against those models by
 * `apps/api/tests/staff/test_web_fixtures.py`.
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

/** Every hand-off reason the API can send (`agent.responses.HandoffReason`, the type of
 * `staff.models.QueueItem.reason`; the staff fixture guard checks they are equal, m9/reason-pin).
 * `core/words.ts` types its words by this list, so a reason added here without words fails the
 * type check instead of showing as "Reason code: x". */
export const HANDOFF_REASONS = [
  "customer_asked",
  "safety",
  "other",
  "step_cap",
  "tool_failure",
  "invalid_model_output",
  "model_unavailable",
  "turn_timeout",
  "safety_floor_off",
  "agent_error",
  "proposal_not_stored",
  "not_configured",
  "routed",
  "router_failed",
  "guard_error",
  "guard_output",
  "budget",
  "guards_not_configured",
  "not_covered_language",
] as const;
export type HandoffReason = (typeof HANDOFF_REASONS)[number];

export interface QueueItem {
  id: string;
  status: HandoffStatus;
  priority: Priority;
  /** `HandoffReason`'s value; shown in plain words (`core/words.ts`). Kept a plain code: a reason
   * the dashboard does not know yet is still shown, as its code, never dropped. */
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

/** How a page is ordered (`staff.handoffs.QueueOrder`, the type of `QueuePageResponse.order`; the
 * staff fixture guard checks they are equal). `fair`: within each rank, each network's oldest item
 * before any network's second (ledger N5). `arrival`: oldest first within each rank, because the
 * fair order could not be read in time (N5's cost redesign); its items carry no group fields. A
 * value outside this list makes the page unreadable (fail closed). */
export const QUEUE_ORDERS = ["fair", "arrival"] as const;
export type QueueOrder = (typeof QUEUE_ORDERS)[number];

/** From how many `urgent_recent` items the dashboard shows its burst line (Q-N5-5 (a); the API's
 * `staff.handoffs.URGENT_RECENT_LINE`, which the staff fixture guard checks it equals) [proposal:
 * 10 items, unmeasured]. */
export const URGENT_RECENT_LINE = 10;

/** The window `urgent_recent` counts (`staff.handoffs.URGENT_RECENT_SECONDS`, 600 s) in minutes,
 * as the burst line says it [proposal, unmeasured]. */
export const URGENT_RECENT_MINUTES = 10;

/** One item on a queue page (`staff.models.QueuePageItem`): the item, and its place in its
 * network's group (ledger N5). Never the network key: the API never sends it, and nothing here
 * could show it. */
export interface QueuePageItem extends QueueItem {
  /** 1 + the unresolved items of its rank from the same network that are older (1: its network's
   * first, or an item without a network key). null on a page in arrival order. On a resolved item
   * it orders only. */
  groupPosition: number | null;
  /** The unresolved items of its rank from the same network, itself included. null on a resolved
   * item and on a page in arrival order. */
  groupSize: number | null;
}

export interface QueuePage {
  items: QueuePageItem[];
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
  /** How many networks `urgentOpen`'s hand-offs come from (an item without a network key counted
   * on its own), in the same snapshot (ledger N5). At most `urgentOpen`. */
  urgentGroups: number;
  /** How many of `urgentOpen`'s hand-offs became urgent (created so, or raised) in the last 10
   * minutes, in the same snapshot (ledger N5). At most `urgentOpen`. */
  urgentRecent: number;
  order: QueueOrder;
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

// ── Metrics (M9 PR 6; D9 (a), D20 (a), O15) ───────────────────────────────────────────────────

/** The windows the metrics page offers (`staff.metrics.MetricsWindow`; the fixture guard checks
 * they are equal): a fixed choice ending now, never a free `since` (sofia 2). */
export const METRICS_WINDOWS = ["24h", "7d", "retention"] as const;
export type MetricsWindow = (typeof METRICS_WINDOWS)[number];

/** k of n, both counts (O15: never a bare rate). */
export interface KOfN {
  k: number;
  n: number;
}

/** One closed code of the API's vocabulary (a turn kind, a reason, an outcome) with k of n. */
export interface CodeCount extends KOfN {
  code: string;
}

/** What a stored drop's `count` counts (`staff.metrics.DropCount.unit`; the fixture guard checks
 * they are equal): whole requests, records inside a trace, or `unknown` for a reason the API's
 * table lacks. */
export const METRICS_DROP_UNITS = ["requests", "records", "unknown"] as const;
export type MetricsDropUnit = (typeof METRICS_DROP_UNITS)[number];

/** Where a turn's kind was read from, in the order the report tries them
 * (`opsreport.traffic.KindSource`; the fixture guard checks they are equal, order included): its
 * `widget_turns` row, the route's `turn` span (M9 PR 3), the assistant's `agent_turn` span, or
 * none. This order pins the lookup order only: the response lists the codes as the report
 * counts them (alphabetical, as the owner CLI prints them) and the page keeps that order. They
 * arrive as plain codes (`kindSource[].code`), so a code outside this list is still shown, as its
 * code ("Source code: x"). */
export const METRICS_KIND_SOURCES = ["row", "turn", "agent_turn", "none"] as const;
export type MetricsKindSource = (typeof METRICS_KIND_SOURCES)[number];

/** What the trace writer lost for this business during the window, for one reason (never a
 * loss whose business it could not tell: that is only in the API's log). */
export interface DropCount {
  reason: string;
  count: number;
  unit: MetricsDropUnit;
}

/** Server-side latency of one cell (`all`, `answered`, or a turn kind), in milliseconds. The
 * median and p95 are numbers (JSON floats, never Decimal strings: this route carries no money),
 * both set exactly when `n >= latencyMinN`, else both null; `n` always. */
export interface KindLatency {
  kind: string;
  n: number;
  sessions: number;
  medianMs: number | null;
  p95Ms: number | null;
  /** More than 1 in 20 of the cell's turns timed out: its p95 is "at least" this value (O9). */
  p95LowerBound: boolean;
  timeouts: number;
}

/** `GET /v1/staff/metrics` (`staff.metrics.StaffMetricsResponse`). No cost, no price, no model
 * name and no catalog version (D20 (a), question 11): the route never reads them. */
export interface StaffMetrics {
  businessId: string;
  window: MetricsWindow;
  since: string;
  until: string;
  /** Always true while the pilot businesses are fictional (O15). */
  synthetic: true;
  /** Latency from the server's root span (D6 (a)). */
  serverSide: true;
  sessions: number;
  turns: number;
  /** Widget messages refused 429, never served: beside `turns`, not in it. */
  rateLimitedTurns: number;
  /** Every count may be low: an incomplete or malformed trace, or a stored drop (the owner
   * report's rule without cost). Never set for a turn without its row (noah's review). */
  lowerBound: boolean;
  /** Traced API requests on every route (not only turns), k complete. */
  completeTraces: KOfN;
  /** Traces without exactly one root: left out of every count (at most n - k above). */
  malformedTraces: number;
  /** Turns served without their `widget_turns` row, k of `turns`: their kind was read from the
   * trace. Shown beside the counts, never a lower-bound cause. */
  turnsWithoutRow: KOfN;
  /** `widget_turns` rows naming none of the window's traces (in flight at its start, expired or
   * dropped), k of the rows read. Beside the counts, never a lower-bound cause. */
  rowsWithoutTrace: KOfN;
  /** Exactly when `drops` lists one. */
  storedDrops: boolean;
  drops: DropCount[];
  turnsByKind: CodeCount[];
  kindSource: CodeCount[];
  handoffsByReason: CodeCount[];
  answerTurns: number;
  answerOutcomes: CodeCount[];
  abstainReasons: CodeCount[];
  /** Turns that hit their bound, of `turns`: a `turn_timeout` reason, or the bound ended the
   * route's `turn` span (status `timeout` without `error_type`, M9 PR 3). */
  timeouts: KOfN;
  latencyMinN: number;
  latency: KindLatency[];
}
