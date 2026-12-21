/**
 * What the dashboard shows, as plain data (M8 PR 5): a pure function of the state, so the unit
 * tests check what a person would read without React, and `ui/StaffView.tsx` only lays it out.
 *
 * - **Priority as text and shape** (WCAG 1.4.1): every item says "Urgent", "High" or "Normal"
 *   beside a shape that differs per priority; colour only repeats it.
 * - **Never plain "system"** (PR 3, zara): an item with PR 3's `urgent_notice` shows that reading
 *   (an unscreened item at any priority, any urgent system item); an urgent item never carries the
 *   "System" tag at all; only a non-urgent system item without a notice is tagged "System".
 * - **Every item the server sent is shown, in its order** (the view never filters or sorts).
 * - **Counts, never rates** (S19), and "not resolved", never "open" (`urgent_open` and
 *   `unscreened_open` count claimed items too; "open" is the status filter's unclaimed).
 * - **Network groups** (ledger N5): a network's first item with others behind it reads "n - 1
 *   more from the same network" and offers "Show all n"; a later one reads "Same network as an
 *   earlier hand-off (k of n)". Fixed words and the two numbers only (S18's alphabet): the
 *   network key never reaches the dashboard. Nothing is grouped on a page in arrival order.
 */

import type { ReviewFilter, StatusFilter, SystemFilter } from "../api/routes.ts";
import { URGENT_RECENT_LINE } from "../api/types.ts";
import type { CurrentDecision, FieldStatus, Level, Priority, QueueItem, QueuePageItem, StaffMe } from "../api/types.ts";
import {
  ARRIVAL_BANNER,
  FAIR_AGAIN_NOTE,
  GROUP_ARRIVAL_NOTE,
  GROUP_MORE,
  PAGING_SKIPPED,
  beyondText,
  burstLine,
  countsLine,
  countsText,
  groupLaterText,
  groupMemberText,
  groupMoreText,
  queueProblem,
  showAllText,
  startProblem,
} from "./announce.ts";
import { POLL_INTERVAL_MS, isGroupFirst } from "./controller.ts";
import type { DashboardState, ExtractionState, FieldDraft, GroupState } from "./state.ts";
import { emptyDraft } from "./state.ts";
import { REPLY_MAX, codePoints, hiddenCharacters, showHidden } from "./validate.ts";
import type { HiddenRule } from "./validate.ts";
import {
  ACTION_STATE_WORDS,
  DOCUMENT_STATUS_WORDS,
  FIELD_STATUS_WORDS,
  LABEL_WORDS,
  LEVEL_WORDS,
  ORIGIN_WORDS,
  PRIORITY_WORDS,
  STATUS_WORDS,
  extractionReasonWords,
  failureWords,
  formatTime,
  intentWords,
  plural,
  reasonWords,
  toolWords,
} from "./words.ts";

export const SYSTEM_TAG = "System: no one decided this hand-off";

export interface PriorityView {
  priority: Priority;
  text: string;
  shape: string;
}

export interface ItemView {
  id: string;
  priority: PriorityView;
  status: string;
  reason: string;
  /** PR 3's fixed reading, shown in place of "system" (never hidden). */
  notice: string | null;
  /** "System: ..." only on a non-urgent system item without a notice. */
  systemTag: string | null;
  claim: string | null;
  meta: string;
  selected: boolean;
  /** Ledger N5: the item's place in its network's group, in fixed words (null: none to say). */
  group: GroupLineView | null;
  /** The network's hand-offs listed in place, once "Show all n" was pressed on this item. */
  members: MembersView | null;
}

/** What a queue item says about its network's group (ledger N5). */
export interface GroupLineView {
  /** "2 more from the same network", "Same network as an earlier hand-off (2 of 3)", or, in a
   * listed group, "First from the same network (1 of 3)". */
  text: string;
  /** "Show all 3" on a network's first item with others behind it (null elsewhere). */
  showAll: string | null;
  /** The listed group is open (the button's `aria-expanded`). */
  expanded: boolean;
}

/** A network's hand-offs listed under the item "Show all n" was pressed on. */
export interface MembersView {
  items: ItemView[];
  loading: boolean;
  loadingMore: boolean;
  canLoadMore: boolean;
  showLoadMore: boolean;
  /** `GROUP_MORE`'s words. */
  moreText: string;
  error: string | null;
  empty: boolean;
  /** `GROUP_ARRIVAL_NOTE` when the group was read in arrival order (no places: N6). */
  orderNote: string | null;
}

export function itemView(item: QueueItem, me: StaffMe | null, selectedId: string | null): ItemView {
  const words = PRIORITY_WORDS[item.priority];
  const claim =
    item.status === "claimed"
      ? item.claimedBy !== null && item.claimedBy === me?.staffId
        ? "Claimed by you"
        : "Claimed by another staff member"
      : null;
  return {
    id: item.id,
    priority: { priority: item.priority, text: words.text, shape: words.shape },
    status: STATUS_WORDS[item.status],
    reason: reasonWords(item.reason),
    notice: item.urgentNotice,
    systemTag: item.system && item.urgentNotice === null && item.priority !== "urgent" ? SYSTEM_TAG : null,
    claim,
    // `count` is the hand-offs merged into this item since it opened (S17), not the session's
    // (noah's PR 5 review): the session's next hand-off after a resolve opens a new item at 1.
    meta: `Created ${formatTime(item.createdAt)} · ${plural(item.count, "hand-off", "hand-offs")} in this item`,
    selected: item.id === selectedId,
    group: null,
    members: null,
  };
}

/** A queue item's group line (ledger N5): none on a page in arrival order, on a resolved item or
 * on a network's only item. `expanded`: its group is listed. */
export function groupLine(item: QueuePageItem, expanded: boolean): GroupLineView | null {
  const { groupPosition: position, groupSize: size } = item;
  if (position === null || size === null || size < 2 || item.status === "resolved") return null;
  if (isGroupFirst(item)) return { text: groupMoreText(size), showAll: showAllText(size), expanded };
  return { text: groupLaterText(position, size), showAll: null, expanded: false };
}

/** A listed member's line: its place among its network's hand-offs, never a button (no list
 * inside a list). */
function memberLine(item: QueuePageItem): GroupLineView | null {
  const { groupPosition: position, groupSize: size } = item;
  if (position === null || size === null || item.status === "resolved") return null;
  return { text: groupMemberText(position, size), showAll: null, expanded: false };
}

function membersView(group: GroupState, me: StaffMe | null, selectedId: string | null): MembersView {
  return {
    items: group.items.map((member) => ({ ...itemView(member, me, selectedId), group: memberLine(member) })),
    loading: group.loading === "first",
    loadingMore: group.loading === "more",
    canLoadMore: group.nextCursor !== null && group.loading === null,
    showLoadMore: group.nextCursor !== null || group.loading === "more",
    moreText: GROUP_MORE,
    error: group.error,
    empty: group.loaded && group.error === null && group.items.length === 0,
    orderNote: group.order === "arrival" && group.items.length > 0 ? GROUP_ARRIVAL_NOTE : null,
  };
}

export const STATUS_FILTERS: readonly { value: StatusFilter; label: string }[] = [
  { value: "working", label: "Open and claimed" },
  { value: "open", label: "Open" },
  { value: "claimed", label: "Claimed" },
  { value: "resolved", label: "Resolved" },
];

export const SYSTEM_FILTERS: readonly { value: SystemFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "only", label: "System only" },
  { value: "hide", label: "Hide system" },
];

export const REVIEW_FILTERS: readonly { value: ReviewFilter; label: string }[] = [
  { value: "needs_review", label: "Needs review" },
  { value: "reviewed", label: "Reviewed" },
  { value: "complete", label: "Complete" },
];

/** Why no filter can hide an emergency (shown beside the filters); it also says what
 * "unscreened" means wherever the counts use the word. */
export const FILTER_NOTE =
  "Urgent and unscreened hand-offs (the safety check could not run on the message) are shown whatever the filters say, until they are resolved.";

export interface QueueView {
  status: StatusFilter;
  system: SystemFilter;
  items: ItemView[];
  /** "5 hand-offs shown · 1 urgent not resolved, 1 unscreened not resolved": counts only (S19). */
  summary: string | null;
  urgentOpen: number | null;
  unscreenedOpen: number | null;
  loading: boolean;
  loadingMore: boolean;
  /** "Load more" may be pressed (a cursor, nothing loading). */
  canLoadMore: boolean;
  /** "Load more" is on the page: kept while its page loads (aria-disabled), so keyboard focus
   * stays on it instead of dropping to the page (the pre-ship review). */
  showLoadMore: boolean;
  /** A row may open its hand-off: not while a claim or resolve is in flight (its outcome is shown
   * where it was made: the pre-ship review). */
  openEnabled: boolean;
  /** A real problem loading a further page: an alert. */
  error: string | null;
  /** A note after a Load more that read the first page instead (S3): seen, not an alert. */
  note: string | null;
  /** The queue changed while more than one page is shown: offer a reload (P7). Not while
   * `skipped` says more, with the same button. */
  stale: boolean;
  /** `PAGING_SKIPPED` beside "Reload from the first page" (S2); null otherwise. */
  skipped: string | null;
  /** Ledger N5's cost redesign: the banner during an arrival episode, or the note after one
   * ended (shesha 2026-12-21, S1); null otherwise. */
  orderNote: { kind: "arrival" | "fair"; text: string } | null;
  /** News announced as past the first page and not shown yet (M9 PR 6b, sofia's review): a
   * visible note beside "Load more hand-offs", not a live region (the alert said it), in the
   * alert's fixed words and counts. null when there is none. */
  pastFirstPage: string | null;
  empty: boolean;
}

export interface ActionView {
  tool: string;
  state: string;
  summary: string | null;
  failure: string | null;
  result: string[];
  times: string[];
}

export interface DetailView {
  id: string;
  loading: boolean;
  error: string | null;
  notice: string | null;
  changed: boolean;
  item: null | {
    heading: ItemView;
    origin: string;
    intent: string;
    count: string;
    uiLanguage: string;
    times: string[];
    traceId: string;
    message: string | null;
    guidance: string[];
    actions: ActionView[];
    resolvedLabel: string | null;
    reply: string | null;
  };
  /** "Back to the queue" may be pressed: not while a claim or resolve is in flight. */
  closeEnabled: boolean;
  /** Claim shows on an open hand-off. */
  canClaim: boolean;
  /** The resolve form shows on a hand-off this member claimed. */
  canResolve: boolean;
  /** The label control: only where `takes_label` (PR 3). */
  showLabel: boolean;
  /** The reply box: only where `takes_reply` (PR 3, D7 (a), D11). */
  showReply: boolean;
  label: string | null;
  reply: string;
  replyCount: string;
  problems: string[];
  busy: "claim" | "resolve" | null;
  /** Resolve may be pressed: nothing in flight and the hand-off not being read again (zara). */
  resolveEnabled: boolean;
  /** Bumped when a reload showed a new version: focus moves to the message (`StaffRoot`). */
  changedSeq: number;
  copied: "copied" | "failed" | null;
  noLabelNote: string | null;
  noReplyNote: string | null;
}

export interface ReviewItemView {
  id: string;
  kind: string;
  status: string;
  counts: string;
  meta: string;
}

export interface ReviewView {
  status: ReviewFilter;
  items: ReviewItemView[];
  loading: boolean;
  loadingMore: boolean;
  canLoadMore: boolean;
  /** As the queue's: kept while its page loads. */
  showLoadMore: boolean;
  /** A row may open its extraction: not while a decision is in flight (the pre-ship review). */
  openEnabled: boolean;
  error: string | null;
  empty: boolean;
}

export interface FieldView {
  field: string;
  status: string;
  inReview: boolean;
  level: string;
  reasons: string[];
  /** The stored value as shown: any hidden character written out as "⟨U+XXXX⟩". */
  value: string | null;
  /** Said beside the value when it holds hidden characters (ananya's PR 5 review). */
  valueHidden: string | null;
  /** On a field with no value: what Confirm and Reject mean there (ananya's PR 5 review). */
  noValueHelp: string | null;
  span: string | null;
  spanHidden: string | null;
  page: string;
  decisions: string;
  /** "Confirmed by you, 2026-11-24 12:00 UTC" (null: undecided). */
  current: string | null;
  /** A correction's value, shown as untrusted text beside `current`. */
  currentValue: string | null;
  currentValueHidden: string | null;
  canConfirm: boolean;
  canWithdraw: boolean;
  draft: FieldDraft;
  busy: boolean;
  anyBusy: boolean;
}

export interface ExtractionView {
  id: string;
  loading: boolean;
  error: string | null;
  notice: string | null;
  /** A decision is in flight: the view cannot be left until its outcome is shown (ananya). */
  busy: boolean;
  item: null | {
    kind: string;
    status: string;
    meta: string[];
    imagePages: string | null;
    fields: FieldView[];
  };
}

/** What is shown outside the sections, so it is seen in both (zara's PR 5 review, Z1 and Z3). */
export interface QueueStatusView {
  /** The counts last read while either is above zero, as a visible line that is not a live
   * region: never stale, never read out again ("As last read" while the queue cannot be read). */
  counts: string | null;
  /** The queue's first page cannot be read, and what that costs; an alert, said again only when
   * `problemSeq` changes. */
  problem: string | null;
  problemSeq: number;
  /** Ledger N5's burst line while `urgent_recent` reaches `URGENT_RECENT_LINE` [proposal]: seen,
   * not live (each new urgent hand-off is still announced on its own). */
  burst: string | null;
}

export interface DashboardView {
  phase: DashboardState["phase"];
  signedOut: DashboardState["signedOut"];
  /** Phase `unavailable`: why, and that no urgent or unscreened hand-off can be shown or
   * announced; an alert, said again only when `startProblemSeq` changes. */
  startProblem: string | null;
  startProblemSeq: number;
  me: { name: string; role: string; business: string } | null;
  /** The admin's link to the metrics page (M9 PR 6, P2): never shown to a reviewer, who would
   * only meet its 403 state. The role is `GET /v1/staff/me`'s. */
  metricsLink: boolean;
  section: DashboardState["section"];
  queue: QueueView;
  queueStatus: QueueStatusView;
  detail: DetailView | null;
  review: ReviewView;
  extraction: ExtractionView | null;
  announcements: DashboardState["announcements"];
  loggingOut: boolean;
  logoutError: string | null;
}

const FIELD_STATUS_ORDER: Readonly<Record<FieldStatus, string>> = FIELD_STATUS_WORDS;

function levelText(level: Level | null): string {
  // "No level" only: whether there is a value is the Value row's to say (ananya's PR 5 review).
  return level === null ? "No level" : LEVEL_WORDS[level];
}

/** The display form of a stored text and, when it holds hidden characters, the sentence that
 * says so (ananya's PR 5 review). */
function shown(text: string | null, rule: HiddenRule, what: string, advice: string): { text: string | null; note: string | null } {
  if (text === null) return { text: null, note: null };
  const hidden = hiddenCharacters(text, rule);
  if (hidden.length === 0) return { text, note: null };
  const codes = [...new Set(hidden)].join(", ");
  return {
    text: showHidden(text, rule),
    note: `${what} ${plural(hidden.length, "hidden character", "hidden characters")} (${codes}), shown as ⟨U+…⟩.${advice}`,
  };
}

export const NO_VALUE_HELP =
  "No value was extracted. Confirm means the document really has none; Reject means it has one that was not found (Correct gives it).";

/** The review list's reading of a document: "Reviewed" once every field in review is decided,
 * although the stored status stays `needs_review` (ananya's PR 5 review). */
function reviewStatus(status: string, inReview: number, decided: number): string {
  if (status === "needs_review" && inReview > 0 && decided === inReview) return "Reviewed: every field in review decided";
  return DOCUMENT_STATUS_WORDS[status] ?? status;
}

function deriveDetail(state: DashboardState): DetailView | null {
  const detail = state.detail;
  if (detail === null) return null;
  const me = state.me;
  const item = detail.item;
  const mine = item !== null && item.status === "claimed" && item.claimedBy !== null && item.claimedBy === me?.staffId;
  const times: string[] = [];
  if (item !== null) {
    times.push(`Created ${formatTime(item.createdAt)}`);
    if (item.pressedAt !== null) times.push(`"Talk to a person" pressed ${formatTime(item.pressedAt)}`);
    if (item.raisedAt !== null) times.push(`Raised ${formatTime(item.raisedAt)}`);
    if (item.claimedAt !== null) times.push(`Claimed ${formatTime(item.claimedAt)}`);
    if (item.resolvedAt !== null) times.push(`Resolved ${formatTime(item.resolvedAt)}`);
    times.push(`Expires ${formatTime(item.expiresAt)}`);
  }
  return {
    id: detail.id,
    loading: detail.loading,
    error: detail.error,
    notice: detail.notice,
    changed: detail.changed,
    item:
      item === null
        ? null
        : {
            heading: itemView(item, me, null),
            origin: ORIGIN_WORDS[item.origin] ?? item.origin,
            intent: intentWords(item.intent),
            count: plural(item.count, "hand-off", "hand-offs"),
            uiLanguage: item.uiLanguage,
            times,
            traceId: item.traceId,
            message: item.messageMasked,
            guidance: item.guidanceShown,
            actions: item.actions.map((action) => ({
              tool: toolWords(action.tool),
              state: ACTION_STATE_WORDS[action.state],
              summary: action.summary,
              failure: action.failureReason === null ? null : failureWords(action.failureReason),
              result: action.result === null ? [] : Object.entries(action.result).map(([key, value]) => `${key}: ${value}`),
              times: [
                `Proposed ${formatTime(action.createdAt)}`,
                `Expires ${formatTime(action.expiresAt)}`,
                ...(action.confirmedAt === null ? [] : [`Confirmed ${formatTime(action.confirmedAt)}`]),
                ...(action.finishedAt === null ? [] : [`Finished ${formatTime(action.finishedAt)}`]),
              ],
            })),
            resolvedLabel: item.staffLabel === null ? null : LABEL_WORDS[item.staffLabel],
            reply: item.reply,
          },
    closeEnabled: detail.busy === null,
    canClaim: item !== null && item.status === "open",
    canResolve: mine,
    resolveEnabled: detail.busy === null && !detail.loading,
    changedSeq: detail.changedSeq,
    showLabel: mine && item !== null && item.takesLabel,
    showReply: mine && item !== null && item.takesReply,
    label: detail.label,
    reply: detail.reply,
    replyCount: `${codePoints(detail.reply)} of ${REPLY_MAX.toLocaleString("en-US")} characters`,
    problems: detail.problems,
    busy: detail.busy,
    copied: detail.copied,
    noLabelNote:
      mine && item !== null && !item.takesLabel
        ? "No label: this hand-off was not a decision the assistant made (a system fallback or the customer's button)."
        : null,
    noReplyNote:
      mine && item !== null && !item.takesReply
        ? "No reply: the customer's chat is not waiting for one (an urgent or safety hand-off tells them not to wait)."
        : null,
  };
}

function decisionText(decision: CurrentDecision, me: StaffMe | null): string {
  const who = decision.decidedBy === me?.staffId ? "by you" : "by another staff member";
  const what = { confirmed: "Confirmed", corrected: "Corrected", rejected: "Rejected" }[decision.decision];
  return `${what} ${who}, ${formatTime(decision.decidedAt)}`;
}

function deriveExtraction(extraction: ExtractionState | null, me: StaffMe | null): ExtractionView | null {
  if (extraction === null) return null;
  const item = extraction.item;
  const inReview = item === null ? 0 : item.fields.filter((field) => field.status === "review").length;
  const decided = item === null ? 0 : item.fields.filter((field) => field.status === "review" && field.decision !== null).length;
  return {
    id: extraction.id,
    loading: extraction.loading,
    error: extraction.error,
    notice: extraction.notice,
    busy: extraction.busyField !== null,
    item:
      item === null
        ? null
        : {
            kind: item.kind,
            status:
              item.status === "needs_review"
                ? `Stored status: needs review · ${decided} of ${plural(inReview, "field", "fields")} in review decided`
                : (DOCUMENT_STATUS_WORDS[item.status] ?? item.status),
            meta: [
              `${plural(item.pages, "page", "pages")}`,
              `Template version ${item.templateVersion}`,
              `Created ${formatTime(item.createdAt)}`,
              `Expires ${formatTime(item.expiresAt)}`,
              ...(item.failure === null ? [] : [`Failure: ${extractionReasonWords(item.failure)}`]),
            ],
            imagePages:
              item.imagePages.length === 0
                ? null
                : `Pages with images (text on them may be unseen): ${item.imagePages.join(", ")}`,
            fields: item.fields.map((field) => {
              const value = shown(field.value, "value", "Contains", " Confirming keeps it; correct the field to remove it.");
              const span = shown(field.span, "text", "The quote contains", "");
              const current = shown(
                field.decision?.decision === "corrected" ? field.decision.value : null,
                "value",
                "The corrected value contains",
                "",
              );
              return {
              field: field.field,
              status: FIELD_STATUS_ORDER[field.status],
              inReview: field.status === "review",
              level: levelText(field.level),
              reasons: field.reasons.map(extractionReasonWords),
              value: value.text,
              valueHidden: value.note,
              noValueHelp: field.value === null ? NO_VALUE_HELP : null,
              span: span.text,
              spanHidden: span.note,
              page: field.page === null ? "No page" : `Page ${field.page}`,
              decisions: plural(field.decisions, "decision", "decisions"),
              current: field.decision === null ? null : decisionText(field.decision, me),
              currentValue: current.text,
              currentValueHidden: current.note,
              canConfirm: field.status === "review",
              canWithdraw: field.decision !== null,
              draft: extraction.drafts[field.field] ?? emptyDraft(),
              busy: extraction.busyField === field.field,
              anyBusy: extraction.busyField !== null,
              };
            }),
          },
  };
}

export function deriveView(state: DashboardState): DashboardView {
  const queue = state.queue;
  const selected = state.detail?.id ?? null;
  const summaryParts: string[] = [];
  if (queue.loaded) summaryParts.push(`${plural(queue.items.length, "hand-off", "hand-offs")} shown`);
  if (queue.urgentOpen !== null && queue.unscreenedOpen !== null) {
    summaryParts.push(countsText({ urgent: queue.urgentOpen, unscreened: queue.unscreenedOpen }));
  }
  const review = state.review;
  const counts =
    queue.urgentOpen === null || queue.unscreenedOpen === null ? null : { urgent: queue.urgentOpen, unscreened: queue.unscreenedOpen };
  const unrefreshed = queue.unrefreshed;
  return {
    phase: state.phase,
    signedOut: state.signedOut,
    startProblem:
      state.phase === "unavailable" && state.startProblem !== null
        ? startProblem(state.startProblem.reason, POLL_INTERVAL_MS / 1000)
        : null,
    startProblemSeq: state.startProblem?.seq ?? 0,
    me:
      state.me === null
        ? null
        : { name: state.me.displayName, role: state.me.role === "admin" ? "Admin" : "Reviewer", business: state.me.businessId },
    metricsLink: state.me?.role === "admin",
    section: state.section,
    queue: {
      status: queue.status,
      system: queue.system,
      items: queue.items.map((item) => {
        const group = queue.groups[item.id];
        return {
          ...itemView(item, state.me, selected),
          group: groupLine(item, group !== undefined),
          members: group === undefined ? null : membersView(group, state.me, selected),
        };
      }),
      summary: summaryParts.length > 0 ? summaryParts.join(" · ") : null,
      urgentOpen: queue.urgentOpen,
      unscreenedOpen: queue.unscreenedOpen,
      loading: queue.loading === "first",
      loadingMore: queue.loading === "more",
      canLoadMore: queue.nextCursor !== null && queue.loading === null,
      showLoadMore: queue.nextCursor !== null || queue.loading === "more",
      openEnabled: state.detail?.busy == null,
      error: queue.error,
      note: queue.note,
      stale: queue.stale && !queue.skipped,
      skipped: queue.skipped ? PAGING_SKIPPED : null,
      pastFirstPage: beyondText(
        {
          urgent: queue.pastFirstPage.filter((mark) => mark.rank === 0).length,
          unscreened: queue.pastFirstPage.filter((mark) => mark.rank === 1).length,
        },
        "note",
      ),
      empty: queue.loaded && queue.items.length === 0,
      orderNote: queue.arrivalEpisode
        ? { kind: "arrival", text: ARRIVAL_BANNER }
        : queue.fairAgain
          ? { kind: "fair", text: FAIR_AGAIN_NOTE }
          : null,
    },
    queueStatus: {
      counts: countsLine(counts, unrefreshed !== null, queue.urgentGroups),
      problem: unrefreshed === null ? null : queueProblem(counts !== null, unrefreshed.reason),
      problemSeq: unrefreshed?.seq ?? 0,
      burst: burstLine(queue.urgentRecent, URGENT_RECENT_LINE, unrefreshed !== null),
    },
    detail: deriveDetail(state),
    review: {
      status: review.status,
      items: review.items.map((item) => ({
        id: item.id,
        kind: item.kind,
        status: reviewStatus(item.status, item.inReview, item.decided),
        counts:
          `${plural(item.inReview, "field", "fields")} in review of ${item.fields}, ` +
          `${item.decided} decided`,
        meta: `${plural(item.pages, "page", "pages")} · created ${formatTime(item.createdAt)}`,
      })),
      loading: review.loading === "first",
      loadingMore: review.loading === "more",
      canLoadMore: review.nextCursor !== null && review.loading === null,
      showLoadMore: review.nextCursor !== null || review.loading === "more",
      openEnabled: state.extraction?.busyField == null,
      error: review.error,
      empty: review.loaded && review.items.length === 0,
    },
    extraction: deriveExtraction(state.extraction, state.me),
    announcements: state.announcements,
    loggingOut: state.loggingOut,
    logoutError: state.logoutError,
  };
}

export { LABEL_WORDS };
export { LABEL_DEFINITION } from "./words.ts";
