/**
 * The browser's side of the staff pages' dependencies: the real `fetch`, timers, the clipboard,
 * the address bar and the tab's title. The one module that may set `document.title` (ESLint
 * allows it here only, S18), and only to the text `core/announce.ts` builds from fixed words and
 * counts. Nothing here touches Web Storage: the staff session is an HttpOnly cookie (S5).
 */

import type { Timers } from "../api/client.ts";
import type { DashboardDeps } from "../core/controller.ts";
import type { LoginDeps } from "../core/login.ts";
import type { MetricsDeps } from "../core/metrics.ts";

function timers(): Timers {
  return {
    setTimeout: (callback, ms) => window.setTimeout(callback, ms),
    clearTimeout: (handle) => window.clearTimeout(handle as number),
    setInterval: (callback, ms) => window.setInterval(callback, ms),
    clearInterval: (handle) => window.clearInterval(handle as number),
  };
}

let wantedTitle: string | null = null;
let titleWatch: MutationObserver | null = null;

/** Sets the title and keeps it: the dashboard titles itself from its first effect ("(queue not
 * loaded)", the pre-ship review), and the page's own `<title>` (the route's metadata, committed
 * after that effect while the page hydrates) would otherwise put the plain title back over it. */
function keepTitle(title: string): void {
  wantedTitle = title;
  if (document.title !== title) document.title = title;
  if (titleWatch !== null || typeof MutationObserver === "undefined") return;
  titleWatch = new MutationObserver(() => {
    if (wantedTitle !== null && document.title !== wantedTitle) document.title = wantedTitle;
  });
  titleWatch.observe(document.head, { childList: true, subtree: true, characterData: true });
}

export function dashboardDeps(): DashboardDeps {
  return {
    fetch: (input, init) => window.fetch(input, init),
    timers: timers(),
    setTitle: keepTitle,
    copy: async (text) => {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch {
        return false; // no clipboard access: the trace id stays selectable on the page
      }
    },
  };
}

export function loginDeps(): LoginDeps {
  return {
    fetch: (input, init) => window.fetch(input, init),
    timers: timers(),
    readHash: () => window.location.hash, // read once, by the first `start()` (zara's review)
    // The same page without its fragment: no reload, no history entry (D4 (a), S3).
    clearFragment: () =>
      window.history.replaceState(window.history.state, "", `${window.location.pathname}${window.location.search}`),
    goTo: (path) => window.location.replace(path),
  };
}

/** The metrics page (M9 PR 6): `fetch` and timers only. Its title is the page's own fixed
 * metadata ("Staff metrics"): nothing here sets it (S18). */
export function metricsDeps(): MetricsDeps {
  return { fetch: (input, init) => window.fetch(input, init), timers: timers() };
}
