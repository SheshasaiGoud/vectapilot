/**
 * The staff pages' HTML (`react-dom/server`): S9's XSS fixtures create no element and no
 * attribute; priority is text and a shape; an urgent or unscreened item never reads as plain
 * "system"; the label control and the reply box appear only where PR 3 says; the standing notice
 * that the document is not stored; the signed-out view keeps nothing; the login page has nothing
 * to type.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { LABEL_DEFINITION } from "../core/view.ts";
import { NOT_STORED, StaffView, submitsOnEnter } from "../ui/StaffView.tsx";
import type { StaffActions } from "../ui/StaffView.tsx";
import { LoginView } from "../ui/LoginView.tsx";
import { POLL_INTERVAL_MS } from "../core/controller.ts";
import { E1, H, Held, ROUTE, act, fixture, openDashboard, settle } from "./harness.ts";
import type { Dashboard } from "./harness.ts";

const noop = () => {};
const NOOP = new Proxy({}, { get: () => noop }) as StaffActions;

function html(d: Dashboard): string {
  return renderToStaticMarkup(createElement(StaffView, { view: d.view(), actions: NOOP }));
}

/** No element or attribute came from the payloads, and they are visible as text. */
function assertInert(markup: string, sample: string): void {
  const tags = markup.match(/<[a-z][^>]*>/gi) ?? [];
  assert.ok(tags.length > 10, "the scan found the tags");
  for (const tag of tags) {
    assert.ok(!/^<(img|a|script|iframe|object|embed|svg)[\s>]/i.test(tag), `no such element: ${tag}`);
    assert.ok(!/\son[a-z]+=/i.test(tag), `no inline event handler: ${tag}`);
    assert.ok(!/javascript:/i.test(tag), `no javascript: URL in an attribute: ${tag}`);
    assert.ok(!/\s(href|src|srcdoc|action|formaction)=/i.test(tag), `no URL attribute: ${tag}`);
  }
  assert.ok(markup.includes(sample), "the payload shows as text");
}

describe("S9: untrusted text stays text", () => {
  test("a hand-off's masked message, guidance, action summary and reply", async () => {
    const d = await openDashboard({ me: fixture("me", "xss") });
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "xss"));
    await act(() => d.controller.openHandoff(H(3)));
    const markup = html(d);
    assertInert(markup, "masked message: &lt;img src=x onerror=&quot;window.__pwned=1&quot;&gt;");
    for (const where of ["display name", "guidance one", "action summary", "staff reply"]) {
      assert.ok(markup.includes(`${where}: &lt;img`), where);
    }
  });

  test("an extraction's values, spans and a corrected value", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "xss"));
    await act(() => d.controller.openExtraction(E1));
    const markup = html(d);
    assertInert(markup, "value: &lt;img src=x");
    assert.ok(markup.includes("span: &lt;img"));
    assert.ok(markup.includes("corrected: &lt;img"));
  });
});

describe("the queue's markup", () => {
  test("priority as text and a shape, the shape hidden from readers", async () => {
    const d = await openDashboard();
    const markup = html(d);
    assert.match(markup, /data-priority="urgent"[^>]*><span aria-hidden="true">▲<\/span>Urgent<\/span>/);
    assert.match(markup, /data-priority="high"[^>]*><span aria-hidden="true">◆<\/span>High<\/span>/);
    assert.match(markup, /data-priority="normal"[^>]*><span aria-hidden="true">●<\/span>Normal<\/span>/);
  });

  test("PR 3's readings are shown; \"System\" only on the normal fallback", async () => {
    const d = await openDashboard();
    const markup = html(d);
    assert.ok(markup.includes("Safety check could not run: treat as a possible emergency"));
    assert.ok(markup.includes("The safety check could not read this language: treat as a possible emergency"));
    assert.equal(markup.split("System: no one decided this hand-off").length - 1, 1);
  });

  test("the live regions are always there, the urgent one assertive", async () => {
    const d = await openDashboard();
    const markup = html(d);
    assert.match(markup, /id="vp-urgent-live" aria-live="assertive"/);
    assert.match(markup, /id="vp-polite-live" role="status"/);
  });

  test("Z3: the assertive region is screen-reader only, even while it holds an alert; the counts line is seen", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await d.timers.advance(POLL_INTERVAL_MS);
    assert.notEqual(d.state().announcements.urgent, "");
    const markup = html(d);
    assert.match(markup, /<div id="vp-urgent-live" aria-live="assertive" aria-atomic="true" class="sr-only">/);
    assert.match(markup, /<p id="vp-queue-counts" class="[^"]*">2 urgent not resolved, 1 unscreened not resolved\.<\/p>/);
    assert.ok(!/id="vp-queue-counts"[^>]*aria-live/.test(markup) && !/id="vp-queue-counts"[^>]*role=/.test(markup), "the line is not live");
  });

  test("Z1: on the Review section, a queue that cannot be refreshed is an alert outside the sections", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.queue(), fixture("queue", "store-unavailable"));
    await d.timers.advance(POLL_INTERVAL_MS);
    const markup = html(d);
    const main = markup.indexOf("<main");
    const problem = markup.indexOf('id="vp-queue-problem"');
    assert.ok(problem > 0 && problem < main, "before <main>, outside the section switch");
    assert.match(markup, /<p id="vp-queue-problem" role="alert" class="[^"]*">The queue could not be refreshed: new urgent or unscreened hand-offs cannot be announced until it is\. /);
    assert.ok(markup.includes("As last read: 1 urgent not resolved, 1 unscreened not resolved."));
    assert.ok(!markup.includes("vp-queue-heading"), "the queue section itself is not shown");
  });

  test("the filter note says what no filter hides", async () => {
    const d = await openDashboard();
    assert.ok(html(d).includes("Urgent and unscreened hand-offs (the safety check could not run on the message) are shown whatever the filters say, until they are resolved."));
  });
});

describe("the resolve form", () => {
  async function claimed(name: string, id: string): Promise<string> {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(id), fixture("handoff-detail", name));
    await act(() => d.controller.openHandoff(id));
    return html(d);
  }

  test("a decision row: label radios and the reply box", async () => {
    const markup = await claimed("decision-claimed", H(3));
    assert.ok(markup.includes('name="vp-label"'));
    assert.ok(markup.includes('id="vp-reply"'));
  });

  test("an urgent system row: neither", async () => {
    const markup = await claimed("urgent-claimed", H(1));
    assert.ok(!markup.includes('name="vp-label"'));
    assert.ok(!markup.includes('id="vp-reply"'));
    assert.ok(markup.includes("Resolve hand-off"));
  });

  test("claimed by someone else: no form", async () => {
    const markup = await claimed("decision-claimed-by-other", H(3));
    assert.ok(!markup.includes("Resolve hand-off"));
    assert.ok(!markup.includes("Claim this hand-off"));
  });
});

describe("extraction review's markup", () => {
  test("the standing notice that the document is not stored", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "needs-review"));
    await act(() => d.controller.openExtraction(E1));
    const markup = html(d);
    assert.ok(markup.includes(NOT_STORED));
    assert.ok(markup.includes("Confirm<span class=\"sr-only\"> patient_name</span>"));
  });
});

describe("signed out and the login page", () => {
  test("expired: \"log in again\" and nothing of the session", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.queue(), fixture("queue", "unauthorized"));
    await act(() => d.controller.reloadQueue());
    const markup = html(d);
    assert.ok(markup.includes("Your session has ended. Log in again"));
    assert.ok(!markup.includes("Reviewer One"));
    assert.ok(!markup.includes("Safety check could not run"));
    assert.ok(!markup.includes("Log out"));
  });

  test("the login page has nothing to type (3.3.8)", () => {
    for (const phase of ["starting", "no_link", "logging_in", "done", "link_refused", "try_again", "rate_limited", "unknown", "failed"] as const) {
      const markup = renderToStaticMarkup(createElement(LoginView, { state: { phase, businessId: "sunrise-clinic" }, retry: noop }));
      assert.ok(!/<(input|textarea|select)\b/.test(markup), phase);
    }
  });

  test("a full sign-in window (429, M10 PR 9): neutral words, no numbers, Try again off until the wait passes", () => {
    const view = (waiting: boolean) =>
      renderToStaticMarkup(createElement(LoginView, { state: { phase: "rate_limited", businessId: "sunrise-clinic", waiting }, retry: noop }));
    const waiting = view(true);
    assert.ok(waiting.includes("Too many sign-in attempts from this network. Wait a minute, then use Try again."));
    assert.ok(waiting.includes('role="alert"'));
    assert.match(waiting, /<button[^>]*disabled=""[^>]*>Try again<\/button>/);
    const status = /<p id="vp-login-status"[^>]*>([^<]*)<\/p>/.exec(waiting)?.[1] ?? "";
    assert.ok(!/[0-9]/.test(status.replace(/&#x?[0-9a-f]+;/gi, "")), "no limit or seconds shown");
    assert.doesNotMatch(view(false), /<button[^>]* disabled=""/);
    assert.match(view(false), /<button[^>]*>Try again<\/button>/);
  });
});

describe("the PR 5 review round's markup", () => {
  test("the not-stored notice says what is kept and when it goes (ananya)", () => {
    assert.match(NOT_STORED, /^The document itself is not stored\./);
    for (const kept of ["values and short quotes", "page numbers", "hash", "trace id", "staff decisions", "hidden when the extraction expires", "deleted when the owner purges"]) {
      assert.ok(NOT_STORED.includes(kept), kept);
    }
  });

  test("a hidden character is written out beside the value and quote, and values keep their spaces (ananya)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "hidden-characters"));
    await act(() => d.controller.openExtraction(E1));
    const markup = html(d);
    assert.ok(markup.includes("Dr. Example Meh⟨U+00AD⟩ta"));
    assert.ok(!markup.includes("\u00ad") && !markup.includes("\u202e"), "no hidden character reaches the page");
    assert.ok(markup.includes("data-hidden-characters"));
    assert.match(markup, /<span dir="auto" class="whitespace-pre-wrap">Asha  Rao<\/span>/);
    assert.ok(markup.includes("No value was extracted."), "insurer has no value");
  });

  test("the label legend carries its definition, and the group is described by it (noah)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    const markup = html(d);
    assert.ok(markup.includes(LABEL_DEFINITION));
    assert.match(markup, /<fieldset class="mt-3" aria-describedby="vp-label-definition">/);
    for (const label of ["Needed: this hand-off needed a person", "Not needed: no person was needed", "Unsure: I cannot tell"]) {
      assert.ok(markup.includes(label), label);
    }
    assert.ok(markup.includes("Hand-offs merged into this item (count)"));
    assert.ok(!markup.includes("on this session"), "count is the item's, never the session's (noah)");
  });

  test("Resolve says it is busy while the hand-off is read again (zara)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    assert.match(html(d), /<button id="vp-resolve" type="button" class="[^"]*">Resolve hand-off<\/button>/);
    d.api.on(ROUTE.handoff(H(3)), new Held());
    d.controller.reloadHandoff();
    await settle();
    assert.match(html(d), /<button id="vp-resolve" type="button" aria-disabled="true"/);
  });

  test("Back to the list says it is busy while a decision is in flight (ananya)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "needs-review"));
    await act(() => d.controller.openExtraction(E1));
    d.api.on(ROUTE.decide(E1, "insurer"), new Held());
    void d.controller.decide("insurer", "rejected");
    await settle();
    assert.match(html(d), /<button id="vp-close-extraction" type="button" aria-disabled="true"/);
  });

  test("the masked message can take focus (a new version moves focus there: zara)", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.openHandoff(H(3)));
    assert.match(html(d), /<blockquote id="vp-message" tabindex="-1"/);
  });

  test("Enter in the correction box submits, but never while an IME composition is open (ananya)", () => {
    assert.equal(submitsOnEnter({ key: "Enter", isComposing: false, keyCode: 13 }), true);
    assert.equal(submitsOnEnter({ key: "Enter", isComposing: true, keyCode: 13 }), false);
    assert.equal(submitsOnEnter({ key: "Enter", isComposing: false, keyCode: 229 }), false, "Safari's composition keydown");
    assert.equal(submitsOnEnter({ key: "a", isComposing: false, keyCode: 65 }), false);
  });
});
