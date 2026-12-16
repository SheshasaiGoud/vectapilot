/**
 * One HTTP call to the staff API, which never throws: every result is a response, a client
 * timeout, a network error or an abort (the page was closed). Nothing here retries.
 *
 * Request options, each on purpose (compare the widget's `src/widget/api/client.ts`):
 * - `credentials: "same-origin"`: the staff session is the `__Host-vp_staff` cookie (HttpOnly,
 *   SameSite=Strict, S5), which the page never reads; the browser sends it to its own origin only.
 * - No `Authorization` header and no token anywhere in the page (S18): the cookie is the session.
 * - `mode` stays the default: the page is served with `Referrer-Policy: no-referrer` (S9), and
 *   under that policy a `mode: "same-origin"` POST sends `Origin: null`, which S5's same-origin
 *   check refuses (403 `cross_site_refused`). The default sends the page's origin.
 * - `redirect: "error"`: a redirect is never followed.
 * - `cache: "no-store"`: masked messages, guidance and replies never sit in the HTTP cache (S9).
 * - A body is always JSON (`Content-Type: application/json`, S5); claim and logout send none.
 * - `poll: true` adds `X-VP-Poll: 1` (`POLL_HEADER`; M10 PR 9, shesha 2026-12-16): a request no
 *   member made (the 10 s queue poll, the automatic retry of who is signed in). The API then only
 *   checks the session's idle window and never renews it, so a dashboard left open signs out
 *   after the idle timeout; a member's own requests never carry it. It can only take renewal
 *   away, never grant anything (`apps/api/src/vectapilot_api/auth/dependencies.py`).
 */

export type FetchLike = (input: string, init: RequestInit) => Promise<Response>;

/** The marker on a request no member made (module docstring); the API reads `x-vp-poll`. */
export const POLL_HEADER = "X-VP-Poll";

export interface Timers {
  setTimeout(callback: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
  setInterval(callback: () => void, ms: number): unknown;
  clearInterval(handle: unknown): void;
}

export type HttpResult =
  | { kind: "response"; status: number; body: unknown }
  | { kind: "timeout" }
  | { kind: "network" }
  | { kind: "aborted" };

export interface RequestOptions {
  method: "GET" | "POST";
  path: string;
  timeoutMs: number;
  body?: unknown;
  signal?: AbortSignal;
  /** An automatic read (module docstring): sends `POLL_HEADER`. */
  poll?: boolean;
}

export async function request(
  fetchImpl: FetchLike,
  timers: Timers,
  options: RequestOptions,
): Promise<HttpResult> {
  const controller = new AbortController();
  let timedOut = false;
  const outer = options.signal;
  const forward = () => controller.abort();
  if (outer?.aborted) return { kind: "aborted" };
  outer?.addEventListener("abort", forward, { once: true });
  const timer = timers.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, options.timeoutMs);

  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.poll === true) headers[POLL_HEADER] = "1";
  const init: RequestInit = {
    method: options.method,
    headers,
    signal: controller.signal,
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
  };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }

  try {
    const response = await fetchImpl(options.path, init);
    const text = await response.text(); // still under the same timeout
    let body: unknown = undefined;
    if (text !== "") {
      try {
        body = JSON.parse(text);
      } catch {
        body = undefined; // not JSON: the caller treats it as a body it cannot read
      }
    }
    return { kind: "response", status: response.status, body };
  } catch {
    if (outer?.aborted) return { kind: "aborted" };
    return timedOut ? { kind: "timeout" } : { kind: "network" };
  } finally {
    timers.clearTimeout(timer);
    outer?.removeEventListener("abort", forward);
  }
}
