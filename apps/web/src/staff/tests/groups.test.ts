/**
 * Ledger N5's UI (urgent-queue flood grouping; `docs/plans/m10-pr-checks.md`, "N5 —
 * m10/queue-grouping", §4): the group fields read as strictly as the rest of a page, the group
 * rows ("n - 1 more from the same network", "Show all n", "Same network as an earlier hand-off (k
 * of n)"), Show all and its 404, the counts line's "from Z networks", the burst line, the arrival
 * banner and the marks on an order change (zara's re-review N6; her N5 UI review's B1, N1 and
 * N6; shesha's S1), open groups read again when the page shows them changed (B2), and paging:
 * a restart only after the member's own resolve on a fair walk, a note otherwise, appends deduped
 * by id (zara N1; shesha's S2 and S3). zara's probes P1, P2, P3 and P6 are tests here. Fixtures: `queue:groups`,
 * `queue:group-of`, `queue:group-not-found`, `queue:burst` and `queue:arrival-page`, each checked
 * against the API by the fixture guard.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { parseQueuePage } from "../api/parse.ts";
import { paths } from "../api/routes.ts";
import { URGENT_RECENT_LINE } from "../api/types.ts";
import {
  ANNOUNCEMENT_ALPHABET,
  ARRIVAL_BANNER,
  BURST_LINE,
  FAIR_AGAIN_NOTE,
  FAIR_STREAK,
  GROUP_ARRIVAL_NOTE,
  GROUP_GONE,
  GROUP_LIST_LABEL,
  GROUP_MORE,
  GROUP_SHOW_ALL_SUFFIX,
  PAGING_SKIPPED,
  POLITE_ALPHABET,
  RESTARTED,
  burstLine,
  countsLine,
  groupLaterText,
  groupMemberText,
  groupMoreText,
  showAllText,
} from "../core/announce.ts";
import { POLL_INTERVAL_MS, appendNew, fairCursor, groupOutdated, marksComplete } from "../core/controller.ts";
import type { GroupState } from "../core/state.ts";
import { StaffView } from "../ui/StaffView.tsx";
import type { StaffActions } from "../ui/StaffView.tsx";
import { H, Held, ROUTE, act, allStrings, body, fixture, openDashboard, settle, withBurstNumbers } from "./harness.ts";
import type { Dashboard } from "./harness.ts";

type Item = Record<string, unknown> & { id: string; count: number; status: string };
type Page = {
  items: Item[];
  urgent_open: number;
  unscreened_open: number;
  urgent_groups: number;
  urgent_recent: number;
  next_cursor: string | null;
  ahead_marks: { id: string; count: number; rank: number }[];
  order: string;
};

function page(name: string, change: (page: Page) => void = () => {}) {
  const value = body<Page>("queue", name);
  change(value);
  return { status: 200, model: "QueuePageResponse", body: withBurstNumbers(value) };
}

const noop = () => {};
const NOOP = new Proxy({}, { get: () => noop }) as StaffActions;
const html = (d: Dashboard) => renderToStaticMarkup(createElement(StaffView, { view: d.view(), actions: NOOP }));

const F = (n: number) => `a2000000-0000-4000-8000-0000000000f${n.toString(16)}`;
const R = "a2000000-0000-4000-8000-0000000000e1";
const N2 = "a2000000-0000-4000-8000-0000000000d1";
const GROUP = (id: string, cursor?: string) => ROUTE.queue(`?group_of=${id}${cursor === undefined ? "" : `&cursor=${cursor}`}`);
const FIRST_CURSOR = "v3.3.1.1795520520000000.a1000000000040008000000000000005";
const ARRIVAL_CURSOR = "v3.3.0.1795520520000000.a1000000000040008000000000000005";
const STORE = "Hand-offs cannot be read or changed now. Try again shortly.";

describe("ledger N5: the group fields, read strictly", () => {
  test("a fair page's group fields and burst numbers, in camelCase; never a key", () => {
    const read = parseQueuePage(body("queue", "groups"));
    assert.ok(read !== null);
    assert.equal(read.order, "fair");
    assert.equal(read.urgentGroups, 2);
    assert.equal(read.urgentRecent, 0);
    assert.deepEqual(
      read.items.map((item) => [item.id, item.groupPosition, item.groupSize]),
      [[F(1), 1, 3], [R, 1, 1], [F(2), 2, 3], [F(3), 3, 3], [H(2), 1, 1], [H(3), 1, 2], [H(4), 1, 1], [H(5), 1, 1], [N2, 2, 2]],
    );
    assert.ok(!allStrings(read).some((text) => /^[0-9a-f]{16}$/.test(text)), "no network key anywhere");
    assert.ok(!JSON.stringify(read).includes("client_group"));
  });

  test("an arrival page: no group fields, its cursor at position 0", () => {
    const read = parseQueuePage(body("queue", "arrival-page"));
    assert.equal(read?.order, "arrival");
    assert.ok(read?.items.every((item) => item.groupPosition === null && item.groupSize === null));
    assert.equal(read?.nextCursor, ARRIVAL_CURSOR);
  });

  test("a resolved item has a position (it orders) and no size", () => {
    const resolved = parseQueuePage(body("queue", "resolved"))?.items.find((item) => item.status === "resolved");
    assert.deepEqual([resolved?.groupPosition, resolved?.groupSize], [1, null]);
  });

  const broken: [string, string, (page: Page) => void][] = [
    ["an unknown order (fail closed)", "groups", (p) => { p.order = "network"; }],
    ["an order in capitals", "groups", (p) => { p.order = "FAIR"; }],
    ["no order", "groups", (p) => { delete (p as Partial<Page>).order; }],
    ["a null order", "groups", (p) => { (p as Record<string, unknown>).order = null; }],
    ["a position of 0", "groups", (p) => { p.items[0].group_position = 0; }],
    ["a size of 0", "groups", (p) => { p.items[0].group_size = 0; }],
    ["a position as text", "groups", (p) => { p.items[0].group_position = "1"; }],
    ["a size as a fraction", "groups", (p) => { p.items[0].group_size = 2.5; }],
    ["an item without group_position", "groups", (p) => { delete p.items[0].group_position; }],
    ["an item without group_size", "groups", (p) => { delete p.items[0].group_size; }],
    ["a fair page's item without a position", "groups", (p) => { p.items[1].group_position = null; }],
    ["an open item without a size", "groups", (p) => { p.items[1].group_size = null; }],
    ["a position past its size", "groups", (p) => { p.items[3].group_position = 4; }],
    ["a resolved item with a size", "resolved", (p) => { p.items[2].group_size = 1; }],
    ["an arrival page with a position", "arrival-page", (p) => { p.items[0].group_position = 1; }],
    ["an arrival page with a size", "arrival-page", (p) => { p.items[0].group_size = 1; }],
    ["an arrival page with a fair cursor", "arrival-page", (p) => { p.next_cursor = FIRST_CURSOR; }],
    ["a fair page with an arrival cursor", "first-page", (p) => { p.next_cursor = ARRIVAL_CURSOR; }],
    ["urgent_groups above urgent_open", "groups", (p) => { p.urgent_groups = 5; }],
    ["no network while urgent ones are open", "groups", (p) => { p.urgent_groups = 0; }],
    ["a network while none is open", "empty", (p) => { p.urgent_groups = 1; }],
    ["urgent_recent above urgent_open", "groups", (p) => { p.urgent_recent = 5; }],
    ["a negative urgent_recent", "groups", (p) => { p.urgent_recent = -1; }],
    ["urgent_groups as text", "groups", (p) => { (p as Record<string, unknown>).urgent_groups = "2"; }],
    ["no urgent_groups", "groups", (p) => { delete (p as Partial<Page>).urgent_groups; }],
    ["no urgent_recent", "groups", (p) => { delete (p as Partial<Page>).urgent_recent; }],
  ];
  for (const [label, name, change] of broken) {
    test(`${label}: the page is unreadable, never shown in part`, () => {
      const value = body<Page>("queue", name);
      assert.notEqual(parseQueuePage(value), null, "the fixture itself is readable");
      change(value);
      assert.equal(parseQueuePage(value), null);
    });
  }
});

describe("ledger N5: the query", () => {
  test("Show all asks for one group by id, with the server's default filters", () => {
    assert.equal(paths.queue({ status: "working", system: "all", cursor: null, groupOf: F(1) }), `/v1/staff/handoffs?group_of=${F(1)}`);
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: null, groupOf: "x&status=resolved" }));
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: null, groupOf: "../me" }));
  });

  test("an arrival walk stays arrival: a cursor at position 0 passes through unchanged", () => {
    assert.equal(
      paths.queue({ status: "working", system: "all", cursor: ARRIVAL_CURSOR }),
      `/v1/staff/handoffs?cursor=${ARRIVAL_CURSOR}`,
    );
    assert.equal(
      paths.queue({ status: "working", system: "all", cursor: ARRIVAL_CURSOR, groupOf: F(1) }),
      `/v1/staff/handoffs?group_of=${F(1)}&cursor=${ARRIVAL_CURSOR}`,
    );
  });
});

describe("ledger N5: the group rows", () => {
  test("a network's first item: \"n - 1 more\" and Show all n; a later one: k of n; one alone: nothing", async () => {
    const d = await openDashboard({ queue: fixture("queue", "groups") });
    const rows = Object.fromEntries(d.view().queue.items.map((item) => [item.id, item.group]));
    assert.deepEqual(rows[F(1)], { text: "2 more from the same network", showAll: "Show all 3", expanded: false });
    assert.equal(rows[R], null, "another network's only item: no line (I2 keeps it 2nd)");
    assert.deepEqual(rows[F(2)], { text: "Same network as an earlier hand-off (2 of 3)", showAll: null, expanded: false });
    assert.deepEqual(rows[F(3)], { text: "Same network as an earlier hand-off (3 of 3)", showAll: null, expanded: false });
    assert.deepEqual(rows[H(3)], { text: "1 more from the same network", showAll: "Show all 2", expanded: false });
    assert.deepEqual(rows[N2], { text: "Same network as an earlier hand-off (2 of 2)", showAll: null, expanded: false });
    for (const single of [H(2), H(4), H(5)]) assert.equal(rows[single], null);
    assert.deepEqual(d.view().queue.items.map((item) => item.id), [F(1), R, F(2), F(3), H(2), H(3), H(4), H(5), N2], "the server's order");
  });

  test("the markup: the line is text in the row; Show all is a disclosure button with its own name", async () => {
    const d = await openDashboard({ queue: fixture("queue", "groups") });
    const markup = html(d);
    assert.match(markup, new RegExp(`id="vp-item-${F(1)}"[^]*?data-group-line="">2 more from the same network</span></button>`));
    assert.ok(!markup.includes("⧉"), "no decorative glyph (zara's N5 UI review, N7)");
    assert.match(
      markup,
      new RegExp(
        `<button type="button" id="vp-show-all-${F(1)}" aria-expanded="false" class="[^"]*"><span aria-hidden="true">▸ </span>Show all 3<span class="sr-only"> hand-offs from the same network</span></button>`,
      ),
    );
    assert.ok(!markup.includes(`aria-controls="vp-group-${F(1)}"`), "controls nothing while closed");
    assert.equal(markup.split("Show all").length - 1, 2, "one per network first with others behind it");
  });

  test("a page in arrival order and a resolved item show no group line", async () => {
    const arrival = await openDashboard({ queue: fixture("queue", "arrival-page") });
    assert.ok(arrival.view().queue.items.every((item) => item.group === null));
    assert.ok(!html(arrival).includes("Show all"));
    const resolved = await openDashboard({ queue: fixture("queue", "resolved") });
    assert.ok(resolved.view().queue.items.every((item) => item.group === null));
  });

  test("the words: fixed words and the two numbers only, inside S18's alphabet", () => {
    const texts = [GROUP_SHOW_ALL_SUFFIX, GROUP_LIST_LABEL, GROUP_GONE, GROUP_MORE, BURST_LINE, ARRIVAL_BANNER, FAIR_AGAIN_NOTE, RESTARTED];
    for (const size of [2, 3, 10, 1000, 86400]) {
      texts.push(groupMoreText(size), showAllText(size));
      for (const position of [1, 2, size]) texts.push(groupLaterText(position, size), groupMemberText(position, size));
    }
    for (const [urgent, groups] of [[4, 2], [2, 1], [1001, 2], [3, 3]]) {
      texts.push(countsLine({ urgent, unscreened: 1 }, false, groups) ?? "", countsLine({ urgent, unscreened: 0 }, true, groups) ?? "");
    }
    texts.push(burstLine(10, URGENT_RECENT_LINE, true) ?? "");
    for (const text of texts) {
      assert.match(text, ANNOUNCEMENT_ALPHABET, text);
      assert.ok(!/[0-9a-f]{16}/.test(text), text);
    }
  });
});

describe("ledger N5: Show all (a hard requirement)", () => {
  async function opened(): Promise<Dashboard> {
    return openDashboard({ queue: fixture("queue", "groups") });
  }

  test("lists the network's hand-offs in place, each its own row, by ?group_of=<id> alone", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    assert.equal(d.api.calls.at(-1)?.path, `/v1/staff/handoffs?group_of=${F(1)}`, "no other filter: every unresolved member");
    const first = d.view().queue.items[0];
    assert.equal(first.group?.expanded, true);
    assert.deepEqual(
      first.members?.items.map((member) => [member.id, member.group?.text]),
      [
        [F(1), "First from the same network (1 of 3)"],
        [F(2), "Same network as an earlier hand-off (2 of 3)"],
        [F(3), "Same network as an earlier hand-off (3 of 3)"],
      ],
    );
    assert.ok(first.members?.items.every((member) => member.group?.showAll === null), "no Show all inside a group");
    assert.equal(d.state().announcements.polite, "Listed 3 hand-offs from the same network.");
    assert.match(d.state().announcements.polite, POLITE_ALPHABET);
    assert.equal(d.state().announcements.urgentSeq, 0, "a group read announces nothing");
    const markup = html(d);
    assert.match(markup, new RegExp(`id="vp-show-all-${F(1)}" aria-expanded="true" aria-controls="vp-group-${F(1)}"`));
    assert.match(markup, new RegExp(`<div id="vp-group-${F(1)}" data-vp-focus-home="vp-show-all-${F(1)}"`));
    assert.match(markup, /<ul aria-label="Hand-offs from the same network"/);
    for (const id of [F(1), F(2), F(3)]) assert.ok(markup.includes(`id="vp-member-${F(1)}-${id}"`), "unique ids");
    assert.equal(markup.split(`id="vp-item-${F(2)}"`).length - 1, 1, "the page's own row keeps its id");
  });

  test("a member row opens its hand-off; claim and resolve stay per item (no group action)", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    d.api.on(ROUTE.handoff(F(3)), fixture("handoff-detail", "not-found"));
    await act(() => d.controller.openHandoff(F(3)));
    assert.equal(d.state().detail?.id, F(3));
    const markup = html(d);
    assert.ok(!/<button[^>]*>[^<]*(Claim|Resolve)[^<]*all/i.test(markup), "no bulk claim or resolve");
    const controller = Object.getOwnPropertyNames(Object.getPrototypeOf(d.controller));
    assert.ok(!controller.some((name) => /all|bulk|group(claim|resolve)/i.test(name)), controller.join(", "));
  });

  test("pressed again, the list closes without a request", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    const calls = d.api.calls.length;
    await act(() => d.controller.toggleGroup(F(1)));
    assert.equal(d.api.calls.length, calls);
    assert.equal(d.view().queue.items[0].members, null);
    assert.equal(d.view().queue.items[0].group?.expanded, false);
  });

  test("404 handoff_not_found: a fixed message, nothing listed", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-not-found"));
    await act(() => d.controller.toggleGroup(F(1)));
    const members = d.view().queue.items[0].members;
    assert.equal(members?.error, GROUP_GONE);
    assert.deepEqual(members?.items, []);
    assert.equal(members?.empty, false, "said as the 404, not as an empty group");
    assert.match(html(d), new RegExp(`<p role="alert" class="[^"]*">${GROUP_GONE.replace(/[.:]/g, "\\$&")}</p>`));
  });

  test("a group that cannot be read says why in fixed words", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "store-unavailable"));
    await act(() => d.controller.toggleGroup(F(1)));
    assert.equal(d.view().queue.items[0].members?.error, `The hand-offs from this network could not be loaded. ${STORE}`);
  });

  test("Show all on an item that is not its network's first with others behind it sends nothing", async () => {
    const d = await opened();
    const calls = d.api.calls.length;
    for (const id of [R, F(2), H(4), "a1000000-0000-4000-8000-0000000000ff"]) d.controller.toggleGroup(id);
    await settle();
    assert.equal(d.api.calls.length, calls);
  });

  test("an answer that arrives after the list was closed is dropped", async () => {
    const d = await opened();
    const held = new Held();
    d.api.on(GROUP(F(1)), held);
    d.controller.toggleGroup(F(1));
    await settle();
    assert.equal(d.view().queue.items[0].members?.loading, true);
    d.controller.toggleGroup(F(1));
    held.release(fixture("queue", "group-of"));
    await settle();
    assert.equal(d.view().queue.items[0].members, null);
  });

  test("closed and opened again: the first read's late answer never replaces the second's", async () => {
    const d = await opened();
    const early = new Held();
    const late = new Held();
    d.api.on(GROUP(F(1)), early, late);
    d.controller.toggleGroup(F(1));
    await settle();
    d.controller.toggleGroup(F(1));
    d.controller.toggleGroup(F(1));
    await settle();
    late.release(fixture("queue", "group-of"));
    await settle();
    early.release(page("group-of", (p) => { p.items.splice(1); }));
    await settle();
    assert.deepEqual(d.view().queue.items[0].members?.items.map((member) => member.id), [F(1), F(2), F(3)]);
  });

  test("a long group pages with its own Load more, each id once", async () => {
    const d = await opened();
    const cursor = "v3.0.2.1795519660000000.a20000000000400080000000000000f2";
    d.api.on(GROUP(F(1)), page("group-of", (p) => { p.items.pop(); p.next_cursor = cursor; }));
    d.api.on(GROUP(F(1), cursor), page("group-of", (p) => { p.items.shift(); })); // repeats F(2)
    await act(() => d.controller.toggleGroup(F(1)));
    assert.equal(d.view().queue.items[0].members?.showLoadMore, true);
    assert.equal(d.view().queue.items[0].members?.moreText, GROUP_MORE);
    await act(() => d.controller.groupMore(F(1)));
    assert.deepEqual(d.view().queue.items[0].members?.items.map((member) => member.id), [F(1), F(2), F(3)]);
    assert.equal(d.view().queue.items[0].members?.showLoadMore, false);
  });

  test("a page that no longer shows the item as its network's first closes the list", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    d.api.on(ROUTE.queue(), page("groups", (p) => {
      p.items[0].group_size = 1;
      p.items.splice(2, 2);
      p.ahead_marks.splice(2, 2);
      p.urgent_open = 2;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.deepEqual(d.state().queue.groups, {});
    assert.equal(d.view().queue.items[0].group, null);
  });

  test("after a resolve, every open group is read again (its members changed)", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    d.controller.setLabel("needed");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-resolved"));
    d.api.on(ROUTE.queue(), fixture("queue", "groups"));
    d.api.on(GROUP(F(1)), page("group-of", (p) => { p.items.pop(); p.items[0].group_size = 2; p.items[1].group_size = 2; }));
    await act(() => d.controller.resolve());
    await settle();
    assert.equal(d.api.count(GROUP(F(1))), 2);
    assert.deepEqual(d.view().queue.items[0].members?.items.map((member) => member.group?.text), [
      "First from the same network (1 of 2)",
      "Same network as an earlier hand-off (2 of 2)",
    ]);
    assert.equal(d.state().announcements.polite, "Hand-off resolved.", "the refresh is quiet");
  });

  /** `groups` with a 4th member of F(1)'s network (a carrier-NAT neighbour, zara's P6): sizes 4,
   * one more urgent hand-off, its mark. */
  const NEW_MEMBER = "a2000000-0000-4000-8000-0000000000f4";
  const fourMembers = (p: Page) => {
    p.urgent_open = 5;
    for (const item of p.items) if (item.id.startsWith("a2000000-0000-4000-8000-0000000000f")) item.group_size = 4;
    p.items.splice(4, 0, { ...p.items[3], id: NEW_MEMBER, group_position: 4, group_size: 4, created_at: "2026-11-24T11:23:00Z" });
    p.ahead_marks = [...p.ahead_marks, { id: NEW_MEMBER, count: 1, rank: 0 }];
  };
  const groupOfFour = page("group-of", (p) => {
    p.urgent_open = 5;
    for (const item of p.items) item.group_size = 4;
    p.items.push({ ...p.items[2], id: NEW_MEMBER, group_position: 4, group_size: 4, created_at: "2026-11-24T11:23:00Z" });
    p.ahead_marks = [...p.ahead_marks, { id: NEW_MEMBER, count: 1, rank: 0 }];
  });

  test("B2 (zara's P6): a poll whose page shows a new member reads the open group again, quietly, as a poll", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    d.api.on(ROUTE.queue(), page("groups", fourMembers));
    d.api.on(GROUP(F(1)), groupOfFour);
    await d.timers.advance(POLL_INTERVAL_MS);
    await settle();
    assert.equal(d.api.count(GROUP(F(1))), 2);
    const first = d.view().queue.items[0];
    assert.equal(first.group?.showAll, "Show all 4");
    assert.equal(first.members?.items.length, 4, "the list matches its button");
    assert.equal(d.api.calls.at(-1)?.headers["x-vp-poll"], "1", "a poll's refresh renews no idle window (M10 PR 9)");
    assert.equal(d.state().announcements.urgentSeq, 1, "the queue's own read announced the new hand-off");
    assert.equal(d.state().announcements.polite, "Listed 3 hand-offs from the same network.", "the refresh says nothing (never \"Listed 4\")");
    await d.timers.advance(POLL_INTERVAL_MS);
    await settle();
    assert.equal(d.api.count(GROUP(F(1))), 2, "the same size again: not read again");
  });

  test("B2: an unchanged page leaves the open group alone", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    await d.timers.advance(POLL_INTERVAL_MS);
    await d.timers.advance(POLL_INTERVAL_MS);
    await settle();
    assert.equal(d.api.count(GROUP(F(1))), 1);
  });

  test("B2: a listed member claimed by someone else, as the page shows it, reads the group again", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    const claimed = { status: "claimed", claimed_by: "8c2d4e6f-1a3b-4c5d-8e7f-9a0b1c2d3e4f", claimed_at: "2026-11-24T11:46:00Z" };
    d.api.on(ROUTE.queue(), page("groups", (p) => { Object.assign(p.items[2], claimed); }));
    d.api.on(GROUP(F(1)), page("group-of", (p) => { Object.assign(p.items[1], claimed); }));
    await d.timers.advance(POLL_INTERVAL_MS);
    await settle();
    assert.equal(d.api.count(GROUP(F(1))), 2);
    assert.equal(d.view().queue.items[0].members?.items[1].claim, "Claimed by another staff member");
  });

  test("B2: a member resolved by someone else (the size falls) reads the group again", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    d.api.on(ROUTE.queue(), page("groups", (p) => {
      p.items.splice(3, 1);
      p.ahead_marks = p.ahead_marks.filter((mark) => mark.id !== F(3));
      p.urgent_open = 3;
      p.items[0].group_size = 2;
      p.items[2].group_size = 2;
    }));
    d.api.on(GROUP(F(1)), page("group-of", (p) => {
      p.items.pop();
      p.urgent_open = 3;
      p.ahead_marks = p.ahead_marks.filter((mark) => mark.id !== F(3));
      for (const item of p.items) item.group_size = 2;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    await settle();
    assert.equal(d.api.count(GROUP(F(1))), 2);
    assert.deepEqual(d.view().queue.items[0].members?.items.map((member) => member.id), [F(1), F(2)]);
  });

  test("B2: a Load more page that shows a listed member changed reads the group again (the load path, not a poll)", async () => {
    const cursor = "v3.0.3.1795519320000000.a20000000000400080000000000000f3";
    const d = await openDashboard({ queue: page("groups", (p) => { p.next_cursor = cursor; }) });
    d.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => d.controller.toggleGroup(F(1)));
    const claimed = { status: "claimed", claimed_by: "8c2d4e6f-1a3b-4c5d-8e7f-9a0b1c2d3e4f", claimed_at: "2026-11-24T11:46:00Z" };
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), page("groups", (p) => {
      p.items = [{ ...p.items[3], ...claimed }];
    }));
    await act(() => d.controller.loadMore());
    await settle();
    assert.equal(d.api.count(GROUP(F(1))), 2);
    assert.equal(d.api.calls.at(-1)?.headers["x-vp-poll"], undefined, "the member's own Load more");
  });

  test("N6: a group read in arrival order says so once and shows no places", async () => {
    const d = await opened();
    d.api.on(GROUP(F(1)), page("group-of", (p) => {
      p.order = "arrival";
      for (const item of p.items) Object.assign(item, { group_position: null, group_size: null });
    }));
    await act(() => d.controller.toggleGroup(F(1)));
    const members = d.view().queue.items[0].members;
    assert.equal(members?.orderNote, GROUP_ARRIVAL_NOTE);
    assert.ok(members?.items.every((member) => member.group === null));
    assert.ok(html(d).includes(`<p class="mb-2 text-sm text-gray-800">${GROUP_ARRIVAL_NOTE}</p>`));
    assert.match(GROUP_ARRIVAL_NOTE, ANNOUNCEMENT_ALPHABET);
    const fair = await opened();
    fair.api.on(GROUP(F(1)), fixture("queue", "group-of"));
    await act(() => fair.controller.toggleGroup(F(1)));
    assert.equal(fair.view().queue.items[0].members?.orderNote, null);
  });

  test("groupOutdated: size, members, and never while loading or after a problem", () => {
    const items = parseQueuePage(body("queue", "groups"))!.items;
    const members = parseQueuePage(body("queue", "group-of"))!.items;
    const group: GroupState = { anchor: F(1), items: members, nextCursor: null, loading: null, error: null, loaded: true, order: "fair", sizeAt: 3 };
    assert.equal(groupOutdated(group, items), false);
    assert.equal(groupOutdated({ ...group, sizeAt: 2 }, items), true);
    assert.equal(groupOutdated({ ...group, sizeAt: null }, items), false, "unknown size: members only");
    const bumped = items.map((item) => (item.id === F(2) ? { ...item, count: 2 } : item));
    assert.equal(groupOutdated(group, bumped), true, "a merge into a member");
    const raised = items.map((item) => (item.id === F(3) ? { ...item, priority: "high" as const } : item));
    assert.equal(groupOutdated(group, raised), true);
    // Each field on its own (the parser ties a claim to its status; the check does not rely on it).
    const status = items.map((item) => (item.id === F(2) ? { ...item, status: "claimed" as const } : item));
    assert.equal(groupOutdated(group, status), true, "a status alone");
    const claim = items.map((item) => (item.id === F(2) ? { ...item, claimedBy: "8c2d4e6f-1a3b-4c5d-8e7f-9a0b1c2d3e4f" } : item));
    assert.equal(groupOutdated(group, claim), true, "a claim alone");
    assert.equal(groupOutdated({ ...group, loading: "first" }, bumped), false);
    assert.equal(groupOutdated({ ...group, error: GROUP_GONE }, bumped), false);
    assert.equal(groupOutdated({ ...group, loaded: false }, bumped), false);
  });
});

describe("ledger N5: the counts line and the burst line", () => {
  test("\"from Z networks\" when the urgent hand-offs come from fewer networks than there are of them", async () => {
    const d = await openDashboard({ queue: fixture("queue", "groups") });
    assert.equal(d.view().queueStatus.counts, "4 urgent not resolved from 2 networks, 1 unscreened not resolved.");
    const one = await openDashboard({ queue: fixture("queue", "first-page") });
    assert.equal(one.view().queueStatus.counts, "1 urgent not resolved, 1 unscreened not resolved.", "Z = Y: nothing added");
    assert.equal(countsLine({ urgent: 1000, unscreened: 0 }, false, 1), "1000 urgent not resolved from 1 network, 0 unscreened not resolved.");
    assert.equal(countsLine({ urgent: 3, unscreened: 0 }, false, null), "3 urgent not resolved, 0 unscreened not resolved.");
    assert.equal(countsLine({ urgent: 3, unscreened: 1 }, true, 2), "As last read: 3 urgent not resolved from 2 networks, 1 unscreened not resolved.");
  });

  test("the title and the announcements keep their words (I3: beside the counts, never instead)", async () => {
    const d = await openDashboard({ queue: fixture("queue", "groups") });
    assert.equal(d.titles.at(-1), "(4 urgent, 1 unscreened) Staff dashboard");
    assert.equal(d.state().announcements.polite, "Queue loaded: 9 hand-offs shown. 4 urgent not resolved, 1 unscreened not resolved.");
  });

  test("the burst line while urgent_recent is 10 or more, seen outside the sections, not live", async () => {
    const d = await openDashboard({ queue: fixture("queue", "burst") });
    assert.equal(d.view().queueStatus.burst, "Many urgent hand-offs in the last 10 minutes. Each is still listed and counted.");
    assert.equal(d.view().queueStatus.counts, "12 urgent not resolved from 2 networks, 0 unscreened not resolved.");
    const markup = html(d);
    assert.match(markup, /<p id="vp-queue-burst" class="[^"]*">Many urgent hand-offs in the last 10 minutes\. Each is still listed and counted\.<\/p>/);
    assert.ok(markup.indexOf('id="vp-queue-burst"') < markup.indexOf("<main"), "outside the sections");
    assert.ok(!/id="vp-queue-burst"[^>]*(aria-live|role=)/.test(markup), "not a live region");
    assert.deepEqual(d.view().queue.items.map((item) => item.id).slice(0, 2), [F(1), R], "the other network's item stays 2nd");
  });

  test("below 10 no burst line; 10 exactly is the line; a failed refresh says \"As last read\"", async () => {
    const nine = await openDashboard({ queue: page("burst", (p) => { p.urgent_recent = 9; }) });
    assert.equal(nine.view().queueStatus.burst, null);
    const ten = await openDashboard({ queue: page("burst", (p) => { p.urgent_recent = 10; }) });
    assert.equal(ten.view().queueStatus.burst, BURST_LINE);
    ten.api.on(ROUTE.queue(), fixture("queue", "store-unavailable"));
    await ten.timers.advance(POLL_INTERVAL_MS);
    assert.equal(ten.view().queueStatus.burst, `As last read: ${BURST_LINE}`);
    assert.equal(URGENT_RECENT_LINE, 10);
  });
});


/** A page read in arrival order, as the API sends it: no group fields, its cursor at position 0. */
const ARRIVAL = (p: Page) => {
  p.order = "arrival";
  for (const item of p.items) Object.assign(item, { group_position: null, group_size: null });
  if (p.next_cursor !== null) p.next_cursor = ARRIVAL_CURSOR;
};
const NEW = (n: number) => `a1000000-0000-4000-8000-0000000000${(0xa0 + n).toString(16)}`;
/** More urgent hand-offs than `AHEAD_MAX`: the marks are only a part of them (the cap). */
const CAPPED = 150;
const capped = (order: "fair" | "arrival") => page("first-page", (p) => {
  if (order === "arrival") ARRIVAL(p);
  p.urgent_open = CAPPED;
});
/** `first-page` with its urgent mark swapped for an unseen one at the same counts: one resolved
 * while another arrived (a swap), news only by its mark. */
const swapped = (order: "fair" | "arrival", { atCap = false, mark = NEW(1) } = {}) =>
  page("first-page", (p) => {
    if (order === "arrival") ARRIVAL(p);
    if (atCap) p.urgent_open = CAPPED;
    p.ahead_marks = [{ id: mark, count: 1, rank: 0 }, p.ahead_marks[1]];
  });

describe("ledger N5: arrival order, its banner and the marks (zara's re-review N6, her N5 UI review B1 and N1, shesha's S1)", () => {
  test("a first page in arrival order: the banner, said once with the load, and no group lines", async () => {
    const d = await openDashboard({ queue: fixture("queue", "arrival-page") });
    assert.deepEqual(d.view().queue.orderNote, { kind: "arrival", text: ARRIVAL_BANNER });
    assert.ok(d.state().announcements.polite.endsWith(` ${ARRIVAL_BANNER}`), d.state().announcements.polite);
    assert.match(
      html(d),
      /<p id="vp-queue-order" data-order="arrival" class="[^"]*"><span aria-hidden="true">ⓘ <\/span>The server could not group the queue by network in time/,
    );
    assert.equal(d.state().announcements.urgentSeq, 0);
  });

  test("the banner's words: true of a mixed list (N1), and what arrival order costs (N3)", () => {
    assert.match(ARRIVAL_BANNER, /some pages are read in arrival order/);
    assert.match(ARRIVAL_BANNER, /Pages read in arrival order show no network groups/);
    assert.match(ARRIVAL_BANNER, /New hand-offs appear at the end of their priority: watch the alerts and the counts\.$/);
    for (const text of [ARRIVAL_BANNER, FAIR_AGAIN_NOTE]) assert.match(text, POLITE_ALPHABET);
  });

  test("a fair page has no banner", async () => {
    const d = await openDashboard();
    assert.equal(d.view().queue.orderNote, null);
    assert.ok(!html(d).includes("vp-queue-order"));
  });

  test("marksComplete: every urgent and unscreened hand-off marked", () => {
    const read = parseQueuePage(body("queue", "first-page"))!;
    assert.equal(marksComplete(read), true);
    assert.equal(marksComplete({ ...read, urgentOpen: CAPPED }), false);
    assert.equal(marksComplete({ ...read, aheadMarks: read.aheadMarks.slice(1) }), false);
  });

  test("B1 (zara's P1): below the cap the order changes no mark, so a swap in the read that changes it is announced", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), swapped("arrival"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 1);
    assert.match(d.state().announcements.urgent, /An urgent one is past the first page/);
    assert.equal(d.view().queue.orderNote?.kind, "arrival");
  });

  test("control: at the cap, a swap in the same order is announced", async () => {
    const d = await openDashboard({ queue: capped("fair") });
    d.api.on(ROUTE.queue(), swapped("fair", { atCap: true }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 1);
  });

  test("at the cap, a poll's first read in a new order is its baseline (the remaining gap: one per order)", async () => {
    const d = await openDashboard({ queue: capped("fair") });
    d.api.on(ROUTE.queue(), swapped("arrival", { atCap: true }), swapped("arrival", { atCap: true }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 0, "its 100 marks are other items: never news");
    assert.equal(d.state().announcements.urgent, "");
    assert.equal(d.view().queue.pastFirstPage, null);
    assert.deepEqual(d.view().queue.orderNote, { kind: "arrival", text: ARRIVAL_BANNER });
    assert.equal(d.state().announcements.polite, ARRIVAL_BANNER, "the first read in arrival order is said, on a poll too");
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 0, "and the next read in that order finds them seen");
  });

  test("S1 (zara's P2): reads that flip at the cap: after one read in each order every swap is announced; the banner is said once and stays", async () => {
    const d = await openDashboard({ queue: capped("fair") });
    d.api.on(ROUTE.queue(), capped("arrival"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.polite, ARRIVAL_BANNER);
    for (let k = 1; k <= 6; k += 1) {
      d.api.on(ROUTE.queue(), swapped(k % 2 === 1 ? "fair" : "arrival", { atCap: true, mark: NEW(k) }));
      await d.timers.advance(POLL_INTERVAL_MS);
      assert.equal(d.state().announcements.urgentSeq, k, `flip ${k}: its swap is news`);
      assert.equal(d.view().queue.orderNote?.kind, "arrival", `flip ${k}: the banner stays up`);
      assert.equal(d.state().announcements.polite, ARRIVAL_BANNER, `flip ${k}: nothing said again`);
    }
  });

  test("S1: the episode ends after FAIR_STREAK fair reads in a row, said once; the note stays until the member's reload", async () => {
    assert.equal(FAIR_STREAK, 3);
    const d = await openDashboard({ queue: fixture("queue", "arrival-page") });
    const loaded = d.state().announcements.polite;
    d.api.always(ROUTE.queue(), fixture("queue", "first-page"));
    for (let k = 1; k < FAIR_STREAK; k += 1) {
      await d.timers.advance(POLL_INTERVAL_MS);
      assert.equal(d.view().queue.orderNote?.kind, "arrival", `fair read ${k}: still the banner`);
      assert.equal(d.state().announcements.polite, loaded);
    }
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.deepEqual(d.view().queue.orderNote, { kind: "fair", text: FAIR_AGAIN_NOTE });
    assert.equal(d.state().announcements.polite, FAIR_AGAIN_NOTE);
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.view().queue.orderNote?.kind, "fair", "the note stays");
    await act(() => d.controller.reloadQueue());
    assert.equal(d.view().queue.orderNote, null);
  });

  test("S1: an arrival read inside the streak starts it again, and the banner is not said again", async () => {
    const d = await openDashboard({ queue: fixture("queue", "arrival-page") });
    const loaded = d.state().announcements.polite;
    for (const name of ["first-page", "first-page", "arrival-page", "first-page", "first-page"]) {
      d.api.on(ROUTE.queue(), fixture("queue", name));
      await d.timers.advance(POLL_INTERVAL_MS);
      assert.equal(d.view().queue.orderNote?.kind, "arrival");
      assert.equal(d.state().announcements.polite, loaded);
    }
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.view().queue.orderNote?.kind, "fair");
  });

  test("N1: an arrival page shown (a fair page 1 and an arrival page 2) keeps the banner however many fair reads", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(`?cursor=${FIRST_CURSOR}`), page("second-page", ARRIVAL));
    await act(() => d.controller.loadMore());
    assert.equal(d.state().queue.pages, 2);
    assert.equal(d.view().queue.orderNote?.kind, "arrival");
    assert.ok(d.state().announcements.polite.endsWith(` ${ARRIVAL_BANNER}`), "said with the Load more");
    d.api.always(ROUTE.queue(), fixture("queue", "first-page"));
    for (let k = 0; k < FAIR_STREAK + 1; k += 1) await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.view().queue.orderNote?.kind, "arrival", "the arrival page is still shown");
    await act(() => d.controller.reloadQueue());
    assert.equal(d.view().queue.orderNote?.kind, "fair", "a fair page 1 replaced it: the episode ends");
    assert.ok(d.state().announcements.polite.endsWith(` ${FAIR_AGAIN_NOTE}`));
  });

  test("the load path: at the cap, a Load more's first read in a new order is its baseline, and a later read in it compares", async () => {
    const d = await openDashboard({ queue: capped("fair") });
    d.api.on(ROUTE.queue(`?cursor=${FIRST_CURSOR}`), page("second-page", (p) => {
      ARRIVAL(p);
      p.urgent_open = CAPPED;
      p.ahead_marks = [{ id: NEW(1), count: 1, rank: 0 }, p.ahead_marks[1]];
    }));
    await act(() => d.controller.loadMore());
    assert.equal(d.state().queue.pages, 2, "applied, not dropped as news");
    assert.equal(d.state().announcements.urgentSeq, 0);
    d.api.on(ROUTE.queue(), swapped("arrival", { atCap: true, mark: NEW(2) }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 1, "arrival is read now: its next swap is news");
  });

  test("control for the load path: below the cap, a Load more in a new order with an unseen mark is news", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(`?cursor=${FIRST_CURSOR}`), page("second-page", (p) => {
      ARRIVAL(p);
      p.ahead_marks = [{ id: NEW(1), count: 1, rank: 0 }, p.ahead_marks[1]];
    }));
    d.api.on(ROUTE.queue(), swapped("fair"));
    await act(() => d.controller.loadMore());
    assert.equal(d.state().queue.pages, 1, "dropped for the first page, which announces it");
    assert.equal(d.state().announcements.urgentSeq, 1);
  });

  test("a count that rose with an order change is still announced", async () => {
    const d = await openDashboard({ queue: capped("fair") });
    d.api.on(ROUTE.queue(), page("urgent-raised", (p) => {
      ARRIVAL(p);
      p.urgent_open = CAPPED + 1;
    }));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.urgentSeq, 1);
    assert.match(d.state().announcements.urgent, /^Urgent alert 1: new or updated urgent hand-off\. 151 urgent not resolved/);
  });

  test("sameItems reads the group fields: with two pages shown, a page 1 that differs only in them offers a reload", async () => {
    const cursor = "v3.2.2.1795521840000000.a20000000000400080000000000000d1";
    for (const change of [
      (p: Page) => { p.items[5].group_size = 3; p.items[8].group_size = 3; },
      (p: Page) => { p.items[8].group_position = 1; p.items[8].group_size = 1; p.items[5].group_size = 1; },
    ]) {
      const d = await openDashboard({ queue: page("groups", (p) => { p.next_cursor = cursor; }) });
      d.api.on(ROUTE.queue(`?cursor=${cursor}`), page("groups", (p) => { p.items = [p.items[4]]; }));
      await act(() => d.controller.loadMore());
      assert.equal(d.state().queue.pages, 2);
      d.api.on(ROUTE.queue(), page("groups", change));
      await d.timers.advance(POLL_INTERVAL_MS);
      assert.equal(d.state().queue.stale, true);
    }
  });
});

describe("ledger N5: paging (zara N1; shesha's S2 and S3)", () => {
  test("appending keeps each id once and the first place it was shown", () => {
    const shown = parseQueuePage(body("queue", "first-page"))!.items;
    const next = parseQueuePage(body("queue", "groups"))!.items;
    const merged = appendNew(shown, next);
    assert.deepEqual(merged.slice(0, 5).map((item) => item.id), [H(1), H(2), H(3), H(4), H(5)]);
    assert.equal(new Set(merged.map((item) => item.id)).size, merged.length);
    assert.deepEqual(merged.slice(5).map((item) => item.id), [F(1), R, F(2), F(3), N2]);
  });

  test("Load more that repeats an item (a fair cursor read in arrival order) shows it once", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(`?cursor=${FIRST_CURSOR}`), page("arrival-page", (p) => { p.next_cursor = null; }));
    await act(() => d.controller.loadMore());
    assert.deepEqual(d.view().queue.items.map((item) => item.id), [H(1), H(2), H(3), H(4), H(5)]);
    assert.equal(d.state().queue.pages, 2);
  });

  test("an arrival walk's cursor (position 0) is sent back unchanged", async () => {
    const d = await openDashboard({ queue: fixture("queue", "arrival-page") });
    d.api.on(ROUTE.queue(`?cursor=${ARRIVAL_CURSOR}`), page("second-page", ARRIVAL));
    await act(() => d.controller.loadMore());
    assert.equal(d.api.calls.at(-1)?.path, `/v1/staff/handoffs?cursor=${ARRIVAL_CURSOR}`);
    assert.equal(d.state().queue.pages, 2);
  });

  test("fairCursor: a cursor whose position is not 0", () => {
    assert.equal(fairCursor(FIRST_CURSOR), true);
    assert.equal(fairCursor(ARRIVAL_CURSOR), false);
    assert.equal(fairCursor(null), false);
  });

  test("S2 (zara's P3): an arrival walk never restarts: every Load more advances while others resolve", async () => {
    let urgent = 60;
    const first = () => page("arrival-page", (p) => { p.urgent_open = urgent; });
    const d = await openDashboard({ queue: first() });
    for (let press = 1; press <= 3; press += 1) {
      urgent -= 1; // another staff member resolved one since the last read
      d.api.on(ROUTE.queue(`?cursor=${ARRIVAL_CURSOR}`), page("second-page", (p) => {
        ARRIVAL(p);
        p.urgent_open = urgent;
        p.next_cursor = ARRIVAL_CURSOR;
      }));
      d.api.on(ROUTE.queue(), first());
      await act(() => d.controller.loadMore());
      assert.equal(d.state().queue.pages, press + 1, `press ${press} advanced`);
      assert.equal(d.view().queue.skipped, null, "an arrival keyset never moves");
      assert.equal(d.view().queue.note, null);
    }
    assert.equal(d.api.count(ROUTE.queue()), 1, "page 1 was read once, at the start");
  });

  test("S2: an arrival walk ignores the member's own resolve too: the answer in flight is kept, and Load more goes on", async () => {
    const d = await openDashboard({ queue: fixture("queue", "arrival-page") });
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    const held = new Held();
    d.api.on(ROUTE.queue(`?cursor=${ARRIVAL_CURSOR}`), held);
    d.controller.loadMore();
    await settle();
    d.controller.setLabel("needed");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-resolved"));
    await act(() => d.controller.resolve());
    held.release(page("second-page", (p) => { ARRIVAL(p); p.next_cursor = ARRIVAL_CURSOR; }));
    await settle();
    assert.equal(d.state().queue.pages, 2, "applied, not dropped");
    assert.equal(d.state().queue.restart, true);
    d.api.on(ROUTE.queue(`?cursor=${ARRIVAL_CURSOR}`), page("second-page", ARRIVAL));
    await act(() => d.controller.loadMore());
    assert.equal(d.api.calls.at(-1)?.path, `/v1/staff/handoffs?cursor=${ARRIVAL_CURSOR}`, "never page 1 again");
    assert.equal(d.state().queue.pages, 3);
  });

  test("S2: on a fair walk, a count that fell on a poll with two pages keeps them and offers the reload, said politely", async () => {
    const twoUrgent = (p: Page) => { p.urgent_open = 2; };
    const d = await openDashboard({ queue: page("first-page", twoUrgent) });
    const second = "v3.3.1.1795520580000000.a1000000000040008000000000000007";
    d.api.on(ROUTE.queue(`?cursor=${FIRST_CURSOR}`), page("second-page", (p) => { twoUrgent(p); p.next_cursor = second; }));
    await act(() => d.controller.loadMore());
    d.api.on(ROUTE.queue(), fixture("queue", "first-page")); // urgent 2 -> 1: someone else resolved one
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().queue.restart, false, "only the member's own resolve restarts");
    assert.equal(d.state().queue.pages, 2);
    assert.equal(d.view().queue.skipped, PAGING_SKIPPED);
    assert.equal(d.view().queue.stale, false, "one note, one button");
    assert.equal(d.state().announcements.polite, PAGING_SKIPPED);
    assert.match(PAGING_SKIPPED, POLITE_ALPHABET);
    const markup = html(d);
    assert.match(markup, /<p id="vp-queue-skipped">Hand-offs were resolved or expired while you were paging/);
    assert.match(markup, /aria-describedby="vp-queue-skipped"[^>]*>Reload from the first page<\/button>/);
    assert.ok(!/role="alert"[^>]*>Hand-offs were resolved/.test(markup));
    d.api.on(ROUTE.queue(`?cursor=${second}`), fixture("queue", "second-page"));
    await act(() => d.controller.loadMore());
    assert.equal(d.api.calls.at(-1)?.path, `/v1/staff/handoffs?cursor=${second}`, "Load more goes on");
    assert.equal(d.view().queue.skipped, PAGING_SKIPPED, "kept until a first page");
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.reloadQueue());
    assert.equal(d.view().queue.skipped, null);
  });

  test("S2: a fair Load more answer whose count fell is appended, with the note, and nothing announced", async () => {
    const d = await openDashboard({ queue: page("first-page", (p) => { p.urgent_open = 2; }) });
    d.api.on(ROUTE.queue(`?cursor=${FIRST_CURSOR}`), fixture("queue", "second-page")); // urgent 1
    await act(() => d.controller.loadMore());
    assert.equal(d.state().queue.pages, 2);
    assert.ok(d.view().queue.items.some((item) => item.id === H(7)));
    assert.equal(d.view().queue.skipped, PAGING_SKIPPED);
    assert.ok(d.state().announcements.polite.endsWith(` ${PAGING_SKIPPED}`), d.state().announcements.polite);
    assert.equal(d.state().announcements.urgentSeq, 0, "a fall is never news");
  });

  test("the member's resolve while a fair Load more is out: dropped for the first page; the note is seen and said, not an alert (S3)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    const held = new Held();
    d.api.on(ROUTE.queue(`?cursor=${FIRST_CURSOR}`), held);
    d.controller.loadMore();
    await settle();
    d.controller.setLabel("needed");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-resolved"));
    await act(() => d.controller.resolve());
    assert.equal(d.state().queue.restart, true, "the refresh waited for the load in flight");
    d.api.on(ROUTE.queue(), fixture("queue", "decision-resolved"));
    held.release(fixture("queue", "second-page"));
    await settle();
    assert.equal(d.state().queue.pages, 1);
    assert.ok(!d.view().queue.items.some((item) => item.id === H(7)));
    assert.equal(d.view().queue.note, RESTARTED);
    assert.equal(d.view().queue.error, null);
    assert.equal(d.state().announcements.polite, RESTARTED);
    assert.equal(d.state().queue.restart, false, "a first page read after the resolve starts a walk");
    const markup = html(d);
    assert.match(markup, /<p id="vp-queue-note" class="[^"]*">A hand-off was resolved while you were paging/);
    assert.ok(!new RegExp(`role="alert"[^>]*>${RESTARTED.replace(/[.:]/g, "\\$&")}`).test(markup), "not an alert");
    assert.match(RESTARTED, POLITE_ALPHABET);
  });

  test("S2: after the member's resolve whose own refresh failed, Load more on a fair walk reads page 1 again, with the note", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    d.controller.setLabel("needed");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-resolved"));
    d.api.on(ROUTE.queue(), fixture("queue", "store-unavailable")); // the resolve's own refresh
    await act(() => d.controller.resolve());
    assert.equal(d.state().queue.restart, true);
    d.api.on(ROUTE.queue(), fixture("queue", "decision-resolved"));
    await act(() => d.controller.loadMore());
    assert.equal(d.api.count(ROUTE.queue(`?cursor=${FIRST_CURSOR}`)), 0, "never the cursor read before the resolve");
    assert.equal(d.state().queue.pages, 1);
    assert.equal(d.view().queue.note, RESTARTED);
    assert.equal(d.state().announcements.polite, RESTARTED);
  });

  test("S2: a poll with news replaces the pages with page 1 and drops the skip note", async () => {
    const d = await openDashboard({ queue: page("first-page", (p) => { p.urgent_open = 2; }) });
    d.api.on(ROUTE.queue(`?cursor=${FIRST_CURSOR}`), fixture("queue", "second-page"));
    await act(() => d.controller.loadMore());
    assert.equal(d.view().queue.skipped, PAGING_SKIPPED);
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().queue.pages, 1);
    assert.equal(d.view().queue.skipped, null);
  });

  test("a resolve whose own refresh reads the first page leaves nothing to restart", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    d.controller.setLabel("needed");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-resolved"));
    d.api.on(ROUTE.queue(), fixture("queue", "decision-resolved"));
    await act(() => d.controller.resolve());
    assert.equal(d.state().queue.restart, false);
    assert.equal(d.view().queue.note, null);
  });
});
