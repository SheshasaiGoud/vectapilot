/**
 * Staff sessions in the dashboard (M8 PR 5; S5, S18): a 401 anywhere signs out into a "log in
 * again" state that keeps nothing of the session (no item, no message, no name, no timer); a
 * result that arrives after it is dropped; "Log out" revokes and clears.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { BASE_TITLE } from "../core/announce.ts";
import { POLL_INTERVAL_MS } from "../core/controller.ts";
import { E1, H, Held, ROUTE, act, allStrings, fixture, openDashboard } from "./harness.ts";
import type { Dashboard } from "./harness.ts";

function assertNothingKept(d: Dashboard): void {
  const state = d.state();
  assert.equal(state.phase, "signed_out");
  assert.equal(state.me, null);
  assert.equal(state.detail, null);
  assert.equal(state.extraction, null);
  assert.deepEqual(state.queue.items, []);
  assert.deepEqual(state.review.items, []);
  const strings = allStrings(d.view()).join("\n");
  for (const secret of ["[PHONE]", "Reviewer One", "chest pain", "Asha Rao", "sunrise-clinic"]) {
    assert.ok(!strings.includes(secret), `nothing of the session is kept: ${secret}`);
  }
  assert.equal(d.titles.at(-1), BASE_TITLE, "the title no longer counts the business's urgent items");
}

describe("session expiry", () => {
  test("401 on load: not signed in, nothing else requested", async () => {
    const d = await openDashboard({ me: fixture("me", "unauthorized"), queue: null });
    assert.equal(d.state().signedOut, "not_signed_in");
    assert.equal(d.api.calls.length, 1);
    await d.timers.advance(POLL_INTERVAL_MS * 3);
    assert.equal(d.api.calls.length, 1, "no polling while signed out");
  });

  test("a 503 on load is not a sign-out: Try again", async () => {
    const d = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    assert.equal(d.state().phase, "unavailable");
    d.api.on(ROUTE.me, fixture("me", "reviewer"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.retryStart());
    assert.equal(d.state().phase, "ready");
  });

  test("401 on a poll while a hand-off is open: expired, and every item and text is gone", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(1)), fixture("handoff-detail", "urgent-open"));
    await act(() => d.controller.openHandoff(H(1)));
    d.api.on(ROUTE.queue(), fixture("queue", "unauthorized"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().signedOut, "expired");
    assertNothingKept(d);
    assert.equal(d.timers.pending(), 0, "no timer is left running (the poller is cleared)");
    const calls = d.api.calls.length;
    await d.timers.advance(POLL_INTERVAL_MS * 3);
    assert.equal(d.api.calls.length, calls, "polling stopped");
  });

  test("401 on claim: expired", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    d.api.on(ROUTE.claim(H(3)), fixture("claim", "unauthorized"));
    await act(() => d.controller.claim());
    assertNothingKept(d);
  });

  test("401 on a decision: expired", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "needs-review"));
    await act(() => d.controller.openExtraction(E1));
    d.api.on(ROUTE.decide(E1, "patient_name"), fixture("decisions", "unauthorized"));
    await act(() => d.controller.decide("patient_name", "confirmed"));
    assertNothingKept(d);
  });

  test("a detail answered after the sign-out is dropped", async () => {
    const d = await openDashboard();
    const held = new Held();
    d.api.on(ROUTE.handoff(H(1)), held);
    d.controller.openHandoff(H(1));
    d.api.on(ROUTE.queue(), fixture("queue", "unauthorized"));
    await d.timers.advance(POLL_INTERVAL_MS);
    held.release(fixture("handoff-detail", "urgent-open"));
    await act(() => undefined);
    assertNothingKept(d);
  });

  test("Log out: 204 clears everything", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.logout, fixture("logout", "ok"));
    await act(() => d.controller.logout());
    assert.equal(d.state().signedOut, "logged_out");
    assertNothingKept(d);
    const sent = d.api.calls.at(-1);
    assert.equal(sent?.path, "/v1/staff/logout");
    assert.equal(sent?.body, undefined);
  });

  test("Log out that fails keeps the session and says so", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.logout, "network");
    await act(() => d.controller.logout());
    assert.equal(d.state().phase, "ready");
    assert.match(d.state().logoutError ?? "", /Could not log out/);
  });
});
