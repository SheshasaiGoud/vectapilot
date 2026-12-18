/**
 * The staff pages call only `/v1/staff/*` (S10's rule, carried to the dashboard): the route list
 * is pinned, every path the client builds is under the staff prefix, and every staff source file
 * is scanned for any other API path. Ids and cursors never reach a URL unchecked. Plus the parsers
 * over every fixture (`fixtures/staff/`, which the fixture guard checks against the API's models).
 */

import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, test } from "node:test";

import {
  parseDetail,
  parseErrorCode,
  parseExtraction,
  parseMe,
  parseMetrics,
  parseQueueItem,
  parseQueuePage,
  parseReviewPage,
} from "../api/parse.ts";
import { ROUTES, STAFF_PREFIX, metricsQuery, paths, queueQuery } from "../api/routes.ts";
import type { MetricsWindow } from "../api/types.ts";
import { PRIORITIES, UNSCREENED_REASONS, queueRank } from "../api/types.ts";
import { REASON_CODES } from "../core/words.ts";
import { allCases, body } from "./harness.ts";

const STAFF_DIR = fileURLToPath(new URL("..", import.meta.url));
const UUID = "a1000000-0000-4000-8000-000000000001";

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "tests" ? [] : sources(path);
    return /\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

describe("the staff pages' API routes", () => {
  test("the route list is exactly the dashboard's (no upload, no widget, no agent)", () => {
    assert.deepEqual(Object.values(ROUTES).sort(), [
      "GET /v1/staff/extractions",
      "GET /v1/staff/extractions/{id}",
      "GET /v1/staff/handoffs",
      "GET /v1/staff/handoffs/{id}",
      "GET /v1/staff/me",
      "GET /v1/staff/metrics",
      "POST /v1/staff/extractions/{id}/fields/{field}/decisions",
      "POST /v1/staff/handoffs/{id}/claim",
      "POST /v1/staff/handoffs/{id}/resolve",
      "POST /v1/staff/login",
      "POST /v1/staff/logout",
    ]);
  });

  test("every path the client builds is under /v1/staff/", () => {
    const built = [
      paths.login(),
      paths.logout(),
      paths.me(),
      paths.queue({ status: "open", system: "only", cursor: "v3.3.1.1795520520000000.a1000000000040008000000000000005" }),
      paths.handoff(UUID),
      paths.claim(UUID),
      paths.resolve(UUID),
      paths.extractions("reviewed", "1795516200000000.e2000000000040008000000000000002"),
      paths.extraction(UUID),
      paths.decide(UUID, "patient_name"),
      paths.metrics("24h"),
      paths.metrics("7d"),
      paths.metrics("retention"),
    ];
    for (const path of built) assert.ok(path.startsWith(STAFF_PREFIX), path);
  });

  test("no staff source names any other API path", () => {
    const files = sources(STAFF_DIR);
    assert.ok(files.length > 8, "the scan found the sources");
    for (const file of files) {
      const text = readFileSync(file, "utf8");
      for (const match of text.matchAll(/\/v1\/[a-z_]*/g)) {
        assert.equal(match[0], "/v1/staff", `${file}: ${match[0]}`);
      }
    }
  });

  test("an id, a field or a cursor that is not of its form never reaches a URL", () => {
    assert.throws(() => paths.handoff("../widget"));
    assert.throws(() => paths.claim("1/../../agent"));
    assert.throws(() => paths.decide(UUID, "../../x"));
    assert.throws(() => paths.decide(UUID, "Patient"));
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: "x&status=resolved" }));
    assert.throws(() => paths.extractions("needs_review", "3.1.a"));
    // PR 3's and v2's retired forms (ledger N5): no page gives them any more, and a v3 cursor
    // only ranks 0 to 3, with a position of at most 10 digits and no leading zero (0 alone: a page
    // served in arrival order, N5's cost redesign).
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: "3.1795520520000000.a1000000000040008000000000000005" }));
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: "v2.3.1795520520000000.a1000000000040008000000000000005" }));
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: "v3.4.1.1795520520000000.a1000000000040008000000000000005" }));
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: "v3.3.00.1795520520000000.a1000000000040008000000000000005" }));
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: "v3.3.01.1795520520000000.a1000000000040008000000000000005" }));
    assert.match(
      paths.queue({ status: "working", system: "all", cursor: "v3.3.0.1795520520000000.a1000000000040008000000000000005" }),
      /cursor=v3\.3\.0\./,
    );
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: "v3.3.1.179552052000000000.a1000000000040008000000000000005" }));
    assert.throws(() => paths.queue({ status: "working", system: "all", cursor: "v3.3.1.1795520520000000.a1000000000040008000000000000005x" }));
    // The longest cursor the API gives (`CURSOR_MAX`, 66 characters) is still accepted.
    const longest = "v3.3.9999999999.99999999999999999.a1000000000040008000000000000005";
    assert.equal(longest.length, 66);
    assert.match(paths.queue({ status: "working", system: "all", cursor: longest }), /cursor=v3\.3\.9999999999\./);
  });

  test("the metrics query is the window alone, and only one the server offers (S18)", () => {
    assert.equal(paths.metrics("7d"), "/v1/staff/metrics?window=7d");
    assert.equal(metricsQuery("24h"), "?window=24h", "the default is named, never left to the server");
    for (const bad of ["30d", "24h&since=2020-01-01", "", "../me"]) {
      assert.throws(() => paths.metrics(bad as MetricsWindow), bad);
    }
  });

  test("the queue's query: the server's defaults are left out", () => {
    assert.equal(queueQuery({ status: "working", system: "all", cursor: null }), "");
    assert.equal(queueQuery({ status: "resolved", system: "hide", cursor: null }), "?status=resolved&system=false");
  });
});

describe("the parsers over every fixture", () => {
  const PARSERS: Record<string, (body: unknown) => unknown> = {
    StaffMe: parseMe,
    QueuePageResponse: parseQueuePage,
    QueueItem: parseQueueItem,
    HandoffDetailResponse: parseDetail,
    ReviewPageResponse: parseReviewPage,
    ExtractionDetailResponse: parseExtraction,
    StaffMetricsResponse: parseMetrics,
  };
  const files = ["me", "queue", "handoff-detail", "claim", "resolve", "extractions", "extraction-detail", "decisions", "login", "logout", "metrics"];

  for (const file of files) {
    for (const [name, found] of Object.entries(allCases(file))) {
      test(`${file}:${name} (${found.model})`, () => {
        const parse = PARSERS[found.model];
        if (parse !== undefined) assert.notEqual(parse(found.body), null, "a body the API sends is read");
        if (found.model === "TypedError" || found.model === "ClosedValidation") {
          assert.notEqual(parseErrorCode(found.body), null);
        }
      });
    }
  }

  test("an unreadable page is null as a whole", () => {
    assert.equal(parseQueuePage(body("queue", "unreadable")), null);
  });

  test("a field whose current decision is withdrawn, or confirmed with a value, is unreadable", () => {
    const detail = body<{ fields: Record<string, unknown>[] }>("extraction-detail", "decided");
    (detail.fields[0].decision as Record<string, unknown>).decision = "withdrawn";
    assert.equal(parseExtraction(detail), null);
    const other = body<{ fields: Record<string, unknown>[] }>("extraction-detail", "decided");
    (other.fields[0].decision as Record<string, unknown>).value = "x";
    assert.equal(parseExtraction(other), null);
  });

  test("a page's two counts are read as sent (m8/staff-unscreened)", () => {
    const page = parseQueuePage(body("queue", "unscreened-raised"));
    assert.equal(page?.urgentOpen, 1);
    assert.equal(page?.unscreenedOpen, 2);
    assert.equal(parseQueuePage(body("queue", "empty"))?.unscreenedOpen, 0);
  });

  for (const [label, value] of [["missing", undefined], ["negative", -1], ["a fraction", 1.5], ["text", "1"], ["null", null]] as const) {
    test(`unscreened_open ${label}: the page is unreadable`, () => {
      const page = body<Record<string, unknown>>("queue", "first-page");
      if (value === undefined) delete page.unscreened_open;
      else page.unscreened_open = value;
      assert.equal(parseQueuePage(page), null);
    });
  }

  test("a page whose next cursor has PR 3's retired form is unreadable", () => {
    const page = body<Record<string, unknown>>("queue", "first-page");
    page.next_cursor = "3.1795520520000000.a1000000000040008000000000000005";
    assert.equal(parseQueuePage(page), null);
  });

  test("system as text, a missing urgent_open, a cursor of another form: unreadable", () => {
    const page = body<{ items: Record<string, unknown>[]; urgent_open?: number; next_cursor?: string }>("queue", "first-page");
    page.items[0].system = "true";
    assert.equal(parseQueuePage(page), null);
    const missing = body<Record<string, unknown>>("queue", "first-page");
    delete missing.urgent_open;
    assert.equal(parseQueuePage(missing), null);
    const cursor = body<Record<string, unknown>>("queue", "first-page");
    cursor.next_cursor = "../../v1/agent";
    assert.equal(parseQueuePage(cursor), null);
  });
});

describe("the queue's rank (staff.handoffs.queue_rank)", () => {
  test("every priority × reason: 0 urgent, 1 unscreened below urgent, 2 high, 3 normal", () => {
    assert.ok(REASON_CODES.length >= 19, "every reason the dashboard has words for");
    for (const priority of PRIORITIES) {
      for (const reason of REASON_CODES) {
        const unscreened = (UNSCREENED_REASONS as readonly string[]).includes(reason);
        const expected = priority === "urgent" ? 0 : unscreened ? 1 : priority === "high" ? 2 : 3;
        assert.equal(queueRank({ priority, reason }), expected, `${priority} ${reason}`);
      }
    }
  });

  test("a reason the dashboard does not know ranks by its priority (never rank 1 by guess)", () => {
    assert.equal(queueRank({ priority: "high", reason: "new_reason" }), 2);
    assert.equal(queueRank({ priority: "normal", reason: "new_reason" }), 3);
    assert.equal(queueRank({ priority: "urgent", reason: "new_reason" }), 0);
  });
});
