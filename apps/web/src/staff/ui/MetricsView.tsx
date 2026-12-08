/**
 * The staff metrics page's markup (M9 PR 6): a pure function of the view model
 * (`core/metrics-view.ts`), so tests render it with `react-dom/server` and check the HTML.
 *
 * Accessibility (S15, WCAG 2.2 AA), as the dashboard: headings and landmarks; the window a native
 * `<select>` with a visible label (a change reads again; focus stays on it); one always-present
 * `role="status"` region for what just happened; failures as `role="alert"`; every `<table>` with
 * a `<caption>` and `<th scope>` headers; the wide latency table in a labelled, focusable scroll
 * region, so it scrolls sideways on a phone without the page doing so (1.4.10) and a keyboard can
 * scroll it (2.1.1); "lower bound" and "no p95" in words (1.4.1); targets at least 44 px high
 * (2.5.8); nothing animates. Text only (S9): no `dangerouslySetInnerHTML`, and the one text from
 * the API, the member's display name, is a React text child.
 */

import type { ReactNode } from "react";

import type { MetricsWindow } from "../api/types.ts";
import { DASHBOARD_HOME, METRICS_PATH } from "../core/metrics-view.ts";
import type { MetricsDataView, MetricsPageView, TableView } from "../core/metrics-view.ts";
import { METRICS_WORDS } from "../core/words.ts";

export interface MetricsActions {
  setWindow(span: MetricsWindow): void;
  refresh(): void;
  retryStart(): void;
  logout(): void;
}

const BUTTON =
  "inline-flex min-h-11 items-center justify-center rounded-md px-4 py-2 text-sm font-semibold " +
  "aria-disabled:cursor-not-allowed aria-disabled:opacity-60";
const PRIMARY = `${BUTTON} bg-blue-800 text-white`;
const SECONDARY = `${BUTTON} border border-gray-600 bg-white text-gray-900`;
const ALERT = "rounded-md border-2 border-red-800 bg-red-50 p-3 text-red-900";
const NOTE = "rounded-md border border-gray-400 bg-gray-50 p-3 text-gray-900";

function Button({
  children,
  onClick,
  enabled = true,
  primary = false,
  id,
}: {
  children: ReactNode;
  onClick: () => void;
  enabled?: boolean;
  primary?: boolean;
  id?: string;
}) {
  // `aria-disabled`, not `disabled`: focus stays on the button while its read is in flight.
  return (
    <button
      id={id}
      type="button"
      onClick={enabled ? onClick : undefined}
      aria-disabled={enabled ? undefined : true}
      className={primary ? PRIMARY : SECONDARY}
    >
      {children}
    </button>
  );
}

function Table({ table }: { table: TableView }) {
  const captionId = `vp-table-${table.id}-caption`;
  const body = (
    <table id={`vp-table-${table.id}`} className={`mt-2 border-collapse text-left text-sm ${table.wide ? "min-w-[40rem]" : "w-full"}`}>
      <caption id={captionId} className="text-left">
        <span className="block text-base font-semibold text-gray-900">{table.title}</span>
        <span className="block text-sm text-gray-800">{table.caption}</span>
      </caption>
      <thead>
        <tr>
          {table.headers.map((header) => (
            <th key={header} scope="col" className="border-b-2 border-gray-600 px-2 py-2 font-semibold">
              {header}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {table.rows.map((row, index) => (
          // The server's order; a code may repeat in no list, but the index keeps React honest.
          <tr key={`${row.head}-${index}`} className="border-b border-gray-300">
            <th scope="row" className="px-2 py-2 font-normal">
              {row.head}
            </th>
            {row.cells.map((cell, column) => (
              <td key={column} className="px-2 py-2 tabular-nums">
                {cell}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
  if (table.rows.length === 0) {
    return (
      <section aria-labelledby={`vp-empty-${table.id}`} className="mt-6">
        <h3 id={`vp-empty-${table.id}`} className="text-base font-semibold">
          {table.title}
        </h3>
        <p className="mt-1 text-sm">{table.emptyText}</p>
      </section>
    );
  }
  if (!table.wide) return <div className="mt-6">{body}</div>;
  return (
    // A region a keyboard can reach and scroll (tabIndex 0), named by the table's caption.
    <div className="mt-6">
      <p id={`vp-table-${table.id}-hint`} className="text-sm text-gray-800 lg:sr-only">
        {METRICS_WORDS.scrollHint}
      </p>
      <div
        id={`vp-table-${table.id}-region`}
        role="region"
        aria-labelledby={captionId}
        aria-describedby={`vp-table-${table.id}-hint`}
        tabIndex={0}
        className="max-w-full overflow-x-auto"
      >
        {body}
      </div>
    </div>
  );
}

function Data({ data }: { data: MetricsDataView }) {
  return (
    <div id="vp-metrics-data">
      <p className="mt-3 font-semibold" id="vp-metrics-summary">
        {data.summary}
      </p>
      <p className="mt-1 text-sm text-gray-800">{data.span}</p>
      <section aria-labelledby="vp-metrics-beside-heading" className="mt-3">
        <h2 id="vp-metrics-beside-heading" className="text-base font-semibold">
          {METRICS_WORDS.besideHeading}
        </h2>
        <ul id="vp-metrics-beside" className="mt-1 list-disc pl-5 text-sm">
          {data.beside.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </section>
      {data.lowerBound !== null && (
        // Words, never colour alone: "Lower bound" leads, then each cause with its counts.
        <div id="vp-lower-bound" className={`mt-3 ${NOTE}`}>
          <p className="font-semibold">{data.lowerBound.lead}</p>
          <ul className="mt-1 list-disc pl-5">
            {data.lowerBound.causes.map((cause) => (
              <li key={cause}>{cause}</li>
            ))}
          </ul>
        </div>
      )}
      {data.empty ? (
        <p id="vp-metrics-empty" className={`mt-4 ${NOTE}`}>
          {METRICS_WORDS.empty}
        </p>
      ) : (
        data.tables.map((table) => <Table key={table.id} table={table} />)
      )}
    </div>
  );
}

function Nav({ current }: { current: boolean }) {
  return (
    <nav aria-label={METRICS_WORDS.sectionsNav} className="mt-3 flex flex-wrap gap-2">
      {/* Whole page loads: the API serves the two pages as files, each reading the session itself. */}
      <a href={DASHBOARD_HOME} className={SECONDARY}>
        {METRICS_WORDS.backToDashboard}
      </a>
      {current && (
        <a href={METRICS_PATH} aria-current="page" className={PRIMARY}>
          {METRICS_WORDS.metricsLink}
        </a>
      )}
    </nav>
  );
}

export function MetricsView({ view, actions }: { view: MetricsPageView; actions: MetricsActions }) {
  return (
    <div className="mx-auto max-w-6xl px-4 py-4 [overflow-wrap:anywhere]">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-400 pb-3">
        {/* tabIndex -1: where focus goes when the control that had it goes away (MetricsRoot). */}
        <h1 id="vp-metrics-heading" tabIndex={-1} className="text-2xl font-semibold">
          {METRICS_WORDS.heading}
        </h1>
        {view.me !== null && (
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-sm">
              <span className="font-semibold">{view.me.name}</span> · {view.me.role} ·{" "}
              <span className="font-mono">{view.me.business}</span>
            </p>
            <Button onClick={actions.logout} enabled={!view.loggingOut} id="vp-logout">
              {view.loggingOut ? METRICS_WORDS.loggingOut : METRICS_WORDS.logOut}
            </Button>
          </div>
        )}
      </header>
      {/* Always present, so assistive technology hears what is put in it (4.1.3). */}
      <div id="vp-polite-live" role="status" aria-atomic="true" className="sr-only">
        {view.phase === "ready" ? view.polite : ""}
      </div>
      {view.logoutError !== null && (
        <p role="alert" className={`mt-3 ${ALERT}`}>
          {view.logoutError}
        </p>
      )}
      {view.phase === "loading" && (
        <main className="mt-4">
          <p>{METRICS_WORDS.loading}</p>
        </main>
      )}
      {view.phase === "signed_out" && (
        <main className="mt-4">
          <p role="alert" className={ALERT} id="vp-signed-out" tabIndex={-1}>
            {view.signedOut}
          </p>
        </main>
      )}
      {view.phase === "unavailable" && (
        <main className="mt-4">
          <p id="vp-start-problem" role="alert" className={ALERT}>
            {view.startProblem}
          </p>
          <div className="mt-3">
            <Button primary onClick={actions.retryStart}>
              {METRICS_WORDS.tryAgain}
            </Button>
          </div>
        </main>
      )}
      {view.phase === "refused" && (
        <>
          <Nav current={false} />
          <main className="mt-4">
            <p id="vp-metrics-refused" role="alert" className={ALERT}>
              {METRICS_WORDS.refused}
            </p>
          </main>
        </>
      )}
      {view.phase === "ready" && (
        <>
          <Nav current />
          <main className="mt-4">
            <p id="vp-metrics-synthetic" className={NOTE}>
              {METRICS_WORDS.synthetic}
            </p>
            <p className="mt-2 text-sm text-gray-800">{METRICS_WORDS.serverSide}</p>
            <p id="vp-metrics-no-target" className="mt-1 text-sm text-gray-800">
              {METRICS_WORDS.noTarget}
            </p>
            <div className="mt-4 flex flex-wrap items-end gap-3">
              <div className="flex min-w-0 max-w-full flex-col">
                <label htmlFor="vp-window" className="text-sm font-semibold">
                  {METRICS_WORDS.windowLabel}
                </label>
                <select
                  id="vp-window"
                  value={view.window}
                  onChange={(event) => actions.setWindow(event.target.value as MetricsWindow)}
                  className="mt-1 min-h-11 max-w-full rounded-md border border-gray-600 bg-white px-3 py-2 text-sm"
                >
                  {view.windows.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </div>
              <Button onClick={actions.refresh} enabled={!view.loading} id="vp-metrics-refresh">
                {METRICS_WORDS.refresh}
              </Button>
            </div>
            {view.loading && (
              <p id="vp-metrics-loading" className="mt-4">
                {METRICS_WORDS.loading}
              </p>
            )}
            {view.error !== null && (
              // Keyed by its number: the same failure caused again is said again.
              <p key={view.errorSeq} id="vp-metrics-error" role="alert" className={`mt-4 ${ALERT}`}>
                {view.error}
              </p>
            )}
            {view.data !== null && <Data data={view.data} />}
          </main>
        </>
      )}
    </div>
  );
}
