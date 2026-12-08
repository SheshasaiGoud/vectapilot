/**
 * The staff metrics page in a real browser (M9 PR 6; D9 (a), D20 (a), O15, S18, S19): the loading,
 * data, empty, error, 403 and signed-out states in both projects (360×800 and 1280×800, reduced
 * motion), keyboard only, axe per state with the plan's pass rule, the API stubbed from
 * `fixtures/staff/metrics.json` (synthetic fixture data: no number here is a measurement). The
 * window is a native `<select>` chosen by keyboard; the wide latency table scrolls inside its own
 * labelled region on a phone, never the page; the dashboard links here for an admin only.
 */

import type { Page } from "@playwright/test";

import { METRICS_WORDS } from "../src/staff/core/words.ts";
import { tabTo } from "./support/checks.ts";
import { Gate, expect, staffFixture, test } from "./support/stack.ts";
import { UI_ORIGIN } from "./support/serve.ts";
import { METRICS, METRICS_PAGE, Staff, expectStaffChecks } from "./support/staff.ts";

const CAPTION_24H = "synthetic · server-side · 11 sessions, 42 turns · last 24 hours";
/** No model, alias or catalog name on the page or in its title (D20 (a), question 11; zara 5). */
const MODEL_NAMES = /claude|voyage|haiku|sonnet|opus|fake-embedding|catalog/i;

/** Chooses an option of the focused, closed `<select>` by typing the start of its label: type-ahead
 * changes a closed select the same way on every platform (on macOS an arrow key opens the popup
 * instead), and it is how a keyboard user picks a known option. */
async function typeAhead(page: Page, start: string): Promise<void> {
  await page.keyboard.type(start);
}

test.describe("staff metrics", () => {
  test("loading: said while the window is read", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    const gate = new Gate();
    await s.openMetrics({ first: [gate] });
    await gate.arrived;
    await expect(page.locator("#vp-metrics-loading")).toHaveText(METRICS_WORDS.loading);
    await expect(page.locator("#vp-window")).toHaveValue("24h");
    await expect(page.locator("table")).toHaveCount(0);
    await expect(page).toHaveTitle(METRICS_WORDS.heading); // S18: a fixed title
    await expectStaffChecks(page, "metrics loading");
    gate.release(staffFixture("metrics", "data"));
    await expect(page.locator("#vp-metrics-summary")).toBeVisible();
  });

  test("data: captioned tables with th scope, k of n, ms, no p95 below 20, counts beside the turns", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.openMetrics();
    await expect(page.locator("#vp-metrics-summary")).toHaveText("11 sessions, 42 turns served; 1 of 42 turns hit their time limit.");
    await expect(page.locator("#vp-metrics-synthetic")).toHaveText(METRICS_WORDS.synthetic);
    await expect(page.locator("table")).toHaveCount(6);
    for (const caption of await page.locator("table caption").all()) {
      await expect(caption).toContainText(CAPTION_24H);
    }
    expect(await page.locator("th[scope='col']").count()).toBeGreaterThan(0);
    expect(await page.locator("th:not([scope])").count()).toBe(0);
    const kinds = page.locator("#vp-table-kinds");
    await expect(kinds.getByRole("row", { name: /Answer from the knowledge base/ })).toContainText("30 of 42");
    const latency = page.locator("#vp-table-latency");
    await expect(latency.getByRole("row", { name: /^All turns/ })).toContainText("812.5 ms");
    await expect(latency.getByRole("row", { name: /^All turns/ })).toContainText("2140 ms");
    await expect(latency.getByRole("row", { name: /^Handed off to a person/ })).toContainText("fewer than 20 turns: no p95");
    await expect(latency.getByRole("row", { name: /^Handed off to a person/ })).toContainText("fewer than 20 turns: no median");
    // A turn without its row is a count beside the turns, never a lower bound (noah 1).
    await expect(page.locator("#vp-lower-bound")).toHaveCount(0);
    const beside = page.locator("#vp-metrics-beside");
    await expect(beside).toContainText("2 customer messages were refused by the message limit (429) and never served: not counted as turns.");
    await expect(beside).toContainText("1 of 42 turns have no turn record; their kind was read from the trace where it was recorded (see How each turn's kind was read).");
    await expect(beside).toContainText("1 of 42 turn records name none of this window's traces (in flight at its start, expired or dropped).");
    await expect(page.locator("#vp-metrics-no-target")).toHaveText(METRICS_WORDS.noTarget);
    await expect(page.locator("#vp-polite-live")).toHaveText("Metrics loaded for the last 24 hours: 11 sessions, 42 turns.");
    const text = await page.locator("body").innerText();
    expect(text).not.toMatch(/\b(cost|usd|price|catalog)\b|\$/i); // D20 (a), question 11
    expect(text).not.toMatch(MODEL_NAMES);
    expect(await page.title()).not.toMatch(MODEL_NAMES);
    await expectStaffChecks(page, "metrics data");
  });

  test("the wide table: a labelled region that keyboard reaches and scrolls; the page never scrolls sideways", async ({ page, stack }, info) => {
    const s = new Staff(page, stack);
    await s.openMetrics();
    const region = page.getByRole("region", { name: /Server-side latency/ });
    await expect(region).toHaveAttribute("tabindex", "0");
    await tabTo(page, region);
    const sizes = await region.evaluate((element) => ({ scroll: element.scrollWidth, client: element.clientWidth }));
    if (info.project.name.startsWith("phone")) {
      expect(sizes.scroll, "the table is wider than the phone").toBeGreaterThan(sizes.client);
      await expect(page.locator("#vp-table-latency-hint")).toBeVisible();
      await page.keyboard.press("ArrowRight");
      await expect.poll(() => region.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0);
    } else {
      expect(sizes.scroll, "the table fits the desktop").toBeLessThanOrEqual(sizes.client);
    }
    await expectStaffChecks(page, "metrics wide table");
  });

  test("the window by keyboard: each choice reads its own window, the old numbers never shown under it", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    const gate = new Gate();
    stack.on(METRICS("7d"), gate);
    stack.on(METRICS("retention"), staffFixture("metrics", "retention"));
    await s.openMetrics();
    await expect(page.locator("#vp-metrics-summary")).toBeVisible();
    const select = page.getByLabel("Window");
    await tabTo(page, select);
    await typeAhead(page, "Last 7");
    await gate.arrived;
    await expect(select).toHaveValue("7d");
    await expect(select).toBeFocused();
    await expect(page.locator("#vp-metrics-summary")).toHaveCount(0);
    await expect(page.locator("#vp-metrics-loading")).toBeVisible();
    gate.release(staffFixture("metrics", "lower-bound"));
    const bound = page.locator("#vp-lower-bound");
    await expect(bound).toContainText("Lower bound: every count on this page may be low.");
    await expect(bound).toContainText("66 of 70 traced API requests (all routes, not only turns) are complete.");
    await expect(bound).toContainText("1 trace has no single starting request and is left out of every count.");
    await expect(bound).toContainText("The trace writer lost 3 requests for this business during this window (the write queue was full).");
    await expect(bound).toContainText("The trace writer lost 7 records for this business during this window (records were dropped inside a trace).");
    expect(await page.locator("body").innerText()).not.toMatch(MODEL_NAMES);
    await expect(page.locator("#vp-table-latency").getByRole("row", { name: /^Handed off to a person/ })).toContainText(
      "at least 5000 ms (lower bound: more than 1 in 20 of these turns timed out)",
    );
    await expectStaffChecks(page, "metrics 7 days, lower bound");
    await tabTo(page, select);
    await typeAhead(page, "Trace");
    await expect(select).toHaveValue("retention");
    await expect(page.locator("table caption").first()).toContainText("trace retention period (14 days)");
    await expect(page.locator("#vp-lower-bound")).toHaveCount(0);
    expect(stack.calls.map((call) => call.path)).toEqual([
      "/v1/staff/me",
      "/v1/staff/metrics?window=24h",
      "/v1/staff/metrics?window=7d",
      "/v1/staff/metrics?window=retention",
    ]);
  });

  test("empty: the counts and one line, no table", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.openMetrics({ first: [staffFixture("metrics", "empty")] });
    await expect(page.locator("#vp-metrics-empty")).toHaveText(METRICS_WORDS.empty);
    await expect(page.locator("#vp-metrics-summary")).toHaveText("0 sessions, 0 turns served; 0 of 0 turns hit their time limit.");
    await expect(page.locator("table")).toHaveCount(0);
    await expectStaffChecks(page, "metrics empty");
  });

  test("errors: said in fixed words; Refresh by keyboard reads again", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.openMetrics({
      first: [
        staffFixture("metrics", "timeout"),
        staffFixture("metrics", "busy"),
        staffFixture("metrics", "window-too-large"),
        staffFixture("metrics", "data"),
      ],
    });
    const alert = page.locator("#vp-metrics-error");
    // 24 h is the shortest window: nothing shorter is suggested (noah 6 (a)).
    await expect(alert).toHaveText("The metrics took too long to read. Try again shortly.");
    await expect(alert).toHaveAttribute("role", "alert");
    await expect(page.locator("table")).toHaveCount(0);
    await expectStaffChecks(page, "metrics timeout");
    await s.press(s.button(METRICS_WORDS.refresh));
    await expect(alert).toHaveText("Other metrics reads are running. Try again in a few seconds.");
    await expectStaffChecks(page, "metrics busy");
    await s.press(s.button(METRICS_WORDS.refresh));
    await expect(alert).toHaveText(
      "This window holds more records than the metrics page reads, and there is no shorter window. Ask the owner for the ops report, which reads larger windows.",
    );
    await expectStaffChecks(page, "metrics window too large");
    await s.press(s.button(METRICS_WORDS.refresh));
    await expect(page.locator("#vp-metrics-summary")).toBeVisible();
    await expect(alert).toHaveCount(0);
    await expect(s.button(METRICS_WORDS.refresh)).toBeFocused();
  });

  test("403: a reviewer visiting directly is refused, and the route is never asked", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.openMetrics({ me: [staffFixture("me", "reviewer")], first: [] });
    await expect(page.locator("#vp-metrics-refused")).toHaveText(METRICS_WORDS.refused);
    await expect(page.locator("select, table")).toHaveCount(0);
    expect(stack.calls.map((call) => call.path)).toEqual(["/v1/staff/me"]);
    await expectStaffChecks(page, "metrics refused (reviewer)");
  });

  test("403 from the route (the role changed): refused too", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.openMetrics({ first: [staffFixture("metrics", "reviewer")] });
    await expect(page.locator("#vp-metrics-refused")).toHaveText(METRICS_WORDS.refused);
    await expectStaffChecks(page, "metrics refused (route)");
  });

  test("not signed in: log in with a link, nothing else requested", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.openMetrics({ me: [staffFixture("me", "unauthorized")], first: [] });
    await expect(page.locator("#vp-signed-out")).toHaveText(METRICS_WORDS.signedOut.not_signed_in);
    expect(stack.calls.map((call) => call.path)).toEqual(["/v1/staff/me"]);
    await expectStaffChecks(page, "metrics not signed in", { controls: false });
  });

  test("the dashboard links here for an admin (keyboard), never for a reviewer", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(METRICS("24h"), staffFixture("metrics", "data"));
    await s.open({ me: [staffFixture("me", "admin")] });
    await s.ready();
    const link = page.getByRole("navigation", { name: "Dashboard sections" }).getByRole("link", { name: "Metrics" });
    await expect(link).toHaveAttribute("href", "/staff/metrics");
    await expectStaffChecks(page, "admin dashboard with the metrics link");
    await s.press(link);
    await page.waitForURL(METRICS_PAGE);
    await expect(page.locator("#vp-metrics-summary")).toBeVisible();
    await expect(page.getByRole("link", { name: "Metrics" })).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("link", { name: METRICS_WORDS.backToDashboard })).toHaveAttribute("href", "/staff/");
    await expectStaffChecks(page, "metrics after the dashboard link");
  });

  test("a reviewer's dashboard has no metrics link", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open();
    await s.ready();
    await expect(page.getByRole("link", { name: "Metrics" })).toHaveCount(0);
    expect(page.url()).toBe(`${UI_ORIGIN}/staff/`);
  });
});
