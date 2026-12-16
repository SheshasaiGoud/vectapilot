/**
 * The pre-ship review's findings (M8 PR 5, step 5e, 2026-11-30), one block each:
 * P1 a dashboard that cannot read who is signed in is said, titled and retried by itself;
 * P2 a poll that is the first good read says the counts as a first load does (Z4);
 * P3 the login page tells a member on a shared computer what the browser's history keeps;
 * P4 focus has somewhere to go (headings that take focus, "Load more" kept while it loads);
 * P5 a claim or resolve in flight keeps its hand-off open until its outcome is shown;
 * P6 a decision in flight keeps its extraction open, as Back already did;
 * P7 a failed reload never says "reloaded" or "read it again below";
 * P8 a refused cursor whose reload fails is not reported as reloaded.
 * Focus itself is checked in the browser (`e2e/staff-queue.spec.ts`).
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { ANNOUNCEMENT_ALPHABET, BASE_TITLE } from "../core/announce.ts";
import { POLL_INTERVAL_MS, REQUEST_TIMEOUT_MS } from "../core/controller.ts";
import { LoginView, SHARED_COMPUTER } from "../ui/LoginView.tsx";
import { StaffView } from "../ui/StaffView.tsx";
import type { StaffActions } from "../ui/StaffView.tsx";
import { E1, H, Held, ROUTE, act, body, fixture, openDashboard, settle } from "./harness.ts";
import type { Dashboard } from "./harness.ts";

const noop = () => {};
const NOOP = new Proxy({}, { get: () => noop }) as StaffActions;
const NOT_LOADED = `(queue not loaded) ${BASE_TITLE}`;
const SESSIONS_DOWN = "Sessions cannot be checked now. Try again shortly.";
const STORE_DOWN = "Hand-offs cannot be read or changed now. Try again shortly.";
const E2 = "e2000000-0000-4000-8000-000000000002";

function html(d: Dashboard): string {
  return renderToStaticMarkup(createElement(StaffView, { view: d.view(), actions: NOOP }));
}

/** The opening tag of the element with `id` in `markup`. */
function tagOf(markup: string, id: string): string {
  const match = new RegExp(`<[a-z0-9]+ [^>]*id="${id}"[^>]*>`).exec(markup);
  assert.ok(match, `no element #${id}`);
  return match[0];
}

describe("P1: GET /v1/staff/me fails (the dashboard cannot start)", () => {
  test("the title says the queue is not loaded from the start, and while unavailable", async () => {
    const d = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    assert.equal(d.state().phase, "unavailable");
    assert.equal(d.titles[0], NOT_LOADED, "set when the dashboard starts, never a normal-looking title");
    assert.equal(d.titles.at(-1), NOT_LOADED);
    assert.ok(!d.titles.includes(BASE_TITLE), "never the plain title while nothing is loaded");
  });

  test("the alert says urgent or unscreened hand-offs cannot be shown or announced, in fixed words", async () => {
    const d = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    const said = d.view().startProblem ?? "";
    assert.equal(
      said,
      "The queue could not be loaded: urgent or unscreened hand-offs cannot be shown or announced until it is. " +
        `${SESSIONS_DOWN} The dashboard tries again every 10 seconds.`,
    );
    assert.match(said, ANNOUNCEMENT_ALPHABET);
    const markup = html(d);
    assert.match(tagOf(markup, "vp-start-problem"), /role="alert"/);
    assert.ok(markup.includes(said));
    const network = await openDashboard({ me: "network", queue: null });
    assert.match(network.view().startProblem ?? "", /The server could not be reached\./);
  });

  test("it recovers by itself on the poll interval: ready, the queue read, its counts said and titled", async () => {
    const d = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    assert.equal(d.timers.pending(), 1, "one automatic retry is scheduled");
    d.api.on(ROUTE.me, fixture("me", "reviewer"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await d.timers.advance(POLL_INTERVAL_MS - 1);
    assert.equal(d.api.count(ROUTE.me), 1, "not before the interval");
    await d.timers.advance(1);
    assert.equal(d.state().phase, "ready");
    assert.equal(d.api.count(ROUTE.me), 2);
    assert.equal(d.view().startProblem, null);
    assert.equal(d.titles.at(-1), `(1 urgent, 1 unscreened) ${BASE_TITLE}`);
    assert.equal(d.state().announcements.polite, "Queue loaded: 5 hand-offs shown. 1 urgent not resolved, 1 unscreened not resolved.");
    assert.equal(d.timers.pending(), 1, "the retry is gone; only the queue's poller is left");
  });

  test("an automatic retry that fails again is not said again; the member's own Try again is", async () => {
    const d = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    const first = d.view().startProblemSeq;
    d.api.on(ROUTE.me, "network", fixture("me", "session-unavailable"));
    await d.timers.advance(POLL_INTERVAL_MS);
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.api.count(ROUTE.me), 3, "one read per interval");
    assert.equal(d.view().startProblemSeq, first, "the same alert: not read out every 10 s");
    d.api.on(ROUTE.me, "network");
    await act(() => d.controller.retryStart());
    assert.ok(d.view().startProblemSeq > first, "a member's own Try again that fails is said again");
    assert.match(d.view().startProblem ?? "", /The server could not be reached\./);
  });

  test("one read at a time: a retry that hangs is not overlapped by the next", async () => {
    const d = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    d.api.on(ROUTE.me, "hang");
    await d.timers.advance(POLL_INTERVAL_MS); // the retry goes out and hangs
    await d.timers.advance(REQUEST_TIMEOUT_MS - 1);
    assert.equal(d.api.count(ROUTE.me), 2, "no second read while the first is out");
    d.api.on(ROUTE.me, fixture("me", "session-unavailable"));
    await d.timers.advance(1 + POLL_INTERVAL_MS); // it times out, then the next waits an interval
    assert.equal(d.api.count(ROUTE.me), 3);
    assert.equal(d.state().phase, "unavailable");
  });

  test("it stops on a 401: not signed in, no timer left", async () => {
    const d = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    d.api.on(ROUTE.me, fixture("me", "unauthorized"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().phase, "signed_out");
    assert.equal(d.state().signedOut, "not_signed_in", "nobody was signed in yet: never \"expired\"");
    assert.equal(d.timers.pending(), 0);
    assert.equal(d.titles.at(-1), BASE_TITLE);
    await d.timers.advance(POLL_INTERVAL_MS * 3);
    assert.equal(d.api.count(ROUTE.me), 2, "nothing more is requested");
  });

  test("Try again replaces the pending automatic retry; dispose leaves no timer", async () => {
    const d = await openDashboard({ me: fixture("me", "session-unavailable"), queue: null });
    d.api.on(ROUTE.me, fixture("me", "session-unavailable"));
    await act(() => d.controller.retryStart());
    assert.equal(d.timers.pending(), 1, "one retry scheduled, never two");
    d.controller.dispose();
    assert.equal(d.timers.pending(), 0);
  });

  test("the title says \"not loaded\" until a first queue page is read once ready", async () => {
    const held = new Held();
    const d = await openDashboard({ queue: held });
    assert.equal(d.state().phase, "ready");
    assert.equal(d.titles.at(-1), NOT_LOADED);
    held.release(fixture("queue", "first-page"));
    await settle();
    assert.equal(d.titles.at(-1), `(1 urgent, 1 unscreened) ${BASE_TITLE}`);
  });
});

describe("P2: a poll that is the first good read after a failed first load (Z4)", () => {
  test("says both counts politely, as a first load does, and announces nothing assertively", async () => {
    const d = await openDashboard({ queue: fixture("queue", "store-unavailable") });
    assert.notEqual(d.view().queueStatus.problem, null);
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.polite, "Queue loaded: 5 hand-offs shown. 1 urgent not resolved, 1 unscreened not resolved.");
    assert.equal(d.state().announcements.urgent, "", "the first read is the baseline");
    assert.equal(d.view().queueStatus.problem, null);
    assert.equal(d.titles.at(-1), `(1 urgent, 1 unscreened) ${BASE_TITLE}`);
  });

  test("a later poll without news says nothing more", async () => {
    const d = await openDashboard({ queue: fixture("queue", "store-unavailable") });
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"), fixture("queue", "first-page"));
    await d.timers.advance(POLL_INTERVAL_MS);
    const said = d.state().announcements.polite;
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.equal(d.state().announcements.polite, said, "unchanged: no second \"Queue loaded\"");
  });
});

describe("P3: the login link and the browser's history", () => {
  const render = (phase: "try_again" | "rate_limited" | "unknown" | "done" | "link_refused" | "failed" | "no_link") =>
    renderToStaticMarkup(createElement(LoginView, { state: { phase, businessId: "sunrise-clinic" }, retry: noop }));

  test("while the link may still be unused, a member on a shared computer is told to finish or abandon the login", () => {
    assert.match(SHARED_COMPUTER, /history keeps the link, which works until it is used or expires/);
    for (const phase of ["try_again", "rate_limited", "unknown"] as const) {
      assert.ok(render(phase).includes(SHARED_COMPUTER.replace("'", "&#x27;")), phase);
    }
  });

  test("once the link is used or refused, the line is not shown", () => {
    for (const phase of ["done", "link_refused", "failed", "no_link"] as const) {
      assert.ok(!render(phase).includes("shared computer"), phase);
    }
  });
});

describe("P4: focus has somewhere to go", () => {
  test("both section headings can take focus, and each section names where focus goes", async () => {
    const d = await openDashboard();
    let markup = html(d);
    assert.match(tagOf(markup, "vp-queue-heading"), /tabindex="-1"/);
    assert.match(markup, /<section [^>]*data-vp-focus-home="vp-queue-heading"/);
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    markup = html(d);
    assert.match(tagOf(markup, "vp-review-heading"), /tabindex="-1"/);
    assert.match(markup, /<section [^>]*data-vp-focus-home="vp-review-heading"/);
  });

  test("\"Load more hand-offs\" stays while its page loads (aria-disabled), then goes with the last page", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    const held = new Held();
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), held);
    d.controller.loadMore();
    await settle();
    assert.equal(d.view().queue.showLoadMore, true);
    assert.equal(d.view().queue.canLoadMore, false);
    assert.match(html(d), /<button type="button" aria-disabled="true" class="[^"]*">Load more hand-offs<\/button>/);
    d.controller.loadMore(); // a press meanwhile sends nothing
    assert.equal(d.api.count(ROUTE.queue(`?cursor=${cursor}`)), 1);
    held.release(fixture("queue", "second-page"));
    await settle();
    assert.equal(d.view().queue.showLoadMore, false);
    assert.ok(!html(d).includes("Load more hand-offs"));
  });

  test("\"Load more extractions\" stays while its page loads, too", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    const held = new Held();
    d.api.on(ROUTE.extractions("?cursor=1795516200000000.e2000000000040008000000000000002"), held);
    d.controller.reviewMore();
    await settle();
    assert.equal(d.view().review.showLoadMore, true);
    assert.match(html(d), /<button type="button" aria-disabled="true" class="[^"]*">Load more extractions<\/button>/);
    held.release(fixture("extractions", "second-page"));
    await settle();
    assert.equal(d.view().review.showLoadMore, d.state().review.nextCursor !== null);
  });

  test("the detail and the extraction name themselves as where their controls' focus goes", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    assert.match(tagOf(html(d), "vp-detail"), /data-vp-focus-home="vp-detail"/);
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "needs-review"));
    await act(() => d.controller.openExtraction(E1));
    assert.match(tagOf(html(d), "vp-extraction"), /data-vp-focus-home="vp-extraction"/);
  });
});

describe("P5: a claim or resolve in flight keeps its hand-off open", () => {
  async function claiming(): Promise<{ d: Dashboard; claim: Held; reread: Held }> {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    const claim = new Held();
    const reread = new Held();
    d.api.on(ROUTE.claim(H(3)), claim);
    d.api.on(ROUTE.handoff(H(3)), reread);
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    void d.controller.claim();
    await settle();
    return { d, claim, reread };
  }

  test("Back and opening another row are refused while the claim is out, and both say so", async () => {
    const { d, claim, reread } = await claiming();
    assert.equal(d.view().detail?.closeEnabled, false);
    assert.equal(d.view().queue.openEnabled, false);
    const markup = html(d);
    assert.match(tagOf(markup, "vp-close-detail"), /aria-disabled="true"/);
    assert.match(tagOf(markup, `vp-item-${H(1)}`), /aria-disabled="true"/);
    d.controller.closeHandoff();
    d.controller.openHandoff(H(1));
    assert.equal(d.state().detail?.id, H(3), "the view stays");
    assert.equal(d.api.count(ROUTE.handoff(H(1))), 0, "nothing else is read");
    claim.release(fixture("claim", "claimed"));
    await settle();
    // Still held while the hand-off is read again: the outcome is not on screen yet.
    assert.equal(d.state().detail?.busy, "claim");
    d.controller.closeHandoff();
    assert.equal(d.state().detail?.id, H(3));
    reread.release(fixture("handoff-detail", "decision-claimed"));
    await settle();
    assert.equal(d.state().detail?.busy, null);
    assert.match(d.view().detail?.notice ?? "", /You claimed this hand-off/, "the outcome is shown where it was made");
    assert.equal(d.view().detail?.closeEnabled, true);
    assert.equal(d.view().queue.openEnabled, true);
    d.controller.closeHandoff();
    assert.equal(d.state().detail, null, "Back works once the outcome is shown");
  });

  test("a resolve in flight: Back is refused, and the 409's words are shown on return of the answer", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    d.controller.setLabel("needed");
    const resolve = new Held();
    const reread = new Held();
    d.api.on(ROUTE.resolve(H(3)), resolve);
    d.api.on(ROUTE.handoff(H(3)), reread);
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    void d.controller.resolve();
    await settle();
    d.controller.closeHandoff();
    d.controller.openHandoff(H(1));
    assert.equal(d.state().detail?.id, H(3));
    resolve.release(fixture("resolve", "changed"));
    await settle();
    // Still held while the hand-off is read again: Back and another row stay refused,
    // so the 409's words cannot be dropped by leaving before the re-read answers.
    assert.equal(d.state().detail?.busy, "resolve");
    assert.equal(d.view().detail?.closeEnabled, false);
    assert.equal(d.view().queue.openEnabled, false);
    d.controller.closeHandoff();
    d.controller.openHandoff(H(1));
    assert.equal(d.state().detail?.id, H(3), "the view stays during the re-read");
    assert.equal(d.api.count(ROUTE.handoff(H(1))), 0, "nothing else is read");
    reread.release(fixture("handoff-detail", "decision-raised"));
    await settle();
    assert.match(d.view().detail?.error ?? "", /changed since you read it/);
    assert.equal(d.state().detail?.busy, null);
    assert.equal(d.view().detail?.closeEnabled, true);
  });
});

describe("P6: a decision in flight keeps its extraction open", () => {
  async function deciding(): Promise<{ d: Dashboard; decision: Held; reread: Held }> {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "needs-review"));
    await act(() => d.controller.openExtraction(E1));
    const decision = new Held();
    const reread = new Held();
    d.api.on(ROUTE.decide(E1, "patient_name"), decision);
    d.api.on(ROUTE.extraction(E1), reread);
    void d.controller.decide("patient_name", "confirmed");
    await settle();
    return { d, decision, reread };
  }

  test("opening another extraction is refused (no second decision, no dropped outcome); the list says so", async () => {
    const { d, decision, reread } = await deciding();
    assert.equal(d.view().review.openEnabled, false);
    assert.match(tagOf(html(d), `vp-extraction-${E1}`), /aria-disabled="true"/);
    d.controller.openExtraction(E2);
    d.controller.openExtraction(E1);
    assert.equal(d.state().extraction?.busyField, "patient_name", "the decision in flight is kept");
    assert.equal(d.api.count(ROUTE.extraction(E2)), 0);
    await d.controller.decide("insurer", "rejected");
    assert.equal(d.api.count(ROUTE.decide(E1, "insurer")), 0, "one decision at a time");
    decision.release(fixture("decisions", "confirmed"));
    await settle();
    assert.equal(d.state().extraction?.busyField, "patient_name", "held while the extraction is read again");
    d.controller.openExtraction(E2);
    d.controller.closeExtraction();
    assert.equal(d.state().extraction?.id, E1);
    reread.release(fixture("extraction-detail", "decided"));
    await settle();
    assert.equal(d.state().extraction?.busyField, null);
    assert.match(d.view().extraction?.notice ?? "", /Decision saved: patient_name confirmed/);
    assert.equal(d.view().review.openEnabled, true);
  });
});

describe("P7: a reload that fails never says \"reloaded\" or \"read it again below\"", () => {
  async function claimed(): Promise<Dashboard> {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    d.controller.setLabel("needed");
    return d;
  }

  test("409 handoff_changed, then the read fails: both said, never \"read it again below\"", async () => {
    const d = await claimed();
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "changed"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "store-unavailable"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.resolve());
    assert.equal(
      d.view().detail?.error,
      "This hand-off changed since you read it: the customer sent another message, or it was raised. " +
        `The hand-off could not be loaded. ${STORE_DOWN}`,
    );
  });

  test("409 handoff_changed, then the read succeeds: the words as before", async () => {
    const d = await claimed();
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "changed"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-raised"));
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await act(() => d.controller.resolve());
    assert.equal(
      d.view().detail?.error,
      "This hand-off changed since you read it: the customer sent another message, or it was raised. " +
        "Read it again below, then resolve it.",
    );
  });

  test("409 already_claimed, then 404: gone, never \"it has been reloaded\"", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    d.api.on(ROUTE.claim(H(3)), fixture("claim", "already-claimed"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "not-found"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.claim());
    assert.equal(
      d.view().detail?.error,
      "Someone else claimed this hand-off first, or it was resolved. This hand-off is no longer available: it expired or does not exist.",
    );
    assert.equal(d.view().detail?.item, null);
  });

  test("a claim with no answer, then the read fails: never \"has been reloaded\"", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    d.api.on(ROUTE.claim(H(3)), "network");
    d.api.on(ROUTE.handoff(H(3)), "network");
    await act(() => d.controller.claim());
    const error = d.view().detail?.error ?? "";
    assert.match(error, /^We could not tell whether the claim went through\. .* The hand-off could not be loaded\. /);
    assert.ok(!/has been reloaded/.test(error), error);
  });

  test("a resolve that went through, then the read fails: the notice stays and the draft is cleared", async () => {
    const d = await claimed();
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(3)), "network");
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.resolve());
    assert.equal(d.view().detail?.notice, "Hand-off resolved.");
    assert.match(d.view().detail?.error ?? "", /^The hand-off could not be loaded\. /);
    assert.equal(d.state().detail?.label, null);
  });
});

describe("P8: a refused cursor whose reload fails is not reported as reloaded", () => {
  test("the review list: the failed reload's error is what is said", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"), fixture("extractions", "store-unavailable"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extractions("?cursor=1795516200000000.e2000000000040008000000000000002"), fixture("extractions", "invalid-cursor"));
    await act(() => d.controller.reviewMore());
    const error = d.view().review.error ?? "";
    assert.match(error, /^The extractions could not be loaded\. /);
    assert.ok(!/reloaded from the first page/.test(error), error);
  });

  test("the queue: the failed reload's problem is what is said, with no note", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), fixture("queue", "invalid-cursor"));
    d.api.on(ROUTE.queue(), fixture("queue", "store-unavailable"));
    await act(() => d.controller.loadMore());
    assert.equal(d.view().queue.error, null);
    assert.match(d.view().queueStatus.problem ?? "", /^The queue could not be refreshed: /);
  });

  test("the queue: a reload replaced by a newer load adds no note either", async () => {
    const d = await openDashboard();
    const cursor = (body("queue", "first-page") as { next_cursor: string }).next_cursor;
    d.api.on(ROUTE.queue(`?cursor=${cursor}`), fixture("queue", "invalid-cursor"));
    const held = new Held();
    d.api.on(ROUTE.queue(), held);
    d.api.on(ROUTE.queue("?status=open"), fixture("queue", "urgent-only"));
    d.controller.loadMore();
    await settle();
    d.controller.setStatusFilter("open"); // a newer load: the refused cursor's reload is dropped
    await settle();
    held.release(fixture("queue", "first-page"));
    await settle();
    assert.equal(d.state().queue.status, "open");
    assert.equal(d.view().queue.error, null, "never \"reloaded from the first page\" for a reload that was not applied");
  });
});
