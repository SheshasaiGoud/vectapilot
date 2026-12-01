/**
 * The two texts a staff member writes, checked in the browser by the server's own rules, so an
 * error is named in text before anything is sent (WCAG 3.3.1, 3.3.3). The server checks again;
 * its answer wins.
 *
 * Lengths are code points, as Python's `len()` counts them (`Array.from(text).length`), never
 * UTF-16 units or graphemes (S16's unit): a Hindi or Telugu text can look shorter than it is.
 *
 * - **A reply** (`staff.models.ResolveRequest.reply`): 1 to 2,000 characters, not blank, no
 *   control, format, surrogate, private-use or unassigned character but a line break, a tab, ZWNJ
 *   and ZWJ (Hindi and Telugu need the last two).
 * - **A corrected value** (`staff.review.DecisionRequest.value`): one line of 1 to 200 characters
 *   (`VALUE_MAX`, migration 0007's bound), not blank, no space around it, none of those characters
 *   but ZWNJ and ZWJ (a line or paragraph separator included), and not the stored value (the
 *   server's 422 `correction_unchanged`: a "correction" to the same value would be a false eval
 *   candidate).
 *
 * Unicode versions differ slightly between the browser's tables and Python's `unicodedata` (a
 * character assigned in one may be unassigned in the other): the server's refusal is then shown
 * as its own error.
 */

export const REPLY_MAX = 2_000;
export const VALUE_MAX = 200;

const ZWNJ = "‌";
const ZWJ = "‍";
const REFUSED = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}]/u;
const REFUSED_IN_VALUE = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u;

export function codePoints(text: string): number {
  return Array.from(text).length;
}

function hasRefused(text: string, pattern: RegExp, allowed: ReadonlySet<string>): boolean {
  return Array.from(text).some((character) => !allowed.has(character) && pattern.test(character));
}

const REPLY_ALLOWED: ReadonlySet<string> = new Set(["\n", "\t", ZWNJ, ZWJ]);
const VALUE_ALLOWED: ReadonlySet<string> = new Set([ZWNJ, ZWJ]);

/** "U+00AD": a code point as Unicode writes it. */
function codeLabel(character: string): string {
  return `U+${(character.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}`;
}

/** Where a stored text may hold characters a reader cannot see (ananya's PR 5 review): a value
 * is one line, so the corrected value's refused set (`value`); a quote may span lines, so the
 * reply's (`text`). The extraction stores what passed its own checks, which refuse none of
 * these, so a soft hyphen from a PDF, a zero-width space or a bidi override can be stored. */
export type HiddenRule = "value" | "text";

function isHidden(character: string, rule: HiddenRule): boolean {
  return rule === "value"
    ? !VALUE_ALLOWED.has(character) && REFUSED_IN_VALUE.test(character)
    : !REPLY_ALLOWED.has(character) && REFUSED.test(character);
}

/** Each hidden character of `text`, in order, as "U+XXXX" (empty: none). */
export function hiddenCharacters(text: string, rule: HiddenRule): string[] {
  return Array.from(text)
    .filter((character) => isHidden(character, rule))
    .map(codeLabel);
}

/** `text` with each hidden character written out as "⟨U+XXXX⟩", so it is seen where it is and a
 * bidi control can no longer reorder what is shown (still React text, S9). */
export function showHidden(text: string, rule: HiddenRule): string {
  return Array.from(text)
    .map((character) => (isHidden(character, rule) ? `⟨${codeLabel(character)}⟩` : character))
    .join("");
}

/** The reply's problems, each a sentence naming it (empty: it may be sent). An empty draft is
 * no reply at all, not an error: the reply is optional. */
export function replyProblems(reply: string): string[] {
  if (reply === "") return [];
  const problems: string[] = [];
  if (reply.trim() === "") problems.push("The reply is only spaces: write a reply, or clear the box.");
  const length = codePoints(reply);
  if (length > REPLY_MAX) {
    problems.push(`The reply is ${length} characters long; the most is ${REPLY_MAX}.`);
  }
  if (hasRefused(reply, REFUSED, REPLY_ALLOWED)) {
    problems.push("The reply contains a control or invisible character: use plain text only.");
  }
  return problems;
}

/** A corrected value's problems, each a sentence naming the field (empty: it may be sent). */
export function correctionProblems(field: string, value: string, stored: string | null): string[] {
  const name = `The corrected value for ${field}`;
  if (value === "") return [`${name} is empty: type the right value, or reject the field.`];
  const problems: string[] = [];
  if (value.trim() === "") problems.push(`${name} is only spaces: type the right value.`);
  else if (value !== value.trim()) problems.push(`${name} starts or ends with a space.`);
  const length = codePoints(value);
  if (length > VALUE_MAX) problems.push(`${name} is ${length} characters long; the most is ${VALUE_MAX}.`);
  if (hasRefused(value, REFUSED_IN_VALUE, VALUE_ALLOWED)) {
    problems.push(`${name} contains a line break, a control or an invisible character: one line of plain text only.`);
  }
  if (stored !== null && value === stored) {
    problems.push(`${name} is the stored value: confirm the field instead.`);
  }
  return problems;
}
