/**
 * S9 on the staff dashboard in a real browser, under its CSP: payloads in a display name, a masked
 * message, the guidance as sent, an action's summary, a staff reply, an extraction's values, spans
 * and a corrected value. Nothing runs and no element or handler is created. Plus the dashboard's
 * motion (none in either preference) and the harness proving it can fail on the staff page.
 */

import type { Page } from "@playwright/test";

import { expectNoAxeViolations, horizontalOverflow } from "./support/checks.ts";
import { expect, staffFixture, test } from "./support/stack.ts";
import { DETAIL, E1, EXTRACTION, EXTRACTIONS, H, Staff, expectStaffChecks } from "./support/staff.ts";

async function inert(page: Page) {
  return page.evaluate(() => ({
    pwned: (window as unknown as { __pwned?: unknown }).__pwned ?? null,
    elements: document.querySelectorAll("img, svg, iframe, object, embed, a[href], form[action]").length,
    scripts: [...document.scripts].filter((script) => script.textContent?.includes("__pwned")).length,
    handlers: [...document.querySelectorAll("*")].filter((element) =>
      element.getAttributeNames().some((name) => name.startsWith("on")),
    ).length,
  }));
}

test("no payload runs on the dashboard, wherever untrusted text is shown", async ({ page, stack }) => {
  const dialogs: string[] = [];
  page.on("dialog", (dialog) => {
    dialogs.push(dialog.message());
    void dialog.dismiss();
  });
  const s = new Staff(page, stack);
  stack.on(DETAIL(H(3)), staffFixture("handoff-detail", "xss"));
  stack.on(EXTRACTIONS, staffFixture("extractions", "needs-review"));
  stack.on(EXTRACTION(E1), staffFixture("extraction-detail", "xss"));
  await s.open({ me: [staffFixture("me", "xss")] });
  await s.ready();
  await s.openItem(H(3));
  await expect(page.locator("#vp-detail blockquote")).toContainText("masked message: <img src=x");
  await expect(page.locator("#vp-detail")).toContainText("staff reply: <img");
  expect(await horizontalOverflow(page), "reflow with the payloads").toBeLessThanOrEqual(0);
  expect(await inert(page)).toEqual({ pwned: null, elements: 0, scripts: 0, handlers: 0 });
  await expectStaffChecks(page, "XSS hand-off");
  await s.press(s.button("Extraction review"));
  await s.press(page.locator(`#vp-extraction-${E1}`));
  await expect(page.locator("#vp-field-patient_name")).toContainText("value: <img src=x");
  await expect(page.locator("#vp-field-policy_number")).toContainText("corrected: <img");
  expect(await inert(page)).toEqual({ pwned: null, elements: 0, scripts: 0, handlers: 0 });
  expect(dialogs).toEqual([]);
  await expectStaffChecks(page, "XSS extraction");
});

for (const preference of ["reduce", "no-preference"] as const) {
  test.describe(`staff dashboard, prefers-reduced-motion: ${preference}`, () => {
    test.use({ reducedMotion: preference });
    test("nothing on the dashboard animates", async ({ page, stack }) => {
      const s = new Staff(page, stack);
      stack.on(DETAIL(H(1)), staffFixture("handoff-detail", "urgent-open"));
      await s.open({ queue: [staffFixture("queue", "first-page"), staffFixture("queue", "urgent-raised")] });
      await s.ready();
      await s.openItem(H(1));
      await page.clock.runFor(10_000);
      await expect(s.urgentLive).not.toHaveText("");
      expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
    });
  });
}

test.describe("the harness fails when it should, on the staff page", () => {
  test("an API path outside /v1/staff/ is recorded and refused", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open();
    await s.ready();
    const answered = await page.evaluate(() => fetch("/v1/widget/sunrise-clinic/config").then(() => "answered", () => "refused"));
    expect(answered).toBe("refused");
    expect(stack.verdict().unanswered).toEqual(["API call with no stub: GET /v1/widget/sunrise-clinic/config"]);
    stack.unanswered.length = 0; // seen: the teardown checks the rest
    stack.consoleErrors.length = 0;
  });

  test("the page's CSP refuses another origin (connect-src 'self')", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open();
    await s.ready();
    const refused = await page.evaluate(() => fetch("https://elsewhere.example/x").then(() => "fetched", () => "refused"));
    expect(refused).toBe("refused");
    expect(stack.unanswered, "it never left the page").toEqual([]);
    expect(stack.verdict().consoleErrors.join("\n")).toContain("Content Security Policy");
    stack.consoleErrors.length = 0;
  });

  test("axe reports a violation on the dashboard", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open();
    await s.ready();
    await page.evaluate(() => document.body.append(Object.assign(document.createElement("img"), { src: "data:," })));
    await expect(expectNoAxeViolations(page, "an image without alt text")).rejects.toThrow(/image-alt/);
  });

  test("something kept in Web Storage is reported", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await s.open();
    await s.ready();
    await page.evaluate(() => window.localStorage.setItem("x", "1"));
    await expect(expectStaffChecks(page, "storage")).rejects.toThrow(/S18/);
    await page.evaluate(() => window.localStorage.clear());
  });
});
