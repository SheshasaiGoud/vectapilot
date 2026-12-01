/**
 * One hand-off (M8 PR 5): the masked message, the guidance shown, intent, count, the trace id
 * and the session's actions (read-only); claim and resolve, with a label only where `takes_label`
 * and a reply only where `takes_reply`; resolve sends the count the member read (`seen_count`)
 * and reloads on 409 `handoff_changed`; 409 `already_claimed`, 409 `not_claimed` and 422
 * `reply_not_shown` answered in text (PR 3).
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { H, Held, ME, ROUTE, act, body, fixture, openDashboard, requestFixture, settle } from "./harness.ts";
import type { Dashboard } from "./harness.ts";

interface Bodies {
  resolve: { cases: Record<string, { detail: string; body: { seen_count: number; label?: "needed" | "not_needed" | "unsure"; reply?: string } }> };
}
const BODIES = requestFixture<Bodies>("bodies");

async function opened(name: string, id = H(3)): Promise<Dashboard> {
  const d = await openDashboard();
  d.api.on(ROUTE.handoff(id), fixture("handoff-detail", name));
  await act(() => d.controller.openHandoff(id));
  return d;
}

describe("the detail", () => {
  test("shows the masked message, guidance, intent, count, trace id and the actions", async () => {
    const d = await opened("urgent-open", H(1));
    const item = d.view().detail?.item;
    assert.ok(item);
    assert.equal(item.message, "My father has [REDACTED] chest pain, call me on [PHONE]");
    assert.equal(item.guidance.length, 4);
    assert.equal(item.guidance[3], "Do not wait for a reply in the chat.");
    assert.equal(item.intent, "Not classified");
    assert.equal(item.count, "1 hand-off");
    assert.equal(item.traceId, "4bf92f3577b34da6a3ce929d0e0e4736");
    assert.equal(item.heading.notice, "Safety check could not run: treat as a possible emergency");
    assert.equal(d.view().detail?.canClaim, true);
    assert.equal(d.view().detail?.canResolve, false);
  });

  test("the session's actions are read-only: tool, state, summary (may be null), result, times", async () => {
    const d = await opened("decision-open");
    const actions = d.view().detail?.item?.actions ?? [];
    assert.equal(actions.length, 4);
    assert.equal(actions[0].tool, "Book an appointment");
    assert.equal(actions[0].state, "Waiting for the customer to confirm");
    assert.match(actions[0].summary ?? "", /^Book General consultation/);
    assert.equal(actions[1].summary, null, "a summary the API could not render is null, never raw");
    assert.deepEqual(actions[1].result, ["ticket_id: c4000000-0000-4000-8000-000000000001"]);
    assert.equal(actions[2].failure, "The slot was no longer free");
    assert.equal(actions[3].state, "Expired, not confirmed");
    const view = JSON.stringify(d.view());
    assert.ok(!/token|arguments|action_id|actionId/i.test(view), "no token, raw argument or action id anywhere");
  });

  test("a missing masked message is never filled in", async () => {
    const d = await opened("system-open", H(5));
    assert.equal(d.view().detail?.item?.message, null);
  });

  test("copy trace id puts exactly the trace id on the clipboard", async () => {
    const d = await opened("decision-open");
    await act(() => d.controller.copyTraceId());
    assert.deepEqual(d.copied, ["5c0a7b9e2d4f4a1b8c3e6d9f0a1b2c3d"]);
    assert.equal(d.view().detail?.copied, "copied");
  });

  test("a refused clipboard says so (the id stays selectable)", async () => {
    const d = await openDashboard({ copy: async () => false });
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-open"));
    await act(() => d.controller.openHandoff(H(3)));
    await act(() => d.controller.copyTraceId());
    assert.equal(d.view().detail?.copied, "failed");
  });

  test("404: the hand-off is gone, said in text", async () => {
    const d = await opened("not-found");
    assert.equal(d.view().detail?.item, null);
    assert.match(d.view().detail?.error ?? "", /no longer available/);
  });
});

describe("claim", () => {
  test("claim (no body), then the detail and the queue are read again", async () => {
    const d = await opened("decision-open");
    d.api.on(ROUTE.claim(H(3)), fixture("claim", "claimed"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.claim());
    const claim = d.api.calls.find((call) => call.path.endsWith("/claim"));
    assert.equal(claim?.body, undefined);
    assert.equal(claim?.headers["content-type"], undefined, "a bodiless POST (Origin is its control, S5)");
    const detail = d.view().detail;
    assert.equal(detail?.canResolve, true);
    assert.equal(detail?.item?.heading.claim, "Claimed by you");
    assert.match(detail?.notice ?? "", /You claimed this hand-off/);
    assert.equal(d.state().announcements.polite, "You claimed this hand-off.");
  });

  test("409 already_claimed: said in text, the hand-off reloaded", async () => {
    const d = await opened("decision-open");
    d.api.on(ROUTE.claim(H(3)), fixture("claim", "already-claimed"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed-by-other"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.claim());
    const detail = d.view().detail;
    assert.match(detail?.error ?? "", /Someone else claimed this hand-off first/);
    assert.equal(detail?.item?.heading.claim, "Claimed by another staff member");
    assert.equal(detail?.canResolve, false);
    assert.equal(detail?.canClaim, false);
  });

  test("a claim with no answer is never guessed: the hand-off is read again", async () => {
    const d = await opened("decision-open");
    d.api.on(ROUTE.claim(H(3)), "network");
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    await act(() => d.controller.claim());
    assert.match(d.view().detail?.error ?? "", /could not tell whether the claim went through/);
    assert.equal(d.view().detail?.canResolve, true);
  });
});

describe("resolve", () => {
  test("a decision row: the label is required, then sent with seen_count = the item's count", async () => {
    const d = await opened("decision-claimed");
    const detail = d.view().detail;
    assert.equal(detail?.showLabel, true);
    assert.equal(detail?.showReply, true);
    await act(() => d.controller.resolve());
    assert.deepEqual(d.view().detail?.problems, ["Choose a label: was a person needed for this hand-off?"]);
    assert.equal(d.api.count(ROUTE.resolve(H(3))), 0, "nothing sent");
    d.controller.setLabel("needed");
    d.controller.setReply("We have refunded the second charge.");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-resolved"));
    d.api.on(ROUTE.queue(), fixture("queue", "decision-resolved"));
    await act(() => d.controller.resolve());
    const sent = d.api.calls.find((call) => call.path.endsWith("/resolve"));
    assert.deepEqual(sent?.body, { seen_count: 1, label: "needed", reply: "We have refunded the second charge." });
    assert.equal(sent?.headers["content-type"], "application/json");
    assert.equal(d.view().detail?.item?.resolvedLabel, "Needed: this hand-off needed a person");
    assert.equal(d.view().detail?.canResolve, false);
    assert.equal(d.state().announcements.polite, "Hand-off resolved.");
  });

  test("an empty reply is not sent (the reply is optional)", async () => {
    const d = await opened("decision-claimed");
    d.controller.setLabel("unsure");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-resolved"));
    d.api.on(ROUTE.queue(), fixture("queue", "decision-resolved"));
    await act(() => d.controller.resolve());
    assert.deepEqual(d.api.calls.find((call) => call.path.endsWith("/resolve"))?.body, { seen_count: 1, label: "unsure" });
  });

  test("an urgent system row: no label control, no reply box, and neither is sent", async () => {
    const d = await opened("urgent-claimed", H(1));
    const detail = d.view().detail;
    assert.equal(detail?.showLabel, false);
    assert.equal(detail?.showReply, false);
    assert.match(detail?.noLabelNote ?? "", /No label/);
    assert.match(detail?.noReplyNote ?? "", /No reply/);
    d.controller.setLabel("not_needed"); // not offered; even if set, never sent
    d.controller.setReply("hello");
    d.api.on(ROUTE.resolve(H(1)), fixture("resolve", "resolved-urgent"));
    d.api.on(ROUTE.handoff(H(1)), fixture("handoff-detail", "urgent-resolved"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.resolve());
    assert.deepEqual(d.api.calls.find((call) => call.path.endsWith("/resolve"))?.body, { seen_count: 1 });
  });

  test("a button row takes a reply but no label", async () => {
    const d = await opened("button-claimed", H(4));
    assert.equal(d.view().detail?.showLabel, false);
    assert.equal(d.view().detail?.showReply, true);
  });

  test("a reply over 2,000 code points (Telugu) is named before anything is sent", async () => {
    const d = await opened("decision-claimed");
    d.controller.setLabel("needed");
    d.controller.setReply("తె".repeat(1001)); // 2,002 code points, 1,001 visible letters
    await act(() => d.controller.resolve());
    assert.deepEqual(d.view().detail?.problems, ["The reply is 2002 characters long; the most is 2000."]);
    assert.equal(d.api.count(ROUTE.resolve(H(3))), 0);
  });

  test("409 handoff_changed: the hand-off is reloaded with its new count, the label cleared", async () => {
    const d = await opened("decision-claimed");
    d.controller.setLabel("not_needed");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "changed"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-raised"));
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await act(() => d.controller.resolve());
    const detail = d.view().detail;
    assert.match(detail?.error ?? "", /changed since you read it/);
    assert.equal(detail?.item?.count, "2 hand-offs");
    assert.equal(detail?.item?.heading.priority.text, "Urgent");
    assert.equal(detail?.label, null, "a label chosen for the old version is not kept");
    assert.equal(detail?.showReply, false, "raised to urgent safety: no reply box any more");
    d.controller.setLabel("needed");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-resolved"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.resolve());
    const second = d.api.calls.filter((call) => call.path.endsWith("/resolve"))[1];
    assert.deepEqual(second.body, { seen_count: 2, label: "needed" }, "the count the member read now");
  });

  test("409 not_claimed: said in text, reloaded", async () => {
    const d = await opened("decision-claimed");
    d.controller.setLabel("needed");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "not-claimed"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed-by-other"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.resolve());
    assert.match(d.view().detail?.error ?? "", /Only the staff member who claimed this hand-off can resolve it/);
    assert.equal(d.view().detail?.canResolve, false);
  });

  test("422 reply_not_shown: said in text, reloaded, the reply box gone", async () => {
    const d = await opened("decision-claimed");
    d.controller.setLabel("needed");
    d.controller.setReply("We will call you.");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "reply-not-shown"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-raised"));
    d.api.on(ROUTE.queue(), fixture("queue", "urgent-raised"));
    await act(() => d.controller.resolve());
    assert.match(d.view().detail?.error ?? "", /not waiting for a reply.*your reply was not sent/);
    assert.equal(d.view().detail?.showReply, false);
    assert.equal(d.view().detail?.reply, "");
  });

  test("422 label_required (the page and the server disagree on takes_label): reloaded, never blamed on a raise", async () => {
    const d = await opened("decision-claimed");
    d.controller.setLabel("needed");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "label-required"));
    d.api.on(ROUTE.handoff(H(3)), fixture("handoff-detail", "decision-claimed"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.resolve());
    const error = d.view().detail?.error ?? "";
    assert.match(error, /This page and the server disagree on whether this hand-off takes a label/);
    assert.match(error, /report this hand-off's trace id/);
    assert.ok(!/raised/.test(error), "a raise bumps the count: that is 409 handoff_changed, never this");
  });

  test("only the member who claimed it sees the resolve form", async () => {
    const d = await opened("decision-claimed-by-other");
    assert.equal(d.view().detail?.canResolve, false);
    assert.equal(d.view().detail?.canClaim, false);
    await act(() => d.controller.resolve());
    assert.equal(d.api.count(ROUTE.resolve(H(3))), 0);
    assert.equal(d.state().me?.staffId, ME);
  });
});

describe("what resolve sends is exactly the fixture body the API accepts (noah's review)", () => {
  for (const [name, { detail, body: expected }] of Object.entries(BODIES.resolve.cases)) {
    test(`${name}: from ${detail}`, async () => {
      const id = body<{ id: string }>("handoff-detail", detail).id;
      const d = await opened(detail, id);
      if (expected.label !== undefined) d.controller.setLabel(expected.label);
      if (expected.reply !== undefined) d.controller.setReply(expected.reply);
      d.api.on(ROUTE.resolve(id), fixture("resolve", "resolved"));
      d.api.on(ROUTE.handoff(id), fixture("handoff-detail", "decision-resolved"));
      d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
      await act(() => d.controller.resolve());
      const sent = d.api.calls.filter((call) => call.path.endsWith("/resolve"));
      assert.equal(sent.length, 1);
      assert.deepEqual(sent[0].body, expected, "the wire value of each label, reply and count");
    });
  }
});

describe("resolve what was read (zara's review)", () => {
  test("a press while the hand-off is read again sends nothing, and the button says it is busy", async () => {
    const d = await opened("decision-claimed");
    d.controller.setLabel("needed");
    const reload = new Held();
    d.api.on(ROUTE.handoff(H(3)), reload);
    d.controller.reloadHandoff();
    await settle();
    assert.equal(d.view().detail?.resolveEnabled, false);
    await act(() => d.controller.resolve());
    assert.equal(d.api.count(ROUTE.resolve(H(3))), 0, "the old version is never resolved");
    reload.release(fixture("handoff-detail", "decision-claimed"));
    await settle();
    assert.equal(d.view().detail?.resolveEnabled, true);
  });

  test("409 handoff_changed with a drafted reply: kept, but checked again before it is sent", async () => {
    const d = await opened("button-claimed", H(4));
    d.controller.setReply("We will call you back today.");
    const raised = body<Record<string, unknown>>("handoff-detail", "button-claimed");
    raised.count = 2;
    raised.message_masked = "Also, can you call after 5?";
    d.api.on(ROUTE.resolve(H(4)), fixture("resolve", "changed"));
    d.api.on(ROUTE.handoff(H(4)), { status: 200, model: "HandoffDetailResponse", body: raised });
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    const before = d.view().detail?.changedSeq ?? 0;
    await act(() => d.controller.resolve());
    assert.equal(d.view().detail?.reply, "We will call you back today.", "the draft is kept");
    assert.equal(d.view().detail?.changedSeq, before + 1, "focus goes to the new message");
    await act(() => d.controller.resolve());
    assert.equal(d.api.count(ROUTE.resolve(H(4))), 1, "the first press after the change sends nothing");
    assert.match(d.view().detail?.problems.join(" ") ?? "", /changed after you wrote your reply/);
    d.api.on(ROUTE.resolve(H(4)), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(4)), fixture("handoff-detail", "decision-resolved"));
    d.api.on(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.resolve());
    const sent = d.api.calls.filter((call) => call.path.endsWith("/resolve"));
    assert.deepEqual(sent.at(-1)?.body, { seen_count: 2, reply: "We will call you back today." }, "a second press confirms it");
  });

  test("editing the reply after the change is the check: the next press sends", async () => {
    const d = await opened("button-claimed", H(4));
    d.controller.setReply("We will call.");
    const raised = body<Record<string, unknown>>("handoff-detail", "button-claimed");
    raised.count = 2;
    d.api.on(ROUTE.resolve(H(4)), fixture("resolve", "changed"), fixture("resolve", "resolved"));
    d.api.on(ROUTE.handoff(H(4)), { status: 200, model: "HandoffDetailResponse", body: raised }, fixture("handoff-detail", "decision-resolved"));
    d.api.always(ROUTE.queue(), fixture("queue", "first-page"));
    await act(() => d.controller.resolve());
    d.controller.setReply("We will call after 5.");
    await act(() => d.controller.resolve());
    assert.deepEqual(d.api.calls.filter((call) => call.path.endsWith("/resolve")).at(-1)?.body, { seen_count: 2, reply: "We will call after 5." });
  });

  test("a reload with the same count moves no focus and asks for no check", async () => {
    const d = await opened("button-claimed", H(4));
    d.controller.setReply("We will call.");
    d.api.on(ROUTE.handoff(H(4)), fixture("handoff-detail", "button-claimed"));
    await act(() => d.controller.reloadHandoff());
    assert.equal(d.view().detail?.changedSeq, 0);
    assert.equal(d.state().detail?.replyCheck, false);
  });
});

describe("refusals named for what they are", () => {
  test("a closed 422 that names the reply: the reply is blamed", async () => {
    const d = await opened("decision-claimed");
    d.controller.setLabel("needed");
    d.controller.setReply("ok");
    d.api.on(ROUTE.resolve(H(3)), fixture("resolve", "invalid"));
    await act(() => d.controller.resolve());
    assert.match(d.view().detail?.error ?? "", /did not accept the reply/);
  });

  for (const loc of [["body", "label"], ["body", "seen_count"], ["body", "seen_version"], ["body"]]) {
    test(`a closed 422 at ${JSON.stringify(loc)}: page and server disagree, never the reply (noah's review)`, async () => {
      const d = await opened("decision-claimed");
      d.controller.setLabel("needed");
      const refused = body<{ problems: { loc: string[]; type: string }[] }>("resolve", "invalid");
      refused.problems = [{ loc, type: "extra_forbidden" }];
      d.api.on(ROUTE.resolve(H(3)), { status: 422, model: "ClosedValidation", body: refused });
      await act(() => d.controller.resolve());
      const error = d.view().detail?.error ?? "";
      assert.match(error, /This page and the server disagree on what a resolve sends/);
      assert.ok(!/reply/.test(error), error);
    });
  }

  test("403 cross_site_refused is named as such, not as the role (ananya's review)", async () => {
    const d = await opened("decision-open");
    d.api.on(ROUTE.claim(H(3)), fixture("claim", "cross-site"));
    await act(() => d.controller.claim());
    assert.match(d.view().detail?.error ?? "", /refused as cross-site\. Reload the page/);
    assert.ok(!/role/.test(d.view().detail?.error ?? ""));
  });
});

describe("defence in depth: the controller's own guards (mutation review M30, M31)", () => {
  test("claim and resolve on a hand-off another member claimed send nothing", async () => {
    const d = await opened("decision-claimed-by-other");
    await act(() => d.controller.claim());
    d.controller.setLabel("needed");
    await act(() => d.controller.resolve());
    assert.equal(d.api.count(ROUTE.claim(H(3))), 0);
    assert.equal(d.api.count(ROUTE.resolve(H(3))), 0);
  });
});
