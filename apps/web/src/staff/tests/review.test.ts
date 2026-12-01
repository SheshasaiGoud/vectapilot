/**
 * Extraction review (M8 PR 5; PR 3's decisions as amended by ananya's review): per field the
 * value, quote span, page, level and reasons; confirm (fields in review only), correct (checked
 * per field, problems named in text; 422 `correction_unchanged`), reject and withdraw; the list's
 * keyset paging; the standing notice that the document is not stored lives in the markup
 * (`render.test.ts`).
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { NO_VALUE_HELP } from "../core/view.ts";
import { E1, Held, ROUTE, act, body, fixture, openDashboard, requestFixture, settle } from "./harness.ts";
import type { Dashboard } from "./harness.ts";

interface Bodies {
  decide: { cases: Record<string, { extraction: string; field: string; body: { decision: "confirmed" | "corrected" | "rejected" | "withdrawn"; value?: string } }> };
}
const BODIES = requestFixture<Bodies>("bodies");

async function reviewing(detail = "needs-review"): Promise<Dashboard> {
  const d = await openDashboard();
  d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
  await act(() => d.controller.setSection("review"));
  d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", detail));
  await act(() => d.controller.openExtraction(E1));
  return d;
}

function field(d: Dashboard, name: string) {
  const found = d.view().extraction?.item?.fields.find((entry) => entry.field === name);
  assert.ok(found, name);
  return found;
}

describe("the review list", () => {
  test("is read when the section opens: counts only, oldest first, keyset paging", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    const review = d.view().review;
    assert.equal(review.items.length, 2);
    assert.equal(review.items[0].counts, "3 fields in review of 6, 0 decided");
    assert.equal(review.items[0].kind, "referral_letter");
    d.api.on(ROUTE.extractions("?cursor=1795516200000000.e2000000000040008000000000000002"), fixture("extractions", "second-page"));
    await act(() => d.controller.reviewMore());
    assert.equal(d.view().review.items.length, 3);
    assert.equal(d.view().review.canLoadMore, false);
  });

  test("the status filter goes to the server", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extractions("?status=complete"), fixture("extractions", "complete"));
    await act(() => d.controller.setReviewFilter("complete"));
    assert.equal(d.view().review.items[0].status, "Complete");
  });

  test("422 invalid_cursor reloads from the first page", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extractions("?cursor=1795516200000000.e2000000000040008000000000000002"), fixture("extractions", "invalid-cursor"));
    await act(() => d.controller.reviewMore());
    assert.equal(d.view().review.items.length, 2);
    assert.match(d.view().review.error ?? "", /reloaded from the first page/);
  });
});

describe("one extraction", () => {
  test("per field: value, quote span, page, level and reasons", async () => {
    const d = await reviewing();
    const name = field(d, "patient_name");
    assert.equal(name.value, "Asha Rao");
    assert.equal(name.span, "Patient name: Asha Rao");
    assert.equal(name.page, "Page 1");
    assert.equal(name.level, "Medium");
    assert.deepEqual(name.reasons, ["The model was not sure"]);
    assert.equal(name.canConfirm, true);
    const insurer = field(d, "insurer");
    assert.equal(insurer.value, null);
    assert.equal(insurer.level, "No level");
    assert.deepEqual(insurer.reasons, ["Required, but not found", "The field's label is in the document"]);
    assert.equal(field(d, "date_of_birth").canConfirm, false, "an accepted field needs nobody's confirmation");
  });

  test("confirm: one decision, then the extraction is read again", async () => {
    const d = await reviewing();
    d.api.on(ROUTE.decide(E1, "patient_name"), fixture("decisions", "confirmed"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
    await act(() => d.controller.decide("patient_name", "confirmed"));
    const sent = d.api.calls.find((call) => call.path.endsWith("/patient_name/decisions"));
    assert.deepEqual(sent?.body, { decision: "confirmed" });
    assert.equal(sent?.headers["content-type"], "application/json");
    assert.match(field(d, "patient_name").current ?? "", /^Confirmed by you, /);
    assert.equal(field(d, "patient_name").canWithdraw, true);
    assert.match(d.state().announcements.polite, /Decision saved: patient_name confirmed/);
  });

  test("correct: the box starts with the stored value; an unchanged value is named, nothing sent", async () => {
    const d = await reviewing();
    d.controller.toggleCorrection("policy_number");
    assert.equal(field(d, "policy_number").draft.value, "AB1");
    await act(() => d.controller.decide("policy_number", "corrected"));
    assert.deepEqual(field(d, "policy_number").draft.problems, [
      "The corrected value for policy_number is the stored value: confirm the field instead.",
    ]);
    assert.equal(d.api.count(ROUTE.decide(E1, "policy_number")), 0);
  });

  for (const [value, problem] of [
    ["", "is empty"],
    ["   ", "is only spaces"],
    [" AB123", "starts or ends with a space"],
    ["AB\n123", "a line break, a control or an invisible character"],
    ["AB 123", "a line break, a control or an invisible character"],
    ["A".repeat(201), "is 201 characters long; the most is 200"],
  ] as const) {
    test(`correct: ${JSON.stringify(value).slice(0, 20)} is refused in text, naming the field`, async () => {
      const d = await reviewing();
      d.controller.toggleCorrection("policy_number");
      d.controller.setCorrection("policy_number", value);
      await act(() => d.controller.decide("policy_number", "corrected"));
      const problems = field(d, "policy_number").draft.problems;
      assert.ok(problems.some((text) => text.includes(problem) && text.includes("policy_number")), problems.join(" | "));
      assert.equal(d.api.count(ROUTE.decide(E1, "policy_number")), 0);
    });
  }

  test("correct: Telugu with ZWJ is one line of plain text and is sent", async () => {
    const d = await reviewing();
    d.controller.toggleCorrection("patient_name");
    d.controller.setCorrection("patient_name", "ఆశ‍రావు");
    const stored = { ...body<Record<string, unknown>>("decisions", "corrected"), field: "patient_name", value: "ఆశ‍రావు" };
    d.api.on(ROUTE.decide(E1, "patient_name"), { ...fixture("decisions", "corrected"), body: stored });
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
    await act(() => d.controller.decide("patient_name", "corrected"));
    assert.equal(d.state().announcements.polite, "Decision saved: patient_name corrected.");
    assert.deepEqual(d.api.calls.find((call) => call.path.endsWith("/patient_name/decisions"))?.body, {
      decision: "corrected",
      value: "ఆశ‍రావు",
    });
    assert.equal(field(d, "patient_name").draft.correcting, false);
  });

  test("422 correction_unchanged from the server is named at the field", async () => {
    const d = await reviewing();
    d.controller.toggleCorrection("policy_number");
    d.controller.setCorrection("policy_number", "AB123");
    d.api.on(ROUTE.decide(E1, "policy_number"), fixture("decisions", "unchanged"));
    await act(() => d.controller.decide("policy_number", "corrected"));
    assert.equal(field(d, "policy_number").draft.error, "The corrected value for policy_number is the stored value: confirm the field instead.");
    assert.equal(field(d, "policy_number").draft.value, "AB123", "the typed value is kept");
  });

  test("reject sends no value; 409 field_not_in_review and nothing_to_withdraw are named", async () => {
    const d = await reviewing();
    d.api.on(ROUTE.decide(E1, "date_of_birth"), fixture("decisions", "rejected"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
    await act(() => d.controller.decide("date_of_birth", "rejected"));
    assert.deepEqual(d.api.calls.find((call) => call.path.endsWith("/date_of_birth/decisions"))?.body, { decision: "rejected" });
    assert.match(field(d, "date_of_birth").current ?? "", /^Rejected by you/);
    d.api.on(ROUTE.decide(E1, "referring_doctor"), fixture("decisions", "not-in-review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
    await act(() => d.controller.decide("referring_doctor", "confirmed"));
    assert.match(field(d, "referring_doctor").draft.error ?? "", /not in review/);
    d.api.on(ROUTE.decide(E1, "insurer"), fixture("decisions", "nothing-to-withdraw"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
    await act(() => d.controller.decide("insurer", "withdrawn"));
    assert.match(field(d, "insurer").draft.error ?? "", /no current decision to withdraw/);
  });

  test("withdraw: the field's decision is taken back", async () => {
    const d = await reviewing("decided");
    assert.equal(field(d, "patient_name").canWithdraw, true);
    d.api.on(ROUTE.decide(E1, "patient_name"), fixture("decisions", "withdrawn"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "needs-review"));
    await act(() => d.controller.decide("patient_name", "withdrawn"));
    assert.deepEqual(d.api.calls.find((call) => call.path.endsWith("/patient_name/decisions"))?.body, { decision: "withdrawn" });
    assert.equal(field(d, "patient_name").current, null);
  });

  test("a correction by another member shows its value", async () => {
    const d = await reviewing("decided");
    const policy = field(d, "policy_number");
    assert.match(policy.current ?? "", /^Corrected by another staff member/);
    assert.equal(policy.currentValue, "AB123");
    assert.equal(policy.decisions, "2 decisions");
  });

  test("one decision at a time", async () => {
    const d = await reviewing();
    d.api.on(ROUTE.decide(E1, "patient_name"), fixture("decisions", "confirmed"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
    const first = d.controller.decide("patient_name", "confirmed");
    void d.controller.decide("insurer", "rejected");
    await act(() => first);
    assert.equal(d.api.count(ROUTE.decide(E1, "insurer")), 0);
  });
});

describe("what a decision sends is exactly the fixture body the API accepts (noah's review)", () => {
  for (const [name, { extraction, field: name_, body: expected }] of Object.entries(BODIES.decide.cases)) {
    test(`${name}: ${name_} on ${extraction}`, async () => {
      const d = await reviewing(extraction);
      if (expected.value !== undefined) {
        d.controller.toggleCorrection(name_);
        d.controller.setCorrection(name_, expected.value);
      }
      d.api.on(ROUTE.decide(E1, name_), { ...fixture("decisions", "confirmed"), body: { ...body<Record<string, unknown>>("decisions", "confirmed"), field: name_, decision: expected.decision, value: expected.value ?? null } });
      d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
      await act(() => d.controller.decide(name_, expected.decision));
      const sent = d.api.calls.filter((call) => call.path.endsWith(`/${name_}/decisions`));
      assert.equal(sent.length, 1);
      assert.deepEqual(sent[0].body, expected);
      assert.match(d.state().announcements.polite, /^Decision saved/);
    });
  }
});

describe("what the reviewer sees is what is stored (ananya's review)", () => {
  test("hidden characters are written out and said in text, beside value and quote", async () => {
    const d = await reviewing("hidden-characters");
    const doctor = field(d, "referring_doctor");
    assert.equal(doctor.value, "Dr. Example Meh⟨U+00AD⟩ta");
    assert.match(doctor.valueHidden ?? "", /^Contains 1 hidden character \(U\+00AD\).*Confirming keeps it; correct the field to remove it\.$/);
    assert.equal(doctor.span, "Referred by Dr. Example Meh⟨U+00AD⟩ta");
    assert.match(doctor.spanHidden ?? "", /^The quote contains 1 hidden character \(U\+00AD\)/);
    const policy = field(d, "policy_number");
    assert.equal(policy.value, "AB⟨U+202E⟩12", "a bidi override can no longer reorder what is shown");
    assert.ok(!(policy.value ?? "").includes("\u202e"));
    const name = field(d, "patient_name");
    assert.equal(name.value, "Asha  Rao", "a double space is kept as stored (shown with pre-wrap)");
    assert.equal(name.valueHidden, null);
  });

  test("the correction box still starts with the stored value, and names the hidden character", async () => {
    const d = await reviewing("hidden-characters");
    d.controller.toggleCorrection("referring_doctor");
    assert.equal(field(d, "referring_doctor").draft.value, "Dr. Example Meh\u00adta");
    await act(() => d.controller.decide("referring_doctor", "corrected"));
    assert.match(field(d, "referring_doctor").draft.problems.join(" "), /invisible character/);
  });

  test("a field with no value says what Confirm and Reject mean there", async () => {
    const d = await reviewing();
    assert.equal(field(d, "insurer").noValueHelp, NO_VALUE_HELP);
    assert.equal(field(d, "patient_name").noValueHelp, null);
  });

  test("the list says Reviewed once every field in review is decided, though the stored status stays needs_review", async () => {
    const d = await openDashboard();
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.setSection("review"));
    d.api.on(ROUTE.extractions("?status=reviewed"), fixture("extractions", "reviewed"));
    await act(() => d.controller.setReviewFilter("reviewed"));
    const items = d.view().review.items;
    assert.ok(items.length > 0);
    for (const item of items) assert.equal(item.status, "Reviewed: every field in review decided");
    assert.equal(d.view().review.items.length, items.length);
  });

  test("the extraction's status counts the decided fields in review", async () => {
    const d = await reviewing();
    assert.equal(d.view().extraction?.item?.status, "Stored status: needs review · 0 of 3 fields in review decided");
  });
});

describe("decisions: outcomes are never lost or misread", () => {
  test("a 201 it cannot read was still saved: said so, and the extraction is read again", async () => {
    const d = await reviewing();
    const before = d.api.count(ROUTE.extraction(E1));
    d.api.on(ROUTE.decide(E1, "patient_name"), { status: 201, model: "none", body: { odd: true } });
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
    await act(() => d.controller.decide("patient_name", "confirmed"));
    assert.match(field(d, "patient_name").draft.error ?? "", /was saved, but the answer could not be read/);
    assert.ok(!/not saved/.test(field(d, "patient_name").draft.error ?? ""));
    assert.equal(d.api.count(ROUTE.extraction(E1)), before + 1);
  });

  test("a 201 for another field is not taken as this decision", async () => {
    const d = await reviewing();
    d.api.on(ROUTE.decide(E1, "patient_name"), { ...fixture("decisions", "confirmed"), body: { ...body<Record<string, unknown>>("decisions", "confirmed"), field: "insurer" } });
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "decided"));
    await act(() => d.controller.decide("patient_name", "confirmed"));
    assert.match(field(d, "patient_name").draft.error ?? "", /was saved, but the answer could not be read/);
  });

  test("Back is ignored while a decision is in flight; its outcome is shown where it was made", async () => {
    const d = await reviewing();
    const held = new Held();
    d.api.on(ROUTE.decide(E1, "insurer"), held);
    void d.controller.decide("insurer", "rejected");
    await settle();
    assert.equal(d.view().extraction?.busy, true);
    d.controller.closeExtraction();
    assert.notEqual(d.state().extraction, null, "the view stays");
    held.release(fixture("decisions", "store-unavailable"));
    await settle();
    assert.match(field(d, "insurer").draft.error ?? "", /could not be read or reviewed now|cannot be read or reviewed now/);
  });

  test("409 field_not_in_review reads the extraction again (M32)", async () => {
    const d = await reviewing();
    const before = d.api.count(ROUTE.extraction(E1));
    d.api.on(ROUTE.decide(E1, "referring_doctor"), fixture("decisions", "not-in-review"));
    d.api.on(ROUTE.extraction(E1), fixture("extraction-detail", "needs-review"));
    await act(() => d.controller.decide("referring_doctor", "confirmed"));
    assert.equal(d.api.count(ROUTE.extraction(E1)), before + 1);
  });

  test("Back reads the list again, so its counts follow the decisions (M33)", async () => {
    const d = await reviewing();
    const before = d.api.count(ROUTE.extractions());
    d.api.on(ROUTE.extractions(), fixture("extractions", "needs-review"));
    await act(() => d.controller.closeExtraction());
    assert.equal(d.api.count(ROUTE.extractions()), before + 1);
  });

  test("a closed 422 at the value names the value; elsewhere it says page and server disagree", async () => {
    const d = await reviewing();
    d.controller.toggleCorrection("policy_number");
    d.controller.setCorrection("policy_number", "AB123");
    const atValue = body<{ problems: { loc: string[]; type: string }[] }>("decisions", "invalid");
    atValue.problems = [{ loc: ["body", "value"], type: "value_error" }];
    d.api.on(ROUTE.decide(E1, "policy_number"), { status: 422, model: "ClosedValidation", body: atValue });
    await act(() => d.controller.decide("policy_number", "corrected"));
    assert.match(field(d, "policy_number").draft.error ?? "", /did not accept the corrected value for policy_number/);
    const elsewhere = body<{ problems: { loc: string[]; type: string }[] }>("decisions", "invalid");
    elsewhere.problems = [{ loc: ["body", "decision"], type: "enum" }];
    d.api.on(ROUTE.decide(E1, "policy_number"), { status: 422, model: "ClosedValidation", body: elsewhere });
    await act(() => d.controller.decide("policy_number", "corrected"));
    assert.match(field(d, "policy_number").draft.error ?? "", /page and the server disagree/);
  });
});
