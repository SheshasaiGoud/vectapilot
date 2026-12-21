/**
 * Every API route the staff dashboard may call (M8 PR 5; S10's rule carried): only
 * `/v1/staff/*`, never the widget's, the agent's, the answer or the KB search route. A test pins
 * this list and scans the dashboard's sources for any API path outside the staff prefix.
 *
 * Paths are relative: the API serves the dashboard from its own origin (D2 (a)), so every call is
 * same-origin, the staff cookie goes with it, and CORS stays off. The admin upload
 * (`POST /v1/staff/extractions`) is not called: see the plan's PR 5 entry. The metrics page (M9
 * PR 6) calls `me`, `logout` and `metrics`, whose only query is the window (S18).
 */

import { METRICS_WINDOWS } from "./types.ts";
import type { MetricsWindow } from "./types.ts";

export const STAFF_PREFIX = "/v1/staff/";

export const ROUTES = {
  login: "POST /v1/staff/login",
  logout: "POST /v1/staff/logout",
  me: "GET /v1/staff/me",
  queue: "GET /v1/staff/handoffs",
  handoff: "GET /v1/staff/handoffs/{id}",
  claim: "POST /v1/staff/handoffs/{id}/claim",
  resolve: "POST /v1/staff/handoffs/{id}/resolve",
  extractions: "GET /v1/staff/extractions",
  extraction: "GET /v1/staff/extractions/{id}",
  decide: "POST /v1/staff/extractions/{id}/fields/{field}/decisions",
  metrics: "GET /v1/staff/metrics",
} as const;

export type RouteName = keyof typeof ROUTES;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
/** A field's name (`extraction.config.SNAKE_PATTERN`, 2 to 40 characters). */
const FIELD = /^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$/;
/** The queue's cursor (`staff.handoffs.CURSOR_PATTERN`, the fixture guard checks it is that
 * pattern) and the review list's (`staff.extractions.CURSOR_PATTERN`): opaque, but never put in a
 * URL unchecked. The queue's is `v3` only (ledger N5: its order has a network position, 0 on a
 * page served in arrival order): PR 3's form and `v2` are never sent by a page, and the API
 * refuses them with a 422 on which the dashboard reloads page 1. */
const QUEUE_CURSOR = /^v3\.[0-3]\.(?:0|[1-9][0-9]{0,9})\.[0-9]{1,17}\.[0-9a-f]{32}$/;
/** `staff.handoffs.CURSOR_MAX` (the fixture guard checks it): a `v3` cursor can be longer than
 * an id's 64 characters. */
export const QUEUE_CURSOR_MAX = 66;
const REVIEW_CURSOR = /^[0-9]{1,17}\.[0-9a-f]{32}$/;

function segment(value: string, pattern: RegExp, max = 64): string {
  // Ids come from an API body or a click: never trusted into a URL unchecked.
  if (value.length > max || !pattern.test(value)) {
    throw new Error("an id in a staff route has an unexpected form");
  }
  return value;
}

export type StatusFilter = "working" | "open" | "claimed" | "resolved";
export type SystemFilter = "all" | "only" | "hide";
export type ReviewFilter = "needs_review" | "reviewed" | "complete";

export interface QueueQuery {
  status: StatusFilter;
  system: SystemFilter;
  cursor: string | null;
  /** Ledger N5's Show all: the id of the hand-off whose network's group to list
   * (`?group_of=<id>`), checked as an id before it reaches the URL. */
  groupOf?: string | null;
}

/** The queue's query string: the server's own filters (it never hides an urgent or unscreened
 * item, PR 3), the group asked for (ledger N5), the cursor as the last page gave it, passed
 * through unchanged (an arrival page's position 0 included: an arrival walk stays arrival).
 * "working" is the server's default. */
export function queueQuery({ status, system, cursor, groupOf = null }: QueueQuery): string {
  const params = new URLSearchParams();
  if (status !== "working") params.set("status", status);
  if (system !== "all") params.set("system", system === "only" ? "true" : "false");
  if (groupOf !== null) params.set("group_of", segment(groupOf, UUID));
  if (cursor !== null) params.set("cursor", segment(cursor, QUEUE_CURSOR, QUEUE_CURSOR_MAX));
  const text = params.toString();
  return text === "" ? "" : `?${text}`;
}

export function reviewQuery(status: ReviewFilter, cursor: string | null): string {
  const params = new URLSearchParams();
  if (status !== "needs_review") params.set("status", status);
  if (cursor !== null) params.set("cursor", segment(cursor, REVIEW_CURSOR));
  const text = params.toString();
  return text === "" ? "" : `?${text}`;
}

/** The metrics route's query: the window alone, always named (the server's default is not
 * relied on), and only one of the windows it offers. */
export function metricsQuery(span: MetricsWindow): string {
  if (!(METRICS_WINDOWS as readonly string[]).includes(span)) {
    throw new Error("a metrics window the server does not offer");
  }
  return `?window=${span}`;
}

export const paths = {
  login: () => `${STAFF_PREFIX}login`,
  logout: () => `${STAFF_PREFIX}logout`,
  me: () => `${STAFF_PREFIX}me`,
  queue: (query: QueueQuery) => `${STAFF_PREFIX}handoffs${queueQuery(query)}`,
  handoff: (id: string) => `${STAFF_PREFIX}handoffs/${segment(id, UUID)}`,
  claim: (id: string) => `${STAFF_PREFIX}handoffs/${segment(id, UUID)}/claim`,
  resolve: (id: string) => `${STAFF_PREFIX}handoffs/${segment(id, UUID)}/resolve`,
  extractions: (status: ReviewFilter, cursor: string | null) =>
    `${STAFF_PREFIX}extractions${reviewQuery(status, cursor)}`,
  extraction: (id: string) => `${STAFF_PREFIX}extractions/${segment(id, UUID)}`,
  decide: (id: string, field: string) =>
    `${STAFF_PREFIX}extractions/${segment(id, UUID)}/fields/${segment(field, FIELD, 40)}/decisions`,
  metrics: (span: MetricsWindow) => `${STAFF_PREFIX}metrics${metricsQuery(span)}`,
} as const;

export { UUID as UUID_PATTERN, QUEUE_CURSOR as QUEUE_CURSOR_PATTERN, REVIEW_CURSOR as REVIEW_CURSOR_PATTERN };
