/**
 * The hand-off queue's state logic (M8 PR 5): the server's filters and order, an urgent and an
 * unscreened item visible under every status × system filter combination, `urgent_open` and
 * `unscreened_open` announced and the queue reloaded from its first page when either rises
 * (m8/staff-unscreened), polling (P7), keyset paging with the opaque cursor, and S18/S19:
 * announcements and the title carry fixed words and counts only, never a rate.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { StatusFilter, SystemFilter } from "../api/routes.ts";
import { ANNOUNCEMENT_ALPHABET, BASE_TITLE, POLITE_ALPHABET } from "../core/announce.ts";
import { POLL_INTERVAL_MS } from "../core/controller.ts";
import { SYSTEM_TAG } from "../core/view.ts";
import { E1, FakeApi, H, Held, ME, ROUTE, act, allStrings, body, fixture, openDashboard, settle, withBurstNumbers } from "./harness.ts";
import type { Dashboard } from "./harness.ts";

type Page = {
  items: Record<string, unknown>[];
  urgent_open: number;
  unscreened_open: number;
  next_cursor: string | null;
  ahead_marks: { id: string; count: number; rank: number }[];
};

function page(name: string, change: (page: Page) => void = () => {}) {
  const value = body<Page>("queue", name);
  change(value);
  return { status: 200, model: "QueuePageResponse", body: withBurstNumbers(value) };
}

const GUARD_ERROR_NOTICE = "Safety check could not run: treat as a possible emergency";
const LANGUAGE_NOTICE = "The safety check could not read this language: treat as a possible emergency";
const URGENT_SYSTEM_NOTICE = "Urgent: the automatic safety step did not clear this message";
const RELOADED = "The queue was reloaded from the first page.";
const URGENT_ALERT_1 = `Urgent alert 1: new or updated urgent hand-off. 2 urgent not resolved, 1 unscreened not resolved. ${RELOADED}`;
const UNSCREENED_NEWS = "new or updated unscreened hand-off: its safety check could not run";

const STATUSES: readonly StatusFilter[] = ["working", "open", "claimed", "resolved"];
const SYSTEMS: readonly SystemFilter[] = ["all", "only", "hide"];

function query(status: StatusFilter, system: SystemFilter): string {
  const params = new URLSearchParams();
  if (status !== "working") params.set("status", status);
  if (system !== "all") params.set("system", system === "only" ? "true" : "false");
  const text = params.toString();
  return text === "" ? "" : `?${text}`;
}

describe("the queue", () => {
  test("loads who is signed in, then the first page, in the server's order", async () => {
    const d = await openDashboard();
    assert.equal(d.state().phase, "ready");
    assert.deepEqual(
      d.api.calls.map((call) => `${call.method} ${call.path}`),
      [ROUTE.me, ROUTE.queue()],
    );
    const items = d.view().queue.items;
    assert.deepEqual(items.map((item) => item.id), [H(1), H(2), H(3), H(4), H(5)]);
    assert.deepEqual(items.map((item) => item.priority.text), ["Urgent", "High", "Normal", "Normal", "Normal"]);
    assert.deepEqual(items.map((item) => item.priority.shape), ["▲", "◆", "●", "●", "●"]);
  });

  test("every request carries the staff cookie and nothing else (S5, S18)", async () => {
    const d = await openDashboard();
    for (const call of d.api.calls) {
      assert.equal(call.init.credentials, "same-origin");
      assert.equal(call.init.redirect, "error");
      assert.equal(call.init.cache, "no-store");
      assert.equal(call.headers.authorization, undefined);
    }
  });

  test("an urgent or unscreened item shows PR 3's reading, never plain \"system\"", async () => {
    const d = await openDashboard();
    const [urgent, language, decision, button, system] = d.view().queue.items;
    assert.equal(urgent.notice, GUARD_ERROR_NOTICE);
    assert.equal(urgent.systemTag, null);
    assert.equal(language.notice, LANGUAGE_NOTICE);
    assert.equal(language.systemTag, null);
    assert.equal(decision.notice, null);
    assert.equal(decision.systemTag, null);
    assert.equal(button.systemTag, null);
    assert.equal(system.notice, null);
    assert.equal(system.systemTag, SYSTEM_TAG, "a normal system fallback is tagged System");
    assert.equal(urgent.reason, "The safety check could not run");
  });

  test("an urgent system item without a notice is still never tagged System", async () => {
    const page = body<{ items: Record<string, unknown>[] }>("queue", "first-page");
    page.items[0].urgent_notice = null; // the API never sends this; the view must not need it
    const d = await openDashboard({ queue: { status: 200, model: "none", body: page } });
    assert.equal(d.view().queue.items[0].systemTag, null);
  });

  for (const status of STATUSES) {
    for (const system of SYSTEMS) {
      test(`an urgent and an unscreened item are visible under status=${status} × system=${system}`, async () => {
        const api = new FakeApi();
        const d = await openDashboard({ api });
        const reply = status === "working" && system === "all" ? fixture("queue", "first-page") // as loaded
          : status === "resolved" ? fixture("queue", "resolved") : system === "only" ? fixture("queue", "system-only") : fixture("queue", "urgent-only");
        api.always(ROUTE.queue(query(status, "all")), reply); // after the status change
        api.always(ROUTE.queue(query(status, system)), reply);
        await act(() => d.controller.setStatusFilter(status));
        await act(() => d.controller.setSystemFilter(system));
        assert.equal(d.api.calls.at(-1)?.path, `/v1/staff/handoffs${query(status, system)}`, "the filters go to the server");
        const view = d.view().queue;
        assert.equal(view.status, status);
        assert.equal(view.system, system);
        const urgent = view.items.find((item) => item.id === H(1));
        assert.ok(urgent !== undefined, "the urgent guard_error item is shown");
        assert.equal(urgent.priority.text, "Urgent");
        assert.equal(urgent.notice, GUARD_ERROR_NOTICE);
        assert.equal(urgent.systemTag, null);
        assert.equal(view.items.length, (reply.body as { items: unknown[] }).items.length, "nothing the server sent is dropped");
        const second = view.items.find((item) => item.id === H(8));
        if (second !== undefined) assert.equal(second.notice, URGENT_SYSTEM_NOTICE);
        // m8/staff-unscreened: the claimed high not_covered_language item, below urgent, is never
        // hidden by a filter while it is not resolved, and its reading is kept.
        const unscreened = view.items.find((item) => item.id === H(2));
        assert.ok(unscreened !== undefined, "the unscreened item below urgent is shown");
        assert.equal(unscreened.priority.text, "High");
        assert.equal(unscreened.notice, LANGUAGE_NOTICE);
        assert.equal(unscreened.systemTag, null);
        assert.equal(view.unscreenedOpen, 1);
        assert.equal(view.urgentOpen, (reply.body as { urgent_open: number }).urgent_open);
      });
    }
  }

  test("the filters never filter in the browser: an item the server sends under \"Hide system\" stays", async () => {
    const api = new FakeApi();
    const d = await openDashboard({ api });
    api.on(ROUTE.queue("?system=false"), fixture("queue", "first-page")); // system items included
    await act(() => d.controller.setSystemFilter("hide"));
    assert.equal(d.view().queue.items.length, 5);
  });

  test("keyset paging: Load more sends the opaque cursor and appends the next page", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), fixture("queue", "second-page"));
    assert.equal(d.view().queue.canLoadMore, true);
    await act(() => d.controller.loadMore());
    assert.deepEqual(d.view().queue.items.map((item) => item.id), [H(1), H(2), H(3), H(4), H(5), H(7)]);
    assert.equal(d.view().queue.canLoadMore, false);
    assert.equal(d.state().queue.pages, 2);
  });

  test("422 invalid_cursor reloads from the first page and says why", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), fixture("queue", "invalid-cursor"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.loadMore());
    assert.equal(d.api.calls.at(-1)?.path, "/v1/staff/handoffs");
    assert.equal(d.state().queue.pages, 1);
    assert.equal(d.view().queue.note, "The next page was out of date, so the queue was reloaded from the first page.");
    assert.equal(d.view().queue.error, null, "a note, not an alert (zara's N5 UI review, S3)");
    assert.equal(d.state().announcements.polite, d.view().queue.note, "said politely");
  });

  test("the closed 422 on a cursor also reloads from the first page", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), fixture("queue", "cursor-refused"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.loadMore());
    assert.equal(d.state().queue.items.length, 5);
  });

  test("a page it cannot read is never shown in part; the last page stays, with an alert", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "unreadable"));
    await act(() => d.controller.reloadQueue());
    assert.equal(d.view().queue.items.length, 5, "the last readable page");
    assert.match(d.view().queueStatus.problem ?? "", /^The queue could not be refreshed: .* The answer could not be read\.$/);
    assert.equal(d.view().queue.error, null, "said once, outside the sections (zara's Z1)");
  });

  test("503 handoff_store_unavailable is named in text", async () => {
    const d = await openDashboard({ queue: fixture("queue", "store-unavailable") });
    assert.equal(
      d.view().queueStatus.problem,
      "The queue could not be loaded: urgent or unscreened hand-offs cannot be shown or announced until it is. " +
        "Hand-offs cannot be read or changed now. Try again shortly.",
    );
    assert.equal(d.titles.at(-1), `(queue not loaded) ${BASE_TITLE}`);
  });

  test("the first read sets the baseline: no urgent announcement on load", async () => {
    const d = await openDashboard();
    assert.equal(d.state().announcements.urgent, "");
    assert.equal(d.titles.at(-1), `(1 urgent, 1 unscreened) ${BASE_TITLE}`);
  });

  test("polling (P7): the first page again every 10 s, with the current filters", async () => {
    const d = await openDashboard();
    d.api.always(ROUTE.queue(), fixture("queue", "first-page"));
    const before = d.api.count(ROUTE.queue());
    await d.timers.advance(POLL_INTERVAL_MS - 1);
    assert.equal(d.api.count(ROUTE.queue()), before);
    await d.timers.advance(1);
    assert.equal(d.api.count(ROUTE.queue()), before + 1);
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.api.count(ROUTE.queue()), before + 2);
    assert.equal(d.state().announcements.urgent, "", "nothing new: nothing announced");
  });

  test("the 10 s poll carries X-VP-Poll; the member's own reads and actions never do (M10 PR 9)", async () => {
    // shesha 2026-12-16: a poll only checks the idle window, so a dashboard left open signs out.
    const marker = (call: { headers: Record<string, string> }) => call.headers["x-vp-poll"];
    const d = await openDashboard();
    assert.deepEqual(d.api.calls.map(marker), [undefined, undefined], "who is signed in, the first page");
    d.api.always(ROUTE.queue(), fixture("queue", "first-page"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.api.calls.length, 3);
    assert.equal(marker(d.api.calls[2]), "1", "the poll");
    await act(() => d.controller.reloadQueue());
    assert.equal(d.api.calls.length, 4);
    assert.equal(marker(d.api.calls[3]), undefined, "the member's own reload");
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    assert.equal(marker(d.api.calls.at(-1)!), undefined, "the member opens a hand-off");
  });

  test("the automatic retry of who is signed in and its first page carry X-VP-Poll; a member's Try again does not (M10 PR 9)", async () => {
    const marker = (call: { headers: Record<string, string> }) => call.headers["x-vp-poll"];
    const d = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    assert.equal(marker(d.api.calls[0]), undefined, "the page's own first read");
    d.api.on(ROUTE.me, fixture("me", "session-unavailable"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(marker(d.api.calls[1]), "1", "the automatic retry");
    d.api.on(ROUTE.me, fixture("me", "reviewer"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.retryStart());
    assert.deepEqual(d.api.calls.slice(2).map(marker), [undefined, undefined], "the member's Try again and its page");
    const e = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    e.api.on(ROUTE.me, fixture("me", "reviewer"));
    e.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await e.timers.advance(POLL_INTERVAL_MS);
    assert.deepEqual(e.api.calls.slice(1).map(marker), ["1", "1"], "the automatic retry and the page it loads");
  });

  test("a poll's 401 (an idle session) shows the signed-out state, with no new login (M10 PR 9)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "unauthorized"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().phase, "signed_out");
    assert.equal(d.api.calls.filter((call) => call.path.includes("/login")).length, 0);
    assert.equal(d.timers.pending(), 0, "nothing keeps polling");
  });

  test("urgent_open rises: announced assertively, counted in the title, reloaded from page 1", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), fixture("queue", "second-page"));
    await act(() => d.controller.loadMore());
    assert.equal(d.state().queue.pages, 2);
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await d.timers.advance(POLL_INTERVAL_MS);
    const state = d.state();
    assert.equal(state.queue.pages, 1, "reloaded from the first page");
    assert.equal(state.queue.items[0].id, H(6));
    assert.equal(state.queue.urgentOpen, 2);
    assert.equal(state.announcements.urgent, URGENT_ALERT_1);
    assert.equal(d.titles.at(-1), `(2 urgent, 1 unscreened) ${BASE_TITLE}`);
  });

  test("a new urgent item is announced even when the count did not rise", async () => {
    const d = await openDashboard();
    const page = body<{ items: Record<string, unknown>[]; urgent_open: number }>("queue", "urgent-raised");
    page.items.splice(1, 1); // the first urgent item was resolved meanwhile
    page.urgent_open = 1;
    d.api.on(ROUTE.queue(), { status: 200, model: "QueuePageResponse", body: withBurstNumbers(page) });
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(
      d.state().announcements.urgent,
      "Urgent alert 1: new or updated urgent hand-off. 1 urgent not resolved, 1 unscreened not resolved. The queue was reloaded from the first page.",
    );
  });

  test("with two pages shown, a change that is not urgent offers a reload instead of moving pages", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), fixture("queue", "second-page"));
    await act(() => d.controller.loadMore());
    d.api.on(ROUTE.queue(), fixture("queue", "decision-resolved"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().queue.pages, 2);
    assert.equal(d.state().queue.items.length, 6, "the pages stay as read");
    assert.equal(d.view().queue.stale, true);
    assert.equal(d.state().announcements.urgent, "");
    d.api.on(ROUTE.queue(), fixture("queue", "decision-resolved"));
    await act(() => d.controller.reloadQueue());
    assert.equal(d.view().queue.stale, false);
    assert.equal(d.state().queue.pages, 1);
  });

  test("a refresh that fails keeps the list and says so", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), "network");
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.view().queue.items.length, 5);
    assert.match(d.view().queueStatus.problem ?? "", /^The queue could not be refreshed: new urgent or unscreened hand-offs cannot be announced until it is\. /);
  });

  test("S18: announcements and the title hold fixed words and counts only, never message text", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await d.timers.advance(POLL_INTERVAL_MS);
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "xss"));
    await act(() => d.controller.openHandoff(H(3)));
    const { urgent, polite } = d.state().announcements;
    for (const text of [urgent, polite, ...d.titles]) {
      assert.match(text, ANNOUNCEMENT_ALPHABET, text);
      assert.ok(!text.includes("<") && !text.includes("[PHONE]"), text);
    }
  });

  test("S19: counts, never rates or percentages, anywhere in the view: queue, detail, review list and extraction", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    assert.equal(d.view().queue.summary, "5 hand-offs shown · 1 urgent not resolved, 1 unscreened not resolved");
    const views = [d.view()];
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
    await act(() => d.controller.openExtraction(E1));
    assert.ok((d.view().extraction?.item?.fields.length ?? 0) > 0, "the extraction is loaded (noah's review)");
    assert.ok((d.view().review.items.length ?? 0) > 0, "the review list is loaded");
    views.push(d.view());
    for (const text of views.flatMap(allStrings)) {
      assert.ok(!text.includes("%"), text);
      assert.ok(!/\brate\b/i.test(text), text);
    }
  });

  test("an empty queue says so", async () => {
    const d = await openDashboard({ queue: fixture("queue", "empty") });
    assert.equal(d.view().queue.empty, true);
    assert.equal(d.titles.at(-1), BASE_TITLE);
  });
});

describe("urgent news (zara's PR 5 review)", () => {
  test("Load more answers a higher urgent_open: page 2 is dropped, page 1 read again, the announcement true", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), page("second-page", (p) => (p.urgent_open = 2)));
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await act(() => d.controller.loadMore());
    const state = d.state();
    assert.equal(state.queue.pages, 1, "reloaded from the first page");
    assert.equal(state.queue.items[0].id, H(6), "the new urgent item, first");
    assert.ok(!state.queue.items.some((item) => item.id === H(7)), "page 2 is not appended");
    assert.equal(state.queue.urgentOpen, 2);
    assert.equal(state.announcements.urgent, URGENT_ALERT_1);
  });

  test("two urgent news in a row are two different texts, so the live region always changes", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised")); // 1 → 2
    await d.timers.advance(POLL_INTERVAL_MS);
    const first = d.state().announcements.urgent;
    d.api.on(ROUTE.queue(), page("urgent-raised", (p) => { p.items.splice(1, 1); p.urgent_open = 1; })); // one resolved: 2 → 1
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgent, "", "a fall empties the region and its visible banner");
    d.api.on(ROUTE.queue(), page("urgent-raised", (p) => { p.items[0].id = H(9); })); // another arrives: 1 → 2
    await d.timers.advance(POLL_INTERVAL_MS);
    const second = d.state().announcements.urgent;
    assert.notEqual(second, "");
    assert.notEqual(second, first, "the same count again, but another announcement");
    assert.equal(d.state().announcements.urgentSeq, 2);
    assert.match(first, ANNOUNCEMENT_ALPHABET);
    assert.match(second, ANNOUNCEMENT_ALPHABET);
  });

  test("the banner goes when no urgent hand-off is open", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.notEqual(d.state().announcements.urgent, "");
    d.api.on(ROUTE.queue(), fixture("queue", "empty"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgent, "");
    assert.equal(d.titles.at(-1), BASE_TITLE);
  });

  test("switching to Resolved does not announce a resolved urgent item (mutation review M17)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue("?status=resolved"), page("resolved", (p) => {
      p.items.push({ ...p.items[1], id: H(9), status: "resolved", priority: "urgent", reason: "safety", urgent_notice: null, takes_reply: false });
    }));
    await act(() => d.controller.setStatusFilter("resolved"));
    assert.equal(d.state().announcements.urgent, "");
  });

  test("S18 (polite region): fixed words, counts and a configured field name only", async () => {
    const d = await openDashboard();
    const polite: string[] = [d.state().announcements.polite];
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    d.api.on(ROUTE.claim(H(3)), fixture("claim", "claimed"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.claim());
    polite.push(d.state().announcements.polite);
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    polite.push(d.state().announcements.polite);
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "xss"));
    await act(() => d.controller.openExtraction(E1));
    const field = d.state().extraction?.item?.fields[0].field ?? "";
    d.api.on(ROUTE.decide(E1, field), { ...fixture("decisions", "rejected"), body: { ...body<Record<string, unknown>>("decisions", "rejected"), field } });
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "xss"));
    await act(() => d.controller.decide(field, "rejected"));
    polite.push(d.state().announcements.polite);
    assert.ok(polite.some((text) => text.startsWith("Decision saved")), polite.join(" | "));
    for (const text of polite) assert.match(text, POLITE_ALPHABET, text);
  });
});

describe("refresh races (mutation review)", () => {
  test("R1: a poll sent before a claim and answered after the claim's own refresh never replaces it", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    const poll = new Held();
    d.api.on(ROUTE.queue(), poll);
    await d.timers.advance(POLL_INTERVAL_MS); // the poll is out, with the pre-claim page
    d.api.on(ROUTE.claim(H(3)), fixture("claim", "claimed"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    d.api.on(ROUTE.queue(), page("first-page", (p) => {
      Object.assign(p.items[2], { status: "claimed", claimed_by: ME, claimed_at: "2026-11-24T12:00:00Z" });
    }));
    await act(() => d.controller.claim());
    assert.equal(d.state().queue.items[2].status, "claimed", "the claim's own refresh");
    poll.release(fixture("queue", "first-page"));
    await settle();
    assert.equal(d.state().queue.items[2].status, "claimed", "the older poll answer is dropped");
    assert.equal(d.state().detail?.changed, false, "no false \"changed\" banner after the member's own claim");
  });

  test("a poll seeing the open hand-off with a new count marks it changed (M38)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    d.api.on(ROUTE.queue(), page("first-page", (p) => {
      Object.assign(p.items[2], { status: "claimed", claimed_by: ME, claimed_at: "2026-11-24T11:45:00Z", count: 2 });
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.view().detail?.changed, true);
  });

  test("a poll seeing the open hand-off with a new priority marks it changed (M45)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    d.api.on(ROUTE.queue(), page("first-page", (p) => {
      Object.assign(p.items[2], { status: "claimed", claimed_by: ME, claimed_at: "2026-11-24T11:45:00Z", priority: "high" });
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.view().detail?.changed, true);
  });

  test("a queue page answered in the same tick as a 401 never reaches the signed-out state (M42)", async () => {
    const d = await openDashboard();
    const poll = new Held();
    const reload = new Held();
    d.api.on(ROUTE.queue(), poll);
    await d.timers.advance(POLL_INTERVAL_MS);
    d.api.on(ROUTE.queue(), reload);
    d.controller.reloadQueue();
    await settle();
    poll.release(fixture("queue", "unauthorized"));
    reload.release(fixture("queue", "urgent-raised"));
    await settle();
    assert.equal(d.state().phase, "signed_out");
    assert.deepEqual(d.state().queue.items, []);
    assert.equal(d.state().queue.urgentOpen, null);
  });

  // Since R1's fix a filter change starts a load, whose sequence alone drops this answer: the
  // poll's own filter check is defence in depth (M28 is then an equivalent mutant).
  test("a poll answer for the old filter never lands under the new filter (M28)", async () => {
    const d = await openDashboard();
    const held = new Held();
    d.api.on(ROUTE.queue(), held);
    await d.timers.advance(POLL_INTERVAL_MS);
    d.api.on(ROUTE.queue("?status=resolved"), fixture("queue", "resolved"));
    await act(() => d.controller.setStatusFilter("resolved"));
    held.release(fixture("queue", "urgent-raised"));
    await settle();
    const resolved = (body("queue", "resolved") as { items: { id: string }[] }).items.map((item) => item.id);
    assert.deepEqual(d.state().queue.items.map((item) => item.id), resolved);
  });

  test("with two pages shown, a count on page 1 changed offers a reload from page 1 (M37)", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), fixture("queue", "second-page"));
    await act(() => d.controller.loadMore());
    d.api.on(ROUTE.queue(), page("first-page", (p) => { p.items[2].count = 2; }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().queue.pages, 2);
    assert.equal(d.view().queue.stale, true);
  });

  test("with two pages shown, urgent_open falling while page 1 reads the same offers a reload (M41)", async () => {
    // Two urgent open, one of them beyond what page 1 shows; it is resolved: page 1 is unchanged.
    const d = await openDashboard({ queue: page("first-page", (p) => { p.urgent_open = 2; }) });
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), page("second-page", (p) => { p.urgent_open = 2; }));
    await act(() => d.controller.loadMore());
    assert.equal(d.state().queue.pages, 2);
    d.api.on(ROUTE.queue(), fixture("queue", "first-page")); // urgent_open 1, the same items
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().queue.pages, 2);
    assert.equal(d.view().queue.stale, true);
    assert.equal(d.state().queue.urgentOpen, 1);
  });
});

describe("unscreened news (m8/staff-unscreened)", () => {
  const cursor = () => (body("queue", "first-page") as { next_cursor: string }).next_cursor;

  test("unscreened_open rises on a poll: one numbered assertive alert, both counts in the title, reloaded from page 1", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(`?cursor=${cursor()}`), fixture("queue", "second-page"));
    await act(() => d.controller.loadMore());
    assert.equal(d.state().queue.pages, 2);
    d.api.on(ROUTE.queue(), fixture("queue", "unscreened-raised")); // 1 → 2
    await d.timers.advance(POLL_INTERVAL_MS);
    const state = d.state();
    assert.equal(state.queue.pages, 1, "reloaded from the first page");
    assert.deepEqual(state.queue.items.map((item) => item.id), [H(1), H(2), H(9), H(3), H(4), H(5)], "the server's order");
    assert.equal(state.queue.unscreenedOpen, 2);
    assert.equal(
      state.announcements.urgent,
      `Urgent alert 1: ${UNSCREENED_NEWS}. 1 urgent not resolved, 2 unscreened not resolved. ${RELOADED}`,
    );
    assert.equal(state.announcements.urgentSeq, 1);
    assert.equal(d.titles.at(-1), `(1 urgent, 2 unscreened) ${BASE_TITLE}`);
    assert.equal(d.view().queue.summary, "6 hand-offs shown · 1 urgent not resolved, 2 unscreened not resolved");
  });

  test("both rise at once: one announcement names both", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "both-raised"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(
      d.state().announcements.urgent,
      `Urgent alert 1: new or updated urgent hand-off, and ${UNSCREENED_NEWS}. 2 urgent not resolved, 2 unscreened not resolved. ${RELOADED}`,
    );
    assert.equal(d.state().announcements.urgentSeq, 1, "one announcement, not two");
    assert.equal(d.titles.at(-1), `(2 urgent, 2 unscreened) ${BASE_TITLE}`);
  });

  test("Load more answers a higher unscreened_open: page 2 is dropped, page 1 read again and announced", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(`?cursor=${cursor()}`), page("second-page", (p) => (p.unscreened_open = 2)));
    d.api.on(ROUTE.queue(), fixture("queue", "unscreened-raised"));
    await act(() => d.controller.loadMore());
    const state = d.state();
    assert.equal(state.queue.pages, 1);
    assert.ok(!state.queue.items.some((item) => item.id === H(7)), "page 2 is not appended");
    assert.ok(state.queue.items.some((item) => item.id === H(9)), "the new unscreened item is shown");
    assert.match(state.announcements.urgent, new RegExp(`^Urgent alert 1: ${UNSCREENED_NEWS}\\.`));
  });

  test("a swap (one resolved, another arrived; the count unchanged) is announced by (id, count)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), page("unscreened-raised", (p) => {
      p.items.splice(1, 1); // the Telugu item was resolved meanwhile
      p.unscreened_open = 1;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(
      d.state().announcements.urgent,
      `Urgent alert 1: ${UNSCREENED_NEWS}. 1 urgent not resolved, 1 unscreened not resolved. ${RELOADED}`,
    );
  });

  test("a seen unscreened item with a new count (another message merged into it) is news again", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), page("first-page", (p) => { p.items[1].count = 2; }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.match(d.state().announcements.urgent, new RegExp(`^Urgent alert 1: ${UNSCREENED_NEWS}\\.`));
    d.api.on(ROUTE.queue(), page("first-page", (p) => { p.items[1].count = 2; }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 1, "the same (id, count) again is no news");
  });

  test("a row raised from normal to an unscreened reason (count and unscreened_open up) is announced", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), page("first-page", (p) => {
      const raised = p.items.splice(2, 1)[0]; // H(3), a normal decision, raised to a high guard_error
      Object.assign(raised, { priority: "high", reason: "guard_error", count: 2, system: true, urgent_notice: GUARD_ERROR_NOTICE, takes_label: false, takes_reply: true, raised_at: "2026-11-24T12:00:05Z" });
      p.items.splice(2, 0, raised);
      p.unscreened_open = 2;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.match(d.state().announcements.urgent, new RegExp(`^Urgent alert 1: ${UNSCREENED_NEWS}\\. 1 urgent not resolved, 2 unscreened not resolved\\.`));
  });

  test("a normal or high row's new count is no news (only rank 0 and 1 are announced)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), page("first-page", (p) => {
      p.items[2].count = 2;
      p.items[4].count = 3;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgent, "");
    assert.equal(d.state().announcements.urgentSeq, 0);
  });

  test("an unresolved unscreened item seen first on the Resolved filter is no news when the working queue shows it", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue("?status=resolved"), fixture("queue", "resolved"));
    await act(() => d.controller.setStatusFilter("resolved"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.setStatusFilter("working"));
    assert.equal(d.state().announcements.urgent, "");
  });

  test("a resolved unscreened item is never news (the Resolved filter shows them)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue("?status=resolved"), page("resolved", (p) => {
      p.items.push({ ...p.items[1], id: H(9), status: "resolved", resolved_at: "2026-11-24T12:05:00Z" });
    }));
    await act(() => d.controller.setStatusFilter("resolved"));
    assert.equal(d.state().announcements.urgent, "");
  });

  for (const [label, query, change] of [
    ["status", "?status=open", (d: Dashboard) => d.controller.setStatusFilter("open")],
    ["system", "?system=false", (d: Dashboard) => d.controller.setSystemFilter("hide")],
  ] as const) {
    test(`a ${label} filter change keeps both counts as the baseline: a rise in its answer is announced`, async () => {
      const d = await openDashboard();
      d.api.on(ROUTE.queue(query), page("urgent-only", (p) => {
        p.items.splice(0, 1); // the same urgent item as before, so only the unscreened count is new
        p.urgent_open = 1;
        p.unscreened_open = 2;
        // The marks as one snapshot gives them (M9 PR 6b): H(8) gone, the new unscreened one beyond.
        p.ahead_marks.splice(0, 1);
        p.ahead_marks.push({ id: "a1000000-0000-4000-8000-00000000000b", count: 1, rank: 1 });
      }));
      await act(() => change(d));
      assert.match(d.state().announcements.urgent, new RegExp(`^Urgent alert 1: ${UNSCREENED_NEWS}\\.`));
    });
  }

  test("a reload (not a poll) takes both counts from its page", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), page("first-page", (p) => {
      p.items.splice(1, 1); // the unscreened item was resolved
      p.unscreened_open = 0;
    }));
    await act(() => d.controller.reloadQueue());
    assert.equal(d.state().queue.unscreenedOpen, 0);
    assert.equal(d.view().queue.summary, "4 hand-offs shown · 1 urgent not resolved, 0 unscreened not resolved");
    assert.equal(d.titles.at(-1), `(1 urgent, 0 unscreened) ${BASE_TITLE}`);
  });

  for (const [label, change, title] of [
    ["unscreened_open falls", (p: Page) => { p.unscreened_open = 1; p.items.splice(2, 1); }, `(1 urgent, 1 unscreened) ${BASE_TITLE}`],
    ["urgent_open falls", (p: Page) => { p.urgent_open = 0; p.items.splice(0, 1); }, `(0 urgent, 2 unscreened) ${BASE_TITLE}`],
    ["both fall at once", (p: Page) => { p.urgent_open = 0; p.unscreened_open = 0; p.items.splice(0, 3); }, BASE_TITLE],
  ] as const) {
    test(`${label} without news: the region and its banner are emptied, the title follows`, async () => {
      const d = await openDashboard();
      d.api.on(ROUTE.queue(), fixture("queue", "unscreened-raised"));
      await d.timers.advance(POLL_INTERVAL_MS);
      assert.notEqual(d.state().announcements.urgent, "");
      d.api.on(ROUTE.queue(), page("unscreened-raised", change));
      await d.timers.advance(POLL_INTERVAL_MS);
      assert.equal(d.state().announcements.urgent, "");
      assert.equal(d.state().announcements.urgentSeq, 1, "a fall is never announced");
      assert.equal(d.titles.at(-1), title);
    });
  }

  test("one count rises while the other falls: announced, with both counts as they are now", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), page("unscreened-raised", (p) => {
      p.urgent_open = 0;
      p.items.splice(0, 1); // the urgent item resolved; a new unscreened one arrived
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(
      d.state().announcements.urgent,
      `Urgent alert 1: ${UNSCREENED_NEWS}. 0 urgent not resolved, 2 unscreened not resolved. ${RELOADED}`,
    );
  });

  test("with two pages shown, unscreened_open falling while page 1 reads the same offers a reload", async () => {
    const d = await openDashboard({ queue: page("first-page", (p) => { p.unscreened_open = 2; }) });
    d.api.on(ROUTE.queue(`?cursor=${cursor()}`), page("second-page", (p) => { p.unscreened_open = 2; }));
    await act(() => d.controller.loadMore());
    d.api.on(ROUTE.queue(), fixture("queue", "first-page")); // unscreened_open 1, the same items
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().queue.pages, 2);
    assert.equal(d.view().queue.stale, true);
    assert.equal(d.state().queue.unscreenedOpen, 1);
  });

  test("the title with unscreened items only", async () => {
    const d = await openDashboard({ queue: page("first-page", (p) => { p.urgent_open = 0; p.items.splice(0, 1); }) });
    assert.equal(d.titles.at(-1), `(0 urgent, 1 unscreened) ${BASE_TITLE}`);
  });

  test("S18/S19: every alert, title and count text is fixed words and counts, says \"not resolved\", never \"open\"", async () => {
    const d = await openDashboard();
    const spoken: string[] = [];
    const summaries: string[] = [];
    for (const name of ["unscreened-raised", "both-raised", "empty", "urgent-raised"]) {
      d.api.on(ROUTE.queue(), fixture("queue", name));
      await d.timers.advance(POLL_INTERVAL_MS);
      spoken.push(d.state().announcements.urgent);
      summaries.push(d.view().queue.summary ?? "");
    }
    spoken.push(...d.titles);
    assert.equal(d.state().announcements.urgentSeq, 3);
    for (const text of spoken) assert.match(text, ANNOUNCEMENT_ALPHABET, text);
    for (const text of [...spoken, ...summaries]) {
      assert.ok(!/\bopen\b/i.test(text), text);
      assert.ok(!text.includes("%") && !/\brate\b/i.test(text), text);
      assert.ok(!text.includes("Telugu") && !text.includes("[PHONE]"), text);
    }
  });
});

describe("a queue that cannot be read, and the counts line (zara's PR 5 review: Z1, Z3, Z4)", () => {
  const NOT_REFRESHED = "The queue could not be refreshed: new urgent or unscreened hand-offs cannot be announced until it is.";
  const STORE_DOWN = "Hand-offs cannot be read or changed now. Try again shortly.";

  test("Z1 (P1): polls fail while the member is on Review: the title, the counts line and one alert say so", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    assert.equal(d.titles.at(-1), `(1 urgent, 1 unscreened) ${BASE_TITLE}`);
    d.api.on(ROUTE.queue(), fixture("queue", "store-unavailable"));
    await d.timers.advance(POLL_INTERVAL_MS);
    const said = d.view().queueStatus;
    assert.equal(d.state().section, "review");
    assert.equal(said.problem, `${NOT_REFRESHED} ${STORE_DOWN}`);
    assert.equal(said.counts, "As last read: 1 urgent not resolved, 1 unscreened not resolved.");
    assert.equal(d.titles.at(-1), `(queue not refreshed) ${BASE_TITLE}`, "never the stale counts as if current");
    for (let i = 0; i < 2; i += 1) {
      d.api.on(ROUTE.queue(), fixture("queue", "store-unavailable"));
      await d.timers.advance(POLL_INTERVAL_MS);
    }
    assert.equal(d.view().queueStatus.problemSeq, said.problemSeq, "said once: a poll that fails again is not said again");
    assert.equal(d.view().queueStatus.problem, said.problem);
    assert.equal(d.state().queue.urgentOpen, 1, "the counts are kept for the recovery");
    assert.equal(d.state().announcements.urgent, "");
  });

  test("Z1: a rise during the outage is announced on the first good poll, and the problem goes", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "store-unavailable"), "network");
    await d.timers.advance(POLL_INTERVAL_MS);
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.notEqual(d.view().queueStatus.problem, null);
    d.api.on(ROUTE.queue(), fixture("queue", "unscreened-raised")); // 1 → 2 unscreened meanwhile
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.match(d.state().announcements.urgent, new RegExp(`^Urgent alert 1: ${UNSCREENED_NEWS}\\. 1 urgent not resolved, 2 unscreened not resolved\\.`));
    assert.equal(d.view().queueStatus.problem, null);
    assert.equal(d.view().queueStatus.counts, "1 urgent not resolved, 2 unscreened not resolved.");
    assert.equal(d.titles.at(-1), `(1 urgent, 2 unscreened) ${BASE_TITLE}`);
  });

  test("Z1: a good poll without news clears the problem and puts the counts back in the title", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), "network");
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.titles.at(-1), `(queue not refreshed) ${BASE_TITLE}`);
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.view().queueStatus.problem, null);
    assert.equal(d.titles.at(-1), `(1 urgent, 1 unscreened) ${BASE_TITLE}`);
    assert.equal(d.state().announcements.urgentSeq, 0, "nothing new: nothing announced");
  });

  test("Z1: the member's own reload that fails again is said again; a filter keeps the problem until a page is read", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), "network");
    await d.timers.advance(POLL_INTERVAL_MS);
    const first = d.view().queueStatus.problemSeq;
    d.api.on(ROUTE.queue(), fixture("queue", "store-unavailable"));
    await act(() => d.controller.reloadQueue());
    assert.ok(d.view().queueStatus.problemSeq > first, "a new number: said again");
    assert.equal(d.view().queueStatus.problem, `${NOT_REFRESHED} ${STORE_DOWN}`);
    const held = new Held();
    d.api.on(ROUTE.queue("?status=open"), held);
    d.controller.setStatusFilter("open");
    await settle();
    assert.notEqual(d.view().queueStatus.problem, null, "kept while the filtered page is read");
    assert.equal(d.titles.at(-1), `(queue not refreshed) ${BASE_TITLE}`);
    held.release(fixture("queue", "urgent-only"));
    await settle();
    assert.equal(d.view().queueStatus.problem, null);
  });

  test("Z1: a further page that cannot be read stays in the queue section; the first page is still read", async () => {
    const d = await openDashboard();
    const next = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${next}`), fixture("queue", "store-unavailable"));
    await act(() => d.controller.loadMore());
    assert.equal(d.view().queue.error, `The next page could not be loaded. ${STORE_DOWN}`);
    assert.equal(d.view().queueStatus.problem, null);
    assert.equal(d.titles.at(-1), `(1 urgent, 1 unscreened) ${BASE_TITLE}`);
  });

  test("Z3 (P4): an unrelated fall empties the live region but never the visible counts line", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgent, URGENT_ALERT_1);
    d.api.on(ROUTE.queue(), page("urgent-raised", (p) => {
      p.unscreened_open = 0;
      p.items = p.items.filter((item) => item.id !== H(2));
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgent, "", "nothing stale is read out (open question 1)");
    assert.equal(d.view().queueStatus.counts, "2 urgent not resolved, 0 unscreened not resolved.", "still seen");
  });

  test("Z3: no counts line while both counts are zero or not read yet", async () => {
    const d = await openDashboard({ queue: fixture("queue", "empty") });
    assert.equal(d.view().queueStatus.counts, null);
    const none = await openDashboard({ queue: fixture("queue", "store-unavailable") });
    assert.equal(none.view().queueStatus.counts, null);
  });

  test("Z4 (P5): a load that finds urgent or unscreened hand-offs says both counts politely; one that finds none does not", async () => {
    const d = await openDashboard();
    assert.equal(
      d.state().announcements.polite,
      "Queue loaded: 5 hand-offs shown. 1 urgent not resolved, 1 unscreened not resolved.",
    );
    assert.match(d.state().announcements.polite, POLITE_ALPHABET);
    const empty = await openDashboard({ queue: fixture("queue", "empty") });
    assert.equal(empty.state().announcements.polite, "Queue loaded: 0 hand-offs shown.");
  });

  test("S18/S19: every problem, counts line and title is fixed words and counts, never \"open\"", async () => {
    const texts: string[] = [];
    for (const reply of [fixture("queue", "store-unavailable"), fixture("queue", "session-unavailable"), fixture("queue", "unreadable"), "network" as const]) {
      const fresh = await openDashboard({ queue: reply });
      texts.push(fresh.view().queueStatus.problem ?? "missing", ...fresh.titles);
      const d = await openDashboard();
      d.api.on(ROUTE.queue(), reply);
      await d.timers.advance(POLL_INTERVAL_MS);
      texts.push(d.view().queueStatus.problem ?? "missing", d.view().queueStatus.counts ?? "missing", ...d.titles);
    }
    for (const text of texts) {
      assert.notEqual(text, "missing");
      assert.match(text, ANNOUNCEMENT_ALPHABET, text);
      assert.ok(!/\bopen\b/i.test(text), text);
      assert.ok(!text.includes("%") && !/\brate\b/i.test(text), text);
    }
  });
});
