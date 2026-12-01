/**
 * The staff login page's controller (M8 PR 5; D4 (a), S3, S5, S18, WCAG 3.3.8).
 *
 * The owner's CLI prints `<origin>/staff/login#b=<business_id>&t=<token>`: the one-time token
 * is in the URL **fragment**, which a browser never sends to a server, so it reaches no access
 * log and no `Referer` (S3). This page:
 * 1. reads the fragment once, then **clears it from the address bar at once** (`history
 *    .replaceState`), before any request, so the token is not left in the address bar or in this
 *    tab's session-history entry (Back, a bookmark made afterwards) whatever happens next. The
 *    browser's **global history** (and its address-bar suggestions) still keeps the URL with the
 *    fragment as it was opened: no page can remove that. It is bounded by the link itself: single
 *    use (one atomic update) and its lifetime (`staff_link_lifetime_seconds`, 15 minutes by
 *    default). So a member on a shared computer is told, whenever a link may still be unused
 *    (`try_again`, `unknown`), to finish or abandon the login (the pre-ship review);
 * 2. POSTs `{token}` as JSON to `/v1/staff/login` (S5: same origin, JSON); a 204 sets the
 *    HttpOnly staff cookie, which the page never sees;
 * 3. goes to the dashboard with `location.replace` (no history entry for the login page).
 *
 * Nothing to type (3.3.8): the link is the whole login. The fragment is read **once** (`readHash`,
 * by the first `start()` only), so nothing but this object's `#token` ever holds the token, and a
 * second `start()` (React's dev remount after a `dispose()`) logs in no second time: the first
 * request already went, and a second would find the link used (zara's PR 5 review). The token is
 * kept for one "Try again" when the answer says the link was not used (a 503: the login is one
 * transaction, so a session that could not be stored leaves the link unused) or when the answer
 * never came; it is dropped as soon as the link is used or refused, or an answer arrives after the
 * page was disposed. Never
 * in Web Storage, the DOM, the console or the title (S18).
 */

import { request } from "../api/client.ts";
import type { FetchLike, Timers } from "../api/client.ts";
import { paths } from "../api/routes.ts";
import { REQUEST_TIMEOUT_MS } from "./controller.ts";

export const DASHBOARD_PATH = "/staff/";

/** `auth.tokens`: `<business_id>.<43 base64url characters>`, at most 84 characters. */
const TOKEN = /^([a-z0-9]+(?:-[a-z0-9]+)*)\.[A-Za-z0-9_-]{43}$/;
const TOKEN_MAX = 84;

export type LoginPhase =
  | "starting"
  | "no_link"
  | "logging_in"
  | "done"
  | "link_refused"
  | "try_again"
  | "unknown"
  | "failed";

export interface LoginState {
  phase: LoginPhase;
  /** The business the link names (the token's own prefix, not a secret: S3). */
  businessId: string | null;
}

export interface LoginDeps {
  fetch: FetchLike;
  timers: Timers;
  /** Reads the page's fragment, with or without its `#` (called once, by the first `start()`). */
  readHash(): string;
  /** Removes the fragment from the address bar without a reload or a history entry. */
  clearFragment(): void;
  /** Goes to `path` on this origin, replacing the login page in the history. */
  goTo(path: string): void;
}

/** The token in `#b=...&t=...`, or null when there is none of the right form. */
export function readLinkToken(hash: string): { token: string; businessId: string } | null {
  const params = new URLSearchParams(hash.startsWith("#") ? hash.slice(1) : hash);
  const tokens = params.getAll("t");
  if (tokens.length !== 1) return null;
  const token = tokens[0];
  if (token.length > TOKEN_MAX) return null;
  const match = TOKEN.exec(token);
  if (match === null || match[1].length < 3 || match[1].length > 40) return null;
  return { token, businessId: match[1] };
}

export class LoginController {
  readonly #deps: LoginDeps;
  #state: LoginState = { phase: "starting", businessId: null };
  readonly #listeners = new Set<() => void>();
  #token: string | null = null;
  #started = false;
  /** False after `dispose()`: an answer that arrives then changes nothing (the page went). */
  #live = true;

  constructor(deps: LoginDeps) {
    this.#deps = deps;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  getSnapshot = (): LoginState => this.#state;

  #set(next: LoginState): void {
    this.#state = next;
    for (const listener of this.#listeners) listener();
  }

  start(): void {
    this.#live = true;
    // React's dev remount (dispose, then start again): the login already under way goes on and
    // its answer is shown; the fragment is never read twice, nor the link sent twice.
    if (this.#started) return;
    this.#started = true;
    const hash = this.#deps.readHash();
    // First, before anything can fail: the token leaves the address bar (module docstring).
    if (hash !== "" && hash !== "#") this.#deps.clearFragment();
    const link = readLinkToken(hash);
    if (link === null) {
      this.#set({ phase: "no_link", businessId: null });
      return;
    }
    this.#token = link.token;
    void this.#login(link.businessId);
  }

  dispose(): void {
    // The request is not aborted: the server may already have used the link, and React's dev
    // remount needs its answer. A page that really goes takes its requests with it.
    this.#live = false;
  }

  /** Only when the answer says the link was not used, or no answer came. */
  retry(): void {
    const { phase, businessId } = this.#state;
    if ((phase !== "try_again" && phase !== "unknown") || this.#token === null) return;
    void this.#login(businessId);
  }

  async #login(businessId: string | null): Promise<void> {
    const token = this.#token;
    if (token === null) return;
    this.#set({ phase: "logging_in", businessId });
    const result = await request(this.#deps.fetch, this.#deps.timers, {
      method: "POST",
      path: paths.login(),
      body: { token },
      timeoutMs: REQUEST_TIMEOUT_MS,
    });
    if (result.kind === "aborted") return;
    if (!this.#live) {
      this.#token = null; // the page went: nothing left to retry from
      return;
    }
    if (result.kind === "timeout" || result.kind === "network") {
      this.#set({ phase: "unknown", businessId });
      return;
    }
    if (result.status === 204) {
      this.#token = null;
      this.#set({ phase: "done", businessId });
      this.#deps.goTo(DASHBOARD_PATH);
      return;
    }
    if (result.status === 503) {
      this.#set({ phase: "try_again", businessId });
      return;
    }
    this.#token = null;
    this.#set({ phase: result.status === 401 ? "link_refused" : "failed", businessId });
  }
}
