/**
 * The staff dashboard's hand-off queue and detail in a real browser (M8 PR 5; D8 (a)): every
 * state in both projects (360×800 and 1280×800, reduced motion), keyboard only, axe per state
 * with the plan's pass rule, the API stubbed in the browser (`support/stack.ts`): $0, closed, and
 * any request no stub answers fails the test. M9 PR 6b adds Z5: an arrival known only by its
 * mark (`ahead_marks`) is announced and reached by Load more.
 */

import { BASE_TITLE } from "../src/staff/core/announce.ts";
import { press } from "./support/checks.ts";
import { Gate, expect, staffFixture, test } from "./support/stack.ts";
import { CLAIM, DETAIL, EXTRACTIONS, H, ME_ROUTE, QUEUE, RESOLVE, Staff, expectStaffChecks } from "./support/staff.ts";

const GUARD_ERROR_NOTICE = "Safety check could not run: treat as a possible emergency";
const LANGUAGE_NOTICE = "The safety check could not read this language: treat as a possible emergency";
const CURSOR = "v3.3.1.1795520520000000.a1000000000040008000000000000005";
const Z5_CURSOR = "v3.0.1.1795521000000000.a1000000000040008000000000000001";
const Z5_NEW = "a1000000-0000-4000-8000-00000000000a";
const Z5_ALERT =
  "Urgent alert 1: new or updated unscreened hand-off: its safety check could not run. 2 urgent not resolved, 1 unscreened not resolved. " +
  "The queue was reloaded from the first page. An unscreened one is past the first page: use Load more hand-offs to reach it.";
const Z5_NOTE = "A new or updated unscreened hand-off is past the first page: use Load more hand-offs to reach it.";
const FILTER_NOTE =
  "Urgent and unscreened hand-offs (the safety check could not run on the message) are shown whatever the filters say, until they are resolved.";

test.describe("staff dashboard: the queue", () => {
  test("not signed in: log in with a link, nothing else requested", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open({ me: [staffFixture("me", "unauthorized")], queue: [] });
    await expect(page.locator("#vp-signed-out")).toHaveText(/You are not logged in/);
    await expect(page.locator("#vp-signed-out")).toHaveAttribute("role", "alert");
    expect(stack.calls.map((call) => call.path)).toEqual(["/v1/staff/me"]);
    await expect(page).toHaveTitle(BASE_TITLE);
    await expectStaffChecks(page, "not signed in", { controls: false });
  });

  test("the queue: priority as text and shape, PR 3's readings, the title counts urgent", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open();
    await s.ready();
    await expect(page.getByText("Reviewer One (synthetic)")).toBeVisible();
    const urgent = s.item(H(1));
    await expect(urgent.locator("[data-priority='urgent']")).toHaveText("▲Urgent");
    await expect(urgent.locator("[data-priority='urgent'] [aria-hidden='true']")).toHaveText("▲");
    await expect(urgent).toContainText(GUARD_ERROR_NOTICE);
    await expect(urgent).not.toContainText("System");
    await expect(s.item(H(2))).toContainText(LANGUAGE_NOTICE);
    await expect(s.item(H(2)).locator("[data-priority='high']")).toHaveText("◆High");
    await expect(s.item(H(5))).toContainText("System: no one decided this hand-off");
    await expect(page.getByText("5 hand-offs shown · 1 urgent not resolved, 1 unscreened not resolved")).toBeVisible();
    await expect(page).toHaveTitle(`(1 urgent, 1 unscreened) ${BASE_TITLE}`);
    await expect(s.urgentLive).toHaveAttribute("aria-live", "assertive");
    await expect(s.urgentLive).toHaveText("");
    await expect(s.urgentLive).toHaveClass("sr-only"); // zara's Z3: what is seen is the counts line
    await expect(page.locator("#vp-queue-counts")).toHaveText("1 urgent not resolved, 1 unscreened not resolved.");
    await expect(page.locator("#vp-polite-live")).toHaveText(
      "Queue loaded: 5 hand-offs shown. 1 urgent not resolved, 1 unscreened not resolved.", // Z4
    );
    await expectStaffChecks(page, "queue");
  });

  test("filters by keyboard go to the server; an urgent and an unscreened item stay under every filter", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    // Arrow keys check each radio on the way, and each choice reads the queue again: every
    // combination is answered as the server would (an urgent item under every one of them).
    for (const status of ["", "status=open", "status=claimed", "status=resolved"]) {
      for (const system of ["", "system=true", "system=false"]) {
        const query = [status, system].filter(Boolean).join("&");
        if (query === "") continue;
        const reply = status === "status=resolved" ? "resolved" : system === "system=true" ? "system-only" : "urgent-only";
        stack.on(`${QUEUE}?${query}`, staffFixture("queue", reply));
      }
    }
    await s.open();
    await s.ready();
    await s.chooseRadio("vp-system", "Hide system");
    await expect(s.item(H(8))).toBeVisible();
    await expect(s.item(H(1))).toContainText(GUARD_ERROR_NOTICE);
    await expect(s.item(H(2))).toContainText(LANGUAGE_NOTICE);
    await s.chooseRadio("vp-status", "Resolved");
    await expect(s.item(H(7))).toContainText("Resolved");
    await expect(s.item(H(1))).toContainText(GUARD_ERROR_NOTICE);
    await expect(s.item(H(2))).toContainText(LANGUAGE_NOTICE);
    await expect(s.item(H(2))).toContainText("Claimed");
    expect(stack.calls.map((call) => call.path)).toContain("/v1/staff/handoffs?status=resolved&system=false");
    await expect(page.getByText(FILTER_NOTE)).toBeVisible();
    await expectStaffChecks(page, "filters");
  });

  test("keyset paging, then a refused cursor reloads from the first page", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(`${QUEUE}?cursor=${CURSOR}`, staffFixture("queue", "invalid-cursor"));
    await s.open();
    await s.ready();
    await s.press(s.button("Load more hand-offs"));
    await expect(page.locator("#vp-queue-note")).toHaveText("The next page was out of date, so the queue was reloaded from the first page.");
    await expect(page.locator("#vp-queue-note")).toBeVisible();
    // A note, said politely, never an alert (zara's N5 UI review, S3).
    await expect(page.getByRole("alert").filter({ hasText: "out of date" })).toHaveCount(0);
    await expect(page.locator("#vp-polite-live")).toHaveText("The next page was out of date, so the queue was reloaded from the first page.");
    expect(stack.count(QUEUE)).toBe(2);
    await expectStaffChecks(page, "invalid cursor");
  });

  test("urgent_open rises on a poll (10 s): announced, counted in the title, reloaded from page 1", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(`${QUEUE}?cursor=${CURSOR}`, staffFixture("queue", "second-page"));
    await s.open({ queue: [staffFixture("queue", "first-page"), staffFixture("queue", "urgent-raised")] });
    await s.ready();
    await s.press(s.button("Load more hand-offs"));
    await expect(s.item(H(7))).toBeVisible();
    await page.clock.runFor(10_000);
    await expect(s.urgentLive).toHaveText(
      "Urgent alert 1: new or updated urgent hand-off. 2 urgent not resolved, 1 unscreened not resolved. The queue was reloaded from the first page.",
    );
    await expect(page).toHaveTitle(`(2 urgent, 1 unscreened) ${BASE_TITLE}`);
    await expect(page.locator("ul[aria-label='Hand-offs, most urgent first'] > li").first()).toContainText("A safety screen flagged the message");
    await expect(s.item(H(7))).toHaveCount(0); // page 2 is gone: reloaded from page 1
    const title = await page.title();
    expect(title).toMatch(/^[A-Za-z0-9 (),]+$/); // S18: fixed words and counts only
    await expectStaffChecks(page, "urgent rise");
  });

  test("unscreened_open rises on a poll: announced, both counts in the title, reloaded from page 1; a fall empties it", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(`${QUEUE}?cursor=${CURSOR}`, staffFixture("queue", "second-page"));
    // Load, poll (a new high guard_error: unscreened_open 1 → 2), poll (it is resolved: 2 → 1).
    await s.open({ queue: [staffFixture("queue", "first-page"), staffFixture("queue", "unscreened-raised"), staffFixture("queue", "first-page")] });
    await s.ready();
    await s.press(s.button("Load more hand-offs"));
    await expect(s.item(H(7))).toBeVisible();
    await page.clock.runFor(10_000);
    await expect(s.urgentLive).toHaveText(
      "Urgent alert 1: new or updated unscreened hand-off: its safety check could not run. " +
        "1 urgent not resolved, 2 unscreened not resolved. The queue was reloaded from the first page.",
    );
    await expect(page).toHaveTitle(`(1 urgent, 2 unscreened) ${BASE_TITLE}`);
    await expect(page.getByText("6 hand-offs shown · 1 urgent not resolved, 2 unscreened not resolved")).toBeVisible();
    const rows = page.locator("ul[aria-label='Hand-offs, most urgent first'] > li");
    await expect(rows.nth(2)).toContainText(GUARD_ERROR_NOTICE); // right after the urgent and the older unscreened item
    await expect(s.item(H(9)).locator("[data-priority='high']")).toHaveText("◆High");
    await expect(s.item(H(9))).not.toContainText("System");
    await expect(s.item(H(7))).toHaveCount(0); // page 2 is gone: reloaded from page 1
    expect(await page.title()).toMatch(/^[A-Za-z0-9 (),]+$/); // S18: fixed words and counts only
    await expectStaffChecks(page, "unscreened rise");
    await page.clock.runFor(10_000);
    await expect(s.item(H(9))).toHaveCount(0);
    await expect(s.urgentLive).toHaveText(""); // a fall is never announced, and the old count goes
    await expect(page).toHaveTitle(`(1 urgent, 1 unscreened) ${BASE_TITLE}`);
    await expect(page.locator("#vp-queue-counts")).toHaveText("1 urgent not resolved, 1 unscreened not resolved.");
    await expectStaffChecks(page, "unscreened fall");
  });

  test("Z5 (M9 PR 6b): one resolved beyond an all-urgent page 1 while another arrived: announced by its mark, reached by Load more", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(`${QUEUE}?cursor=${Z5_CURSOR}`, staffFixture("queue", "z5-second-page"));
    // Load (page 1 all urgent, the Telugu item beyond it), then every poll: it was resolved and a
    // new high guard_error arrived beyond page 1. Page 1 and both counts read the same.
    await s.open({ queue: [staffFixture("queue", "z5-before"), staffFixture("queue", "z5-after")] });
    await s.ready();
    await expect(s.item(H(8))).toBeVisible();
    await expect(s.urgentLive).toHaveText("");
    await page.clock.runFor(10_000);
    await expect(s.urgentLive).toHaveText(Z5_ALERT);
    await expect(page).toHaveTitle(`(2 urgent, 1 unscreened) ${BASE_TITLE}`);
    await expect(s.item(Z5_NEW)).toHaveCount(0); // past the first page, as the alert says
    // Seen too, not only heard (sofia's review): a note beside the button it names, not live.
    const note = page.locator("#vp-past-first-page");
    await expect(note).toHaveText(Z5_NOTE);
    await expect(note).not.toHaveAttribute("aria-live");
    await expect(s.button("Load more hand-offs")).toHaveAttribute("aria-describedby", "vp-past-first-page");
    expect(await page.title()).toMatch(/^[A-Za-z0-9 (),]+$/); // S18: fixed words and counts only
    await expectStaffChecks(page, "z5 mark announced");
    await s.press(s.button("Load more hand-offs"));
    await expect(s.item(Z5_NEW)).toBeVisible();
    await expect(s.item(Z5_NEW)).toContainText(GUARD_ERROR_NOTICE);
    await expect(note).toHaveCount(0); // the page that shows it ends the note
    await page.clock.runFor(10_000);
    await expect(s.urgentLive).toHaveText(Z5_ALERT); // the same marks again: never announced twice
    await expect(s.item(Z5_NEW)).toBeVisible(); // and the pages shown are kept
    await expectStaffChecks(page, "z5 reached by load more");
  });

  test("Z5 by Load more (M9 PR 6b, sofia's review): its answer with an unseen mark is dropped, page 1 is read again and announces it once", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(`${QUEUE}?cursor=${Z5_CURSOR}`, staffFixture("queue", "z5-second-page"));
    // Load z5-before; the next page already holds the new mark; page 1 read again is z5-after.
    await s.open({ queue: [staffFixture("queue", "z5-before"), staffFixture("queue", "z5-after")] });
    await s.ready();
    await expect(s.urgentLive).toHaveText("");
    const more = s.button("Load more hand-offs");
    await s.press(more);
    await expect(s.urgentLive).toHaveText(Z5_ALERT);
    await expect(s.item(Z5_NEW)).toHaveCount(0); // the dropped page was not added
    await expect(page.locator("#vp-past-first-page")).toHaveText(Z5_NOTE);
    // Focus stays on the button it pressed (still there: page 1 has a next page), never the page.
    await expect(more).toBeFocused();
    await expectStaffChecks(page, "z5 load more dropped");
    await s.press(more);
    await expect(s.item(Z5_NEW)).toBeVisible();
    await expect(page.locator("#vp-past-first-page")).toHaveCount(0);
    await expect(s.urgentLive).toHaveText(Z5_ALERT); // no second alert
    await expect(page.locator("#vp-queue-heading")).toBeFocused(); // the last page: as M8's Load more
    await expectStaffChecks(page, "z5 reached after the drop");
  });

  test("the queue cannot be read: the alert names it, nothing is shown in part", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open({ queue: [staffFixture("queue", "unreadable")] });
    await expect(page.getByRole("alert").filter({ hasText: "The queue could not be loaded" })).toHaveText(
      "The queue could not be loaded: urgent or unscreened hand-offs cannot be shown or announced until it is. " +
        "The answer could not be read.",
    );
    await expect(page).toHaveTitle(`(queue not loaded) ${BASE_TITLE}`);
    await expect(page.locator("ul[aria-label='Hand-offs, most urgent first']")).toHaveCount(0);
    await expectStaffChecks(page, "unreadable queue");
  });

  test("polls fail while on Review: an alert outside the sections and the title say so; recovery announces the rise", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(EXTRACTIONS, staffFixture("extractions", "needs-review"));
    // Load, two polls the store refuses (503), then a poll with a new unscreened item (zara's Z1).
    await s.open({
      queue: [
        staffFixture("queue", "first-page"),
        staffFixture("queue", "store-unavailable"),
        staffFixture("queue", "store-unavailable"),
        staffFixture("queue", "unscreened-raised"),
      ],
    });
    await s.ready();
    await s.press(s.button("Extraction review"));
    await expect(page.getByRole("heading", { level: 2, name: "Extraction review" })).toBeVisible();
    await page.clock.runFor(10_000);
    const problem = page.locator("#vp-queue-problem");
    await expect(problem).toHaveText(
      "The queue could not be refreshed: new urgent or unscreened hand-offs cannot be announced until it is. " +
        "Hand-offs cannot be read or changed now. Try again shortly.",
    );
    await expect(problem).toHaveAttribute("role", "alert");
    await expect(page).toHaveTitle(`(queue not refreshed) ${BASE_TITLE}`);
    await expect(page.locator("#vp-queue-counts")).toHaveText("As last read: 1 urgent not resolved, 1 unscreened not resolved.");
    await expectStaffChecks(page, "queue not refreshed");
    await page.clock.runFor(10_000); // fails again: nothing more is said
    await expect.poll(() => stack.count(QUEUE)).toBe(3);
    await expect(problem).toHaveCount(1);
    await page.clock.runFor(10_000);
    await expect(problem).toHaveCount(0);
    await expect(s.urgentLive).toHaveText(
      "Urgent alert 1: new or updated unscreened hand-off: its safety check could not run. " +
        "1 urgent not resolved, 2 unscreened not resolved. The queue was reloaded from the first page.",
    );
    await expect(page).toHaveTitle(`(1 urgent, 2 unscreened) ${BASE_TITLE}`);
    await expect(page.locator("#vp-queue-counts")).toHaveText("1 urgent not resolved, 2 unscreened not resolved.");
    await expectStaffChecks(page, "queue refreshed again");
  });

  test("who is signed in cannot be read: the title and an alert say so, and it recovers by itself in 10 s (pre-ship review)", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open({ me: [staffFixture("me", "session-unavailable"), staffFixture("me", "reviewer")] });
    const problem = page.locator("#vp-start-problem");
    await expect(problem).toHaveText(
      "The queue could not be loaded: urgent or unscreened hand-offs cannot be shown or announced until it is. " +
        "Sessions cannot be checked now. Try again shortly. The dashboard tries again every 10 seconds.",
    );
    await expect(problem).toHaveAttribute("role", "alert");
    await expect(page).toHaveTitle(`(queue not loaded) ${BASE_TITLE}`);
    await expectStaffChecks(page, "dashboard cannot start");
    await page.clock.runFor(10_000);
    await s.ready();
    await expect(problem).toHaveCount(0);
    await expect(page).toHaveTitle(`(1 urgent, 1 unscreened) ${BASE_TITLE}`);
    await expect(page.locator("#vp-polite-live")).toHaveText(
      "Queue loaded: 5 hand-offs shown. 1 urgent not resolved, 1 unscreened not resolved.",
    );
    expect(stack.count(ME_ROUTE)).toBe(2);
    await expectStaffChecks(page, "dashboard recovered");
  });

  test("Load more keeps keyboard focus while its page loads, then hands it to the queue's heading, never the page (pre-ship review)", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    const gate = new Gate();
    stack.on(`${QUEUE}?cursor=${CURSOR}`, gate);
    await s.open();
    await s.ready();
    const more = s.button("Load more hand-offs");
    await s.press(more);
    await gate.arrived;
    await expect(more).toBeFocused();
    await expect(more).toHaveAttribute("aria-disabled", "true");
    await expect(page.getByText("Loading more…")).toBeVisible();
    gate.release(staffFixture("queue", "second-page"));
    await expect(s.item(H(7))).toBeVisible();
    await expect(more).toHaveCount(0); // the last page: nothing more to load
    await expect(page.locator("#vp-queue-heading")).toBeFocused();
    await expectStaffChecks(page, "after the last page");
  });
});

test.describe("staff dashboard: one hand-off", () => {
  test("detail: masked message, guidance, intent, count, copyable trace id, read-only actions", async ({ page, stack, context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    const s = new Staff(page, stack);
    stack.on(DETAIL(H(3)), staffFixture("handoff-detail", "decision-open"));
    await s.open();
    await s.ready();
    await s.openItem(H(3));
    const detail = page.locator("#vp-detail");
    await expect(detail).toContainText("I was charged twice for my visit, my card ends [CARD]");
    await expect(detail).toContainText("No guidance was shown.");
    await expect(detail).toContainText("Complaint");
    await expect(detail).toContainText("1 hand-off");
    await expect(detail.locator("#vp-trace")).toHaveText("5c0a7b9e2d4f4a1b8c3e6d9f0a1b2c3d");
    await expect(detail).toContainText("Book General consultation on 2026-11-26 at 10:30 (30 minutes).");
    await expect(detail).toContainText("No summary available.");
    await expect(detail.getByRole("button", { name: /confirm/i })).toHaveCount(0);
    await s.press(s.button("Copy trace id"));
    await expect(detail.getByText("Copied.")).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("5c0a7b9e2d4f4a1b8c3e6d9f0a1b2c3d");
    await expectStaffChecks(page, "detail");
  });

  test("an urgent hand-off's detail: the guidance it was shown, its reading, no label and no reply", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(DETAIL(H(1)), staffFixture("handoff-detail", "urgent-open"), staffFixture("handoff-detail", "urgent-claimed"));
    stack.on(CLAIM(H(1)), staffFixture("claim", "claimed-urgent"));
    await s.open();
    await s.ready();
    await s.openItem(H(1));
    const detail = page.locator("#vp-detail");
    await expect(detail.locator("ul[lang='en'] li")).toHaveText([
      "We cannot treat emergencies.",
      "Please call 112 now, or go to the nearest hospital emergency department, or tell someone near you.",
      "You do not have to handle this alone.",
      "Do not wait for a reply in the chat.",
    ]);
    await expect(detail).toContainText(GUARD_ERROR_NOTICE);
    await s.press(s.button("Claim this hand-off"));
    await expect(detail).toContainText("Claimed by you");
    await expect(page.locator("input[name='vp-label']")).toHaveCount(0);
    await expect(page.locator("#vp-reply")).toHaveCount(0);
    await expect(detail).toContainText("No reply: the customer's chat is not waiting for one");
    await expectStaffChecks(page, "urgent claimed");
  });

  test("claim, then resolve with a label and a reply, by keyboard", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(DETAIL(H(3)), staffFixture("handoff-detail", "decision-open"), staffFixture("handoff-detail", "decision-claimed"), staffFixture("handoff-detail", "decision-resolved"));
    stack.on(CLAIM(H(3)), staffFixture("claim", "claimed"));
    stack.on(RESOLVE(H(3)), staffFixture("resolve", "resolved"));
    await s.open();
    await s.ready();
    await s.openItem(H(3));
    await s.press(s.button("Claim this hand-off"));
    await expect(page.locator("#vp-detail")).toContainText("You claimed this hand-off.");
    const claim = stack.callsTo(CLAIM(H(3)))[0];
    expect(claim.body).toBeNull();
    expect(claim.headers.origin).toBe("http://localhost:8000"); // S5's control on a bodiless POST
    await s.press(s.button("Resolve hand-off"));
    await expect(page.locator("#vp-resolve-problems")).toHaveText("Choose a label: was a person needed for this hand-off?");
    await expectStaffChecks(page, "resolve form with a problem");
    await s.chooseRadio("vp-label", "Needed: this hand-off needed a person");
    await s.typeInto(page.locator("#vp-reply"), "We have refunded the second charge.");
    await expect(page.getByText("35 of 2,000 characters")).toBeVisible();
    await s.press(s.button("Resolve hand-off"));
    await expect(page.locator("#vp-detail")).toContainText("Hand-off resolved.");
    await expect(page.locator("#vp-detail")).toContainText("Label: Needed: this hand-off needed a person");
    const resolve = stack.callsTo(RESOLVE(H(3)))[0];
    expect(resolve.body).toEqual({ seen_count: 1, label: "needed", reply: "We have refunded the second charge." });
    expect(resolve.headers["content-type"]).toBe("application/json");
    expect(resolve.headers.origin).toBe("http://localhost:8000");
    await expectStaffChecks(page, "resolved");
  });

  test("409 on claim: someone else claimed it first", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(DETAIL(H(3)), staffFixture("handoff-detail", "decision-open"), staffFixture("handoff-detail", "decision-claimed-by-other"));
    stack.on(CLAIM(H(3)), staffFixture("claim", "already-claimed"));
    await s.open();
    await s.ready();
    await s.openItem(H(3));
    await s.press(s.button("Claim this hand-off"));
    await expect(page.locator("#vp-detail [role='alert']")).toHaveText(
      "Someone else claimed this hand-off first, or it was resolved. It has been reloaded.",
    );
    await expect(page.locator("#vp-detail")).toContainText("Claimed by another staff member");
    await expect(s.button("Resolve hand-off")).toHaveCount(0);
    await expect(page.locator("#vp-detail")).toBeFocused(); // the Claim button went: focus stays in the detail
    await expectStaffChecks(page, "claim 409");
  });

  test("a claim in flight: Back and the rows wait (aria-disabled) until its outcome is shown (pre-ship review)", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    const gate = new Gate();
    stack.on(DETAIL(H(3)), staffFixture("handoff-detail", "decision-open"), staffFixture("handoff-detail", "decision-claimed"));
    stack.on(CLAIM(H(3)), gate);
    await s.open();
    await s.ready();
    await s.openItem(H(3));
    await s.press(s.button("Claim this hand-off"));
    await gate.arrived;
    const back = s.button("Back to the queue");
    await expect(back).toHaveAttribute("aria-disabled", "true");
    await expect(s.item(H(1))).toHaveAttribute("aria-disabled", "true");
    // By keyboard (`press` refuses an aria-disabled target): back from Claim to Back, then Enter.
    for (let presses = 0; presses < 40 && !(await back.evaluate((element) => element === document.activeElement)); presses += 1) {
      await page.keyboard.press("Shift+Tab");
    }
    await expect(back).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.locator("#vp-detail")).toBeVisible();
    await expect(back).toBeFocused(); // nothing happened, and focus stayed where it was
    gate.release(staffFixture("claim", "claimed"));
    await expect(page.locator("#vp-detail")).toContainText("You claimed this hand-off.");
    await expect(back).not.toHaveAttribute("aria-disabled");
    await expect(s.item(H(1))).not.toHaveAttribute("aria-disabled");
    await expectStaffChecks(page, "claim outcome shown");
  });

  test("409 handoff_changed: reloaded and said; the next resolve sends the new count", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(DETAIL(H(3)), staffFixture("handoff-detail", "decision-claimed"), staffFixture("handoff-detail", "decision-raised"));
    stack.on(RESOLVE(H(3)), staffFixture("resolve", "changed"), staffFixture("resolve", "resolved"));
    await s.open();
    await s.ready();
    await s.openItem(H(3));
    await s.chooseRadio("vp-label", "Not needed: no person was needed");
    await s.press(s.button("Resolve hand-off"));
    await expect(page.locator("#vp-detail [role='alert']")).toContainText("This hand-off changed since you read it");
    await expect(page.locator("#vp-detail")).toContainText("Now I have chest pain");
    await expect(page.locator("#vp-detail")).toContainText("2 hand-offs");
    await expect(page.locator("#vp-message")).toBeFocused(); // the new version: read what changed first (zara)
    await expect(page.getByRole("radio", { name: "Not needed: no person was needed" })).not.toBeChecked();
    await expectStaffChecks(page, "handoff changed");
    await s.chooseRadio("vp-label", "Needed: this hand-off needed a person");
    const done = new Gate();
    stack.set(RESOLVE(H(3)), done);
    await s.press(s.button("Resolve hand-off"));
    await done.arrived;
    expect(stack.callsTo(RESOLVE(H(3)))[1].body).toEqual({ seen_count: 2, label: "needed" });
    done.release(staffFixture("resolve", "resolved"));
    await expect(page.locator("#vp-detail")).toContainText("Hand-off resolved.");
  });

  test("422 reply_not_shown: said in text, the reply box gone", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(DETAIL(H(4)), staffFixture("handoff-detail", "button-claimed"), staffFixture("handoff-detail", "urgent-claimed"));
    stack.on(RESOLVE(H(4)), staffFixture("resolve", "reply-not-shown"));
    await s.open();
    await s.ready();
    await s.openItem(H(4));
    await s.typeInto(page.locator("#vp-reply"), "We will call you back.");
    await s.press(s.button("Resolve hand-off"));
    await expect(page.locator("#vp-detail [role='alert']")).toContainText("your reply was not sent");
    await expect(page.locator("#vp-reply")).toHaveCount(0);
    await expectStaffChecks(page, "reply not shown");
  });

  test("session expiry during a claim: log in again, and no message text is left on the page", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(DETAIL(H(1)), staffFixture("handoff-detail", "urgent-open"));
    stack.on(CLAIM(H(1)), staffFixture("claim", "unauthorized"));
    await s.open();
    await s.ready();
    await s.openItem(H(1));
    await expect(page.locator("#vp-detail")).toContainText("[PHONE]");
    await s.press(s.button("Claim this hand-off"));
    await expect(page.locator("#vp-signed-out")).toHaveText(
      "Your session has ended. Log in again: open a new one-time login link from the owner.",
    );
    await expect(page.locator("#vp-signed-out")).toBeFocused();
    const text = await page.locator("body").innerText();
    for (const gone of ["[PHONE]", "chest pain", "Reviewer One", GUARD_ERROR_NOTICE, "Log out"]) {
      expect(text, gone).not.toContain(gone);
    }
    await expect(page).toHaveTitle(BASE_TITLE);
    const calls = stack.calls.length;
    await page.clock.runFor(30_000);
    expect(stack.calls.length, "no polling after expiry").toBe(calls);
    await expectStaffChecks(page, "session expired", { controls: false });
  });

  test("Log out by keyboard", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on("POST /v1/staff/logout", staffFixture("logout", "ok"));
    await s.open();
    await s.ready();
    await press(page, s.button("Log out"));
    await expect(page.locator("#vp-signed-out")).toHaveText(/You have logged out/);
    await expectStaffChecks(page, "logged out", { controls: false });
  });
});
