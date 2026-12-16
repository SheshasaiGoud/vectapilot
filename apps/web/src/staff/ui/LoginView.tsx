/**
 * The staff login page's markup (M8 PR 5): a pure function of the login state. Nothing to type
 * (WCAG 3.3.8): the one-time link is the whole login; the only control is "Try again", shown when
 * the link was not used (or no answer came); after a 429 it is disabled until the wait has passed.
 */

import type { LoginState } from "../core/login.ts";

/** The browser's history keeps the link as it was opened (`core/login.ts`); while it may still
 * be unused, a member on a shared computer is told what to do (the pre-ship review). */
export const SHARED_COMPUTER =
  "On a shared computer, finish or abandon this login before you leave: the browser's history keeps the link, which works until it is used or expires.";

const TEXTS: Readonly<Record<LoginState["phase"], string>> = {
  starting: "Opening your login link…",
  no_link:
    "This page needs a one-time login link. Ask the owner for a new link, then open it in this browser.",
  logging_in: "Logging you in…",
  done: "You are logged in. Opening the dashboard…",
  link_refused:
    "This login link has expired, was already used, or is not valid. Ask the owner for a new one-time link.",
  try_again: `Logins cannot be checked right now. Your link was not used: try again in a moment. ${SHARED_COMPUTER}`,
  // M10 PR 9 (zara's review): neutral, no limit numbers; the link was not used.
  rate_limited: `Too many sign-in attempts from this network. Wait a minute, then use Try again. Your link was not used. ${SHARED_COMPUTER}`,
  unknown: `The server did not answer. Try again; if the link was already used, ask the owner for a new one. ${SHARED_COMPUTER}`,
  failed: "This login could not be completed. Ask the owner for a new one-time link.",
};

const PROBLEM: ReadonlySet<LoginState["phase"]> = new Set(["no_link", "link_refused", "try_again", "rate_limited", "unknown", "failed"]);

export function LoginView({ state, retry }: { state: LoginState; retry: () => void }) {
  const problem = PROBLEM.has(state.phase);
  const canRetry = state.phase === "try_again" || state.phase === "unknown" || state.phase === "rate_limited";
  // After a 429 the button is shown but off until the wait has passed (M10 PR 9).
  const waiting = state.phase === "rate_limited" && state.waiting === true;
  return (
    <main className="mx-auto max-w-xl px-4 py-10">
      <h1 className="text-2xl font-semibold">Staff login</h1>
      {state.businessId !== null && (
        <p className="mt-2 text-sm text-gray-700">
          Business: <span className="font-mono">{state.businessId}</span>
        </p>
      )}
      <p
        id="vp-login-status"
        role={problem ? "alert" : "status"}
        className={problem ? "mt-6 rounded-md border-2 border-red-800 bg-red-50 p-3 text-red-900" : "mt-6"}
      >
        {TEXTS[state.phase]}
      </p>
      {canRetry && (
        <button
          type="button"
          onClick={retry}
          disabled={waiting}
          className="mt-4 inline-flex min-h-11 items-center justify-center rounded-md bg-blue-800 px-4 py-2 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:bg-gray-600"
        >
          Try again
        </button>
      )}
    </main>
  );
}
