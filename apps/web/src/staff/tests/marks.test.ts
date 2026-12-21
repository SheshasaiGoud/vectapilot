/**
 * M9 PR 6b: the API's marks close M8's known limit Z5. Every queue page carries `ahead_marks`,
 * the (id, count, rank) of every urgent and unscreened hand-off not resolved (the rows
 * `urgent_open` and `unscreened_open` count), read in the same snapshot as the page. With page 1
 * all urgent, an unscreened item beyond it that is resolved while another arrives leaves page 1
 * and both counts as they were; the new mark is what is announced. Fixtures: `queue:z5-before`,
 * `queue:z5-after` and `queue:z5-second-page` (checked against the API by the fixture guard).
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { parseQueuePage } from "../api/parse.ts";
import { ANNOUNCEMENT_ALPHABET, BASE_TITLE, beyondText } from "../core/announce.ts";
import { POLL_INTERVAL_MS } from "../core/controller.ts";
import { deriveView } from "../core/view.ts";
import { H, ROUTE, act, body, fixture, openDashboard, withBurstNumbers } from "./harness.ts";

type Mark = { id: string; count: number; rank: number };
type Page = {
  items: Record<string, unknown>[];
  urgent_open: number;
  unscreened_open: number;
  next_cursor: string | null;
  ahead_marks: Mark[];
};

function page(name: string, change: (page: Page) => void = () => {}) {
  const value = body<Page>("queue", name);
  change(value);
  return { status: 200, model: "QueuePageResponse", body: withBurstNumbers(value) };
}

const NEW_UNSCREENED = "a1000000-0000-4000-8000-00000000000a";
const Z5_CURSOR = "v3.0.1.1795521000000000.a1000000000040008000000000000001";
const RELOADED = "The queue was reloaded from the first page.";
const UNSCREENED_NEWS = "new or updated unscreened hand-off: its safety check could not run";
const BEYOND_UNSCREENED = "An unscreened one is past the first page: use Load more hand-offs to reach it.";
const NOTE_UNSCREENED = "A new or updated unscreened hand-off is past the first page: use Load more hand-offs to reach it.";
const NEW_URGENT = "a1000000-0000-4000-8000-00000000000c";
const Z5_ALERT = `Urgent alert 1: ${UNSCREENED_NEWS}. 2 urgent not resolved, 1 unscreened not resolved. ${RELOADED} ${BEYOND_UNSCREENED}`;

describe("Z5: the marks beside every page (M9 PR 6b)", () => {
  test("Z5: one resolved beyond page 1 while another arrived, page 1 and both counts unchanged: announced", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    assert.equal(d.state().announcements.urgent, "", "the first read is the baseline");
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"));
    await d.timers.advance(POLL_INTERVAL_MS);
    const state = d.state();
    assert.deepEqual(state.queue.items.map((item) => item.id), [H(8), H(1)], "page 1 as it was");
    assert.equal(state.queue.urgentOpen, 2);
    assert.equal(state.queue.unscreenedOpen, 1, "the counts as they were");
    assert.equal(state.announcements.urgent, Z5_ALERT);
    assert.equal(state.announcements.urgentSeq, 1);
    assert.match(state.announcements.urgent, ANNOUNCEMENT_ALPHABET);
    assert.equal(d.titles.at(-1), `(2 urgent, 1 unscreened) ${BASE_TITLE}`);
    assert.equal(deriveView(state).queue.pastFirstPage, NOTE_UNSCREENED, "seen too, not only heard (sofia's review)");
  });

  test("the same marks on the next poll are no news: never announced twice", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"), fixture("queue", "z5-after"));
    await d.timers.advance(POLL_INTERVAL_MS);
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 1);
    assert.equal(d.state().announcements.urgent, Z5_ALERT, "kept, not emptied: no count moved");
  });

  test("Load more after the announcement reaches the new unscreened item", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"));
    await d.timers.advance(POLL_INTERVAL_MS);
    d.api.on(ROUTE.queue(`?cursor=${Z5_CURSOR}`), fixture("queue", "z5-second-page"));
    await act(() => d.controller.loadMore());
    const state = d.state();
    assert.deepEqual(state.queue.items.map((item) => item.id), [H(8), H(1), NEW_UNSCREENED]);
    assert.equal(state.announcements.urgentSeq, 1, "its own page brings no second announcement");
    assert.equal(deriveView(state).queue.pastFirstPage, null, "the note goes once a page shows it");
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(deriveView(d.state()).queue.pastFirstPage, null, "and a poll that keeps the pages does not bring it back");
  });

  test("a Load more answer with a mark not seen drops its page, reads page 1 and announces once", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(`?cursor=${Z5_CURSOR}`), fixture("queue", "z5-second-page"));
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"));
    await act(() => d.controller.loadMore());
    const state = d.state();
    assert.equal(state.queue.pages, 1, "page 2 is not appended");
    assert.deepEqual(state.queue.items.map((item) => item.id), [H(8), H(1)]);
    assert.equal(state.announcements.urgent, Z5_ALERT, "announced by the page-1 read, not lost");
    assert.equal(state.announcements.urgentSeq, 1);
    assert.equal(deriveView(state).queue.pastFirstPage, NOTE_UNSCREENED);
  });

  test("the first read's marks are the baseline, beyond page 1 too", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-after") });
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 0);
    assert.equal(d.state().announcements.urgent, "");
  });

  test("a resolve beyond page 1 alone (its mark gone, unscreened_open down) is no news", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), page("z5-before", (p) => {
      p.ahead_marks.pop();
      p.unscreened_open = 0;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 0);
    assert.equal(d.titles.at(-1), `(2 urgent, 0 unscreened) ${BASE_TITLE}`);
  });

  test("another message merged into an item beyond page 1 (its mark's count) is news, said as updated", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), page("z5-before", (p) => { p.ahead_marks[2].count = 2; }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(
      d.state().announcements.urgent,
      `Urgent alert 1: ${UNSCREENED_NEWS}. 2 urgent not resolved, 1 unscreened not resolved. ${RELOADED} ${BEYOND_UNSCREENED}`,
    );
  });

  test("a count rise with a new mark in the same page is one announcement", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), page("z5-after", (p) => {
      p.ahead_marks.push({ id: "a1000000-0000-4000-8000-00000000000b", count: 1, rank: 1 });
      p.unscreened_open = 2;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 1);
    assert.match(d.state().announcements.urgent, /^Urgent alert 1: new or updated unscreened hand-off/);
  });

  test("an urgent mark not seen, beyond page 1, is said as urgent and past the first page", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), page("z5-before", (p) => {
      p.ahead_marks.splice(1, 1, { id: "a1000000-0000-4000-8000-00000000000c", count: 1, rank: 0 });
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(
      d.state().announcements.urgent,
      `Urgent alert 1: new or updated urgent hand-off. 2 urgent not resolved, 1 unscreened not resolved. ${RELOADED} An urgent one is past the first page: use Load more hand-offs to reach it.`,
    );
  });

  // noah's PR 6b mutation check (W6 survived): the both-beyond words were never asserted.
  test("an urgent and an unscreened mark not seen, both beyond page 1: both are named as past the first page", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), page("z5-before", (p) => {
      p.urgent_open = 3;
      p.ahead_marks = [
        ...p.ahead_marks.filter((m) => m.rank === 0),
        { id: NEW_URGENT, count: 1, rank: 0 },
        { id: NEW_UNSCREENED, count: 1, rank: 1 },
      ];
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    const said = d.state().announcements.urgent;
    assert.match(said, /^Urgent alert 1: new or updated urgent hand-off, and new or updated unscreened hand-off/);
    assert.ok(
      said.endsWith(" An urgent one and an unscreened one are past the first page: use Load more hand-offs to reach them."),
      said,
    );
    assert.equal(
      deriveView(d.state()).queue.pastFirstPage,
      "A new or updated urgent hand-off and a new or updated unscreened hand-off are past the first page: use Load more hand-offs to reach them.",
    );
  });

  test("urgent news shown on page 1 and unscreened news beyond it: only the unscreened one is past", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), page("z5-before", (p) => {
      p.items[0].count = 2;
      p.ahead_marks = [
        { ...p.ahead_marks[0], count: 2 },
        ...p.ahead_marks.slice(1).filter((m) => m.rank === 0),
        { id: NEW_UNSCREENED, count: 1, rank: 1 },
      ];
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    const said = d.state().announcements.urgent;
    assert.match(said, /^Urgent alert 1: new or updated urgent hand-off, and new or updated unscreened hand-off/);
    assert.ok(said.endsWith(` ${RELOADED} ${BEYOND_UNSCREENED}`), said);
  });

  test("news of one kind on page 1 and past it: 'an urgent one', never 'the' one (zara's and sofia's reviews)", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), page("z5-before", (p) => {
      p.items[0].count = 2; // merged into H(8), shown on page 1
      p.urgent_open = 3;
      p.ahead_marks = [{ ...p.ahead_marks[0], count: 2 }, p.ahead_marks[1], { id: NEW_URGENT, count: 1, rank: 0 }, p.ahead_marks[2]];
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    const said = d.state().announcements.urgent;
    assert.ok(said.endsWith(" An urgent one is past the first page: use Load more hand-offs to reach it."), said);
    assert.ok(!said.includes("The urgent one"), said);
  });

  test("two new marks of one kind past page 1 are counted: '2 unscreened ones' (sofia's P6)", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), page("z5-before", (p) => {
      p.unscreened_open = 3;
      p.ahead_marks.push(
        { id: NEW_UNSCREENED, count: 1, rank: 1 },
        { id: "a1000000-0000-4000-8000-00000000000b", count: 1, rank: 1 },
      );
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    const said = d.state().announcements.urgent;
    assert.ok(said.endsWith(" 2 unscreened ones are past the first page: use Load more hand-offs to reach them."), said);
    assert.match(said, ANNOUNCEMENT_ALPHABET);
    assert.equal(
      deriveView(d.state()).queue.pastFirstPage,
      "2 new or updated unscreened hand-offs are past the first page: use Load more hand-offs to reach them.",
    );
  });

  test("the note keeps a mark until a page shows it or the mark leaves the marks", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(deriveView(d.state()).queue.pastFirstPage, NOTE_UNSCREENED);
    // A filter change keeps it (no filter hides such an item), and the reload still does not show it.
    d.api.on(ROUTE.queue("?system=false"), fixture("queue", "z5-after"));
    await act(() => d.controller.setSystemFilter("hide"));
    assert.equal(deriveView(d.state()).queue.pastFirstPage, NOTE_UNSCREENED);
    // Resolved: its mark is gone (and unscreened_open fell), so the note goes, with no news.
    d.api.on(ROUTE.queue("?system=false"), page("z5-after", (p) => {
      p.ahead_marks.pop();
      p.unscreened_open = 0;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(deriveView(d.state()).queue.pastFirstPage, null);
    assert.equal(d.state().announcements.urgentSeq, 1);
  });

  test("a status filter keeps the note too (urgent and unscreened items are shown under every filter)", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"));
    await d.timers.advance(POLL_INTERVAL_MS);
    d.api.on(ROUTE.queue("?status=open"), fixture("queue", "z5-after"));
    await act(() => d.controller.setStatusFilter("open"));
    assert.equal(d.state().queue.status, "open");
    assert.equal(deriveView(d.state()).queue.pastFirstPage, NOTE_UNSCREENED);
    assert.equal(d.state().announcements.urgentSeq, 1, "and says nothing again");
  });

  test("with two pages shown, a poll drops the note once its mark is gone, and keeps the pages", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"));
    await d.timers.advance(POLL_INTERVAL_MS);
    // A next page that does not hold the noted item (another unscreened one comes first).
    d.api.on(ROUTE.queue(`?cursor=${Z5_CURSOR}`), page("z5-second-page", (p) => {
      p.items[0].id = "a1000000-0000-4000-8000-00000000000b";
      p.next_cursor = Z5_CURSOR;
    }));
    await act(() => d.controller.loadMore());
    assert.equal(d.state().queue.pages, 2);
    assert.equal(deriveView(d.state()).queue.pastFirstPage, NOTE_UNSCREENED, "not shown yet: kept");
    d.api.on(ROUTE.queue(), page("z5-after", (p) => {
      p.ahead_marks.pop();
      p.unscreened_open = 0;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().queue.pages, 2, "the pages shown are kept");
    assert.equal(deriveView(d.state()).queue.pastFirstPage, null);
  });

  test("a merge into the noted item replaces its note: one hand-off, announced again as updated", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue(), fixture("queue", "z5-after"), page("z5-after", (p) => { p.ahead_marks[2].count = 2; }));
    await d.timers.advance(POLL_INTERVAL_MS);
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 2);
    assert.equal(deriveView(d.state()).queue.pastFirstPage, NOTE_UNSCREENED, "one hand-off, not two");
  });

  test("the note's and the alert's words: fixed words and counts only, the button's own name", () => {
    for (const urgent of [0, 1, 2]) {
      for (const unscreened of [0, 1, 3]) {
        for (const form of ["alert", "note"] as const) {
          const text = beyondText({ urgent, unscreened }, form);
          if (urgent + unscreened === 0) {
            assert.equal(text, null);
            continue;
          }
          assert.ok(text !== null);
          assert.match(text, ANNOUNCEMENT_ALPHABET);
          assert.ok(text.includes("use Load more hand-offs to reach"), text);
          assert.match(text, /^[A-Z0-9]/);
        }
      }
    }
  });

  test("news shown on page 1 does not say past the first page", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "unscreened-raised"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.ok(!d.state().announcements.urgent.includes("past the first page"), d.state().announcements.urgent);
  });

  test("a filter changes nothing in the marks: no news", async () => {
    const d = await openDashboard({ queue: fixture("queue", "z5-before") });
    d.api.on(ROUTE.queue("?status=resolved"), fixture("queue", "z5-before"));
    await act(() => d.controller.setStatusFilter("resolved"));
    assert.equal(d.state().announcements.urgentSeq, 0);
  });

  test("more marks than AHEAD_MAX, or one hand-off marked twice, is unreadable (sofia's review)", () => {
    const twice = body<Page>("queue", "z5-after");
    twice.ahead_marks[1] = { ...twice.ahead_marks[0] };
    assert.equal(parseQueuePage(twice), null);
    const full = body<Page>("queue", "z5-after");
    full.ahead_marks = Array.from({ length: 100 }, (_, n) => ({
      id: `b1000000-0000-4000-8000-${n.toString(16).padStart(12, "0")}`,
      count: 1,
      rank: 0,
    }));
    assert.equal(parseQueuePage(full)?.aheadMarks.length, 100, "100 is the cap, still readable");
    full.ahead_marks.push({ id: "b1000000-0000-4000-8000-ffffffffffff", count: 1, rank: 1 });
    assert.equal(parseQueuePage(full), null);
  });

  test("a page without ahead_marks, or with a mark of rank 2 or count 0, is unreadable", () => {
    const valid = body<Page>("queue", "z5-after");
    assert.notEqual(parseQueuePage(valid), null);
    assert.deepEqual(parseQueuePage(valid)?.aheadMarks.at(-1), { id: NEW_UNSCREENED, count: 1, rank: 1 });
    const without = body<Record<string, unknown>>("queue", "z5-after");
    delete without.ahead_marks;
    assert.equal(parseQueuePage(without), null);
    for (const [key, value] of [["rank", 2], ["count", 0], ["id", "not-an-id"], ["rank", "1"]] as const) {
      const broken = body<Page>("queue", "z5-after");
      (broken.ahead_marks[0] as Record<string, unknown>)[key] = value;
      assert.equal(parseQueuePage(broken), null, `${key} ${String(value)}`);
    }
  });
});

/**
 * Ledger N5 (I2, I4; the plan's §6 "UI"): during a 1,000-item burst from one network, a new
 * network's first item is placed 2nd by the server's fair order, so it is on page 1 and among the
 * marks; the dashboard announces it and shows it there, never as "past the first page". Bodies
 * built as the API sends them (fair order, page of 50, 100 marks), from `queue:burst`'s item.
 */
describe("ledger N5: a new network's first item during a 1,000-item burst", () => {
  const FLOOD = 1000;
  const REAL = "b4000000-0000-4000-8000-000000000001";
  const floodId = (n: number) => `b3000000-0000-4000-8000-${n.toString(16).padStart(12, "0")}`;
  const template = body<{ items: Record<string, unknown>[] }>("queue", "burst").items[0];
  const start = Date.parse("2026-11-24T11:40:00Z");

  /** The flood's n-th item (1 = oldest), created a half second apart, its network's n of `size`. */
  function floodItem(n: number, size: number): Record<string, unknown> {
    const created = new Date(start + (n - 1) * 500).toISOString().replace(".000Z", "Z");
    return { ...template, id: floodId(n), created_at: created, expires_at: "2026-12-24T11:40:00Z", group_position: n, group_size: size };
  }

  function burstPage({ real, resolvedOne = false }: { real: boolean; resolvedOne?: boolean }) {
    // One flood item resolved meanwhile (the swap case): the flood keeps 999, its oldest gone.
    const first = resolvedOne ? 2 : 1;
    const size = resolvedOne ? FLOOD - 1 : FLOOD;
    const flood: Record<string, unknown>[] = Array.from({ length: size }, (_, k) => ({ ...floodItem(first + k, size), group_position: k + 1 }));
    const newcomer: Record<string, unknown> = { ...template, id: REAL, created_at: "2026-11-24T11:59:30Z", expires_at: "2026-12-24T11:59:30Z", group_position: 1, group_size: 1 };
    // Fair order in rank 0: every network's first item (the flood's, then the newcomer's), then
    // the flood's second, third...
    const ordered = real ? [flood[0], newcomer, ...flood.slice(1)] : flood;
    const items = ordered.slice(0, 50);
    const last = items[items.length - 1];
    const micros = Date.parse(String(last.created_at)) * 1000;
    return {
      status: 200,
      model: "QueuePageResponse",
      body: {
        items,
        next_cursor: `v3.0.${String(last.group_position)}.${micros}.${String(last.id).replaceAll("-", "")}`,
        urgent_open: ordered.length,
        unscreened_open: 0,
        ahead_marks: ordered.slice(0, 100).map((item) => ({ id: item.id, count: 1, rank: 0 })),
        urgent_groups: real ? 2 : 1,
        urgent_recent: ordered.length, // all within the last 10 minutes at this page's "now"
        order: "fair",
      },
    };
  }

  test("the count rose: announced, and on page 1 in 2nd place, never past the first page", async () => {
    const d = await openDashboard({ queue: burstPage({ real: false }) });
    assert.equal(d.state().queue.urgentOpen, FLOOD);
    assert.equal(d.view().queueStatus.burst, "Many urgent hand-offs in the last 10 minutes. Each is still listed and counted.");
    assert.equal(d.view().queueStatus.counts, "1000 urgent not resolved from 1 network, 0 unscreened not resolved.");
    d.api.on(ROUTE.queue(), burstPage({ real: true }));
    await d.timers.advance(POLL_INTERVAL_MS);
    const state = d.state();
    assert.equal(
      state.announcements.urgent,
      `Urgent alert 1: new or updated urgent hand-off. 1001 urgent not resolved, 0 unscreened not resolved. ${RELOADED}`,
    );
    assert.ok(!state.announcements.urgent.includes("past the first page"));
    assert.match(state.announcements.urgent, ANNOUNCEMENT_ALPHABET);
    const view = deriveView(state);
    assert.equal(view.queue.items[1].id, REAL, "2nd: the flood's first, then this network's first");
    assert.equal(view.queue.items.length, 50);
    assert.equal(view.queue.items[1].group, null, "its own network's only item");
    assert.deepEqual(view.queue.items[0].group, { text: "999 more from the same network", showAll: "Show all 1000", expanded: false });
    assert.equal(view.queue.items[2].group?.text, "Same network as an earlier hand-off (2 of 1000)");
    assert.equal(view.queue.pastFirstPage, null);
    assert.equal(view.queueStatus.counts, "1001 urgent not resolved from 2 networks, 0 unscreened not resolved.");
    assert.equal(d.titles.at(-1), `(1001 urgent, 0 unscreened) ${BASE_TITLE}`);
  });

  test("one flood item resolved as it arrived (the count unchanged): announced by its mark, on page 1", async () => {
    const d = await openDashboard({ queue: burstPage({ real: false }) });
    d.api.on(ROUTE.queue(), burstPage({ real: true, resolvedOne: true }));
    await d.timers.advance(POLL_INTERVAL_MS);
    const state = d.state();
    assert.equal(state.queue.urgentOpen, FLOOD, "1,000 before and after");
    assert.equal(
      state.announcements.urgent,
      `Urgent alert 1: new or updated urgent hand-off. 1000 urgent not resolved, 0 unscreened not resolved. ${RELOADED}`,
    );
    assert.equal(state.queue.items[1].id, REAL);
    assert.equal(deriveView(state).queue.pastFirstPage, null);
  });
});
