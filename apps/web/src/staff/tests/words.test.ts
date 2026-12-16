/**
 * The hand-off reasons' plain words (m9/reason-pin, noah 5 on M9 PR 6): `HANDOFF_REASONS` is the
 * API's `HandoffReason` (the staff fixture guard checks it), `core/words.ts` is typed by it, and
 * here every reason has words of its own, never the "Reason code: x" fallback. The queue (M8) and
 * the metrics page (M9 PR 6) both say reasons through `reasonWords`.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { HANDOFF_REASONS } from "../api/types.ts";
import { FAILURE_CODES, REASON_CODES, failureWords, reasonWords } from "../core/words.ts";

describe("hand-off reason words (pinned to the API's HandoffReason)", () => {
  test("the words cover exactly the API's reasons, no more", () => {
    assert.deepEqual([...REASON_CODES].sort(), [...HANDOFF_REASONS].sort());
  });

  test("every reason has its own words, never the code fallback", () => {
    const words = HANDOFF_REASONS.map(reasonWords);
    for (const [i, said] of words.entries()) {
      assert.ok(!said.startsWith("Reason code:"), `${HANDOFF_REASONS[i]}: ${said}`);
      assert.ok(!said.includes("_"), `${HANDOFF_REASONS[i]} is said in words, not as its code`);
    }
    assert.equal(new Set(words).size, words.length, "each reason reads apart");
  });

  // zara's review (M10): the words a reviewer triages safety hand-offs by change only on purpose,
  // in this test as well as in `core/words.ts`.
  test("the safety reasons' words are pinned", () => {
    const pinned: Readonly<Partial<Record<(typeof HANDOFF_REASONS)[number], string>>> = {
      safety: "A safety screen flagged the message",
      safety_floor_off: "The automatic safety step is off",
      guard_error: "The safety check could not run",
      guard_output: "An output check withheld the reply",
      guards_not_configured: "No safety checks are configured",
      not_covered_language: "The safety check does not cover this language",
    };
    for (const [reason, words] of Object.entries(pinned)) assert.equal(reasonWords(reason), words, reason);
  });

  test("a reason the dashboard does not know is said as its code, never dropped", () => {
    assert.equal(reasonWords("new_reason"), "Reason code: new_reason");
    assert.equal(reasonWords("constructor"), "Reason code: constructor", "not a prototype key");
    assert.equal(reasonWords("toString"), "Reason code: toString");
  });
});

/** The API's `WriteFailure` values (`tools/types.py`), written out: a new one changes both. */
const WRITE_FAILURES = [
  "slot_unavailable",
  "booking_changed",
  "not_enabled",
  "invalid_arguments",
  "writes_disabled",
] as const;

describe("action failure words (the API's WriteFailure)", () => {
  test("the words cover exactly the API's failures, each in words of its own", () => {
    assert.deepEqual([...FAILURE_CODES].sort(), [...WRITE_FAILURES].sort());
    const words = WRITE_FAILURES.map(failureWords);
    for (const [i, said] of words.entries()) {
      assert.ok(!said.startsWith("Failure code:"), `${WRITE_FAILURES[i]}: ${said}`);
      assert.ok(!said.includes("_"), `${WRITE_FAILURES[i]} is said in words, not as its code`);
    }
    assert.equal(new Set(words).size, words.length, "each failure reads apart");
  });

  // zara's Q8 (M10 PR 10): fixed text, no value formatted in.
  test("writes switched off is pinned", () => {
    assert.equal(
      failureWords("writes_disabled"),
      "Changes through the assistant were paused for this business",
    );
  });

  test("a failure the dashboard does not know is said as its code, never dropped", () => {
    assert.equal(failureWords("new_failure"), "Failure code: new_failure");
    assert.equal(failureWords("constructor"), "Failure code: constructor", "not a prototype key");
  });
});
