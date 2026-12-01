/**
 * Extraction review in a real browser (M8 PR 5): the list, one extraction with each field's value,
 * quote span, page, level and reasons, the standing notice that the document is not stored, and
 * confirm, correct (problems named in text, 422 `correction_unchanged`), reject and withdraw by
 * keyboard. Both projects, axe per state, the API stubbed in the browser.
 */

import { NOT_STORED } from "../src/staff/ui/StaffView.tsx";
import { expect, staffFixture, test } from "./support/stack.ts";
import { DECIDE, E1, EXTRACTION, EXTRACTIONS, Staff, expectStaffChecks } from "./support/staff.ts";

async function reviewing(s: Staff, details: string[] = ["needs-review"]): Promise<void> {
  s.stack.on(EXTRACTIONS, staffFixture("extractions", "needs-review"));
  s.stack.on(EXTRACTION(E1), ...details.map((name) => staffFixture("extraction-detail", name)));
  await s.open();
  await s.ready();
  await s.press(s.button("Extraction review"));
  await expect(s.page.locator(`#vp-extraction-${E1}`)).toContainText("3 fields in review of 6, 0 decided");
  await s.press(s.page.locator(`#vp-extraction-${E1}`));
  await expect(s.page.locator("#vp-extraction-heading")).toBeFocused();
}

test.describe("staff dashboard: extraction review", () => {
  test("the list and one extraction: per field value, quote, page, level, reasons; the notice", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await reviewing(s);
    await expect(page.locator("#vp-not-stored")).toHaveText(NOT_STORED);
    const name = page.locator("#vp-field-patient_name");
    await expect(name).toContainText("Asha Rao");
    await expect(name.locator("q")).toHaveText("Patient name: Asha Rao");
    await expect(name).toContainText("Page 1");
    await expect(name).toContainText("Medium");
    await expect(name).toContainText("The model was not sure");
    await expect(page.locator("#vp-field-date_of_birth").getByRole("button", { name: "Confirm date_of_birth" })).toHaveCount(0);
    await expectStaffChecks(page, "extraction");
  });

  test("a stored value with hidden characters: written out and said, a double space kept (ananya)", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    await reviewing(s, ["hidden-characters"]);
    const doctor = page.locator("#vp-field-referring_doctor");
    await expect(doctor).toContainText("Dr. Example Meh⟨U+00AD⟩ta");
    await expect(doctor).toContainText("Contains 1 hidden character (U+00AD)");
    await expect(page.locator("#vp-field-policy_number")).toContainText("AB⟨U+202E⟩12");
    const shown = await page.locator("#vp-extraction").innerText();
    expect(shown).not.toMatch(/[\u00ad\u202e]/); // no hidden character reaches the page's text
    await expect(page.locator("#vp-field-patient_name span.whitespace-pre-wrap").first()).toHaveText("Asha  Rao");
    await expectStaffChecks(page, "hidden characters");
  });

  test("confirm, then withdraw, by keyboard", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(DECIDE(E1, "patient_name"), staffFixture("decisions", "confirmed"), staffFixture("decisions", "withdrawn"));
    await reviewing(s, ["needs-review", "decided", "needs-review"]);
    await s.press(page.getByRole("button", { name: "Confirm patient_name", exact: true }));
    await expect(page.locator("#vp-field-patient_name")).toContainText("Confirmed by you, 2026-11-24 12:00 UTC");
    expect(stack.callsTo(DECIDE(E1, "patient_name"))[0].body).toEqual({ decision: "confirmed" });
    await expectStaffChecks(page, "confirmed");
    await s.press(page.getByRole("button", { name: "Withdraw decision patient_name", exact: true }));
    await expect(page.locator("#vp-field-patient_name")).toContainText("None yet");
    expect(stack.callsTo(DECIDE(E1, "patient_name"))[1].body).toEqual({ decision: "withdrawn" });
  });

  test("correct: the unchanged value is named before sending; the server's 422 is named too", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(DECIDE(E1, "policy_number"), staffFixture("decisions", "unchanged"), staffFixture("decisions", "corrected"));
    await reviewing(s, ["needs-review", "decided"]);
    await s.press(page.getByRole("button", { name: "Correct policy_number", exact: true }));
    const input = page.getByLabel("Corrected value for policy_number (one line, at most 200 characters)");
    await expect(input).toHaveValue("AB1");
    await s.press(page.getByRole("button", { name: "Save correction policy_number", exact: true }));
    await expect(page.locator("#vp-field-policy_number-problems")).toHaveText(
      "The corrected value for policy_number is the stored value: confirm the field instead.",
    );
    await expect(input).toHaveAttribute("aria-invalid", "true");
    expect(stack.callsTo(DECIDE(E1, "policy_number"))).toEqual([]);
    await expectStaffChecks(page, "correction problem");
    // A value the browser accepts but the server refuses as unchanged (its own rule wins).
    await s.typeInto(input, "23");
    await page.keyboard.press("Enter");
    await expect(page.locator("#vp-field-policy_number [role='alert']")).toHaveText(
      "The corrected value for policy_number is the stored value: confirm the field instead.",
    );
    await expect(input).toHaveValue("AB123");
    await s.press(page.getByRole("button", { name: "Save correction policy_number", exact: true }));
    await expect(page.locator("#vp-field-policy_number")).toContainText("Corrected by another staff member");
    expect(stack.callsTo(DECIDE(E1, "policy_number")).map((call) => call.body)).toEqual([
      { decision: "corrected", value: "AB123" },
      { decision: "corrected", value: "AB123" },
    ]);
    await expectStaffChecks(page, "corrected");
  });

  test("reject an accepted field (a silent error found in review)", async ({ page, stack }) => {
    const s = new Staff(page, stack);
    stack.on(DECIDE(E1, "date_of_birth"), staffFixture("decisions", "rejected"));
    await reviewing(s, ["needs-review", "decided"]);
    await s.press(page.getByRole("button", { name: "Reject date_of_birth", exact: true }));
    await expect(page.locator("#vp-field-date_of_birth")).toContainText("Rejected by you");
    expect(stack.callsTo(DECIDE(E1, "date_of_birth"))[0].body).toEqual({ decision: "rejected" });
  });
});
