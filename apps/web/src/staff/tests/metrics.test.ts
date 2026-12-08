/**
 * The staff metrics page (M9 PR 6; D9 (a), D20 (a), O15, S5, S18, S19): admin only (a reviewer is
 * refused without the route being asked), a fixed window as the only query, an older window's
 * answer dropped, every failure in fixed words, a 401 that clears the page; the parser refuses a
 * body that breaks the response's rules; the markup has a caption and `<th scope>` on every
 * table, "lower bound" and "no p95" in words, units in the text, the wide table in a labelled,
 * focusable scroll region, a native `<select>`, and no cost, model, percentage or rate. All on
 * `fixtures/staff/metrics.json` (synthetic, checked against the API's model by the fixture guard).
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { parseMetrics } from "../api/parse.ts";
import { METRICS_KIND_SOURCES } from "../api/types.ts";
import { MetricsController } from "../core/metrics.ts";
import { deriveMetricsView, metricsDataView } from "../core/metrics-view.ts";
import type { MetricsPageView } from "../core/metrics-view.ts";
import { KIND_SOURCE_WORDS, METRICS_WORDS, dropWords, kindSourceWords } from "../core/words.ts";
import { MetricsView } from "../ui/MetricsView.tsx";
import type { MetricsActions } from "../ui/MetricsView.tsx";
import { StaffView } from "../ui/StaffView.tsx";
import type { StaffActions } from "../ui/StaffView.tsx";
import { FakeApi, Held, ManualTimers, allStrings, body, fixture, openDashboard, settle } from "./harness.ts";
import type { Reply } from "./harness.ts";

const ME = "GET /v1/staff/me";
const LOGOUT = "POST /v1/staff/logout";
const METRICS = (span: string) => `GET /v1/staff/metrics?window=${span}`;
const noop = () => {};
const NOOP_METRICS = new Proxy({}, { get: () => noop }) as MetricsActions;
const NOOP_STAFF = new Proxy({}, { get: () => noop }) as StaffActions;

interface Page {
  controller: MetricsController;
  api: FakeApi;
  view(): MetricsPageView;
  html(): string;
}

async function openMetrics({ me = fixture("me", "admin"), first = fixture("metrics", "data") }: { me?: Reply; first?: Reply | null } = {}): Promise<Page> {
  const api = new FakeApi().on(ME, me);
  if (first !== null) api.on(METRICS("24h"), first);
  const controller = new MetricsController({ fetch: api.fetch, timers: new ManualTimers() });
  controller.start();
  await settle();
  const view = () => deriveMetricsView(controller.getSnapshot());
  return {
    controller,
    api,
    view,
    html: () => renderToStaticMarkup(createElement(MetricsView, { view: view(), actions: NOOP_METRICS })),
  };
}

/** The page on one metrics fixture, whichever window it is for (opened on 24 h, then switched). */
async function showing(name: string): Promise<Page> {
  const span = (body("metrics", name) as { window: "24h" | "7d" | "retention" }).window;
  const p = await openMetrics({ first: span === "24h" ? fixture("metrics", name) : fixture("metrics", "data") });
  if (span !== "24h") {
    p.api.on(METRICS(span), fixture("metrics", name));
    p.controller.setWindow(span);
    await settle();
  }
  assert.equal(p.view().window, span);
  assert.notEqual(p.view().data, null, `${name} is shown`);
  return p;
}

/** The page's visible text (tags dropped, React's entities read back). */
function textOf(markup: string): string {
  return markup
    .replace(/<[^>]+>/g, " ")
    .replaceAll("&#x27;", "'")
    .replaceAll("&quot;", '"')
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&amp;", "&");
}

describe("who may see the metrics (P2)", () => {
  test("a reviewer is refused, and the metrics route is never asked", async () => {
    const p = await openMetrics({ me: fixture("me", "reviewer"), first: null });
    assert.equal(p.view().phase, "refused");
    assert.deepEqual(p.api.calls.map((call) => call.path), ["/v1/staff/me"]);
    const markup = p.html();
    assert.ok(markup.includes(METRICS_WORDS.refused));
    assert.match(markup, /<p id="vp-metrics-refused" role="alert"/);
    assert.ok(!/<(select|table)\b/.test(markup), "no window and no table");
    assert.ok(markup.includes('href="/staff/"'), "a way back to the dashboard");
    assert.ok(!markup.includes('href="/staff/metrics"'), "no link to the page it cannot open");
  });

  test("an admin whose role changed meets the route's 403 role_refused: refused too", async () => {
    const p = await openMetrics({ first: fixture("metrics", "reviewer") });
    assert.equal(p.view().phase, "refused");
    assert.equal(p.view().data, null);
  });

  test("the dashboard links to the page for an admin only", async () => {
    const markupFor = async (who: string) => {
      const d = await openDashboard({ me: fixture("me", who) });
      return renderToStaticMarkup(createElement(StaffView, { view: d.view(), actions: NOOP_STAFF }));
    };
    const admin = await markupFor("admin");
    assert.match(admin, /<a href="\/staff\/metrics" class="[^"]*">Metrics<\/a>/);
    assert.ok(!(await markupFor("reviewer")).includes("/staff/metrics"));
  });
});

describe("the window (sofia 2, S18)", () => {
  test("the page opens on 24 h, asks for it by name, and announces counts only", async () => {
    const p = await openMetrics();
    assert.deepEqual(p.api.calls.map((call) => call.path), ["/v1/staff/me", "/v1/staff/metrics?window=24h"]);
    const call = p.api.calls[1];
    assert.equal(call.init.credentials, "same-origin");
    assert.equal(call.init.cache, "no-store");
    assert.equal(p.view().polite, "Metrics loaded for the last 24 hours: 11 sessions, 42 turns.");
  });

  test("a new window reads again; the old numbers go while it loads", async () => {
    const p = await openMetrics();
    const held = new Held();
    p.api.on(METRICS("7d"), held);
    p.controller.setWindow("7d");
    await settle();
    assert.equal(p.view().loading, true);
    assert.equal(p.view().data, null, "never the last window's numbers under the new window's name");
    assert.equal(p.view().window, "7d");
    assert.ok(p.html().includes(METRICS_WORDS.loading));
    held.release(fixture("metrics", "lower-bound"));
    await settle();
    assert.equal(p.view().data?.summary, "20 sessions, 64 turns served; 3 of 64 turns hit their time limit.");
  });

  test("an answer for an older choice is dropped", async () => {
    const p = await openMetrics();
    const slow = new Held();
    p.api.on(METRICS("7d"), slow);
    p.api.on(METRICS("retention"), fixture("metrics", "retention"));
    p.controller.setWindow("7d");
    await settle();
    p.controller.setWindow("retention");
    await settle();
    slow.release(fixture("metrics", "lower-bound"));
    await settle();
    assert.equal(p.view().window, "retention");
    assert.ok(p.view().data?.span.includes("2026-11-24 12:00 UTC"), "the retention window's numbers stay");
  });

  test("a body for another window than asked is not shown", async () => {
    const p = await openMetrics({ first: fixture("metrics", "lower-bound") });
    assert.equal(p.view().data, null);
    assert.equal(p.view().error, "The answer could not be read. Try again.");
  });

  test("a body for another business than the signed-in member's is not shown (zara 3)", async () => {
    const other = body<Record<string, unknown>>("metrics", "data");
    other.business_id = "paws-and-co";
    assert.notEqual(parseMetrics(other), null, "the body itself is readable");
    const p = await openMetrics({ first: { status: 200, model: "none", body: other } });
    assert.equal(p.view().data, null);
    assert.equal(p.view().error, "The answer could not be read. Try again.");
    assert.ok(!p.html().includes("paws-and-co"), "nothing of it is shown");
  });

  test("Refresh reads the same window again", async () => {
    const p = await openMetrics({ first: fixture("metrics", "timeout") });
    p.api.on(METRICS("24h"), fixture("metrics", "data"));
    p.controller.refresh();
    await settle();
    assert.equal(p.api.count(METRICS("24h")), 2);
    assert.equal(p.view().error, null);
    assert.notEqual(p.view().data, null);
  });
});

describe("every failure in fixed words", () => {
  // The page opens on 24 h, the shortest window: nothing shorter is suggested (noah 6 (a)).
  const CASES: [string, string][] = [
    [
      "window-too-large",
      "This window holds more records than the metrics page reads, and there is no shorter window. Ask the owner for the ops report, which reads larger windows.",
    ],
    ["timeout", "The metrics took too long to read. Try again shortly."],
    ["busy", "Other metrics reads are running. Try again in a few seconds."],
    ["store-unavailable", "Metrics cannot be read now. Try again shortly."],
    ["unavailable", "Metrics cannot be built from the stored records now. Try again later."],
    ["session-unavailable", "Sessions cannot be checked now. Try again shortly."],
    ["invalid-window", "The page asked for a window the server does not offer. Reload the page."],
  ];
  for (const [name, words] of CASES) {
    test(`${name}: said, nothing shown, the window kept`, async () => {
      const p = await openMetrics({ first: fixture("metrics", name) });
      assert.equal(p.view().phase, "ready");
      assert.equal(p.view().error, words);
      assert.equal(p.view().data, null);
      assert.equal(p.view().window, "24h");
      const markup = p.html();
      assert.match(markup, /<p id="vp-metrics-error" role="alert"/);
      assert.ok(markup.includes("<select"), "the window can still be changed");
      assert.ok(!markup.includes(String((fixture("metrics", name).body as { detail: string }).detail)), "never the server's own detail");
    });
  }

  for (const span of ["7d", "retention"] as const) {
    test(`${span}: a window too large or too slow suggests a shorter one`, async () => {
      const p = await openMetrics();
      p.api.on(METRICS(span), fixture("metrics", "window-too-large"));
      p.controller.setWindow(span);
      await settle();
      assert.equal(
        p.view().error,
        "This window holds more records than the metrics page reads. Choose a shorter window, or ask the owner for the ops report, which reads larger windows.",
      );
      p.api.on(METRICS(span), fixture("metrics", "timeout"));
      p.controller.refresh();
      await settle();
      assert.equal(p.view().error, "The metrics took too long to read. Try again, or choose a shorter window.");
    });
  }

  test("no answer, or a network failure: said", async () => {
    const p = await openMetrics({ first: "network" });
    assert.equal(p.view().error, "The server could not be reached. Check the connection and try again.");
  });

  test("a 200 the parser cannot read", async () => {
    const broken = body<Record<string, unknown>>("metrics", "data");
    broken.turns = "42";
    const p = await openMetrics({ first: { status: 200, model: "none", body: broken } });
    assert.equal(p.view().error, "The answer could not be read. Try again.");
  });

  test("who is signed in cannot be read: said, and Try again starts over", async () => {
    const p = await openMetrics({ me: fixture("me", "session-unavailable"), first: null });
    assert.equal(p.view().phase, "unavailable");
    assert.equal(p.view().startProblem, "Sessions cannot be checked now. Try again shortly.");
    p.api.on(ME, fixture("me", "admin"));
    p.api.on(METRICS("24h"), fixture("metrics", "data"));
    p.controller.retryStart();
    await settle();
    assert.equal(p.view().phase, "ready");
  });
});

describe("the session (S5, S18)", () => {
  test("no session: not signed in, nothing else asked", async () => {
    const p = await openMetrics({ me: fixture("me", "unauthorized"), first: null });
    assert.equal(p.view().phase, "signed_out");
    assert.equal(p.view().signedOut, METRICS_WORDS.signedOut.not_signed_in);
    assert.equal(p.api.calls.length, 1);
  });

  test("a 401 on the metrics: signed out, and nothing of the session is kept", async () => {
    const p = await openMetrics({ first: fixture("metrics", "unauthorized") });
    const state = p.controller.getSnapshot();
    assert.equal(state.phase, "signed_out");
    assert.equal(p.view().signedOut, METRICS_WORDS.signedOut.expired);
    assert.ok(!allStrings(state).some((text) => text.includes("Admin One") || text.includes("sunrise-clinic")));
    assert.ok(!p.html().includes("Log out"));
  });

  test("Log out: 204 signs out", async () => {
    const p = await openMetrics();
    p.api.on(LOGOUT, fixture("logout", "ok"));
    await p.controller.logout();
    await settle();
    assert.equal(p.view().phase, "signed_out");
    assert.equal(p.view().signedOut, METRICS_WORDS.signedOut.logged_out);
  });
});

describe("the parser (fail closed: never half a report)", () => {
  for (const name of ["data", "lower-bound", "retention", "empty", "abstain-short"]) {
    test(`${name} is read`, () => {
      assert.notEqual(parseMetrics(body("metrics", name)), null);
    });
  }

  const BROKEN: [string, string, (b: Record<string, unknown> & { latency: Record<string, unknown>[] }) => void][] = [
    ["a median below n = 20", "data", (b) => (b.latency[3].median_ms = 90)],
    ["a p95 at n >= 20 missing", "data", (b) => (b.latency[0].p95_ms = null)],
    ["at least without a p95", "data", (b) => (b.latency[3].p95_lower_bound = true)],
    ["milliseconds as a Decimal string", "data", (b) => (b.latency[0].median_ms = "812.5")],
    ["k above n", "data", (b) => (b.timeouts = { k: 50, n: 42 })],
    ["a cost key", "data", (b) => (b.cost_usd = "0.01")],
    ["the models that answered", "data", (b) => (b.models_answered = ["m-1"])],
    ["an alias key", "data", (b) => (b.aliases_used = ["small"])],
    ["a model inside a latency cell", "data", (b) => (b.latency[0].model = "m-1")],
    ["a catalog version inside a list", "data", (b) => ((b.turns_by_kind as Record<string, unknown>[])[0].catalog_version = "v1")],
    ["a price inside a drop", "lower-bound", (b) => ((b.drops as Record<string, unknown>[])[0].price = "1")],
    ["a stored drop flagged with none listed", "data", (b) => (b.stored_drops = true)],
    ["a drop listed but not flagged", "lower-bound", (b) => (b.stored_drops = false)],
    ["a drop unit it does not know", "lower-bound", (b) => ((b.drops as Record<string, unknown>[])[0].unit = "bytes")],
    ["a drop of zero", "lower-bound", (b) => ((b.drops as Record<string, unknown>[])[0].count = 0)],
    ["more malformed traces than incomplete ones", "lower-bound", (b) => (b.malformed_traces = 5)],
    ["a lower bound without a cause", "data", (b) => (b.lower_bound = true)],
    ["a cause without the lower bound", "lower-bound", (b) => (b.lower_bound = false)],
    ["429s as text", "data", (b) => (b.rate_limited_turns = "2")],
    ["rows without a trace above the rows read", "data", (b) => (b.rows_without_trace = { k: 43, n: 42 })],
    ["not synthetic", "data", (b) => (b.synthetic = false)],
    ["not server-side", "data", (b) => (b.server_side = false)],
    ["a window it does not offer", "data", (b) => (b.window = "30d")],
    ["text as a code", "data", (b) => ((b.turns_by_kind as Record<string, unknown>[])[0].code = "Answer!")],
    ["a cell with more sessions than turns", "data", (b) => (b.latency[3].sessions = 3)],
  ];
  for (const [label, name, breakIt] of BROKEN) {
    test(`${label}: unreadable`, () => {
      const broken = body<Record<string, unknown> & { latency: Record<string, unknown>[] }>("metrics", name);
      breakIt(broken);
      assert.equal(parseMetrics(broken), null);
    });
  }
});

describe("the markup (tables, words, units)", () => {
  test("every table: a caption with what it counts and the window's line, th scope on both axes", async () => {
    const markup = (await openMetrics()).html();
    const tables = markup.match(/<table\b[\s\S]*?<\/table>/g) ?? [];
    assert.equal(tables.length, 6);
    for (const table of tables) {
      assert.match(table, /<caption id="vp-table-[a-z]+-caption"[^>]*>.*synthetic · server-side · 11 sessions, 42 turns · last 24 hours/);
      assert.ok(table.includes('<th scope="col"'), "column headers");
      assert.ok(table.includes('<th scope="row"'), "row headers");
      assert.ok(!/<td[^>]*>\s*<\/td>/.test(table), "no empty cell");
    }
  });

  test("counts as k of n, latency with its unit, no p95 below 20 in words", async () => {
    const markup = (await openMetrics()).html();
    for (const shown of [
      "Answer from the knowledge base</th><td class=\"px-2 py-2 tabular-nums\">30 of 42",
      "The safety check could not run</th><td class=\"px-2 py-2 tabular-nums\">4 of 42",
      "Answered with sources</th><td class=\"px-2 py-2 tabular-nums\">24 of 30",
      "Documents matched too weakly</th><td class=\"px-2 py-2 tabular-nums\">3 of 30",
      "812.5 ms",
      "2140 ms",
      "fewer than 20 turns: no median",
      "fewer than 20 turns: no p95",
    ]) {
      assert.ok(markup.includes(shown), shown);
    }
  });

  test("lower bound: said in words with each cause and its counts (the owner report's rule)", async () => {
    const view = (await showing("lower-bound")).view();
    assert.deepEqual(view.data?.lowerBound, {
      lead: "Lower bound: every count on this page may be low.",
      causes: [
        "66 of 70 traced API requests (all routes, not only turns) are complete.",
        "1 trace has no single starting request and is left out of every count.",
        "The trace writer lost 3 requests for this business during this window (the write queue was full).",
        "The trace writer lost 7 records for this business during this window (records were dropped inside a trace).",
      ],
    });
    const markup = (await showing("lower-bound")).html();
    assert.match(markup, /<div id="vp-lower-bound"[^>]*><p class="font-semibold">Lower bound: every count on this page may be low\.<\/p>/);
    assert.ok(markup.includes("at least 5000 ms (lower bound: more than 1 in 20 of these turns timed out)"));
  });

  test("a turn without its row is beside the counts, never a lower bound (noah 1)", async () => {
    const p = await showing("data");
    assert.equal(p.view().data?.lowerBound, null);
    assert.deepEqual(p.view().data?.beside, [
      "2 customer messages were refused by the message limit (429) and never served: not counted as turns.",
      "1 of 42 turns have no turn record; their kind was read from the trace where it was recorded (see How each turn's kind was read).",
      "1 of 42 turn records name none of this window's traces (in flight at its start, expired or dropped).",
    ]);
    const markup = p.html();
    assert.ok(!markup.includes("Lower bound"));
    assert.match(markup, /<h2 id="vp-metrics-beside-heading"[^>]*>Beside the counts<\/h2><ul id="vp-metrics-beside"/);
    assert.ok(textOf(markup).includes("1 of 42 turns have no turn record; their kind was read from the trace where it was recorded (see How each turn's kind was read)."));
  });

  test("a malformed trace alone, or one stored drop alone, is named as the cause", async () => {
    const malformed = body<Record<string, unknown>>("metrics", "data");
    malformed.complete_traces = { k: 46, n: 47 };
    malformed.malformed_traces = 1;
    malformed.lower_bound = true;
    const m = await openMetrics({ first: { status: 200, model: "none", body: malformed } });
    assert.deepEqual(m.view().data?.lowerBound?.causes, [
      "46 of 47 traced API requests (all routes, not only turns) are complete.",
      "1 trace has no single starting request and is left out of every count.",
    ]);
    const dropped = body<Record<string, unknown>>("metrics", "data");
    dropped.stored_drops = true;
    dropped.drops = [{ reason: "write_timeout", count: 1, unit: "requests" }];
    dropped.lower_bound = true;
    const d = await openMetrics({ first: { status: 200, model: "none", body: dropped } });
    assert.deepEqual(d.view().data?.lowerBound?.causes, [
      "The trace writer lost 1 request for this business during this window (a write timed out).",
    ]);
  });

  test("a drop reason or unit the page does not know is said as a code, never guessed", () => {
    assert.equal(
      dropWords({ reason: "disk_full", count: 2, unit: "unknown" }),
      "The trace writer lost 2 (unit not known) for this business during this window (reason code: disk_full).",
    );
    assert.equal(
      dropWords({ reason: "records_dropped", count: 1, unit: "records" }),
      "The trace writer lost 1 record for this business during this window (records were dropped inside a trace).",
    );
  });

  test("every kind source the report gives has words of its own, never the code fallback (PR 3)", () => {
    // METRICS_KIND_SOURCES is opsreport.traffic.KindSource, order included (the fixture guard).
    assert.deepEqual(Object.keys(KIND_SOURCE_WORDS), [...METRICS_KIND_SOURCES]);
    const words = METRICS_KIND_SOURCES.map(kindSourceWords);
    for (const [i, said] of words.entries()) {
      assert.ok(!said.startsWith("Source code:"), `${METRICS_KIND_SOURCES[i]}: ${said}`);
    }
    assert.equal(new Set(words).size, words.length, "each source reads apart");
    assert.equal(kindSourceWords("turn"), "From the turn's trace (no turn record)");
    assert.equal(kindSourceWords("agent_turn"), "From the assistant's trace (no turn record)");
    assert.equal(kindSourceWords("cache"), "Source code: cache", "a later source is said as a code");
    assert.equal(kindSourceWords("constructor"), "Source code: constructor", "never an inherited key");
  });

  test("the turn span as a kind source: its words in the sources table, no code fallback (PR 3)", async () => {
    // React writes the apostrophe as an entity; the row's header and its count, read back.
    const row = (words: string, count: string) => `${words.replaceAll("'", "&#x27;")}</th><td class="px-2 py-2 tabular-nums">${count}`;
    const bound = (await showing("lower-bound")).html();
    assert.ok(bound.includes(row("From the turn's trace (no turn record)", "1 of 64")));
    assert.ok(bound.includes(row("From the turn record", "63 of 64")));
    const data = (await showing("data")).html();
    assert.ok(data.includes(row("From the assistant's trace (no turn record)", "1 of 42")));
    for (const markup of [bound, data]) assert.ok(!markup.includes("Source code:"), "no source shown as a code");
  });

  test("the report's unknown reason and outcome read as not recorded, never as a code (noah 3)", () => {
    // A hand-off whose trace kept no reason, an answer whose trace kept no outcome (PR 3's
    // turn span makes both reachable without a turn record): `unknown` in the report.
    const raw = body<{ handoffs_by_reason: { code: string }[]; answer_outcomes: { code: string }[] }>("metrics", "data");
    raw.handoffs_by_reason[0].code = "unknown";
    raw.answer_outcomes[0].code = "unknown";
    const data = parseMetrics(raw);
    assert.notEqual(data, null);
    const tables = metricsDataView(data!).tables;
    const heads = (id: string) => tables.find((t) => t.id === id)!.rows.map((r) => r.head);
    assert.equal(heads("handoffs")[0], METRICS_WORDS.reasonNotRecorded);
    assert.equal(heads("outcomes")[0], METRICS_WORDS.outcomeNotRecorded);
    for (const id of ["handoffs", "outcomes"]) {
      assert.ok(heads(id).every((h) => !/code: /.test(h)), `${id}: no code fallback`);
    }
  });

  test("nothing lost: no lower-bound note", async () => {
    const markup = (await showing("retention")).html();
    assert.ok(!markup.includes("Lower bound"));
    assert.ok(markup.includes("trace retention period (14 days)"));
    assert.ok(markup.includes("No hand-offs in this window."), "an empty list is said, never an empty table");
  });

  test("an empty window: the counts and one line, no table", async () => {
    const markup = (await openMetrics({ first: fixture("metrics", "empty") })).html();
    assert.ok(markup.includes("0 sessions, 0 turns served; 0 of 0 turns hit their time limit."));
    assert.match(markup, /<p id="vp-metrics-empty"[^>]*>No turns in this window\.<\/p>/);
    assert.ok(!markup.includes("<table"));
  });

  test("the wide table sits in a labelled, focusable scroll region", async () => {
    const markup = (await openMetrics()).html();
    assert.match(
      markup,
      /<div id="vp-table-latency-region" role="region" aria-labelledby="vp-table-latency-caption" aria-describedby="vp-table-latency-hint" tabindex="0" class="max-w-full overflow-x-auto">/,
    );
  });

  test("the window is a native select with a visible label and the three windows", async () => {
    const markup = (await openMetrics()).html();
    assert.match(markup, /<label for="vp-window"[^>]*>Window<\/label><select id="vp-window"/);
    assert.deepEqual([...markup.matchAll(/<option value="([^"]+)"/g)].map((m) => m[1]), ["24h", "7d", "retention"]);
  });

  test("synthetic and server-side are said; no cost, model, catalog, percentage or rate (D20 (a), S19)", async () => {
    for (const name of ["data", "lower-bound", "retention", "empty"]) {
      const words = textOf((await showing(name)).html());
      assert.ok(words.includes(METRICS_WORDS.synthetic), name);
      assert.ok(words.includes(METRICS_WORDS.serverSide), name);
      assert.ok(words.includes(METRICS_WORDS.noTarget), `${name}: no row is the service target (noah 8)`);
      assert.ok(!/claude|voyage|haiku|sonnet|opus|fake-embedding/i.test(words), `${name}: no model name (zara 5)`);
      assert.ok(!words.includes("%"), `${name}: no percentage`);
      assert.ok(!words.includes("$"), `${name}: no dollar`);
      assert.ok(!/\brate\b/i.test(words), `${name}: no rate`);
      assert.ok(!/\b(cost|usd|price|model name|catalog)\b/i.test(words), `${name}: no cost or catalog`);
    }
  });

  test("the loading state before anything is read (the prerendered snapshot)", () => {
    const markup = renderToStaticMarkup(
      createElement(MetricsView, {
        view: deriveMetricsView(new MetricsController({ fetch: () => new Promise(noop), timers: new ManualTimers() }).getSnapshot()),
        actions: NOOP_METRICS,
      }),
    );
    assert.ok(markup.includes(METRICS_WORDS.loading));
    assert.match(markup, /<div id="vp-polite-live" role="status" aria-atomic="true" class="sr-only">/);
  });
});
