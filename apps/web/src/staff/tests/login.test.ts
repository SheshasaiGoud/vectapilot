/**
 * The staff login page's logic (M8 PR 5; D4 (a), S3, S5, S18, WCAG 3.3.8): the fragment is read,
 * then cleared from the address bar before any request; the token goes as JSON to the login
 * route; a 204 goes to the dashboard; nothing to type; "Try again" only when the link was not
 * used (503, or M10 PR 9's 429 from the client's login window) or no answer came.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { DASHBOARD_PATH, LoginController, readLinkToken } from "../core/login.ts";
import { FakeApi, Held, ManualTimers, fixture, settle } from "./harness.ts";

const TOKEN = `sunrise-clinic.${"A".repeat(40)}b_-`;
const HASH = `#b=sunrise-clinic&t=${TOKEN}`;
const LOGIN = "POST /v1/staff/login";

function login(hash: string, api: FakeApi, timers = new ManualTimers()) {
  const events: string[] = [];
  const reads = { count: 0 };
  const controller = new LoginController({
    fetch: (input, init) => {
      events.push(`fetch ${input}`);
      return api.fetch(input, init);
    },
    timers,
    readHash: () => {
      reads.count += 1;
      return hash;
    },
    clearFragment: () => events.push("clear"),
    goTo: (path) => events.push(`go ${path}`),
  });
  return { controller, events, reads };
}

describe("the login link", () => {
  test("reads t= of the right form only", () => {
    assert.deepEqual(readLinkToken(HASH), { token: TOKEN, businessId: "sunrise-clinic" });
    assert.equal(readLinkToken(""), null);
    assert.equal(readLinkToken("#b=sunrise-clinic"), null);
    assert.equal(readLinkToken(`#t=${TOKEN}&t=${TOKEN}`), null, "two tokens");
    assert.equal(readLinkToken(`#t=${TOKEN}x`), null);
    assert.equal(readLinkToken(`#t=Sunrise.${"A".repeat(43)}`), null);
  });

  test("clears the fragment first, posts the token as JSON, then replaces the page with the dashboard", async () => {
    const api = new FakeApi().on(LOGIN, fixture("login", "ok"));
    const { controller, events } = login(HASH, api);
    controller.start();
    await settle();
    assert.deepEqual(events, ["clear", "fetch /v1/staff/login", `go ${DASHBOARD_PATH}`]);
    const call = api.calls[0];
    assert.deepEqual(call.body, { token: TOKEN });
    assert.equal(call.headers["content-type"], "application/json");
    assert.equal(call.init.credentials, "same-origin");
    assert.equal(call.init.redirect, "error");
    assert.equal(controller.getSnapshot().phase, "done");
    assert.ok(!JSON.stringify(controller.getSnapshot()).includes(TOKEN), "the token is never in the state");
  });

  test("no link: the fragment is still cleared, nothing is sent", async () => {
    const api = new FakeApi();
    const { controller, events } = login("#t=not-a-token", api);
    controller.start();
    await settle();
    assert.deepEqual(events, ["clear"]);
    assert.equal(controller.getSnapshot().phase, "no_link");
  });

  test("401: the link is refused, no retry", async () => {
    const api = new FakeApi().on(LOGIN, fixture("login", "unauthorized"));
    const { controller } = login(HASH, api);
    controller.start();
    await settle();
    assert.equal(controller.getSnapshot().phase, "link_refused");
    controller.retry();
    await settle();
    assert.equal(api.calls.length, 1);
  });

  test("503: the link was not used, so Try again sends the same token once more", async () => {
    const api = new FakeApi().on(LOGIN, fixture("login", "session-unavailable"), fixture("login", "ok"));
    const { controller, events } = login(HASH, api);
    controller.start();
    await settle();
    assert.equal(controller.getSnapshot().phase, "try_again");
    controller.retry();
    await settle();
    assert.equal(api.calls.length, 2);
    assert.deepEqual(api.calls[1].body, { token: TOKEN });
    assert.equal(events.at(-1), `go ${DASHBOARD_PATH}`);
  });

  test("limits-unavailable (M10 PR 9): the link was not used, so Try again sends the same token", async () => {
    const api = new FakeApi().on(LOGIN, fixture("login", "limits-unavailable"), fixture("login", "ok"));
    const { controller, events } = login(HASH, api);
    controller.start();
    await settle();
    assert.equal(controller.getSnapshot().phase, "try_again");
    controller.retry();
    await settle();
    assert.equal(api.calls.length, 2);
    assert.deepEqual(api.calls[1].body, { token: TOKEN });
    assert.equal(events.at(-1), `go ${DASHBOARD_PATH}`);
  });

  test("rate-limited (M10 PR 9): Try again waits for Retry-After, then sends the same token", async () => {
    const timers = new ManualTimers();
    const api = new FakeApi().on(LOGIN, fixture("login", "rate-limited"), fixture("login", "ok"));
    const { controller, events } = login(HASH, api, timers);
    controller.start();
    await settle();
    assert.deepEqual(controller.getSnapshot(), { phase: "rate_limited", businessId: "sunrise-clinic", waiting: true });
    controller.retry(); // still waiting: nothing is sent
    await settle();
    assert.equal(api.calls.length, 1);
    await timers.advance(41_999); // the fixture's retry_after_seconds is 42
    controller.retry();
    await settle();
    assert.equal(api.calls.length, 1);
    await timers.advance(1);
    assert.equal(controller.getSnapshot().waiting, false);
    controller.retry();
    await settle();
    assert.equal(api.calls.length, 2);
    assert.deepEqual(api.calls[1].body, { token: TOKEN });
    assert.equal(events.at(-1), `go ${DASHBOARD_PATH}`);
  });

  test("no answer: unknown, Try again allowed (a used link then answers 401)", async () => {
    const api = new FakeApi().on(LOGIN, "network", fixture("login", "unauthorized"));
    const { controller } = login(HASH, api);
    controller.start();
    await settle();
    assert.equal(controller.getSnapshot().phase, "unknown");
    controller.retry();
    await settle();
    assert.equal(controller.getSnapshot().phase, "link_refused");
  });

  test("403 cross_site_refused: failed, no retry", async () => {
    const api = new FakeApi().on(LOGIN, fixture("login", "cross-site"));
    const { controller } = login(HASH, api);
    controller.start();
    await settle();
    assert.equal(controller.getSnapshot().phase, "failed");
  });

  test("the fragment is read once; React's dev remount (dispose, start) sends no second login (zara's review)", async () => {
    const held = new Held();
    const api = new FakeApi().on(LOGIN, held);
    const { controller, events, reads } = login(HASH, api);
    controller.start();
    await settle();
    controller.dispose();
    controller.start();
    await settle();
    assert.equal(reads.count, 1, "the fragment is read by the first start only");
    assert.equal(api.calls.length, 1, "the link is sent once");
    assert.deepEqual(events, ["clear", "fetch /v1/staff/login"]);
    held.release(fixture("login", "ok"));
    await settle();
    assert.equal(controller.getSnapshot().phase, "done", "the remounted page shows the first login's answer");
    assert.equal(events.at(-1), `go ${DASHBOARD_PATH}`);
  });

  test("an answer after the page went changes nothing, and the token is not kept for a retry", async () => {
    const held = new Held();
    const api = new FakeApi().on(LOGIN, held, fixture("login", "ok"));
    const { controller, events } = login(HASH, api);
    controller.start();
    await settle();
    controller.dispose();
    held.release(fixture("login", "session-unavailable"));
    await settle();
    assert.equal(controller.getSnapshot().phase, "logging_in");
    controller.retry();
    await settle();
    assert.equal(api.calls.length, 1);
    assert.ok(!events.some((event) => event.startsWith("go ")));
  });

  test("while the request is out, the address bar has already lost the token", async () => {
    const held = new Held();
    const api = new FakeApi().on(LOGIN, held);
    const { controller, events } = login(HASH, api);
    controller.start();
    await settle();
    assert.deepEqual(events, ["clear", "fetch /v1/staff/login"]);
    assert.equal(controller.getSnapshot().phase, "logging_in");
    held.release(fixture("login", "ok"));
    await settle();
    assert.equal(controller.getSnapshot().phase, "done");
  });
});
