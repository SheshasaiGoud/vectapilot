/**
 * The staff dashboard's controller (M8 PR 5): every request the dashboard makes and every state
 * it shows. No React and no browser globals: `fetch`, timers, the title and the clipboard are
 * passed in (`ui/browser.ts`), so `node --test` drives the same code with fakes.
 *
 * The rules it keeps (the plan's PR 3 and PR 5, S5, S18, S19, P7):
 * - **The queue is the server's** (PR 3, m8/staff-unscreened): urgent, then unscreened below
 *   urgent, high, normal, then oldest; the filters go to the server, which never hides an urgent
 *   or unscreened item that is not resolved. The dashboard never filters, sorts or drops an item
 *   itself, and a page it cannot read is not shown in part (`api/parse.ts`).
 * - **Urgent first, out loud** (zara's PR 3 review, S18): every page carries `urgent_open` and
 *   `unscreened_open`, the business's urgent and unscreened-below-urgent hand-offs not resolved,
 *   whatever the cursor and filters, and `ahead_marks` (M9 PR 6b), the (id, count, rank) of each
 *   of them, read in the same snapshot. When either count rises, or a mark or an item of rank 0
 *   or 1 on the first page has an (id, count) the dashboard has not seen (one resolved while
 *   another arrived, a merge, or a row raised), wherever it is in the queue, the queue is
 *   reloaded from its first page and one numbered
 *   `aria-live="assertive"` announcement says which; the tab's title counts both. Both carry
 *   fixed words and counts only (`announce.ts`). The assertive region is screen-reader only; what
 *   is seen is a counts line drawn from the counts last read, outside the sections (zara's Z3).
 *   A first load that names either count says it in the polite region too (Z4).
 * - **A queue that cannot be read is said, everywhere** (zara's Z1): while the first page fails
 *   (a poll, a reload, a filter), the title shows "(queue not refreshed)" in place of the counts,
 *   the counts line reads "As last read", and an alert outside the sections says that new urgent
 *   or unscreened hand-offs cannot be announced until it is read: once when polls start failing,
 *   again only on a member's own reload. The counts are kept, so a rise during the outage is
 *   announced on the first good read.
 * - **Z5, closed by the marks up to 100** (M9 PR 6b): when page 1 is all urgent items, an
 *   unscreened item beyond it that is resolved while another arrives leaves both counts and page
 *   1 as they were; the new item's mark is what is announced, with how many are "past the first
 *   page: use Load more hand-offs to reach it" when the reloaded first page does not show them.
 *   The same words are a visible note beside "Load more hand-offs" (not a live region) until an
 *   applied page shows the item or its mark leaves the marks (sofia's review), so a sighted
 *   member is told too. A Load more answer with a mark not seen is dropped and page 1 read again
 *   (as a count rise), and a mark is counted as seen only once its page is applied, so that news
 *   is announced once, up to 100 marks.
 * - **Known gaps of the marks** (zara's and sofia's PR 6b reviews; each errs towards saying
 *   more, except the first): past 100 marks (more than 100 urgent and unscreened hand-offs not
 *   resolved) the rest are checked by the counts and page 1 alone, as in M8, so beyond the cap
 *   (1) a resolve and an arrival together are missed until a count moves or the item enters the
 *   marks, and (2) an item first counted beyond the cap is announced a second time when it
 *   enters the marks (an older one resolved). (3) Each unseen mark reloads from the first page:
 *   with more than 50 urgent and unscreened hand-offs and customers writing often, every merge
 *   into any of them takes a member reading page 2 back to page 1 and drops a Load more answer in
 *   flight, so the alert's own "use Load more" can be undone again and again (before PR 6b only
 *   merges on page 1 did this). Keeping the pages and marking them stale instead is shesha's
 *   call (it would reverse M8's reload policy).
 * - **A dashboard that cannot start is said too** (the pre-ship review): while `GET /v1/staff/me`
 *   fails, the title reads "(queue not loaded)" (as while it starts), the alert says that urgent
 *   or unscreened hand-offs cannot be shown or announced, and the read is tried again on the poll
 *   interval, one request at a time, until it succeeds or answers 401 (once when it starts
 *   failing; again only on a member's own Try again).
 * - **Polling** (P7): the first page again every 10 s while the dashboard is open and signed in.
 *   With more than one page shown, a change offers "Reload from the first page" instead of
 *   replacing pages under the reader (urgent or unscreened news reloads anyway).
 * - **Keyset paging** with the API's opaque cursor; a cursor the server refuses (422) reloads from
 *   the first page.
 * - **Resolve what was read** (zara's PR 3 review): resolve sends `seen_count`, the count the
 *   member read; a 409 `handoff_changed` reloads the hand-off and says why. A label is sent only
 *   where `takes_label`, a reply only where `takes_reply`.
 * - **Session expiry** (S5): any 401 signs out and clears every item, text and name from the
 *   state before the next render; a result that arrives later is dropped.
 * - **Flood grouping** (ledger N5): the server orders each rank by network (`fair`), so a
 *   network's later items sort behind every newer network's first. A network's first item with
 *   others behind it offers "Show all n" (`toggleGroup`), which lists that network's hand-offs in
 *   place (`?group_of=<id>`, a hard requirement: during a flood it is what reaches them). A group
 *   read changes neither the counts nor the marks: the queue's own reads and the 10 s poll keep
 *   announcing news. After every applied page (a load or a poll), an open group whose item shows
 *   another size, or one of whose listed members the page shows changed, is read again quietly
 *   (zara's N5 UI review, B2); a member's own Refresh, claim or resolve reads every open group
 *   again. No group action: claim and resolve stay per item (Q-N5-4 (a)).
 * - **The order can change** (N5's cost redesign): a page past the server's budget is in arrival
 *   order. Below the marks' cap (every urgent and unscreened hand-off marked) the order changes
 *   nothing about the marks, so an unseen one is news as always (zara's N5 UI review, B1). At the
 *   cap, the first read in an order the dashboard has not read since sign-in brings other items'
 *   marks: they are its baseline, never news (zara's re-review N6), and only a count that rose is
 *   news; later reads in either order compare with everything seen (shesha 2026-12-21, S1).
 *   Known gap: one swap (a resolve and an arrival, counts equal) per order per dashboard life,
 *   in the first capped read in that order, is not announced. The banner shows from any read in
 *   arrival order until `FAIR_STREAK` fair reads in a row with no arrival page shown, and is said
 *   once per such episode; its end is said once too.
 * - **Paging** (zara N1; shesha 2026-12-21, S2): the member's own resolve moves that network's
 *   later hand-offs one place earlier, so on a walk in the fair order the next "Load more" reads
 *   the first page again (`restart`) and a Load more answer read across the resolve is dropped
 *   for the first page. Someone else's resolve or an expiry (a count that fell) keeps the pages
 *   and offers "Reload from the first page" (`skipped`): one moved hand-off may be skipped, which
 *   page 1 and its network's Show all still reach. A walk in arrival order never restarts (its
 *   keyset does not move). Appending keeps each id once (a fair cursor read in arrival order
 *   repeats items, never skips one). The notes are seen and said politely, never alerts (S3).
 */

import { request } from "../api/client.ts";
import type { FetchLike, HttpResult, Timers } from "../api/client.ts";
import {
  isDecision,
  parseDetail,
  parseErrorCode,
  parseExtraction,
  parseMe,
  parseProblemLocations,
  parseQueueItem,
  parseQueuePage,
  parseReviewPage,
} from "../api/parse.ts";
import { paths } from "../api/routes.ts";
import type { ReviewFilter, StatusFilter, SystemFilter } from "../api/routes.ts";
import { queueRank } from "../api/types.ts";
import type {
  Decision,
  HandoffDetail,
  QueueItem,
  QueueOrder,
  QueuePage,
  QueuePageItem,
  StaffLabel,
} from "../api/types.ts";
import {
  ARRIVAL_BANNER,
  BASE_TITLE,
  FAIR_AGAIN_NOTE,
  FAIR_STREAK,
  GROUP_GONE,
  NO_NEWS,
  OUT_OF_DATE,
  PAGING_SKIPPED,
  RESTARTED,
  alertAnnouncement,
  countsText,
  pageTitle,
} from "./announce.ts";
import type { QueueCounts, QueueNews } from "./announce.ts";
import {
  emptyDetail,
  emptyDraft,
  emptyExtraction,
  emptyQueue,
  emptyReview,
  initialState,
  queueQueryOf,
  signedOutState,
} from "./state.ts";
import type {
  DashboardState,
  DetailState,
  ExtractionState,
  FieldDraft,
  GroupState,
  PastMark,
  QueueState,
  Section,
} from "./state.ts";
import { correctionProblems, replyProblems } from "./validate.ts";
import { plural } from "./words.ts";

/** P7: the dashboard reads the queue's first page again every 10 s. Configuration, unmeasured. */
export const POLL_INTERVAL_MS = 10_000;
/** [proposal] The client bound for every staff call (P7 names none for the dashboard; above the
 * server's store bound, `handoff_store_timeout_seconds`, 2 s). Configuration, unmeasured. */
export const REQUEST_TIMEOUT_MS = 15_000;

export interface DashboardDeps {
  fetch: FetchLike;
  timers: Timers;
  setTitle(title: string): void;
  /** Writes `text` to the clipboard; false when the browser refused. */
  copy(text: string): Promise<boolean>;
}

const UNREADABLE = "The answer could not be read.";
const UNREACHABLE = "The server could not be reached. Check the connection and try again.";
const TIMED_OUT = "The server did not answer in time. Try again.";
const QUEUE_STORE = "Hand-offs cannot be read or changed now. Try again shortly.";
const REVIEW_STORE = "Extractions cannot be read or reviewed now. Try again shortly.";
const SESSIONS_DOWN = "Sessions cannot be checked now. Try again shortly.";
const GONE = "This hand-off is no longer available: it expired or does not exist.";

function transportProblem(result: HttpResult): string | null {
  if (result.kind === "timeout") return TIMED_OUT;
  if (result.kind === "network") return UNREACHABLE;
  return null;
}

function codeOf(result: HttpResult): string | null {
  return result.kind === "response" ? parseErrorCode(result.body) : null;
}

/** A failed queue or detail read, in text (a 401 never gets here: it signs out). */
function readProblem(result: HttpResult, storeText: string): string {
  const transport = transportProblem(result);
  if (transport !== null) return transport;
  const code = codeOf(result);
  if (code === "session_store_unavailable") return SESSIONS_DOWN;
  if (code === "handoff_store_unavailable" || code === "extraction_store_unavailable") return storeText;
  // S5's same-origin check, not the role (ananya's PR 5 review): a reload sends the page's Origin.
  if (code === "cross_site_refused") return "The request was refused as cross-site. Reload the page.";
  if (result.kind === "response" && result.status === 403) {
    return "Your staff role may not use this. Ask the owner.";
  }
  return UNREADABLE;
}

/** A closed 422's problem locations name only `["body", field]` (noah's PR 5 review): anything
 * else (`label`, `seen_count`, an unknown key) means this page and the server disagree on the
 * request's shape, which no edit by the member can fix. */
function onlyBodyField(body: unknown, field: string): boolean {
  const locations = parseProblemLocations(body);
  return (
    locations !== null &&
    locations.length > 0 &&
    locations.every((loc) => loc.length === 2 && loc[0] === "body" && loc[1] === field)
  );
}

/** The counts last read (null before the first page: the baseline). */
function countsOf(queue: QueueState): QueueCounts | null {
  return queue.urgentOpen === null || queue.unscreenedOpen === null
    ? null
    : { urgent: queue.urgentOpen, unscreened: queue.unscreenedOpen };
}

function pageCounts(page: QueuePage): QueueCounts {
  return { urgent: page.urgentOpen, unscreened: page.unscreenedOpen };
}

/** An item "ahead" (rank 0 or 1), or its mark, as it was seen: a raise or a merge changes its
 * `count`. */
function seenKey(item: { id: string; count: number }): string {
  return `${item.id}:${item.count}`;
}

/** What a page brings (`#news`), the (id, count) keys it shows, committed as seen only when the
 * page is applied (`#commitSeen`), and the news among them that the first page does not show. */
interface PageNews {
  news: QueueNews;
  seen: string[];
  beyond: PastMark[];
}

/** The visible note's marks once a page is applied (sofia's PR 6b review): those announced past
 * the first page before and now, while the page's marks still hold their (id, count) and no item
 * shown does. */
function keepPastFirstPage(
  before: readonly PastMark[],
  added: readonly PastMark[],
  page: QueuePage,
  items: readonly QueueItem[],
): PastMark[] {
  const marked = new Set(page.aheadMarks.map(seenKey));
  const shown = new Set(items.filter((item) => item.status !== "resolved").map(seenKey));
  const kept = new Map<string, PastMark>();
  for (const mark of [...before, ...added]) {
    if (marked.has(mark.key) && !shown.has(mark.key)) kept.set(mark.key, mark);
  }
  return [...kept.values()];
}

function sameItems(a: readonly QueuePageItem[], b: readonly QueuePageItem[]): boolean {
  return (
    a.length === b.length &&
    a.every((item, index) => {
      const other = b[index];
      return (
        item.id === other.id &&
        item.count === other.count &&
        item.priority === other.priority &&
        item.status === other.status &&
        item.claimedBy === other.claimedBy &&
        // Ledger N5: "n - 1 more" and "k of n" are read from these, so a change offers a reload.
        item.groupPosition === other.groupPosition &&
        item.groupSize === other.groupSize
      );
    })
  );
}

/** Appends a page's items to those shown, each id once (zara N1): a fair page's cursor read in
 * arrival order restarts its rank and repeats items, and a raise can move an item onto a later
 * page. The first occurrence keeps its place; nothing is sorted. */
export function appendNew(shown: readonly QueuePageItem[], added: readonly QueuePageItem[]): QueuePageItem[] {
  const ids = new Set(shown.map((item) => item.id));
  return [...shown, ...added.filter((item) => !ids.has(item.id))];
}

/** A network's first unresolved item of its rank with others behind it: the item that offers
 * "Show all n" (ledger N5). Never on an arrival page (no group fields). */
export function isGroupFirst(item: QueuePageItem): boolean {
  return item.status !== "resolved" && item.groupPosition === 1 && item.groupSize !== null && item.groupSize > 1;
}

/** The open groups whose item is still shown and still its network's first with others behind
 * it; the same object when none closed (no needless render). */
function keepGroups(groups: Readonly<Record<string, GroupState>>, items: readonly QueuePageItem[]): Readonly<Record<string, GroupState>> {
  const anchors = new Set(items.filter(isGroupFirst).map((item) => item.id));
  const kept = Object.entries(groups).filter(([anchor]) => anchors.has(anchor));
  return kept.length === Object.keys(groups).length ? groups : Object.fromEntries(kept);
}

/** Either count fell since the last read (zara N1): a resolve or an expiry may have moved a
 * hand-off before a cursor read earlier. */
function countsFell(before: QueueCounts | null, page: QueuePage): boolean {
  return before !== null && (page.urgentOpen < before.urgent || page.unscreenedOpen < before.unscreened);
}

/** A cursor of a walk in the fair order: its position is not 0 (the API gives 0 exactly on a page
 * in arrival order, whose keyset a resolve never moves: shesha 2026-12-21, S2). */
export function fairCursor(cursor: string | null): boolean {
  return cursor !== null && cursor.split(".")[2] !== "0";
}

/** Every urgent and unscreened hand-off not resolved is marked (below `AHEAD_MAX`): then the
 * order changes nothing about which are marked (zara's N5 UI review, B1). */
export function marksComplete(page: QueuePage): boolean {
  return page.aheadMarks.length === page.urgentOpen + page.unscreenedOpen;
}

type OrderFields = Pick<QueueState, "order" | "arrivalEpisode" | "fairStreak" | "arrivalShown" | "fairAgain">;

/** The order's state after an applied read (shesha 2026-12-21, S1, and zara's N5 UI review, N1):
 * `shown` says what the read did to the list (`replace`d it, was `append`ed, or was `kept` out of
 * it: a poll while more than one page is shown). `said`: the banner when an episode starts, the
 * "grouped again" note when one ends, else null. */
export function orderStep(
  now: QueueState,
  page: QueuePage,
  shown: "replace" | "append" | "kept",
): { fields: OrderFields; said: string | null } {
  const arrival = page.order === "arrival";
  const arrivalShown = shown === "replace" ? arrival : shown === "append" ? now.arrivalShown || arrival : now.arrivalShown;
  if (arrival) {
    return {
      fields: { order: "arrival", arrivalEpisode: true, fairStreak: 0, arrivalShown, fairAgain: false },
      said: now.arrivalEpisode ? null : ARRIVAL_BANNER,
    };
  }
  if (!now.arrivalEpisode) {
    return { fields: { order: "fair", arrivalEpisode: false, fairStreak: 0, arrivalShown, fairAgain: now.fairAgain }, said: null };
  }
  const fairStreak = now.fairStreak + 1;
  if (fairStreak >= FAIR_STREAK && !arrivalShown) {
    return { fields: { order: "fair", arrivalEpisode: false, fairStreak: 0, arrivalShown, fairAgain: true }, said: FAIR_AGAIN_NOTE };
  }
  return { fields: { order: "fair", arrivalEpisode: true, fairStreak, arrivalShown, fairAgain: false }, said: null };
}

/** Texts said together in the polite region (null parts left out). */
function joined(...parts: (string | null)[]): string | null {
  const said = parts.filter((part): part is string => part !== null);
  return said.length > 0 ? said.join(" ") : null;
}

/** An open group the page shows changed since its last read (zara's N5 UI review, B2): its item
 * with another size (a member arrived, or one was resolved or merged), or a listed member with
 * another count, status, claim or priority. Not while it loads (a read in flight is newer than
 * its last one: the next page compares again) or after a problem (the member reopens it). */
export function groupOutdated(group: GroupState, items: readonly QueuePageItem[]): boolean {
  if (!group.loaded || group.loading !== null || group.error !== null) return false;
  const anchor = items.find((item) => item.id === group.anchor);
  if (anchor?.groupSize != null && group.sizeAt !== null && anchor.groupSize !== group.sizeAt) return true;
  const listed = new Map(group.items.map((item) => [item.id, item]));
  return items.some((item) => {
    const member = listed.get(item.id);
    return (
      member !== undefined &&
      (member.count !== item.count ||
        member.status !== item.status ||
        member.claimedBy !== item.claimedBy ||
        member.priority !== item.priority)
    );
  });
}

/** The network's size as a group's first page gives it: its item's own size in the fair order,
 * else every member when one page listed them all, else unknown. */
function groupSizeOf(anchor: string, page: QueuePage): number | null {
  return page.items.find((item) => item.id === anchor)?.groupSize ?? (page.nextCursor === null ? page.items.length : null);
}

function emptyGroup(anchor: string): GroupState {
  return { anchor, items: [], nextCursor: null, loading: null, error: null, loaded: false, order: null, sizeAt: null };
}

export class DashboardController {
  readonly #deps: DashboardDeps;
  #state: DashboardState = initialState();
  readonly #listeners = new Set<() => void>();
  /** Bumped on sign-out: a result that arrives later belongs to a cleared view and is dropped. */
  #epoch = 0;
  #lifetime = new AbortController();
  #poller: unknown = null;
  #pollInFlight = false;
  /** The next automatic read of who is signed in while the dashboard cannot start. */
  #startRetry: unknown = null;
  /** Numbers each read of who is signed in: an older answer never replaces a newer one. */
  #meSeq = 0;
  /** Items of rank 0 or 1 seen, by (id, count), on a page or as a mark (M9 PR 6b), so a new one
   * is announced even when no count rose (one resolved while another arrived, or a row raised:
   * m8/staff-unscreened), wherever it is in the queue. */
  #seenAhead = new Set<string>();
  /** The orders whose marks have been committed since sign-in (shesha 2026-12-21, S1): the first
   * capped read in a new order is its baseline, later ones compare with everything seen. */
  #ordersRead = new Set<QueueOrder>();
  /** Numbers the queue problems said (zara's Z1): a new number is said again. */
  #problemSeq = 0;
  #queueSeq = 0;
  #reviewSeq = 0;
  #detailSeq = 0;
  #extractionSeq = 0;
  /** Bumped by every resolve (zara N1): a read that started before the last bump may hold a
   * cursor that skips a hand-off moved earlier. A count that fell is caught by comparing counts. */
  #restartSeq = 0;
  /** Numbers each group read; the latest per group (by the item it was opened from) wins, and a
   * closed group's read in flight is dropped. */
  #groupSeq = 0;
  #groupSeqs = new Map<string, number>();
  #title = "";

  constructor(deps: DashboardDeps) {
    this.#deps = deps;
  }

  // ── Store protocol (useSyncExternalStore) ─────────────────────────────────────────────────

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  getSnapshot = (): DashboardState => this.#state;

  #set(next: DashboardState): void {
    this.#state = next;
    this.#syncTitle();
    for (const listener of this.#listeners) listener();
  }

  /** The tab's title: the counts once the queue is read; "(queue not loaded)" before (while the
   * dashboard starts, cannot read who is signed in, or has not read a first page yet) and
   * "(queue not refreshed)" while page 1 fails (Z1); plain once signed out (nothing of the session). */
  #syncTitle(): void {
    const state = this.#state;
    let title: string;
    if (state.phase === "signed_out") title = BASE_TITLE;
    else if (state.phase !== "ready") title = pageTitle(null, true);
    else {
      const counts = countsOf(state.queue);
      title = pageTitle(counts, counts === null || state.queue.unrefreshed !== null);
    }
    if (title !== this.#title) {
      this.#title = title;
      this.#deps.setTitle(title);
    }
  }

  #patch(change: Partial<DashboardState>): void {
    this.#set({ ...this.#state, ...change });
  }

  #say(polite: string): void {
    this.#patch({ announcements: { ...this.#state.announcements, polite } });
  }

  /** `poll`: a request no member made (M10 PR 9), which only checks the idle window. */
  async #call(
    method: "GET" | "POST",
    path: string,
    body?: unknown,
    poll = false,
  ): Promise<{ result: HttpResult; current: boolean }> {
    const epoch = this.#epoch;
    const result = await request(this.#deps.fetch, this.#deps.timers, {
      method,
      path,
      body,
      timeoutMs: REQUEST_TIMEOUT_MS,
      signal: this.#lifetime.signal,
      poll,
    });
    const current = epoch === this.#epoch && result.kind !== "aborted";
    if (current && result.kind === "response" && result.status === 401) {
      // Before the dashboard was ready (starting, or retrying who is signed in), nobody was.
      this.#signOut(this.#state.phase === "ready" ? "expired" : "not_signed_in");
      return { result, current: false };
    }
    return { result, current };
  }

  /** Clears everything the session showed (S18) and stops every timer and request. */
  #signOut(reason: "not_signed_in" | "expired" | "logged_out"): void {
    this.#epoch += 1;
    this.#lifetime.abort();
    this.#lifetime = new AbortController();
    this.#stopTimers();
    this.#seenAhead = new Set(); // defence in depth: a signed-out page needs a new login and controller
    this.#ordersRead = new Set();
    this.#groupSeqs = new Map();
    this.#set(signedOutState(reason));
  }

  // ── Lifecycle ─────────────────────────────────────────────────────────────────────────────

  start(): void {
    this.#lifetime = new AbortController(); // a fresh one after a dispose (React's dev remount)
    this.#syncTitle(); // "(queue not loaded)" from the start, never a title that looks normal
    void this.#loadMe("member");
  }

  dispose(): void {
    this.#epoch += 1;
    this.#lifetime.abort();
    this.#stopTimers();
  }

  /** The member's own Try again: read now (the automatic retry waits for the next interval). */
  retryStart(): void {
    if (this.#state.phase !== "unavailable") return;
    this.#stopStartRetry();
    this.#set(initialState());
    void this.#loadMe("member");
  }

  /** Who is signed in, then the queue. `auto`: the automatic retry while the dashboard cannot
   * start, which keeps the problem as it was said (no new alert every 10 s, as Z1's polls). */
  async #loadMe(how: "member" | "auto"): Promise<void> {
    const seq = ++this.#meSeq;
    // The automatic retry is no member's request: it only checks the idle window (M10 PR 9).
    const { result, current } = await this.#call("GET", paths.me(), undefined, how === "auto");
    if (!current || seq !== this.#meSeq) return; // a 401 signed out; a newer read is out
    const me = result.kind === "response" && result.status === 200 ? parseMe(result.body) : null;
    if (me === null) {
      const kept = how === "auto" ? this.#state.startProblem : null;
      const startProblem = kept ?? { reason: readProblem(result, SESSIONS_DOWN), seq: ++this.#problemSeq };
      this.#patch({ phase: "unavailable", startProblem });
      this.#scheduleStartRetry();
      return;
    }
    this.#stopStartRetry();
    this.#patch({ phase: "ready", me, startProblem: null });
    this.#startPolling();
    // After the automatic retry, the first page is no member's request either (M10 PR 9).
    await this.#loadQueue("first", { poll: how === "auto" });
  }

  /** One automatic read of who is signed in, a poll interval after the last one failed: one
   * request at a time (each bounded by the client timeout), never a tight loop. */
  #scheduleStartRetry(): void {
    this.#stopStartRetry();
    this.#startRetry = this.#deps.timers.setTimeout(() => {
      this.#startRetry = null;
      if (this.#state.phase === "unavailable") void this.#loadMe("auto");
    }, POLL_INTERVAL_MS);
  }

  #stopStartRetry(): void {
    if (this.#startRetry !== null) this.#deps.timers.clearTimeout(this.#startRetry);
    this.#startRetry = null;
  }

  #stopTimers(): void {
    this.#stopPolling();
    this.#stopStartRetry();
  }

  #startPolling(): void {
    this.#stopPolling();
    this.#poller = this.#deps.timers.setInterval(() => void this.#poll(), POLL_INTERVAL_MS);
  }

  #stopPolling(): void {
    if (this.#poller !== null) this.#deps.timers.clearInterval(this.#poller);
    this.#poller = null;
  }

  async logout(): Promise<void> {
    if (this.#state.phase !== "ready" || this.#state.loggingOut) return;
    this.#patch({ loggingOut: true, logoutError: null });
    const { result, current } = await this.#call("POST", paths.logout());
    if (!current) return; // a 401 already signed out
    if (result.kind === "response" && result.status === 204) {
      this.#signOut("logged_out");
      return;
    }
    this.#patch({
      loggingOut: false,
      logoutError: `Could not log out. ${readProblem(result, QUEUE_STORE)}`,
    });
  }

  setSection(section: Section): void {
    if (this.#state.phase !== "ready" || this.#state.section === section) return;
    this.#patch({ section });
    if (section === "review" && !this.#state.review.loaded && this.#state.review.loading === null) {
      void this.#loadReview("first");
    }
  }

  // ── The queue ─────────────────────────────────────────────────────────────────────────────

  /** What a filter change keeps: the business's counts and burst numbers, the order last read
   * and its episode, the problem and the note (no filter hides an urgent or unscreened item). */
  #kept(): Pick<
    QueueState,
    "urgentOpen" | "unscreenedOpen" | "urgentGroups" | "urgentRecent" | "order" | "arrivalEpisode" | "fairStreak" | "unrefreshed" | "pastFirstPage"
  > {
    const { urgentOpen, unscreenedOpen, urgentGroups, urgentRecent, order, arrivalEpisode, fairStreak, unrefreshed, pastFirstPage } =
      this.#state.queue;
    return { urgentOpen, unscreenedOpen, urgentGroups, urgentRecent, order, arrivalEpisode, fairStreak, unrefreshed, pastFirstPage };
  }

  setStatusFilter(status: StatusFilter): void {
    if (this.#state.phase !== "ready" || this.#state.queue.status === status) return;
    this.#patch({ queue: { ...emptyQueue(status, this.#state.queue.system), ...this.#kept() } });
    void this.#loadQueue("first");
  }

  setSystemFilter(system: SystemFilter): void {
    if (this.#state.phase !== "ready" || this.#state.queue.system === system) return;
    this.#patch({ queue: { ...emptyQueue(this.#state.queue.status, system), ...this.#kept() } });
    void this.#loadQueue("first");
  }

  /** The member's own Refresh: the first page, then every open group again (their members may
   * have been claimed or resolved). The "grouped by network again" note goes with it. */
  reloadQueue(): void {
    if (this.#state.phase !== "ready" || this.#state.queue.loading !== null) return;
    this.#patch({ queue: { ...this.#state.queue, fairAgain: false } });
    void this.#loadQueue("first", { refreshAll: true });
  }

  /** The next page, or the first page again after the member's own resolve on a walk in the fair
   * order (zara N1; shesha 2026-12-21, S2). */
  loadMore(): void {
    const queue = this.#state.queue;
    if (this.#state.phase !== "ready" || queue.loading !== null || queue.nextCursor === null) return;
    if (queue.restart && fairCursor(queue.nextCursor)) {
      void this.#restartWalk();
      return;
    }
    void this.#loadQueue("more");
  }

  /** Reads the first page instead of the next one and says why, as a note (zara N1, S3); true
   * when applied. */
  async #restartWalk({ quiet = false } = {}): Promise<boolean> {
    if (!(await this.#loadQueue("first", { quiet: true }))) return false;
    this.#patch({ queue: { ...this.#state.queue, note: RESTARTED } });
    if (!quiet) this.#say(RESTARTED);
    return true;
  }

  /** Reads a page of the queue; true when this call (or the first-page load it handed over to)
   * applied a page, so a caller says "reloaded" only when it was (the pre-ship review). */
  async #loadQueue(which: "first" | "more", { quiet = false, poll = false, refreshAll = false } = {}): Promise<boolean> {
    const queue = this.#state.queue;
    const cursor = which === "more" ? queue.nextCursor : null;
    const seq = ++this.#queueSeq;
    const restartAt = this.#restartSeq;
    this.#patch({ queue: { ...queue, loading: which, error: null, note: null } });
    const { result, current } = await this.#call("GET", paths.queue(queueQueryOf(queue, cursor)), undefined, poll);
    if (!current || seq !== this.#queueSeq) return false;
    const now = this.#state.queue;
    if (result.kind === "response" && result.status === 422 && which === "more") {
      // A cursor the server no longer takes (`invalid_cursor`, or the closed 422): start over.
      this.#patch({ queue: { ...now, loading: null } });
      // The reload failed (its problem is what is said) or a newer load replaced it: no note.
      if (!(await this.#loadQueue("first", { quiet: true }))) return false;
      this.#patch({ queue: { ...this.#state.queue, note: OUT_OF_DATE } });
      if (!quiet) this.#say(OUT_OF_DATE);
      return true;
    }
    const page = result.kind === "response" && result.status === 200 ? parseQueuePage(result.body) : null;
    if (page === null) {
      const reason = readProblem(result, QUEUE_STORE);
      if (which === "first") {
        // Said outside the sections, again each time a load fails (zara's Z1).
        this.#patch({ queue: { ...now, loading: null, unrefreshed: { reason, seq: ++this.#problemSeq } } });
      } else {
        this.#patch({ queue: { ...now, loading: null, error: `The next page could not be loaded. ${reason}` } });
      }
      return false;
    }
    const { news, seen, beyond } = this.#news(countsOf(now), page, which === "first", this.#rebaseline(page));
    const risen = news.urgent || news.unscreened;
    // zara N1 and S2: only a walk in the fair order can skip a hand-off a resolve moved. The
    // member's own resolve since this read started drops the page for the first one; a count
    // that fell otherwise (someone else, an expiry) keeps it and offers a reload.
    const fairWalk = which === "more" && fairCursor(cursor) && page.order === "fair";
    const moved = fairWalk && this.#restartSeq !== restartAt;
    const fell = fairWalk && countsFell(countsOf(now), page);
    if (which === "more" && (risen || moved)) {
      // The new urgent or unscreened item sorts ahead of this page, towards page 1 (zara's PR 5
      // review), or is known by its mark only (M9 PR 6b): drop this page, keep its keys unseen,
      // and read the first page again, which finds the news and announces it once. A move alone
      // says why the list went back to page 1.
      this.#patch({ queue: { ...now, loading: null } });
      return moved && !risen ? this.#restartWalk({ quiet }) : this.#loadQueue("first", { quiet });
    }
    this.#commitSeen(seen, page.order);
    // Each id once (zara N1): a later page may repeat an item a raise or an order change moved.
    const items = which === "more" ? appendNew(now.items, page.items) : page.items;
    const step = orderStep(now, page, which === "more" ? "append" : "replace");
    this.#patch({
      queue: {
        ...now,
        items,
        nextCursor: page.nextCursor,
        pages: which === "more" ? now.pages + 1 : 1,
        urgentOpen: page.urgentOpen,
        unscreenedOpen: page.unscreenedOpen,
        urgentGroups: page.urgentGroups,
        urgentRecent: page.urgentRecent,
        ...step.fields,
        // A first page read after the member's last resolve starts a walk no move can skip.
        restart: which === "first" ? this.#restartSeq !== restartAt : now.restart,
        skipped: which === "first" ? false : now.skipped || fell,
        groups: keepGroups(now.groups, items),
        loading: null,
        error: null,
        unrefreshed: which === "first" ? null : now.unrefreshed,
        stale: false,
        pastFirstPage: keepPastFirstPage(now.pastFirstPage, beyond, page, items),
        loaded: true,
      },
      announcements: this.#alertNews(news, countsOf(now), pageCounts(page)),
    });
    this.#markChanged(page.items);
    const said = joined(step.said, fell && !now.skipped ? PAGING_SKIPPED : null);
    if (!risen && !quiet) this.#sayLoaded(items.length, pageCounts(page), said);
    else if (said !== null) this.#say(said);
    if (refreshAll) this.#refreshGroups({ poll });
    else this.#refreshOutdated(page.items, { poll });
    return true;
  }

  /** The first capped read in an order not read since sign-in (B1 and S1, module docstring). */
  #rebaseline(page: QueuePage): boolean {
    return !marksComplete(page) && !this.#ordersRead.has(page.order);
  }

  /** A screen reader does not read a title change: a load that finds urgent or unscreened
   * hand-offs names both counts in the polite region too (zara's Z4), in the same fixed words;
   * then what changed in the order, if anything (ledger N5). */
  #sayLoaded(shown: number, counts: QueueCounts, order: string | null = null): void {
    const ahead = counts.urgent > 0 || counts.unscreened > 0 ? ` ${countsText(counts)}.` : "";
    this.#say(`Queue loaded: ${plural(shown, "hand-off", "hand-offs")} shown.${ahead}${order === null ? "" : ` ${order}`}`);
  }

  /** The announcements after a page: a new, numbered announcement when there is news; the old
   * one emptied when either count changed without news (it fell, one or both), so neither the
   * region nor its visible banner keeps a count that is no longer true (zara's PR 5 review). */
  #alertNews(news: QueueNews, before: QueueCounts | null, after: QueueCounts): DashboardState["announcements"] {
    const announcements = this.#state.announcements;
    if (news.urgent || news.unscreened) {
      const urgentSeq = announcements.urgentSeq + 1;
      return { ...announcements, urgentSeq, urgent: alertAnnouncement(news, after, urgentSeq) };
    }
    const changed = before === null || before.urgent !== after.urgent || before.unscreened !== after.unscreened;
    if (changed && announcements.urgent !== "") return { ...announcements, urgent: "" };
    return announcements;
  }

  /** What this page brings: a count that rose, or an (id, count) not seen before, each by its
   * kind (urgent, or unscreened below urgent): an item of rank 0 or 1 on a first page, or any of
   * the page's marks (M9 PR 6b: page-independent, so on a Load more answer too). The first read of
   * the queue sets the baseline and announces nothing. A resolved item is never news (the
   * Resolved filter shows them: mutation review M17); the marks hold none. Nothing is marked seen
   * here: the caller commits `seen` when it applies the page. */
  #news(before: QueueCounts | null, page: QueuePage, firstPage: boolean, rebaseline = false): PageNews {
    const ahead = page.items.flatMap((item): PastMark[] => {
      const rank = queueRank(item);
      return item.status !== "resolved" && (rank === 0 || rank === 1) ? [{ key: seenKey(item), rank }] : [];
    });
    const marks = page.aheadMarks.map((mark) => ({ key: seenKey(mark), rank: mark.rank }));
    const seen = [...ahead, ...marks].map((entry) => entry.key);
    if (before === null) return { news: NO_NEWS, seen, beyond: [] };
    if (rebaseline) {
      // Ledger N5 (zara's re-review N6, B1, S1): the first capped read in a new order, whose 100
      // marks are other items of the same queue. They are its baseline; only a count that rose
      // is news.
      const urgent = page.urgentOpen > before.urgent;
      const unscreened = page.unscreenedOpen > before.unscreened;
      return { news: urgent || unscreened ? { urgent, unscreened } : NO_NEWS, seen, beyond: [] };
    }
    const shown = new Set(firstPage ? ahead.map((entry) => entry.key) : []);
    const unseen = [...(firstPage ? ahead : []), ...marks].filter((entry) => !this.#seenAhead.has(entry.key));
    // Page items are all `shown`, and the parser refuses a hand-off marked twice: one entry each.
    const beyond = unseen.filter((entry) => !shown.has(entry.key));
    const pastOf = (rank: 0 | 1) => beyond.filter((entry) => entry.rank === rank).length;
    return {
      news: {
        urgent: page.urgentOpen > before.urgent || unseen.some((entry) => entry.rank === 0),
        unscreened: page.unscreenedOpen > before.unscreened || unseen.some((entry) => entry.rank === 1),
        beyond: { urgent: pastOf(0), unscreened: pastOf(1) },
      },
      seen,
      beyond,
    };
  }

  #commitSeen(seen: readonly string[], order: QueueOrder): void {
    for (const key of seen) this.#seenAhead.add(key);
    this.#ordersRead.add(order);
  }

  /** A refresh saw the open hand-off with another count, priority, status or claim. */
  #markChanged(items: readonly QueueItem[]): void {
    const detail = this.#state.detail;
    if (detail?.item == null) return;
    const seen = items.find((item) => item.id === detail.id);
    if (seen === undefined) return;
    const item = detail.item;
    if (
      seen.count !== item.count ||
      seen.priority !== item.priority ||
      seen.status !== item.status ||
      seen.claimedBy !== item.claimedBy
    ) {
      this.#patch({ detail: { ...detail, changed: true } });
    }
  }

  async #poll(): Promise<void> {
    const state = this.#state;
    if (state.phase !== "ready" || this.#pollInFlight || state.queue.loading !== null) return;
    this.#pollInFlight = true;
    try {
      const queue = state.queue;
      const seq = this.#queueSeq;
      const restartAt = this.#restartSeq;
      // The 10 s poll is no member's request: it only checks the idle window (M10 PR 9), so an
      // open dashboard left alone signs out; its 401 shows the signed-out state (`#call`).
      const poll = paths.queue(queueQueryOf(queue, null));
      const { result, current } = await this.#call("GET", poll, undefined, true);
      // A load that started meanwhile (a claim's or resolve's own refresh, a filter, a reload) is
      // newer than this answer: never let an older page replace it (mutation review).
      if (!current || seq !== this.#queueSeq) return;
      const now = this.#state.queue;
      // Defence in depth: a filter change starts a load, so the sequence check above drops this already.
      if (now.loading !== null || now.status !== queue.status || now.system !== queue.system) return;
      const page = result.kind === "response" && result.status === 200 ? parseQueuePage(result.body) : null;
      if (page === null) {
        // Said once, when polls start failing (zara's Z1): a poll that fails again keeps the
        // problem as it is, so the alert is not read out every 10 s.
        const unrefreshed = now.unrefreshed ?? { reason: readProblem(result, QUEUE_STORE), seq: ++this.#problemSeq };
        if (unrefreshed !== now.unrefreshed) this.#patch({ queue: { ...now, unrefreshed } });
        return;
      }
      // No counts yet: the first load failed, so this poll is the first good read. It sets the
      // baseline (no news, as a first load) and says the counts as a first load does (Z4).
      const firstRead = countsOf(now) === null;
      const { news, seen, beyond } = this.#news(countsOf(now), page, true, this.#rebaseline(page));
      // A poll's page is applied or its news announced: either way, seen.
      this.#commitSeen(seen, page.order);
      this.#markChanged(page.items);
      const announcements = this.#alertNews(news, countsOf(now), pageCounts(page));
      const counts = {
        urgentOpen: page.urgentOpen,
        unscreenedOpen: page.unscreenedOpen,
        urgentGroups: page.urgentGroups,
        urgentRecent: page.urgentRecent,
      };
      // Page 1 replaces what was shown: its cursor starts a walk, unless the member's resolve came
      // after it was asked for (zara N1).
      const fresh = { restart: this.#restartSeq !== restartAt, skipped: false, error: null, unrefreshed: null, stale: false, loaded: true };
      if (news.urgent || news.unscreened) {
        // Reload from the first page (zara's PR 3 review), whatever was shown.
        const queueNow = this.#state.queue;
        const past = keepPastFirstPage(queueNow.pastFirstPage, beyond, page, page.items);
        const groups = keepGroups(queueNow.groups, page.items);
        const step = orderStep(queueNow, page, "replace");
        this.#patch({
          queue: { ...queueNow, items: page.items, nextCursor: page.nextCursor, pages: 1, ...counts, ...step.fields, ...fresh, groups, pastFirstPage: past },
          announcements,
        });
        if (step.said !== null) this.#say(step.said);
        this.#refreshOutdated(page.items, { poll: true });
        return;
      }
      const latest = this.#state.queue;
      if (latest.pages <= 1) {
        const past = keepPastFirstPage(latest.pastFirstPage, beyond, page, page.items);
        const groups = keepGroups(latest.groups, page.items);
        const step = orderStep(latest, page, "replace");
        this.#patch({
          queue: { ...latest, items: page.items, nextCursor: page.nextCursor, pages: 1, ...counts, ...step.fields, ...fresh, groups, pastFirstPage: past },
          announcements,
        });
        if (firstRead) this.#sayLoaded(page.items.length, pageCounts(page), step.said);
        else if (step.said !== null) this.#say(step.said);
        this.#refreshOutdated(page.items, { poll: true });
        return;
      }
      const firstPage = latest.items.slice(0, page.items.length);
      const changed =
        !sameItems(firstPage, page.items) ||
        page.urgentOpen !== latest.urgentOpen ||
        page.unscreenedOpen !== latest.unscreenedOpen;
      // zara N1 and S2: a count that fell (someone else's resolve, an expiry) may have moved a
      // hand-off before the cursor of a walk in the fair order: the pages are kept and a note
      // offers the reload. (No load is in flight here: one started after this poll would have
      // dropped its answer above.)
      const fell = fairCursor(latest.nextCursor) && countsFell(countsOf(latest), page);
      // The pages shown are kept: the note keeps only marks still marked and not among them.
      const past = keepPastFirstPage(latest.pastFirstPage, beyond, page, latest.items);
      const step = orderStep(latest, page, "kept");
      this.#patch({
        queue: {
          ...latest,
          ...counts,
          ...step.fields,
          error: null,
          unrefreshed: null,
          stale: latest.stale || changed,
          skipped: latest.skipped || fell,
          pastFirstPage: past,
        },
        announcements,
      });
      const said = joined(step.said, fell && !latest.skipped ? PAGING_SKIPPED : null);
      if (said !== null) this.#say(said);
      this.#refreshOutdated(page.items, { poll: true });
    } finally {
      this.#pollInFlight = false;
    }
  }

  // ── One hand-off ──────────────────────────────────────────────────────────────────────────

  /** Not while a claim or resolve is in flight (the pre-ship review): its outcome must be shown
   * where it was made, never dropped with the view (as `closeExtraction`). */
  openHandoff(id: string): void {
    if (this.#state.phase !== "ready" || this.#state.detail?.busy != null) return;
    this.#patch({ detail: emptyDetail(id) });
    void this.#loadDetail(id);
  }

  closeHandoff(): void {
    if (this.#state.phase !== "ready" || this.#state.detail?.busy != null) return;
    this.#detailSeq += 1;
    this.#patch({ detail: null });
  }

  reloadHandoff(): void {
    const detail = this.#state.detail;
    if (this.#state.phase !== "ready" || detail === null || detail.loading || detail.busy !== null) return;
    void this.#loadDetail(detail.id);
  }

  /** Reads the hand-off again. `after` is what the action that led here did (a notice, a cleared
   * draft): kept whatever the read answers. `outcome` is said as the error: `said`, then
   * `reloaded` only when the read succeeded; otherwise `said`, then why the read failed, so the
   * page never says "read it again below" over stale or missing content (the pre-ship review). */
  async #loadDetail(
    id: string,
    after: Partial<Pick<DetailState, "notice" | "label" | "reply">> = {},
    outcome: { said: string; reloaded: string } | null = null,
  ): Promise<void> {
    const seq = ++this.#detailSeq;
    const start = this.#state.detail;
    if (start === null || start.id !== id) return;
    this.#patch({ detail: { ...start, loading: true } });
    const { result, current } = await this.#call("GET", paths.handoff(id));
    if (!current || seq !== this.#detailSeq) return;
    const detail = this.#state.detail;
    if (detail === null || detail.id !== id) return;
    const failed = (problem: string): string => (outcome === null ? problem : `${outcome.said} ${problem}`);
    if (result.kind === "response" && result.status === 404) {
      this.#patch({
        detail: { ...detail, ...after, item: null, loading: false, error: failed(GONE) },
      });
      return;
    }
    const item = result.kind === "response" && result.status === 200 ? parseDetail(result.body) : null;
    if (item === null) {
      this.#patch({
        detail: { ...detail, ...after, loading: false, error: failed(`The hand-off could not be loaded. ${readProblem(result, QUEUE_STORE)}`) },
      });
      return;
    }
    // `takesLabel` is defence in depth: `resolve()` sends a label only where it is true anyway.
    const keepLabel = detail.item !== null && detail.item.takesLabel === item.takesLabel && detail.item.count === item.count;
    const newVersion = detail.item !== null && detail.item.count !== item.count;
    const reply = item.takesReply ? detail.reply : "";
    this.#patch({
      detail: {
        ...detail,
        item,
        loading: false,
        changed: false,
        label: keepLabel ? detail.label : null,
        reply,
        // A reply written for the version before is checked again before it is sent (zara).
        replyCheck: reply === "" ? false : detail.replyCheck || newVersion,
        changedSeq: newVersion ? detail.changedSeq + 1 : detail.changedSeq,
        problems: [],
        error: outcome === null ? null : `${outcome.said} ${outcome.reloaded}`,
        ...after,
      },
    });
  }

  /** Ends a claim or resolve: `busy` is held until its outcome (and the read it led to) is on
   * screen, so the view cannot be left or switched meanwhile (the pre-ship review). */
  #endBusy(id: string): void {
    const detail = this.#state.detail;
    if (this.#state.phase === "ready" && detail !== null && detail.id === id && detail.busy !== null) {
      this.#patch({ detail: { ...detail, busy: null } });
    }
  }

  async claim(): Promise<void> {
    const detail = this.#state.detail;
    if (this.#state.phase !== "ready" || detail?.item == null || detail.busy !== null) return;
    if (detail.item.status !== "open") return;
    const id = detail.id;
    this.#patch({ detail: { ...detail, busy: "claim", error: null, notice: null } });
    const { result, current } = await this.#call("POST", paths.claim(id));
    if (!current) return;
    const now = this.#state.detail;
    if (now === null || now.id !== id) return;
    try {
      await this.#claimOutcome(id, result);
    } finally {
      this.#endBusy(id);
    }
  }

  async #claimOutcome(id: string, result: HttpResult): Promise<void> {
    if (result.kind === "response" && result.status === 200 && parseQueueItem(result.body) !== null) {
      this.#say("You claimed this hand-off.");
      await this.#loadDetail(id, { notice: "You claimed this hand-off. Resolve it when it is handled." });
      void this.#refreshAfterChange();
      return;
    }
    const code = codeOf(result);
    if (code === "already_claimed") {
      await this.#loadDetail(id, {}, { said: "Someone else claimed this hand-off first, or it was resolved.", reloaded: "It has been reloaded." });
      void this.#refreshAfterChange();
      return;
    }
    if (code === "handoff_not_found") {
      this.#patch({ detail: { ...this.#state.detail!, item: null, error: GONE } });
      void this.#refreshAfterChange();
      return;
    }
    if (result.kind === "timeout" || result.kind === "network") {
      // The claim may have been stored: read the hand-off again rather than guess.
      await this.#loadDetail(id, {}, {
        said: `We could not tell whether the claim went through. ${transportProblem(result)}`,
        reloaded: "The hand-off has been reloaded.",
      });
      return;
    }
    this.#patch({ detail: { ...this.#state.detail!, error: `Could not claim. ${readProblem(result, QUEUE_STORE)}` } });
  }

  setLabel(label: StaffLabel): void {
    const detail = this.#state.detail;
    if (detail === null || detail.busy !== null) return;
    this.#patch({ detail: { ...detail, label, problems: [] } });
  }

  setReply(reply: string): void {
    const detail = this.#state.detail;
    if (detail === null || detail.busy !== null) return;
    this.#patch({ detail: { ...detail, reply, replyCheck: false, problems: [] } });
  }

  async resolve(): Promise<void> {
    const detail = this.#state.detail;
    const me = this.#state.me;
    // While the hand-off is read again, the version on screen may already be the old one (zara's
    // PR 5 review): a press waits for the reload, like a press while a request is in flight.
    if (this.#state.phase !== "ready" || me === null || detail?.item == null || detail.busy !== null || detail.loading) return;
    const item: HandoffDetail = detail.item;
    if (item.status !== "claimed" || item.claimedBy !== me.staffId) return;
    const problems: string[] = [];
    if (item.takesLabel && detail.label === null) {
      problems.push("Choose a label: was a person needed for this hand-off?");
    }
    if (item.takesReply) problems.push(...replyProblems(detail.reply));
    const recheck = item.takesReply && detail.reply !== "" && detail.replyCheck;
    if (recheck) {
      problems.push(
        "This hand-off changed after you wrote your reply. Read the new message, check your reply, then press Resolve again.",
      );
    }
    if (problems.length > 0) {
      this.#patch({ detail: { ...detail, problems, replyCheck: false } });
      return;
    }
    const body: Record<string, unknown> = { seen_count: item.count };
    if (item.takesLabel && detail.label !== null) body.label = detail.label;
    if (item.takesReply && detail.reply !== "") body.reply = detail.reply;
    const id = detail.id;
    this.#patch({ detail: { ...detail, busy: "resolve", error: null, notice: null, problems: [] } });
    const { result, current } = await this.#call("POST", paths.resolve(id), body);
    if (!current) return;
    const now = this.#state.detail;
    if (now === null || now.id !== id) return;
    try {
      await this.#resolveOutcome(id, result);
    } finally {
      this.#endBusy(id);
    }
  }

  async #resolveOutcome(id: string, result: HttpResult): Promise<void> {
    if (result.kind === "response" && result.status === 200 && parseQueueItem(result.body) !== null) {
      this.#say("Hand-off resolved.");
      // zara N1: its group-mates moved one place earlier, so a cursor read before this resolve
      // can skip one: the next "Load more" reads the first page again.
      this.#restartSeq += 1;
      if (this.#state.phase === "ready") this.#patch({ queue: { ...this.#state.queue, restart: true } });
      await this.#loadDetail(id, { notice: "Hand-off resolved.", label: null, reply: "" });
      void this.#refreshAfterChange();
      return;
    }
    const code = codeOf(result);
    const reload = async (said: string, reloaded: string) => {
      await this.#loadDetail(id, {}, { said, reloaded });
      void this.#refreshAfterChange();
    };
    switch (code) {
      case "handoff_changed":
        return reload(
          "This hand-off changed since you read it: the customer sent another message, or it was raised.",
          "Read it again below, then resolve it.",
        );
      case "not_claimed":
        return reload("Only the staff member who claimed this hand-off can resolve it.", "It has been reloaded.");
      case "label_required":
      case "label_refused":
        // Never a raise: a raise bumps the count, which is 409 `handoff_changed` first (noah's
        // PR 5 review). Only this page and the server disagreeing on `takes_label` gets here.
        return reload(
          "This page and the server disagree on whether this hand-off takes a label.",
          "It has been reloaded. If this happens again, report this hand-off's trace id.",
        );
      case "reply_not_shown":
        return reload(
          "The customer's chat is not waiting for a reply to this hand-off, so your reply was not sent.",
          "Resolve it without a reply.",
        );
      case "handoff_not_found":
        this.#patch({ detail: { ...this.#state.detail!, item: null, error: GONE } });
        void this.#refreshAfterChange();
        return;
      case "invalid_request":
        this.#patch({
          detail: {
            ...this.#state.detail!,
            error: onlyBodyField(result.kind === "response" ? result.body : null, "reply")
              ? "The server did not accept the reply: use plain text only, at most 2,000 characters."
              : "This page and the server disagree on what a resolve sends, so nothing was saved. " +
                "Reload the page; if this happens again, report this hand-off's trace id.",
          },
        });
        return;
    }
    if (result.kind === "timeout" || result.kind === "network") {
      return reload(`We could not tell whether it was resolved. ${transportProblem(result)}`, "The hand-off has been reloaded.");
    }
    this.#patch({ detail: { ...this.#state.detail!, error: `Could not resolve. ${readProblem(result, QUEUE_STORE)}` } });
  }

  async copyTraceId(): Promise<void> {
    const detail = this.#state.detail;
    if (detail?.item == null) return;
    const id = detail.id;
    let copied = false;
    try {
      copied = await this.#deps.copy(detail.item.traceId);
    } catch {
      copied = false;
    }
    const now = this.#state.detail;
    if (now === null || now.id !== id) return;
    this.#patch({ detail: { ...now, copied: copied ? "copied" : "failed" } });
  }

  /** After a claim or resolve: the queue's first page again (counts and order changed), then
   * every group still open (its members' status, and their places, changed too). */
  async #refreshAfterChange(): Promise<void> {
    if (this.#state.phase !== "ready" || this.#state.queue.loading !== null) return;
    await this.#loadQueue("first", { quiet: true, refreshAll: true });
  }

  // ── Groups (ledger N5) ────────────────────────────────────────────────────────────────────

  /** "Show all n" on a network's first item: lists that network's hand-offs in place; pressed
   * again, closes the list (a read in flight is then dropped). No group action exists: claim and
   * resolve stay per item (Q-N5-4 (a)). */
  toggleGroup(anchor: string): void {
    if (this.#state.phase !== "ready") return;
    const queue = this.#state.queue;
    if (anchor in queue.groups) {
      this.#groupSeqs.delete(anchor);
      const groups = Object.fromEntries(Object.entries(queue.groups).filter(([id]) => id !== anchor));
      this.#patch({ queue: { ...queue, groups } });
      return;
    }
    const item = queue.items.find((entry) => entry.id === anchor);
    if (item === undefined || !isGroupFirst(item)) return;
    this.#patch({ queue: { ...queue, groups: { ...queue.groups, [anchor]: emptyGroup(anchor) } } });
    void this.#loadGroup(anchor, "first");
  }

  /** The next page of a listed group (a group can be longer than one page during a flood). */
  groupMore(anchor: string): void {
    const group = this.#state.queue.groups[anchor];
    if (this.#state.phase !== "ready" || group === undefined || group.loading !== null || group.nextCursor === null) return;
    void this.#loadGroup(anchor, "more");
  }

  /** Every open group again, quietly (after the member's own Refresh, claim or resolve). */
  #refreshGroups({ poll = false } = {}): void {
    for (const anchor of Object.keys(this.#state.queue.groups)) void this.#loadGroup(anchor, "first", { quiet: true, poll });
  }

  /** The open groups the page shows changed, again, quietly (zara's N5 UI review, B2). After a
   * poll it is no member's request either (`poll`: M10 PR 9, the idle window is not renewed). */
  #refreshOutdated(items: readonly QueuePageItem[], { poll = false } = {}): void {
    for (const group of Object.values(this.#state.queue.groups)) {
      if (groupOutdated(group, items)) void this.#loadGroup(group.anchor, "first", { quiet: true, poll });
    }
  }

  #patchGroup(anchor: string, change: Partial<GroupState>): void {
    const queue = this.#state.queue;
    const group = queue.groups[anchor];
    if (group === undefined) return;
    this.#patch({ queue: { ...queue, groups: { ...queue.groups, [anchor]: { ...group, ...change } } } });
  }

  /** One page of `anchor`'s group (`GET /v1/staff/handoffs?group_of=<id>`), read with the
   * server's default filters, so it lists every unresolved member (the `n` of "Show all n"). Its
   * counts and marks are not used (module docstring). True when applied. */
  async #loadGroup(anchor: string, which: "first" | "more", { quiet = false, poll = false } = {}): Promise<boolean> {
    const start = this.#state.queue.groups[anchor];
    if (start === undefined) return false;
    const cursor = which === "more" ? start.nextCursor : null;
    const seq = ++this.#groupSeq;
    this.#groupSeqs.set(anchor, seq);
    this.#patchGroup(anchor, { loading: which, error: null });
    const path = paths.queue({ status: "working", system: "all", cursor, groupOf: anchor });
    const { result, current } = await this.#call("GET", path, undefined, poll);
    if (!current || this.#groupSeqs.get(anchor) !== seq) return false;
    const now = this.#state.queue.groups[anchor];
    if (now === undefined) return false;
    if (result.kind === "response" && result.status === 404) {
      // Unknown here or expired (another business's id is the same 404): nothing to list.
      this.#patchGroup(anchor, { items: [], nextCursor: null, loading: null, error: GROUP_GONE, loaded: true });
      return false;
    }
    if (result.kind === "response" && result.status === 422 && which === "more") {
      this.#patchGroup(anchor, { loading: null });
      return this.#loadGroup(anchor, "first", { quiet, poll });
    }
    const page = result.kind === "response" && result.status === 200 ? parseQueuePage(result.body) : null;
    if (page === null) {
      const error = `The hand-offs from this network could not be loaded. ${readProblem(result, QUEUE_STORE)}`;
      this.#patchGroup(anchor, { loading: null, error });
      return false;
    }
    const items = which === "more" ? appendNew(now.items, page.items) : page.items;
    const order: QueueOrder = which === "more" && now.order === "arrival" ? "arrival" : page.order;
    const sizeAt = which === "first" ? groupSizeOf(anchor, page) : now.sizeAt;
    this.#patchGroup(anchor, { items, nextCursor: page.nextCursor, loading: null, error: null, loaded: true, order, sizeAt });
    if (!quiet) this.#say(`Listed ${plural(items.length, "hand-off", "hand-offs")} from the same network.`);
    return true;
  }

  // ── Extraction review ─────────────────────────────────────────────────────────────────────

  setReviewFilter(status: ReviewFilter): void {
    if (this.#state.phase !== "ready" || this.#state.review.status === status) return;
    this.#patch({ review: emptyReview(status) });
    void this.#loadReview("first");
  }

  reloadReview(): void {
    if (this.#state.phase !== "ready" || this.#state.review.loading !== null) return;
    void this.#loadReview("first");
  }

  reviewMore(): void {
    const review = this.#state.review;
    if (this.#state.phase !== "ready" || review.loading !== null || review.nextCursor === null) return;
    void this.#loadReview("more");
  }

  /** Reads a page of the review list; true when this call (or the first-page load it handed over
   * to) applied a page, as `#loadQueue`. */
  async #loadReview(which: "first" | "more"): Promise<boolean> {
    const review = this.#state.review;
    const cursor = which === "more" ? review.nextCursor : null;
    const seq = ++this.#reviewSeq;
    this.#patch({ review: { ...review, loading: which, error: null } });
    const { result, current } = await this.#call("GET", paths.extractions(review.status, cursor));
    if (!current || seq !== this.#reviewSeq) return false;
    const now = this.#state.review;
    if (result.kind === "response" && result.status === 422 && which === "more") {
      this.#patch({ review: { ...now, loading: null } });
      // The reload failed (its error is what is said) or a newer load replaced it: no note.
      if (!(await this.#loadReview("first"))) return false;
      this.#patch({ review: { ...this.#state.review, error: "The next page was out of date, so the list was reloaded from the first page." } });
      return true;
    }
    const page = result.kind === "response" && result.status === 200 ? parseReviewPage(result.body) : null;
    if (page === null) {
      this.#patch({ review: { ...now, loading: null, error: `The extractions could not be loaded. ${readProblem(result, REVIEW_STORE)}` } });
      return false;
    }
    const items = which === "more" ? [...now.items, ...page.items] : page.items;
    this.#patch({ review: { ...now, items, nextCursor: page.nextCursor, loading: null, error: null, loaded: true } });
    this.#say(`Extractions loaded: ${plural(items.length, "document", "documents")} shown.`);
    return true;
  }

  /** Not while a decision is in flight (the pre-ship review), as `closeExtraction`. */
  openExtraction(id: string): void {
    if (this.#state.phase !== "ready" || this.#state.extraction?.busyField != null) return;
    this.#patch({ extraction: emptyExtraction(id) });
    void this.#loadExtraction(id);
  }

  closeExtraction(): void {
    // Not while a decision is in flight: its outcome must be shown where it was made (ananya's
    // PR 5 review), never dropped with the view.
    if (this.#state.phase !== "ready" || this.#state.extraction?.busyField != null) return;
    this.#extractionSeq += 1;
    this.#patch({ extraction: null });
    void this.#loadReview("first"); // counts changed with the decisions
  }

  async #loadExtraction(id: string, after: Partial<ExtractionState> = {}): Promise<void> {
    const seq = ++this.#extractionSeq;
    const start = this.#state.extraction;
    if (start === null || start.id !== id) return;
    this.#patch({ extraction: { ...start, loading: true } });
    const { result, current } = await this.#call("GET", paths.extraction(id));
    if (!current || seq !== this.#extractionSeq) return;
    const now = this.#state.extraction;
    if (now === null || now.id !== id) return;
    if (result.kind === "response" && result.status === 404) {
      this.#patch({ extraction: { ...now, item: null, loading: false, error: "This extraction is no longer available: it expired or does not exist.", ...after } });
      return;
    }
    const item = result.kind === "response" && result.status === 200 ? parseExtraction(result.body) : null;
    if (item === null) {
      this.#patch({ extraction: { ...now, loading: false, error: `The extraction could not be loaded. ${readProblem(result, REVIEW_STORE)}`, ...after } });
      return;
    }
    this.#patch({ extraction: { ...now, item, loading: false, error: null, ...after } });
  }

  #draft(field: string): FieldDraft {
    return this.#state.extraction?.drafts[field] ?? emptyDraft();
  }

  #setDraft(field: string, change: Partial<FieldDraft>): void {
    const extraction = this.#state.extraction;
    if (extraction === null) return;
    this.#patch({
      extraction: { ...extraction, drafts: { ...extraction.drafts, [field]: { ...this.#draft(field), ...change } } },
    });
  }

  toggleCorrection(field: string): void {
    const extraction = this.#state.extraction;
    if (extraction?.item == null || extraction.busyField !== null) return;
    const draft = this.#draft(field);
    const stored = extraction.item.fields.find((entry) => entry.field === field);
    if (stored === undefined) return;
    this.#setDraft(field, {
      correcting: !draft.correcting,
      value: draft.correcting ? draft.value : draft.value || (stored.value ?? ""),
      problems: [],
      error: null,
    });
  }

  setCorrection(field: string, value: string): void {
    if (this.#state.extraction?.busyField != null) return;
    this.#setDraft(field, { value, problems: [] });
  }

  async decide(field: string, decision: Decision): Promise<void> {
    const extraction = this.#state.extraction;
    if (this.#state.phase !== "ready" || extraction?.item == null || extraction.busyField !== null) return;
    const stored = extraction.item.fields.find((entry) => entry.field === field);
    if (stored === undefined) return;
    const draft = this.#draft(field);
    const body: Record<string, unknown> = { decision };
    if (decision === "corrected") {
      const problems = correctionProblems(field, draft.value, stored.value);
      if (problems.length > 0) {
        this.#setDraft(field, { problems, error: null });
        return;
      }
      body.value = draft.value;
    }
    const id = extraction.id;
    this.#patch({ extraction: { ...extraction, busyField: field, notice: null } });
    this.#setDraft(field, { problems: [], error: null });
    const { result, current } = await this.#call("POST", paths.decide(id, field), body);
    if (!current) return;
    const now = this.#state.extraction;
    if (now === null || now.id !== id) return;
    try {
      await this.#decisionOutcome(id, field, decision, result);
    } finally {
      // Held until the outcome (and the read it led to) is on screen (the pre-ship review).
      const latest = this.#state.extraction;
      if (this.#state.phase === "ready" && latest !== null && latest.id === id && latest.busyField !== null) {
        this.#patch({ extraction: { ...latest, busyField: null } });
      }
    }
  }

  async #decisionOutcome(id: string, field: string, decision: Decision, result: HttpResult): Promise<void> {
    if (result.kind === "response" && result.status >= 200 && result.status < 300) {
      if (result.status === 201 && isDecision(result.body, id, field, decision)) {
        const words = { confirmed: "confirmed", corrected: "corrected", rejected: "rejected", withdrawn: "withdrawn" }[decision];
        this.#say(`Decision saved: ${field} ${words}.`);
        this.#setDraft(field, { correcting: false, value: "", problems: [], error: null });
        await this.#loadExtraction(id, { notice: `Decision saved: ${field} ${words}.` });
        return;
      }
      // A success it cannot read was still a success (ananya's PR 5 review): never "not saved".
      this.#setDraft(field, { correcting: false, error: `The decision for ${field} was saved, but the answer could not be read. The extraction has been reloaded.` });
      await this.#loadExtraction(id);
      return;
    }
    const code = codeOf(result);
    const refusal: Record<string, string> = {
      correction_unchanged: `The corrected value for ${field} is the stored value: confirm the field instead.`,
      field_not_in_review: `${field} is not in review, so nobody needs to confirm it: correct or reject it instead.`,
      nothing_to_withdraw: `${field} has no current decision to withdraw.`,
      field_not_found: `This extraction has no field named ${field}.`,
      extraction_changed: "This extraction changed while the decision was being stored. It has been reloaded.",
      invalid_request: onlyBodyField(result.kind === "response" ? result.body : null, "value")
        ? `The server did not accept the corrected value for ${field}: one line of plain text, at most 200 characters.`
        : "This page and the server disagree on what a decision sends, so nothing was saved. Reload the page.",
    };
    if (code === "extraction_not_found") {
      this.#patch({ extraction: { ...this.#state.extraction!, item: null, error: "This extraction is no longer available: it expired or does not exist." } });
      return;
    }
    if (code !== null && code in refusal) {
      this.#setDraft(field, { error: refusal[code] });
      if (code !== "correction_unchanged" && code !== "invalid_request") {
        await this.#loadExtraction(id);
      }
      return;
    }
    if (result.kind === "timeout" || result.kind === "network") {
      this.#setDraft(field, { error: `We could not tell whether the decision was saved. ${transportProblem(result)}` });
      await this.#loadExtraction(id);
      return;
    }
    this.#setDraft(field, { error: `The decision was not saved. ${readProblem(result, REVIEW_STORE)}` });
  }
}
