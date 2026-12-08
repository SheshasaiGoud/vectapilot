/**
 * The staff dashboard as a keyboard user meets it (M8 PR 5): locators by role and text, actions
 * by keyboard only, the API stubbed from `fixtures/staff/` (`staffFixture`), and the checks every
 * dashboard state ends with (`expectStaffChecks`): S18 (nothing in Web Storage; the staff session
 * is an HttpOnly cookie), S19 (no percentage or rate in the page's text), reflow, axe with the plan's pass rule, and a visible focus ring at every
 * Tab stop. The dashboard shows no customer guidance banner of its own, so there is no guidance
 * check here; the guidance a customer was shown is part of a hand-off's detail.
 */

import { expect } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

import { expectNoAxeViolations, horizontalOverflow, press, tabTo, walkFocus } from "./checks.ts";
import { UI_ORIGIN } from "./serve.ts";
import { staffFixture } from "./stack.ts";
import type { Reply, Stack } from "./stack.ts";

export const STAFF_API_PREFIX = "/v1/staff/";
export const ME = "5b0e1c3a-7d2f-4e8a-9c61-0f3b2a4d5e6f";
export const H = (n: number) => `a1000000-0000-4000-8000-00000000000${n}`;
export const E1 = "e2000000-0000-4000-8000-000000000001";
export const QUEUE = "GET /v1/staff/handoffs";
export const ME_ROUTE = "GET /v1/staff/me";
export const DETAIL = (id: string) => `GET /v1/staff/handoffs/${id}`;
export const CLAIM = (id: string) => `POST /v1/staff/handoffs/${id}/claim`;
export const RESOLVE = (id: string) => `POST /v1/staff/handoffs/${id}/resolve`;
export const EXTRACTIONS = "GET /v1/staff/extractions";
export const EXTRACTION = (id: string) => `GET /v1/staff/extractions/${id}`;
export const DECIDE = (id: string, field: string) => `POST /v1/staff/extractions/${id}/fields/${field}/decisions`;
/** The metrics route for one window (M9 PR 6): the window is its only query. */
export const METRICS = (span: "24h" | "7d" | "retention") => `GET /v1/staff/metrics?window=${span}`;
export const METRICS_PAGE = `${UI_ORIGIN}/staff/metrics`;

export class Staff {
  readonly page: Page;
  readonly stack: Stack;

  constructor(page: Page, stack: Stack) {
    this.page = page;
    this.stack = stack;
    stack.apiPrefix = STAFF_API_PREFIX; // any other API path is refused and fails the test
  }

  /** Stubs who is signed in and the queue's first page (each repeats). */
  prepare({ me, queue }: { me?: Reply[]; queue?: Reply[] } = {}): void {
    this.stack.on(ME_ROUTE, ...(me ?? [staffFixture("me", "reviewer")]));
    if (queue === undefined || queue.length > 0) {
      this.stack.on(QUEUE, ...(queue ?? [staffFixture("queue", "first-page")]));
    }
  }

  async open(stubs: { me?: Reply[]; queue?: Reply[] } = {}): Promise<void> {
    this.prepare(stubs);
    await this.page.goto(`${UI_ORIGIN}/staff/`);
  }

  /** Opens the metrics page (M9 PR 6) as `me`, the 24 h window answered by `first` (none: the
   * route must not be asked). */
  async openMetrics({ me, first }: { me?: Reply[]; first?: Reply[] } = {}): Promise<void> {
    this.stack.on(ME_ROUTE, ...(me ?? [staffFixture("me", "admin")]));
    const replies = first ?? [staffFixture("metrics", "data")];
    if (replies.length > 0) this.stack.on(METRICS("24h"), ...replies);
    await this.page.goto(METRICS_PAGE);
  }

  async ready(): Promise<void> {
    await this.page.getByRole("heading", { level: 2, name: "Hand-off queue" }).waitFor();
    await expect(this.page.getByText("Loading the queue…")).toHaveCount(0);
  }

  item(id: string): Locator {
    return this.page.locator(`#vp-item-${id}`);
  }

  button(name: string): Locator {
    return this.page.getByRole("button", { name, exact: true });
  }

  text(value: string): Locator {
    return this.page.getByText(value, { exact: true });
  }

  get urgentLive(): Locator {
    return this.page.locator("#vp-urgent-live");
  }

  /** Opens a hand-off by keyboard (Tab to its row, Enter). */
  async openItem(id: string): Promise<void> {
    await press(this.page, this.item(id));
    await expect(this.page.locator("#vp-detail-heading")).toBeFocused();
  }

  async press(target: Locator): Promise<void> {
    await press(this.page, target);
  }

  /** Chooses a radio by keyboard: Tab to the group's checked radio, then arrow keys. */
  async chooseRadio(group: string, label: string): Promise<void> {
    const checked = this.page.locator(`input[type=radio][name='${group}']:checked`);
    const target = this.page.getByRole("radio", { name: label, exact: true });
    if ((await checked.count()) > 0) await tabTo(this.page, checked);
    else await tabTo(this.page, this.page.locator(`input[type=radio][name='${group}']`).first());
    for (let presses = 0; presses < 6; presses += 1) {
      if (await target.isChecked()) return;
      await this.page.keyboard.press("ArrowRight");
    }
    await expect(target).toBeChecked();
  }

  /** Tab to a text control and type (the keyboard only). */
  async typeInto(target: Locator, text: string): Promise<void> {
    await tabTo(this.page, target);
    await this.page.keyboard.press("End"); // Tab selects a field's text: type after it instead
    await this.page.keyboard.type(text);
  }
}

/** What every dashboard state ends with (module docstring); focus moves, so it runs last. */
export async function expectStaffChecks(
  page: Page,
  label: string,
  { controls = true }: { controls?: boolean } = {},
): Promise<void> {
  const stored = await page.evaluate(async () => ({
    sessionStorage: window.sessionStorage.length,
    localStorage: window.localStorage.length,
    indexedDB: typeof indexedDB === "undefined" ? 0 : (await indexedDB.databases()).length,
    cacheStorage: typeof caches === "undefined" ? 0 : (await caches.keys()).length,
    cookie: document.cookie, // the stubbed API sets none; the real cookie is HttpOnly anyway
  }));
  expect(stored, `S18: nothing stored in ${label}`).toEqual({
    sessionStorage: 0,
    localStorage: 0,
    indexedDB: 0,
    cacheStorage: 0,
    cookie: "",
  });
  // S19 (noah's PR 5 review): counts only, never a rate or a percentage, on any staff page.
  const text = await page.locator("body").innerText();
  expect(text, `S19: no percentage in ${label}`).not.toContain("%");
  expect(text, `S19: no rate in ${label}`).not.toMatch(/\brate\b/i);
  expect(await horizontalOverflow(page), `horizontal overflow in ${label}`).toBeLessThanOrEqual(0);
  await expectNoAxeViolations(page, label);
  const { stops, problems } = await walkFocus(page, page, 80);
  // `controls: false`: a login state with nothing to press (3.3.8: nothing to type either).
  if (controls) expect(stops.length, `Tab reaches the controls in ${label}`).toBeGreaterThan(0);
  else expect(stops, `nothing to Tab to in ${label}`).toEqual([]);
  expect(problems, `focus visible at every Tab stop in ${label}`).toEqual([]);
}
