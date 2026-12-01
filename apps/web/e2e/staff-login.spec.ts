/**
 * The staff login page in a real browser (M8 PR 5; D4 (a), S3, S5, S18, WCAG 3.3.8): the token
 * leaves the address bar before the login request is answered; the request is JSON with the
 * page's own Origin; a 204 replaces the page with the dashboard; nothing to type. Both projects,
 * keyboard only, axe per state.
 */

import type { Page } from "@playwright/test";

import { Gate, expect, staffFixture, test } from "./support/stack.ts";
import { UI_ORIGIN } from "./support/serve.ts";
import { Staff, expectStaffChecks } from "./support/staff.ts";

const TOKEN = `sunrise-clinic.${"A".repeat(40)}b_-`;
const LINK = `${UI_ORIGIN}/staff/login#b=sunrise-clinic&t=${TOKEN}`;
const LOGIN = "POST /v1/staff/login";
const BARE = `${UI_ORIGIN}/staff/login`;

/** No fragment in the address bar now, nor after the page has run a while (zara's PR 5 review:
 * Next's router keeps the first URL, fragment included, and would put it back on any later
 * router-state change; nothing on this page may cause one). */
async function expectNoFragment(page: Page, state: string): Promise<void> {
  expect(page.url(), `no fragment in ${state}`).toBe(BARE);
  await page.clock.runFor(5_000);
  expect(page.url(), `still no fragment in ${state}, 5 s later`).toBe(BARE);
  expect(await page.evaluate(() => window.location.hash), state).toBe("");
}

test.describe("staff login", () => {
  test("a link logs in: the fragment is cleared first, then the dashboard replaces the page", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    const gate = new Gate();
    stack.on(LOGIN, gate);
    s.prepare();
    await page.goto(LINK);
    await gate.arrived;
    // While the login is still out: no token in the address bar, the history or the page.
    expect(await page.evaluate(() => window.location.href)).toBe(BARE);
    const entries = await page.evaluate(() => window.history.length);
    await expect(page.getByRole("status")).toHaveText("Logging you in…");
    expect(await page.content()).not.toContain(TOKEN.split(".")[1]);
    await expect(page.locator("input, textarea, select")).toHaveCount(0); // nothing to type (3.3.8)
    await expectStaffChecks(page, "logging in", { controls: false });
    const call = stack.callsTo(LOGIN)[0];
    expect(call.body).toEqual({ token: TOKEN });
    expect(call.headers["content-type"]).toBe("application/json");
    expect(call.headers.origin).toBe(UI_ORIGIN); // S5's same-origin check needs it
    expect(call.headers.referer).toBeUndefined(); // Referrer-Policy: no-referrer
    gate.release(staffFixture("login", "ok"));
    await page.waitForURL(`${UI_ORIGIN}/staff/`);
    await s.ready();
    expect(await page.evaluate(() => window.history.length), "no history entry added").toBe(entries);
  });

  test("a used or expired link: said in text, no retry", async ({ page, stack }) => {
    stack.apiPrefix = "/v1/staff/";
    stack.on(LOGIN, staffFixture("login", "unauthorized"));
    await page.goto(LINK);
    await expect(page.locator("#vp-login-status")).toHaveText(
      "This login link has expired, was already used, or is not valid. Ask the owner for a new one-time link.",
    );
    await expect(page.getByRole("button")).toHaveCount(0);
    await expectNoFragment(page, "link refused");
    await expectStaffChecks(page, "link refused", { controls: false });
  });

  test("no link at all: nothing is sent", async ({ page, stack }) => {
    stack.apiPrefix = "/v1/staff/";
    await page.goto(`${UI_ORIGIN}/staff/login`);
    await expect(page.locator("#vp-login-status")).toContainText("This page needs a one-time login link.");
    expect(stack.calls).toEqual([]);
    await expectStaffChecks(page, "no link", { controls: false });
  });

  test("503: the link was not used, Try again by keyboard logs in", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(LOGIN, staffFixture("login", "session-unavailable"), staffFixture("login", "ok"));
    s.prepare();
    await page.goto(LINK);
    await expect(page.locator("#vp-login-status")).toContainText("Your link was not used");
    await expectNoFragment(page, "try again");
    await expectStaffChecks(page, "login try again");
    await s.press(s.button("Try again"));
    await page.waitForURL(`${UI_ORIGIN}/staff/`);
    await s.ready();
    expect(stack.callsTo(LOGIN).map((call) => call.body)).toEqual([{ token: TOKEN }, { token: TOKEN }]);
  });

  test("no answer: Try again offered, and the token never comes back to the address bar", async ({ page, stack }) => {
    stack.apiPrefix = "/v1/staff/";
    stack.on(LOGIN, "network");
    await page.goto(LINK);
    await expect(page.locator("#vp-login-status")).toContainText("The server did not answer.");
    await expectNoFragment(page, "unknown");
    expect(await page.content()).not.toContain(TOKEN.split(".")[1]);
    await expectStaffChecks(page, "login unknown");
  });

  test("a failed login (403): no retry, no fragment", async ({ page, stack }) => {
    stack.apiPrefix = "/v1/staff/";
    stack.on(LOGIN, staffFixture("login", "cross-site"));
    await page.goto(LINK);
    await expect(page.locator("#vp-login-status")).toContainText("This login could not be completed.");
    await expect(page.getByRole("button")).toHaveCount(0);
    await expectNoFragment(page, "failed");
    await expectStaffChecks(page, "login failed", { controls: false });
  });
});
