/**
 * What the dashboard says out loud and in its tab's title (S18): **priority and count only**,
 * never a message, a reason a customer could be identified by, a name or an id. Every text here
 * is built from fixed words and numbers alone, so no API text can reach an announcement or
 * `document.title`; a test checks that each one matches `ANNOUNCEMENT_ALPHABET`.
 *
 * Two counts (m8/staff-unscreened): the business's urgent hand-offs and its unscreened ones below
 * urgent (the safety check could not run on the message), each "not resolved" (open or claimed),
 * never "open", which the status filter uses for unclaimed. Counts only, never a rate (S19).
 *
 * The polite region (`role="status"`) says what just happened in the same fixed words and counts;
 * a saved decision also names its field, which is the business's configured field name (snake
 * case, from the extraction template), never customer or document text. Its texts are checked
 * against `POLITE_ALPHABET` (zara's PR 5 review).
 */

import { URGENT_RECENT_MINUTES } from "../api/types.ts";

export const BASE_TITLE = "Staff dashboard";

/** The two counts every queue page carries (`urgent_open`, `unscreened_open`). */
export interface QueueCounts {
  urgent: number;
  unscreened: number;
}

/** How many hand-offs of each kind are news known only by their marks (M9 PR 6b): not on the
 * first page that was shown, so the member needs Load more to reach them. */
export interface BeyondCounts {
  urgent: number;
  unscreened: number;
}

/** What a page brought that the member has not been told: an urgent hand-off, an unscreened one
 * below urgent, or both. `beyond`: of each kind, how many of them are past the first page. */
export interface QueueNews {
  urgent: boolean;
  unscreened: boolean;
  beyond?: BeyondCounts;
}

export const NO_NEWS: QueueNews = { urgent: false, unscreened: false };

/** "1 urgent not resolved, 2 unscreened not resolved": the queue's counts in fixed words, the
 * one place they are written (zara's N5 UI review, N5: the counts line cannot drift from the
 * announcements). `urgentGroups` adds ledger N5's "from Z networks" after the urgent count while
 * the urgent hand-offs come from fewer networks than there are of them (`urgent_groups` below
 * `urgent_open`), beside the count, never instead of it (I3); the title and the announcements
 * pass none. */
export function countsText(counts: QueueCounts, urgentGroups: number | null = null): string {
  const networks =
    urgentGroups !== null && urgentGroups >= 1 && urgentGroups < counts.urgent
      ? ` from ${urgentGroups} ${urgentGroups === 1 ? "network" : "networks"}`
      : "";
  return `${counts.urgent} urgent not resolved${networks}, ${counts.unscreened} unscreened not resolved`;
}

/** The title: both counts while either is above zero (none when both are zero or unknown).
 * While the queue's first page cannot be read (`unrefreshed`), fixed words in place of the counts,
 * which would be stale (zara's PR 5 review, Z1): "(queue not refreshed)" once it has been read,
 * "(queue not loaded)" before, which is also the title while the dashboard starts or cannot read
 * who is signed in (the pre-ship review: a tab that looks normal must never hide that). */
export function pageTitle(counts: QueueCounts | null, unrefreshed = false): string {
  if (unrefreshed) return `(${counts === null ? "queue not loaded" : "queue not refreshed"}) ${BASE_TITLE}`;
  if (counts === null || (counts.urgent <= 0 && counts.unscreened <= 0)) return BASE_TITLE;
  return `(${counts.urgent} urgent, ${counts.unscreened} unscreened) ${BASE_TITLE}`;
}

/** The visible counts line, outside the sections (zara's Z3): drawn from the counts last read
 * whenever either is above zero, so it can never keep a count that is no longer true and is never
 * read out again (it is not a live region). "As last read" while the first page cannot be read.
 * Ledger N5: with "from Z networks" (`countsText`). */
export function countsLine(counts: QueueCounts | null, unrefreshed: boolean, urgentGroups: number | null = null): string | null {
  if (counts === null || (counts.urgent <= 0 && counts.unscreened <= 0)) return null;
  return `${unrefreshed ? "As last read: " : ""}${countsText(counts, urgentGroups)}.`;
}

// ── Ledger N5: flood grouping's fixed words (S18: fixed words and numbers only) ──────────────

/** The burst line (Q-N5-5 (a)), shown while `urgent_recent` is at least `URGENT_RECENT_LINE`
 * [proposal, unmeasured]: a flood is on, and nothing was dropped. */
export const BURST_LINE = `Many urgent hand-offs in the last ${URGENT_RECENT_MINUTES} minutes. Each is still listed and counted.`;

/** The burst line while `urgentRecent` reaches `threshold` (null below it, or not read yet), "As
 * last read" while the first page cannot be read, as the counts line. */
export function burstLine(urgentRecent: number | null, threshold: number, unrefreshed: boolean): string | null {
  if (urgentRecent === null || urgentRecent < threshold) return null;
  return `${unrefreshed ? "As last read: " : ""}${BURST_LINE}`;
}

/** The banner from a read in arrival order (N5's cost redesign) until `FAIR_STREAK` fair reads in
 * a row with no arrival page shown [proposal for shesha's wording]: what the member sees instead
 * of the network groups, and why. True of a mixed list too (a fair page 1 and arrival pages, or
 * reads that flip: zara's N5 UI review, N1), and it says what arrival order costs (N3). */
export const ARRIVAL_BANNER =
  "The server could not group the queue by network in time, so some pages are read in arrival order for now. " +
  "Pages read in arrival order show no network groups, and within each priority the oldest hand-off comes first. " +
  "New hand-offs appear at the end of their priority: watch the alerts and the counts.";

/** The note when the banner's episode ends (zara's re-review N6) [proposal]. */
export const FAIR_AGAIN_NOTE =
  "The queue is grouped by network again: each network's oldest hand-off comes before any network's second.";

/** Fair reads in a row (polls and loads, none in arrival order, no arrival page shown) that end
 * the arrival banner's episode and say `FAIR_AGAIN_NOTE` (shesha 2026-12-21, S1) [proposal,
 * unmeasured]: a server near its budget flips between the orders, and saying each flip would
 * repeat the polite region every 10 s. */
export const FAIR_STREAK = 3;

/** "2 more from the same network": on a network's first item of its rank with others behind it. */
export function groupMoreText(size: number): string {
  return `${size - 1} more from the same network`;
}

/** "Show all 3": the button that lists a network's hand-offs in place (a hard requirement,
 * shesha 2026-12-18). Its accessible name adds `GROUP_SHOW_ALL_SUFFIX` after these words. */
export function showAllText(size: number): string {
  return `Show all ${size}`;
}

/** Said after "Show all n" by screen readers only, so the button's name tells what it lists (the
 * visible words stay first: WCAG 2.5.3). */
export const GROUP_SHOW_ALL_SUFFIX = " hand-offs from the same network";

/** "Same network as an earlier hand-off (2 of 3)": on a network's later item. */
export function groupLaterText(position: number, size: number): string {
  return `Same network as an earlier hand-off (${position} of ${size})`;
}

/** A member in a listed group: its place among its network's hand-offs. */
export function groupMemberText(position: number, size: number): string {
  return position === 1 ? `First from the same network (1 of ${size})` : groupLaterText(position, size);
}

/** The listed group's name (its list's accessible name). */
export const GROUP_LIST_LABEL = "Hand-offs from the same network";

/** A 404 `handoff_not_found` on Show all: the hand-off it was opened from is unknown here or
 * expired (another business's id is the same 404). */
export const GROUP_GONE =
  "The hand-offs from this network could not be listed: this hand-off expired or no longer exists. Refresh the queue.";

/** "Load more" for a listed group longer than one page. */
export const GROUP_MORE = "Load more from the same network";

/** A listed group read in arrival order (zara's N5 UI review, N6): its members carry no place. */
export const GROUP_ARRIVAL_NOTE = "Listed in arrival order: places in the network are not shown.";

/** The note when "Load more" read the first page again (zara N1; shesha 2026-12-21, S2): only
 * after the member's own resolve on a walk in the fair order, which moves that network's later
 * hand-offs one place earlier, so the next page could skip one. Seen and said politely, not an
 * alert (S3). */
export const RESTARTED =
  "A hand-off was resolved while you were paging, so the queue starts again at the first page: none is skipped.";

/** The note after a refused cursor (422): the next page was read from the first page. */
export const OUT_OF_DATE = "The next page was out of date, so the queue was reloaded from the first page.";

/** The note beside "Reload from the first page" when someone else's resolve or an expiry lowered
 * a count during a walk in the fair order (shesha 2026-12-21, S2): the pages are kept and one
 * moved hand-off may have been skipped, which page 1 and its network's Show all still reach. */
export const PAGING_SKIPPED =
  "Hand-offs were resolved or expired while you were paging, so one may have been skipped. " +
  "Reload from the first page, or use its network's Show all, to reach it.";

/** The queue's first page cannot be read (zara's Z1): said outside the sections, so it is seen
 * and heard in both, with what it costs. `reason` is the controller's fixed words. */
export function queueProblem(loadedBefore: boolean, reason: string): string {
  return loadedBefore
    ? `The queue could not be refreshed: new urgent or unscreened hand-offs cannot be announced until it is. ${reason}`
    : `The queue could not be loaded: urgent or unscreened hand-offs cannot be shown or announced until it is. ${reason}`;
}

/** Who is signed in could not be read, so neither could the queue (the pre-ship review): the same
 * words as a queue that was never loaded, and that the dashboard keeps trying by itself. */
export function startProblem(reason: string, retrySeconds: number): string {
  return `${queueProblem(false, reason)} The dashboard tries again every ${retrySeconds} seconds.`;
}

/** "new or updated" (zara's Z6): the news key is (id, count), so another message merged into an
 * item already seen, or a row raised, is news too, and "new" alone would misname it. */
const NEWS_WORDS = {
  urgent: "new or updated urgent hand-off",
  unscreened: "new or updated unscreened hand-off: its safety check could not run",
  both: "new or updated urgent hand-off, and new or updated unscreened hand-off: its safety check could not run",
} as const;

/** "an urgent one", "2 unscreened ones" (the alert, after the news words have named the kind),
 * or "a new or updated urgent hand-off", "2 new or updated unscreened hand-offs" (the note). */
function beyondPart(count: number, kind: "urgent" | "unscreened", form: "alert" | "note"): string {
  if (form === "alert") return count === 1 ? `an ${kind} one` : `${count} ${kind} ones`;
  return count === 1 ? `a new or updated ${kind} hand-off` : `${count} new or updated ${kind} hand-offs`;
}

/** M9 PR 6b: news the first page does not show (its mark only), how many of each kind, and where
 * to find it, by the button's own name (WCAG 2.5.3: zara's review). An indefinite "an urgent
 * one", never "the urgent one": other news of the same kind may be on the first page (zara's and
 * sofia's reviews). null when there is none. The alert's form ends the announcement; the note's
 * form is the visible line beside "Load more hand-offs" (sofia's review), so a sighted member
 * learns it too. */
export function beyondText(beyond: BeyondCounts, form: "alert" | "note"): string | null {
  const parts: string[] = [];
  if (beyond.urgent > 0) parts.push(beyondPart(beyond.urgent, "urgent", form));
  if (beyond.unscreened > 0) parts.push(beyondPart(beyond.unscreened, "unscreened", form));
  if (parts.length === 0) return null;
  const subject = parts.join(" and ");
  const one = beyond.urgent + beyond.unscreened === 1;
  return (
    `${subject.charAt(0).toUpperCase()}${subject.slice(1)} ${one ? "is" : "are"} past the first page: ` +
    `use Load more hand-offs to reach ${one ? "it" : "them"}.`
  );
}

/** `aria-live="assertive"`: a new urgent or unscreened hand-off arrived, another message was
 * merged into one, or an item was raised to either. `sequence` numbers the announcements of this page, so two news in a row are two
 * different texts: a live region whose text does not change is not read again (zara's PR 5
 * review). News past the first page (M9 PR 6b, Z5) says how much and where, so a member who looks
 * at page 1 and finds nothing new knows where it is. */
export function alertAnnouncement(news: QueueNews, counts: QueueCounts, sequence: number): string {
  const what = news.urgent && news.unscreened ? NEWS_WORDS.both : news.urgent ? NEWS_WORDS.urgent : NEWS_WORDS.unscreened;
  const beyond = {
    urgent: news.urgent ? (news.beyond?.urgent ?? 0) : 0,
    unscreened: news.unscreened ? (news.beyond?.unscreened ?? 0) : 0,
  };
  const where = beyondText(beyond, "alert");
  return `Urgent alert ${sequence}: ${what}. ${countsText(counts)}. The queue was reloaded from the first page.${where === null ? "" : ` ${where}`}`;
}

/** Fixed words, digits and punctuation only: what any announcement or title may contain. */
export const ANNOUNCEMENT_ALPHABET = /^[A-Za-z0-9 .,:()'-]*$/;

/** The polite region: the same, plus `_` for a configured field name (snake case). */
export const POLITE_ALPHABET = /^[A-Za-z0-9 .,:()'_-]*$/;
