/**
 * The dashboard's state (M8 PR 5): plain data, replaced (never mutated) on every change, so the
 * view is a pure function of it (`view.ts`). No secret is ever here: the staff session is an
 * HttpOnly cookie the page cannot read (S5, S18).
 */

import type { QueueQuery, ReviewFilter, StatusFilter, SystemFilter } from "../api/routes.ts";
import type {
  ExtractionDetail,
  HandoffDetail,
  QueueItem,
  ReviewItem,
  StaffLabel,
  StaffMe,
} from "../api/types.ts";

export type Section = "queue" | "review";
export type SignedOut = "not_signed_in" | "expired" | "logged_out";

export interface QueueState {
  status: StatusFilter;
  system: SystemFilter;
  items: QueueItem[];
  nextCursor: string | null;
  /** Pages shown (1 after a first-page load; each "Load more" adds one). */
  pages: number;
  /** The business's urgent hand-offs not resolved, as last read (null: not read yet). */
  urgentOpen: number | null;
  /** Its unscreened hand-offs below urgent not resolved, as last read (null: not read yet). Read
   * with `urgentOpen` from the same page, so both are null or neither. */
  unscreenedOpen: number | null;
  loading: "first" | "more" | null;
  /** The last problem reading a further page, or the note after a refused cursor (the list shown
   * stays the last one read). A first page that cannot be read is `unrefreshed`, shown outside
   * the sections. */
  error: string | null;
  /** The last read of the first page failed (zara's PR 5 review, Z1): the counts and the title
   * are as last read, and no new urgent or unscreened hand-off can be announced until a first
   * page is read again. `reason` is fixed words (the controller's `readProblem`); `seq` changes
   * when the problem is to be said again (a member's own reload), never on a poll that fails
   * again. null after a first page is read. Kept across a filter change, like the counts. */
  unrefreshed: { reason: string; seq: number } | null;
  /** A refresh saw changes while more than one page is shown: offer a reload from page 1. */
  stale: boolean;
  /** The (id, count) keys and ranks of news announced as past the first page (M9 PR 6b, sofia's
   * review): shown as a visible note beside "Load more hand-offs" until an applied page shows
   * the item, or its mark leaves the marks (resolved, merged again, or pushed past the cap). Kept
   * across a filter change, like the counts: no filter hides such an item. */
  pastFirstPage: PastMark[];
  /** The first page has been read at least once. */
  loaded: boolean;
}

/** One mark announced as past the first page: its (id, count) key and its rank. */
export interface PastMark {
  key: string;
  rank: 0 | 1;
}

export interface DetailState {
  id: string;
  item: HandoffDetail | null;
  loading: boolean;
  busy: "claim" | "resolve" | null;
  /** The last problem (a refusal named in text, or a request that failed). */
  error: string | null;
  /** The last thing that happened (claimed, resolved). */
  notice: string | null;
  /** A queue refresh saw this hand-off with another count, priority or status. */
  changed: boolean;
  label: StaffLabel | null;
  reply: string;
  /** The hand-off was read again with a new count while a reply was drafted: the next Resolve
   * asks the member to check the reply against the new message first (zara's PR 5 review). */
  replyCheck: boolean;
  /** Bumped when a reload shows a new version of the open hand-off (a new count): the page moves
   * focus to the customer's message, so the member reads what changed (zara's PR 5 review). */
  changedSeq: number;
  /** The resolve form's problems, found before sending (each names its control). */
  problems: string[];
  copied: "copied" | "failed" | null;
}

export interface ReviewState {
  status: ReviewFilter;
  items: ReviewItem[];
  nextCursor: string | null;
  loading: "first" | "more" | null;
  error: string | null;
  loaded: boolean;
}

export interface FieldDraft {
  /** The correction box is open. */
  correcting: boolean;
  value: string;
  problems: string[];
  /** The server's last refusal for this field, in text. */
  error: string | null;
}

export interface ExtractionState {
  id: string;
  item: ExtractionDetail | null;
  loading: boolean;
  error: string | null;
  notice: string | null;
  /** The field whose decision is in flight (one at a time). */
  busyField: string | null;
  drafts: Readonly<Record<string, FieldDraft>>;
}

export interface Announcements {
  /** `aria-live="assertive"`: a new urgent or unscreened hand-off, with priority and counts only
   * (S18). Each announcement carries its own number (`urgentSeq`), so two in a row never read the
   * same and the region always changes (zara's PR 5 review); emptied when either count changes
   * without news (it fell), since the text carries both counts. Screen-reader only: what is
   * seen is the counts line drawn from the current counts (`view.ts`, zara's Z3). */
  urgent: string;
  /** How many such announcements this session has made. */
  urgentSeq: number;
  /** `role="status"`: what just happened (loaded, claimed, resolved, saved): fixed words, counts
   * and, for a decision, the field's configured name (`POLITE_ALPHABET`). */
  polite: string;
}

export interface DashboardState {
  phase: "loading" | "ready" | "signed_out" | "unavailable";
  signedOut: SignedOut | null;
  /** Who is signed in could not be read (phase `unavailable`): the queue cannot be loaded, so no
   * urgent or unscreened hand-off can be shown or announced (the pre-ship review). `reason` is
   * fixed words (the controller's `readProblem`); `seq` changes when the problem is to be said
   * again (a member's own Try again), never on an automatic retry that fails again. */
  startProblem: { reason: string; seq: number } | null;
  me: StaffMe | null;
  section: Section;
  queue: QueueState;
  detail: DetailState | null;
  review: ReviewState;
  extraction: ExtractionState | null;
  announcements: Announcements;
  loggingOut: boolean;
  logoutError: string | null;
}

export function emptyQueue(status: StatusFilter = "working", system: SystemFilter = "all"): QueueState {
  return {
    status,
    system,
    items: [],
    nextCursor: null,
    pages: 0,
    urgentOpen: null,
    unscreenedOpen: null,
    loading: null,
    error: null,
    unrefreshed: null,
    stale: false,
    pastFirstPage: [],
    loaded: false,
  };
}

export function emptyReview(status: ReviewFilter = "needs_review"): ReviewState {
  return { status, items: [], nextCursor: null, loading: null, error: null, loaded: false };
}

export function emptyDetail(id: string): DetailState {
  return {
    id,
    item: null,
    loading: true,
    busy: null,
    error: null,
    notice: null,
    changed: false,
    label: null,
    reply: "",
    replyCheck: false,
    changedSeq: 0,
    problems: [],
    copied: null,
  };
}

export function emptyExtraction(id: string): ExtractionState {
  return { id, item: null, loading: true, error: null, notice: null, busyField: null, drafts: {} };
}

export function emptyDraft(): FieldDraft {
  return { correcting: false, value: "", problems: [], error: null };
}

export function initialState(): DashboardState {
  return {
    phase: "loading",
    signedOut: null,
    startProblem: null,
    me: null,
    section: "queue",
    queue: emptyQueue(),
    detail: null,
    review: emptyReview(),
    extraction: null,
    announcements: { urgent: "", urgentSeq: 0, polite: "" },
    loggingOut: false,
    logoutError: null,
  };
}

/** The signed-out view keeps nothing from the session: no item, no text, no name (S18). */
export function signedOutState(reason: SignedOut): DashboardState {
  return { ...initialState(), phase: "signed_out", signedOut: reason };
}

export function queueQueryOf(queue: QueueState, cursor: string | null): QueueQuery {
  return { status: queue.status, system: queue.system, cursor };
}
