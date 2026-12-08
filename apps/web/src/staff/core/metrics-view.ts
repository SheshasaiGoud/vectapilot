/**
 * What the metrics page shows, as plain data (M9 PR 6): a pure function of the controller's state,
 * so the unit tests check what a person reads without React, and `ui/MetricsView.tsx` only lays it
 * out.
 *
 * - **Tables, not charts** (a chart library would be a rule-11 package): each with a caption that
 *   names what it counts and "synthetic · server-side · n sessions, m turns · window", a header
 *   row (`scope="col"`) and a header per row (`scope="row"`).
 * - **Counts beside every share** ("k of n", S19), in the server's order (the view never sorts,
 *   drops or sums a row).
 * - **No p95 below 20 turns, and "at least" when more than 1 in 20 timed out**, both said in
 *   words; latency with its unit (ms).
 * - **No cost, no model, no catalog** (D20 (a), question 11): the response carries none.
 * - **Lower bound by the owner report's rule** (noah's review): an incomplete or malformed trace,
 *   or a stored drop, each named with its counts; a turn without its row, a row without its trace
 *   and the 429s are counts beside the turns, never a cause.
 * - **No target judged** (noah 8): neither "All turns" nor "Answered turns" is presented as the
 *   service's p95.
 */

import type { MetricsWindow, StaffMetrics } from "../api/types.ts";
import { METRICS_WINDOWS } from "../api/types.ts";
import type { MetricsState } from "./metrics.ts";
import {
  LOWER_BOUND_LEAD,
  METRICS_WINDOW_WORDS,
  METRICS_WORDS,
  abstainWords,
  belowMinN,
  besideCounts,
  formatMs,
  kOfN,
  kindSourceWords,
  lowerBoundCauses,
  metricsCaption,
  metricsSummary,
  outcomeWords,
  p95AtLeast,
  reasonWords,
  turnKindWords,
  windowPhrase,
  windowSpan,
} from "./words.ts";

/** Where the API serves the page (`ui.pages`: `staff/metrics.html` at `/staff/metrics`). */
export const METRICS_PATH = "/staff/metrics";
/** Where the dashboard is (`staff.html` at `/staff/`). */
export const DASHBOARD_HOME = "/staff/";

export interface TableRow {
  /** The row's header (`<th scope="row">`): the code's plain words. */
  head: string;
  cells: string[];
}

export interface TableView {
  /** The element ids derive from it (`vp-table-<id>`). */
  id: string;
  title: string;
  caption: string;
  /** The column headers (`<th scope="col">`), the row header's first. */
  headers: string[];
  rows: TableRow[];
  /** Shown instead of the table when there is no row. */
  emptyText: string;
  /** Wider than a phone: drawn in a labelled, focusable scroll region (WCAG 1.4.10, 2.1.1). */
  wide: boolean;
}

export interface MetricsDataView {
  summary: string;
  span: string;
  /** null when no count is a lower bound; else the lead and each cause, in words and counts. */
  lowerBound: { lead: string; causes: string[] } | null;
  /** The counts shown beside the turns (429s, turns without a row, rows without a trace). */
  beside: string[];
  empty: boolean;
  tables: TableView[];
}

export interface MetricsPageView {
  phase: MetricsState["phase"];
  signedOut: string | null;
  startProblem: string | null;
  me: { name: string; role: string; business: string } | null;
  window: MetricsWindow;
  windows: readonly { value: MetricsWindow; label: string }[];
  loading: boolean;
  error: string | null;
  errorSeq: number;
  data: MetricsDataView | null;
  polite: string;
  loggingOut: boolean;
  logoutError: string | null;
}

export const WINDOW_OPTIONS: readonly { value: MetricsWindow; label: string }[] = METRICS_WINDOWS.map((value) => ({
  value,
  label: METRICS_WINDOW_WORDS[value],
}));

/** The report's code for a hand-off without a reason or an answer without an outcome
 * (`opsreport.report`: `turn.reason or "unknown"`; an outcome cell's `opaque(value, UNKNOWN)`). */
const NOT_RECORDED = "unknown";

function metricsReasonWords(code: string): string {
  return code === NOT_RECORDED ? METRICS_WORDS.reasonNotRecorded : reasonWords(code);
}

function metricsOutcomeWords(code: string): string {
  return code === NOT_RECORDED ? METRICS_WORDS.outcomeNotRecorded : outcomeWords(code);
}

function shareTable(
  id: string,
  title: string,
  caption: string,
  headers: [string, string],
  rows: readonly { code: string; k: number; n: number }[],
  words: (code: string) => string,
  emptyText: string,
): TableView {
  return {
    id,
    title,
    caption,
    headers,
    rows: rows.map((row) => ({ head: words(row.code), cells: [kOfN(row.k, row.n)] })),
    emptyText,
    wide: false,
  };
}

export function metricsDataView(data: StaffMetrics): MetricsDataView {
  const caption = metricsCaption(data.sessions, data.turns, windowPhrase(data.window, data.since, data.until));
  const h = METRICS_WORDS.headers;
  const t = METRICS_WORDS.tables;
  const minN = data.latencyMinN;
  const causes = lowerBoundCauses(data);
  return {
    summary: metricsSummary(data.sessions, data.turns, data.timeouts.k),
    span: windowSpan(data.since, data.until),
    lowerBound: data.lowerBound ? { lead: LOWER_BOUND_LEAD, causes } : null,
    beside: besideCounts(data),
    empty: data.turns === 0,
    tables: [
      shareTable("kinds", t.kinds, caption, [h.kind, h.turns], data.turnsByKind, turnKindWords, METRICS_WORDS.empty),
      shareTable("handoffs", t.handoffs, caption, [h.reason, h.turns], data.handoffsByReason, metricsReasonWords, METRICS_WORDS.noHandoffs),
      shareTable("outcomes", t.outcomes, caption, [h.outcome, h.answers], data.answerOutcomes, metricsOutcomeWords, METRICS_WORDS.noAnswers),
      shareTable("abstain", t.abstain, caption, [h.reason, h.answers], data.abstainReasons, abstainWords, METRICS_WORDS.noAbstain),
      {
        id: "latency",
        title: t.latency,
        caption,
        headers: [h.cell, h.n, h.sessions, h.median, h.p95, h.timeouts],
        rows: data.latency.map((cell) => ({
          head: turnKindWords(cell.kind),
          cells: [
            String(cell.n),
            String(cell.sessions),
            cell.medianMs === null ? belowMinN(minN, "median") : formatMs(cell.medianMs),
            cell.p95Ms === null
              ? belowMinN(minN, "p95")
              : cell.p95LowerBound
                ? p95AtLeast(cell.p95Ms)
                : formatMs(cell.p95Ms),
            kOfN(cell.timeouts, cell.n),
          ],
        })),
        emptyText: METRICS_WORDS.empty,
        wide: true,
      },
      shareTable("sources", t.sources, caption, [h.source, h.turns], data.kindSource, kindSourceWords, METRICS_WORDS.empty),
    ],
  };
}

export function deriveMetricsView(state: MetricsState): MetricsPageView {
  const load = state.load;
  return {
    phase: state.phase,
    signedOut: state.phase === "signed_out" ? METRICS_WORDS.signedOut[state.signedOut ?? "not_signed_in"] : null,
    startProblem: state.phase === "unavailable" ? state.startProblem : null,
    me:
      state.me === null || state.phase === "signed_out"
        ? null
        : { name: state.me.displayName, role: state.me.role === "admin" ? "Admin" : "Reviewer", business: state.me.businessId },
    window: load.window,
    windows: WINDOW_OPTIONS,
    loading: load.loading,
    error: load.error,
    errorSeq: load.errorSeq,
    data: load.data === null ? null : metricsDataView(load.data),
    polite: state.polite,
    loggingOut: state.loggingOut,
    logoutError: state.logoutError,
  };
}
