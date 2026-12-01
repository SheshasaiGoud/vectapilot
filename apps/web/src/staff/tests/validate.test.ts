/**
 * The two texts a staff member writes, checked by the server's rules before sending (M8 PR 5):
 * the reply (`staff.models.ResolveRequest`) and a corrected value (`staff.review.DecisionRequest`),
 * in code points, each problem named in text.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  REPLY_MAX,
  VALUE_MAX,
  codePoints,
  correctionProblems,
  hiddenCharacters,
  replyProblems,
  showHidden,
} from "../core/validate.ts";
import { requestFixture } from "./harness.ts";

interface Texts {
  corrections: { value: string; stored: string | null; accepted: boolean; why: string }[];
  replies: { reply: string; accepted: boolean; why: string }[];
}
const TEXTS = requestFixture<Texts>("texts");

describe("a reply", () => {
  test("empty is no reply (it is optional), and fine", () => {
    assert.deepEqual(replyProblems(""), []);
  });

  test("line breaks, tabs, ZWNJ and ZWJ are allowed (Hindi and Telugu need the last two)", () => {
    assert.deepEqual(replyProblems("Hello,\n\twe will call.‌‍ క్ష"), []);
  });

  test("blank, a control or format character, and over 2,000 code points are named", () => {
    assert.deepEqual(replyProblems("  \n "), ["The reply is only spaces: write a reply, or clear the box."]);
    assert.match(replyProblems("a\u0000b")[0], /control or invisible character/);
    assert.match(replyProblems("a‮b")[0], /control or invisible character/, "a bidi override");
    assert.match(replyProblems("a­b")[0], /control or invisible character/, "a soft hyphen (Cf)");
    assert.deepEqual(replyProblems("x".repeat(REPLY_MAX)), []);
    assert.deepEqual(replyProblems("x".repeat(REPLY_MAX + 1)), [`The reply is ${REPLY_MAX + 1} characters long; the most is ${REPLY_MAX}.`]);
  });

  test("the unit is code points: an emoji is one, a Telugu letter with its sign is two", () => {
    assert.equal(codePoints("😀"), 1);
    assert.equal("😀".length, 2);
    assert.equal(codePoints("కి"), 2);
  });
});

describe("a corrected value", () => {
  test("one line of plain text that differs from the stored value", () => {
    assert.deepEqual(correctionProblems("policy_number", "AB123", "AB1"), []);
    assert.deepEqual(correctionProblems("insurer", "Example Health (fictional)", null), []);
    assert.deepEqual(correctionProblems("patient_name", "ఆశ‍రావు", "Asha Rao"), []);
  });

  test("every problem names the field", () => {
    const cases: [string, RegExp][] = [
      ["", /is empty/],
      ["  ", /is only spaces/],
      ["AB123 ", /starts or ends with a space/],
      ["AB\t123", /one line of plain text only/],
      ["AB 123", /one line of plain text only/],
      ["x".repeat(VALUE_MAX + 1), /is 201 characters long; the most is 200/],
      ["AB1", /is the stored value: confirm the field instead/],
    ];
    for (const [value, problem] of cases) {
      const problems = correctionProblems("policy_number", value, "AB1");
      assert.ok(problems.some((text) => problem.test(text) && text.includes("policy_number")), `${JSON.stringify(value)}: ${problems.join(" | ")}`);
    }
  });

  test("200 code points of Hindi is the bound, not 200 UTF-16 units or graphemes", () => {
    const hindi = "कि".repeat(100); // 200 code points, 100 graphemes
    assert.deepEqual(correctionProblems("patient_name", hindi, null), []);
    assert.equal(correctionProblems("patient_name", `${hindi}क`, null).length, 1);
  });
});

describe("the same rows as the API (fixtures/staff/requests/texts.json; ananya's and noah's reviews)", () => {
  for (const row of TEXTS.corrections) {
    test(`a correction: ${row.why} → ${row.accepted ? "sent" : "refused in the browser"}`, () => {
      assert.equal(correctionProblems("patient_name", row.value, row.stored).length === 0, row.accepted);
    });
  }
  for (const row of TEXTS.replies) {
    test(`a reply: ${row.why} → ${row.accepted ? "sent" : "refused in the browser"}`, () => {
      assert.equal(replyProblems(row.reply).length === 0, row.accepted);
    });
  }

  test("the reply limit counts code points (mutation review M20)", () => {
    assert.deepEqual(replyProblems("😀".repeat(1001)), []);
    assert.match(replyProblems("😀".repeat(2001)).join(" "), /2001 characters long/);
  });
});

describe("hidden characters in a stored text (ananya's review)", () => {
  test("a value: soft hyphen, zero-width space and bidi override are named and written out", () => {
    assert.deepEqual(hiddenCharacters("Meh\u00adta", "value"), ["U+00AD"]);
    assert.equal(showHidden("Meh\u00adta", "value"), "Meh⟨U+00AD⟩ta");
    assert.deepEqual(hiddenCharacters("A\u200bB\u202eC", "value"), ["U+200B", "U+202E"]);
    assert.deepEqual(hiddenCharacters("A\nB", "value"), ["U+000A"], "a value is one line");
  });

  test("ZWNJ and ZWJ are never hidden characters (Hindi and Telugu need them)", () => {
    assert.deepEqual(hiddenCharacters("\u0c06\u0c36\u200d\u0c30 \u0915\u094d\u200c\u0937", "value"), []);
  });

  test("a quote may span lines, so a line break or tab in it is not hidden", () => {
    assert.deepEqual(hiddenCharacters("Patient name:\n\tAsha Rao", "text"), []);
    assert.deepEqual(hiddenCharacters("Asha\u00adRao", "text"), ["U+00AD"]);
  });
});
