/**
 * The staff metrics page's controller (M9 PR 6; D9 (a), D20 (a), O15, S5, S18). No React and no
 * browser globals: `fetch` and timers are passed in (`ui/browser.ts`), so `node --test` drives the
 * same code with fakes, as the dashboard's controller.
 *
 * - **Admin only** (P2): who is signed in is read first (`GET /v1/staff/me`). A reviewer gets the
 *   refused state and the metrics route is never called; an admin whose role changed since gets
 *   the same state from the route's own 403 `role_refused`.
 * - **A fixed window** (sofia 2, S18): `24h`, `7d` or `retention`, the only query the page sends;
 *   a new choice reads again, and an answer for an older choice is dropped (`#seq`).
 * - **No polling**: the numbers change slowly and the read is bounded server-side; "Refresh the
 *   metrics" reads again on request.
 * - **Every failure in words**: a typed error's code picks fixed text (never the server's
 *   `detail`); a body the parser cannot read is never half-shown, nor one for another window or
 *   another business than the signed-in member's (zara's review).
 * - **Session expiry** (S5): a 401 signs out and clears the state; a later answer is dropped.
 */

import { request } from "../api/client.ts";
import type { FetchLike, HttpResult, Timers } from "../api/client.ts";
import { parseErrorCode, parseMe, parseMetrics } from "../api/parse.ts";
import { paths } from "../api/routes.ts";
import type { MetricsWindow, StaffMe, StaffMetrics } from "../api/types.ts";
import { REQUEST_TIMEOUT_MS } from "./controller.ts";
import type { SignedOut } from "./state.ts";
import { METRICS_WINDOW_WORDS, plural, windowPhrase } from "./words.ts";

/** [proposal] The window the page opens on: the API's own default (`DEFAULT_WINDOW`). */
export const FIRST_WINDOW: MetricsWindow = "24h";

const UNREADABLE = "The answer could not be read. Try again.";
const UNREACHABLE = "The server could not be reached. Check the connection and try again.";
const TIMED_OUT = "The server did not answer in time. Try again.";
const SESSIONS_DOWN = "Sessions cannot be checked now. Try again shortly.";

/** A typed error's code → fixed words (`staff.metrics`; never the body's `detail`). */
const METRICS_PROBLEMS: Readonly<Record<string, string>> = {
  window_too_large:
    "This window holds more records than the metrics page reads. Choose a shorter window, or ask the owner for the ops report, which reads larger windows.",
  metrics_timeout: "The metrics took too long to read. Try again, or choose a shorter window.",
  metrics_busy: "Other metrics reads are running. Try again in a few seconds.",
  metrics_store_unavailable: "Metrics cannot be read now. Try again shortly.",
  metrics_unavailable: "Metrics cannot be built from the stored records now. Try again later.",
  session_store_unavailable: SESSIONS_DOWN,
  cross_site_refused: "The request was refused as cross-site. Reload the page.",
  invalid_request: "The page asked for a window the server does not offer. Reload the page.",
};

/** On the shortest window there is no shorter one to suggest (noah 6 (a)). */
const SHORTEST_WINDOW_PROBLEMS: Readonly<Record<string, string>> = {
  window_too_large:
    "This window holds more records than the metrics page reads, and there is no shorter window. Ask the owner for the ops report, which reads larger windows.",
  metrics_timeout: "The metrics took too long to read. Try again shortly.",
};
const SHORTEST_WINDOW: MetricsWindow = "24h";

export type MetricsPhase = "loading" | "ready" | "refused" | "signed_out" | "unavailable";

export interface MetricsLoad {
  /** The window the numbers below are for (or are being read for). */
  window: MetricsWindow;
  loading: boolean;
  data: StaffMetrics | null;
  /** The last read's problem, in fixed words (the data is then null: never an older window's). */
  error: string | null;
  /** Bumped on each failure a member caused, so the alert is said again. */
  errorSeq: number;
}

export interface MetricsState {
  phase: MetricsPhase;
  signedOut: SignedOut | null;
  me: StaffMe | null;
  /** Who is signed in could not be read (phase `unavailable`), in fixed words. */
  startProblem: string | null;
  load: MetricsLoad;
  /** `role="status"`: what just happened, in fixed words and counts. */
  polite: string;
  loggingOut: boolean;
  logoutError: string | null;
}

export interface MetricsDeps {
  fetch: FetchLike;
  timers: Timers;
}

export function initialMetricsState(): MetricsState {
  return {
    phase: "loading",
    signedOut: null,
    me: null,
    startProblem: null,
    load: { window: FIRST_WINDOW, loading: false, data: null, error: null, errorSeq: 0 },
    polite: "",
    loggingOut: false,
    logoutError: null,
  };
}

/** Nothing of the session is kept once signed out (S18). */
function signedOutMetrics(reason: SignedOut): MetricsState {
  return { ...initialMetricsState(), phase: "signed_out", signedOut: reason };
}

function transportProblem(result: HttpResult): string | null {
  if (result.kind === "timeout") return TIMED_OUT;
  if (result.kind === "network") return UNREACHABLE;
  return null;
}

/** A failed read, in text (a 401 never gets here: it signs out; a 403 `role_refused` is the
 * refused state). `span`: the window asked for, when a metrics read failed. */
export function metricsProblem(result: HttpResult, span?: MetricsWindow): string {
  const transport = transportProblem(result);
  if (transport !== null) return transport;
  const code = result.kind === "response" ? parseErrorCode(result.body) : null;
  if (code === null) return UNREADABLE;
  return (span === SHORTEST_WINDOW ? SHORTEST_WINDOW_PROBLEMS[code] : undefined) ?? METRICS_PROBLEMS[code] ?? UNREADABLE;
}

/** The polite announcement once a window is read: fixed words and counts only. */
export function loadedText(data: StaffMetrics): string {
  return (
    `Metrics loaded for the ${windowPhrase(data.window, data.since, data.until)}: ` +
    `${plural(data.sessions, "session", "sessions")}, ${plural(data.turns, "turn", "turns")}.`
  );
}

export class MetricsController {
  readonly #deps: MetricsDeps;
  #state: MetricsState = initialMetricsState();
  readonly #listeners = new Set<() => void>();
  #epoch = 0;
  #lifetime = new AbortController();
  /** Numbers each metrics read: an older answer never replaces a newer one. */
  #seq = 0;
  #errorSeq = 0;

  constructor(deps: MetricsDeps) {
    this.#deps = deps;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  getSnapshot = (): MetricsState => this.#state;

  #set(next: MetricsState): void {
    this.#state = next;
    for (const listener of this.#listeners) listener();
  }

  #patch(change: Partial<MetricsState>): void {
    this.#set({ ...this.#state, ...change });
  }

  async #call(method: "GET" | "POST", path: string): Promise<{ result: HttpResult; current: boolean }> {
    const epoch = this.#epoch;
    const result = await request(this.#deps.fetch, this.#deps.timers, {
      method,
      path,
      timeoutMs: REQUEST_TIMEOUT_MS,
      signal: this.#lifetime.signal,
    });
    const current = epoch === this.#epoch && result.kind !== "aborted";
    if (current && result.kind === "response" && result.status === 401) {
      this.#signOut(this.#state.phase === "ready" || this.#state.phase === "refused" ? "expired" : "not_signed_in");
      return { result, current: false };
    }
    return { result, current };
  }

  #signOut(reason: SignedOut): void {
    this.#epoch += 1;
    this.#lifetime.abort();
    this.#lifetime = new AbortController();
    this.#set(signedOutMetrics(reason));
  }

  start(): void {
    this.#lifetime = new AbortController(); // a fresh one after a dispose (React's dev remount)
    void this.#loadMe();
  }

  dispose(): void {
    this.#epoch += 1;
    this.#lifetime.abort();
  }

  /** The member's own Try again after who is signed in could not be read. */
  retryStart(): void {
    if (this.#state.phase !== "unavailable") return;
    this.#set(initialMetricsState());
    void this.#loadMe();
  }

  async #loadMe(): Promise<void> {
    const { result, current } = await this.#call("GET", paths.me());
    if (!current) return;
    const me = result.kind === "response" && result.status === 200 ? parseMe(result.body) : null;
    if (me === null) {
      this.#patch({ phase: "unavailable", startProblem: metricsProblem(result) });
      return;
    }
    if (me.role !== "admin") {
      // P2: the metrics are an admin's; the route is not even asked.
      this.#patch({ phase: "refused", me, startProblem: null });
      return;
    }
    this.#patch({ phase: "ready", me, startProblem: null });
    await this.#loadMetrics(this.#state.load.window);
  }

  setWindow(span: MetricsWindow): void {
    if (this.#state.phase !== "ready" || span === this.#state.load.window) return;
    void this.#loadMetrics(span);
  }

  refresh(): void {
    if (this.#state.phase !== "ready" || this.#state.load.loading) return;
    void this.#loadMetrics(this.#state.load.window);
  }

  async #loadMetrics(span: MetricsWindow): Promise<void> {
    const seq = ++this.#seq;
    // The numbers shown are always the chosen window's: the old ones go while the new are read.
    this.#patch({
      load: { ...this.#state.load, window: span, loading: true, data: null, error: null },
      polite: `Loading the metrics for ${METRICS_WINDOW_WORDS[span].toLowerCase()}…`,
    });
    const { result, current } = await this.#call("GET", paths.metrics(span));
    if (!current || seq !== this.#seq) return; // signed out, gone, or a newer choice is out
    if (result.kind === "response" && result.status === 403 && parseErrorCode(result.body) === "role_refused") {
      this.#patch({ phase: "refused", polite: "" });
      return;
    }
    const data = result.kind === "response" && result.status === 200 ? parseMetrics(result.body) : null;
    // Tripwires (zara 3): a body for another window, or another business, is never shown.
    if (data === null || data.window !== span || data.businessId !== this.#state.me?.businessId) {
      const error = data === null ? metricsProblem(result, span) : UNREADABLE;
      this.#patch({
        load: { window: span, loading: false, data: null, error, errorSeq: ++this.#errorSeq },
        polite: "",
      });
      return;
    }
    this.#patch({
      load: { window: span, loading: false, data, error: null, errorSeq: this.#state.load.errorSeq },
      polite: loadedText(data),
    });
  }

  async logout(): Promise<void> {
    if ((this.#state.phase !== "ready" && this.#state.phase !== "refused") || this.#state.loggingOut) return;
    this.#patch({ loggingOut: true, logoutError: null });
    const { result, current } = await this.#call("POST", paths.logout());
    if (!current) return;
    if (result.kind === "response" && result.status === 204) {
      this.#signOut("logged_out");
      return;
    }
    this.#patch({ loggingOut: false, logoutError: `Could not log out. ${metricsProblem(result)}` });
  }
}
