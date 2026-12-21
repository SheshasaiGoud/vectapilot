/**
 * Ledger N5's dashboard in a real browser (urgent-queue flood grouping; `docs/plans/m10-pr-checks.md`,
 * "N5 — m10/queue-grouping", §4 and §6 "UI"): an open group reached by keyboard ("Show all n", a
 * disclosure with `aria-expanded`), its 404, the burst line with "from Z networks", and the
 * arrival-order banner after an order change, each state in both projects (360×800 and 1280×800,
 * reduced motion) and ending with axe, reflow and a visible focus ring at every Tab stop
 * (`expectStaffChecks`). The API is stubbed from `fixtures/staff/queue.json` (`groups`,
 * `group-of`, `group-not-found`, `burst`, `arrival-page`), which the fixture guard checks against
 * the API's models: $0 and closed.
 */

import { ARRIVAL_BANNER, BURST_LINE, GROUP_GONE, PAGING_SKIPPED } from "../src/staff/core/announce.ts";
import { expect, staffFixture, test } from "./support/stack.ts";
import type { FixtureCase } from "./support/stack.ts";
import { DETAIL, H, QUEUE, Staff, expectStaffChecks } from "./support/staff.ts";

const F = (n: number) => `a2000000-0000-4000-8000-0000000000f${n.toString(16)}`;
const R = "a2000000-0000-4000-8000-0000000000e1";
const GROUP_OF = (id: string) => `${QUEUE}?group_of=${id}`;
const SHOW_ALL = "Show all 3 hand-offs from the same network";

type Body = Record<string, unknown> & { items: Record<string, unknown>[]; next_cursor: string | null };
/** A copy of a fixture case with its body changed (the fixture guard checks the cases themselves). */
function changed(file: string, name: string, change: (body: Body) => void): FixtureCase {
  const reply = staffFixture(file, name);
  const body = structuredClone(reply.body) as Body;
  change(body);
  return { ...reply, body };
}

test.describe("staff dashboard: urgent-queue flood grouping (ledger N5)", () => {
  test("an open group: Show all by keyboard lists the network's hand-offs in place; a member opens and focus returns to it", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(GROUP_OF(F(1)), staffFixture("queue", "group-of"));
    stack.on(DETAIL(F(3)), staffFixture("handoff-detail", "not-found")); // its text is not this test's subject
    await s.open({ queue: [staffFixture("queue", "groups")] });
    await s.ready();
    // The rows: text inside each row, the other network's item 2nd with no line.
    await expect(s.item(F(1))).toContainText("2 more from the same network");
    await expect(s.item(F(2))).toContainText("Same network as an earlier hand-off (2 of 3)");
    await expect(s.item(R)).not.toContainText("network");
    const rows = page.locator("ul[aria-label='Hand-offs, most urgent first'] > li > button");
    await expect(rows.nth(1)).toHaveId(`vp-item-${R}`);
    await expect(page.locator("#vp-queue-counts")).toHaveText("4 urgent not resolved from 2 networks, 1 unscreened not resolved.");
    // The disclosure, closed: its name starts with the visible words (2.5.3), its state is said.
    const showAll = page.getByRole("button", { name: SHOW_ALL, exact: true });
    await expect(showAll).toHaveText("▸ Show all 3 hand-offs from the same network");
    await expect(showAll).toHaveAttribute("aria-expanded", "false");
    await expect(showAll).not.toHaveAttribute("aria-controls");
    await expectStaffChecks(page, "groups, closed");

    await s.press(showAll);
    await expect(showAll).toHaveAttribute("aria-expanded", "true");
    await expect(showAll).toHaveAttribute("aria-controls", `vp-group-${F(1)}`);
    await expect(showAll).toBeFocused(); // pressing it moves nothing
    const members = page.getByRole("list", { name: "Hand-offs from the same network", exact: true });
    await expect(members.getByRole("listitem")).toHaveCount(3);
    await expect(members.getByRole("listitem").nth(0)).toContainText("First from the same network (1 of 3)");
    await expect(members.getByRole("listitem").nth(2)).toContainText("Same network as an earlier hand-off (3 of 3)");
    await expect(page.locator("#vp-polite-live")).toHaveText("Listed 3 hand-offs from the same network.");
    await expect(s.urgentLive).toHaveText(""); // a group read announces nothing
    expect(stack.calls.map((call) => call.path)).toContain(`/v1/staff/handoffs?group_of=${F(1)}`);
    // No group action: the only buttons in the group are its rows (claim and resolve stay per item).
    await expect(page.locator(`#vp-group-${F(1)} button`)).toHaveCount(3);
    await expectStaffChecks(page, "groups, open");

    const member = page.locator(`#vp-member-${F(1)}-${F(3)}`);
    await s.press(member);
    await expect(page.locator("#vp-detail-heading")).toBeFocused();
    await s.press(s.button("Back to the queue"));
    await expect(member).toBeFocused(); // back to the row that opened it, not the page's own row

    await s.press(showAll);
    await expect(showAll).toHaveAttribute("aria-expanded", "false");
    await expect(members).toHaveCount(0);
    await expect(showAll).toBeFocused();
  });

  test("Show all's 404: a fixed message in place, said as an alert", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(GROUP_OF(F(1)), staffFixture("queue", "group-not-found"));
    await s.open({ queue: [staffFixture("queue", "groups")] });
    await s.ready();
    await s.press(page.getByRole("button", { name: SHOW_ALL, exact: true }));
    const alert = page.locator(`#vp-group-${F(1)} [role='alert']`);
    await expect(alert).toHaveText(GROUP_GONE);
    await expect(page.getByRole("list", { name: "Hand-offs from the same network" })).toHaveCount(0);
    await expectStaffChecks(page, "group 404");
  });

  test("a burst: the burst line and the networks are seen outside the sections, not live", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open({ queue: [staffFixture("queue", "burst")] });
    await s.ready();
    const burst = page.locator("#vp-queue-burst");
    await expect(burst).toHaveText(BURST_LINE);
    await expect(burst).not.toHaveAttribute("aria-live");
    await expect(burst).not.toHaveAttribute("role");
    await expect(page.locator("#vp-queue-counts")).toHaveText("12 urgent not resolved from 2 networks, 0 unscreened not resolved.");
    await expect(s.item(F(1))).toContainText("10 more from the same network");
    const rows = page.locator("ul[aria-label='Hand-offs, most urgent first'] > li > button");
    await expect(rows.nth(1)).toHaveId(`vp-item-${R}`); // the other network's item stays 2nd
    expect(await page.title()).toMatch(/^[A-Za-z0-9 (),]+$/); // S18: fixed words and counts only
    await expectStaffChecks(page, "burst");
  });

  test("the order changes to arrival on a poll: the banner, said politely, nothing announced, no group rows", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    // The same hand-offs and marks, read in arrival order (below the marks' cap: nothing is news).
    const arrival = changed("queue", "groups", (body) => {
      body.order = "arrival";
      for (const item of body.items) Object.assign(item, { group_position: null, group_size: null });
    });
    await s.open({ queue: [staffFixture("queue", "groups"), arrival] });
    await s.ready();
    await expect(page.locator("#vp-queue-order")).toHaveCount(0);
    await page.clock.runFor(10_000);
    const banner = page.locator("#vp-queue-order");
    await expect(banner).toHaveText(`ⓘ ${ARRIVAL_BANNER}`);
    await expect(banner).toHaveAttribute("data-order", "arrival");
    await expect(banner).not.toHaveAttribute("aria-live");
    await expect(page.locator("#vp-polite-live")).toHaveText(ARRIVAL_BANNER);
    await expect(s.urgentLive).toHaveText(""); // re-baselined: only the order changed
    await expect(page.getByRole("button", { name: /^Show all/ })).toHaveCount(0);
    await expect(page.getByText("more from the same network")).toHaveCount(0);
    await expectStaffChecks(page, "arrival banner");
  });

  test("someone else's resolve during a fair walk: the pages stay and a note offers the reload, seen and said, not an alert", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    const first = staffFixture("queue", "first-page");
    const cursor = (first.body as Body).next_cursor;
    const twoUrgent = changed("queue", "first-page", (body) => { body.urgent_open = 2; });
    stack.on(`${QUEUE}?cursor=${cursor}`, changed("queue", "second-page", (body) => {
      body.urgent_open = 2;
      body.next_cursor = "v3.3.1.1795520580000000.a1000000000040008000000000000007";
    }));
    await s.open({ queue: [twoUrgent, first] }); // then urgent 2 -> 1 on the poll
    await s.ready();
    await s.press(s.button("Load more hand-offs"));
    await expect(s.item(H(7))).toBeVisible();
    await page.clock.runFor(10_000);
    const note = page.locator("#vp-queue-skipped");
    await expect(note).toHaveText(PAGING_SKIPPED);
    await expect(page.locator("#vp-polite-live")).toHaveText(PAGING_SKIPPED);
    await expect(page.getByRole("alert").filter({ hasText: "paging" })).toHaveCount(0);
    await expect(s.item(H(7))).toBeVisible(); // the pages are kept
    const reload = page.getByRole("button", { name: "Reload from the first page", exact: true });
    await expect(reload).toHaveCount(1); // one note, one button
    await expect(reload).toHaveAccessibleDescription(PAGING_SKIPPED);
    await expectStaffChecks(page, "paging skipped");
    await s.press(reload);
    await expect(note).toHaveCount(0);
    await expect(s.item(H(7))).toHaveCount(0);
  });
});
