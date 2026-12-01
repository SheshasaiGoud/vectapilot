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

export const BASE_TITLE = "Staff dashboard";

/** The two counts every queue page carries (`urgent_open`, `unscreened_open`). */
export interface QueueCounts {
  urgent: number;
  unscreened: number;
}

/** What a page brought that the member has not been told: an urgent hand-off, an unscreened one
 * below urgent, or both. */
export interface QueueNews {
  urgent: boolean;
  unscreened: boolean;
}

export const NO_NEWS: QueueNews = { urgent: false, unscreened: false };

/** "1 urgent not resolved, 2 unscreened not resolved": the queue's counts in fixed words. */
export function countsText(counts: QueueCounts): string {
  return `${counts.urgent} urgent not resolved, ${counts.unscreened} unscreened not resolved`;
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
 * read out again (it is not a live region). "As last read" while the first page cannot be read. */
export function countsLine(counts: QueueCounts | null, unrefreshed: boolean): string | null {
  if (counts === null || (counts.urgent <= 0 && counts.unscreened <= 0)) return null;
  return `${unrefreshed ? "As last read: " : ""}${countsText(counts)}.`;
}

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

/** `aria-live="assertive"`: a new urgent or unscreened hand-off arrived, another message was
 * merged into one, or an item was raised to either. `sequence` numbers the announcements of this page, so two news in a row are two
 * different texts: a live region whose text does not change is not read again (zara's PR 5
 * review). */
export function alertAnnouncement(news: QueueNews, counts: QueueCounts, sequence: number): string {
  const what = news.urgent && news.unscreened ? NEWS_WORDS.both : news.urgent ? NEWS_WORDS.urgent : NEWS_WORDS.unscreened;
  return `Urgent alert ${sequence}: ${what}. ${countsText(counts)}. The queue was reloaded from the first page.`;
}

/** Fixed words, digits and punctuation only: what any announcement or title may contain. */
export const ANNOUNCEMENT_ALPHABET = /^[A-Za-z0-9 .,:()'-]*$/;

/** The polite region: the same, plus `_` for a configured field name (snake case). */
export const POLITE_ALPHABET = /^[A-Za-z0-9 .,:()'_-]*$/;
