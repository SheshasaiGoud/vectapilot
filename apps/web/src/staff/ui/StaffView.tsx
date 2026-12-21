/**
 * The staff dashboard's markup (M8 PR 5): a pure function of the view model (`core/view.ts`), so
 * tests render it with `react-dom/server` and check the HTML (S9's XSS fixtures).
 *
 * Text only (S9): every string from the API (a masked message, guidance as sent, a reply, an
 * action's summary, an extraction's values and spans, a display name) is a React text child, never
 * HTML: no `dangerouslySetInnerHTML` (ESLint `react/no-danger: error`), no markdown, no link
 * built from untrusted text. Customer and document text carries `dir="auto"`.
 *
 * Accessibility (S15, WCAG 2.2 AA): native buttons, radios, a textarea and text inputs with
 * labels; headings and landmarks; priority as text and a shape (1.4.1); one always-present,
 * screen-reader-only `aria-live="assertive"` region for new or updated urgent and unscreened
 * hand-offs and one `role="status"` for the rest, both with counts only (S18); outside the
 * sections, a visible counts line that is not live and the alert for a queue that cannot be read
 * (zara's PR 5 review, Z1 and Z3); targets at least 44 px high (2.5.8); no dragging (2.5.7); normal
 * document flow that reflows at 320 px and 200 % zoom; nothing animates. `overflow-wrap: anywhere`
 * on the root, so a long unbroken untrusted string never makes the page scroll sideways (1.4.10).
 *
 * Ledger N5: a network's first item with others behind it has a "Show all n" disclosure button
 * beside its row (`aria-expanded`, `aria-controls` while open), which lists that network's
 * hand-offs in place, each its own row; the group line is text inside the row, so a screen
 * reader hears it with the item. The arrival-order banner and the burst line are seen, not live.
 */

import type { KeyboardEvent, ReactNode } from "react";

import type { ReviewFilter, StatusFilter, SystemFilter } from "../api/routes.ts";
import type { Decision, StaffLabel } from "../api/types.ts";
import type {
  DashboardView,
  DetailView,
  ExtractionView,
  FieldView,
  ItemView,
  PriorityView,
  QueueStatusView,
  QueueView,
  ReviewView,
} from "../core/view.ts";
import { FILTER_NOTE, LABEL_DEFINITION, LABEL_WORDS, REVIEW_FILTERS, STATUS_FILTERS, SYSTEM_FILTERS } from "../core/view.ts";
import type { MembersView } from "../core/view.ts";
import { GROUP_LIST_LABEL, GROUP_SHOW_ALL_SUFFIX } from "../core/announce.ts";
import { LABELS } from "../api/types.ts";
import { METRICS_PATH } from "../core/metrics-view.ts";
import { METRICS_WORDS } from "../core/words.ts";

export interface StaffActions {
  logout(): void;
  retryStart(): void;
  setSection(section: "queue" | "review"): void;
  setStatusFilter(status: StatusFilter): void;
  setSystemFilter(system: SystemFilter): void;
  reloadQueue(): void;
  loadMore(): void;
  openHandoff(id: string): void;
  /** Ledger N5: "Show all n" on a network's first item (pressed again, closes the list). */
  toggleGroup(anchor: string): void;
  groupMore(anchor: string): void;
  closeHandoff(): void;
  reloadHandoff(): void;
  claim(): void;
  setLabel(label: StaffLabel): void;
  setReply(reply: string): void;
  resolve(): void;
  copyTraceId(): void;
  setReviewFilter(status: ReviewFilter): void;
  reloadReview(): void;
  reviewMore(): void;
  openExtraction(id: string): void;
  closeExtraction(): void;
  toggleCorrection(field: string): void;
  setCorrection(field: string, value: string): void;
  decide(field: string, decision: Decision): void;
}

/** Whether a keydown in a one-line box submits it: Enter, never while an IME composition is
 * open, where Enter commits the composition (Safari reports that keydown as keyCode 229), as the
 * widget does (ananya's PR 5 review: D9's Hindi and Telugu are typed with an IME). */
export function submitsOnEnter(event: { key: string; isComposing: boolean; keyCode: number }): boolean {
  return event.key === "Enter" && !event.isComposing && event.keyCode !== 229;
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
  describedBy,
}: {
  children: ReactNode;
  onClick: () => void;
  enabled?: boolean;
  primary?: boolean;
  id?: string;
  describedBy?: string;
}) {
  // `aria-disabled`, not `disabled`: a disabled button drops keyboard focus to the page while a
  // request is in flight (WCAG 2.4.3); the controller ignores a press while busy anyway.
  return (
    <button
      id={id}
      type="button"
      onClick={enabled ? onClick : undefined}
      aria-disabled={enabled ? undefined : true}
      aria-describedby={describedBy}
      className={primary ? PRIMARY : SECONDARY}
    >
      {children}
    </button>
  );
}

const PRIORITY_STYLE: Readonly<Record<PriorityView["priority"], string>> = {
  urgent: "border-red-800 bg-red-50 text-red-900",
  high: "border-amber-800 bg-amber-50 text-amber-900",
  normal: "border-gray-600 bg-white text-gray-900",
};

/** Text and a shape, never colour alone (1.4.1); the shape is hidden from readers. */
function Priority({ priority }: { priority: PriorityView }) {
  return (
    <span
      data-priority={priority.priority}
      className={`inline-flex items-center gap-1 rounded border-2 px-2 py-0.5 text-sm font-bold ${PRIORITY_STYLE[priority.priority]}`}
    >
      <span aria-hidden="true">{priority.shape}</span>
      {priority.text}
    </span>
  );
}

function Notice({ text }: { text: string }) {
  return (
    <span className="block font-semibold text-red-900" data-urgent-notice="">
      <span aria-hidden="true">⚠ </span>
      {text}
    </span>
  );
}

function Radios<T extends string>({
  legend,
  name,
  options,
  value,
  onChange,
  describedBy,
  hint,
}: {
  legend: string;
  name: string;
  options: readonly { value: T; label: string }[];
  value: T | null;
  onChange: (value: T) => void;
  describedBy?: string;
  /** A line under the legend, which the group is described by. */
  hint?: { id: string; text: string };
}) {
  const described = [hint?.id, describedBy].filter(Boolean).join(" ") || undefined;
  return (
    <fieldset className="mt-3" aria-describedby={described}>
      <legend className="text-sm font-semibold">{legend}</legend>
      {hint !== undefined && (
        <p id={hint.id} className="mt-1 text-sm text-gray-800">
          {hint.text}
        </p>
      )}
      <div className="mt-1 flex flex-wrap gap-x-4">
        {options.map((option) => (
          <label key={option.value} className="inline-flex min-h-11 items-center gap-2 text-sm">
            <input
              type="radio"
              name={name}
              value={option.value}
              checked={value === option.value}
              onChange={() => onChange(option.value)}
              className="h-5 w-5"
            />
            {option.label}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

// ── The queue ───────────────────────────────────────────────────────────────────────────────

/** One hand-off's row: a button that opens it. `domId` differs for a row listed inside a group
 * (the same hand-off may also be on the page itself: ids stay unique). */
function RowButton({ item, domId, actions, enabled }: { item: ItemView; domId: string; actions: StaffActions; enabled: boolean }) {
  // `aria-disabled` while a claim or resolve is in flight: its outcome is shown where it was made.
  return (
    <button
      type="button"
      id={domId}
      aria-current={item.selected ? "true" : undefined}
      aria-disabled={enabled ? undefined : true}
      onClick={enabled ? () => actions.openHandoff(item.id) : undefined}
      className={
        "block min-h-11 w-full rounded-md border p-3 text-left " +
        (item.selected ? "border-blue-800 bg-blue-50" : "border-gray-400 bg-white")
      }
    >
      <span className="flex flex-wrap items-center gap-2">
        <Priority priority={item.priority} />
        <span className="text-sm font-semibold">{item.status}</span>
        {item.claim !== null && <span className="text-sm text-gray-700">{item.claim}</span>}
      </span>
      <span className="mt-1 block">{item.reason}</span>
      {item.notice !== null && <Notice text={item.notice} />}
      {item.systemTag !== null && (
        <span className="mt-1 inline-block rounded border border-gray-600 px-2 text-sm text-gray-800">
          {item.systemTag}
        </span>
      )}
      <span className="mt-1 block text-sm text-gray-700">{item.meta}</span>
      {item.group !== null && (
        // Ledger N5: text alone (zara's N5 UI review, N7: no decorative glyph); never colour alone.
        <span className="mt-1 block text-sm font-semibold text-gray-900" data-group-line="">
          {item.group.text}
        </span>
      )}
    </button>
  );
}

/** A network's hand-offs, listed in place under its first item (ledger N5). Where focus goes
 * when one of its controls goes away: the "Show all" button that opened it. */
function Members({ anchor, members, actions, enabled }: { anchor: string; members: MembersView; actions: StaffActions; enabled: boolean }) {
  return (
    <div
      id={`vp-group-${anchor}`}
      data-vp-focus-home={`vp-show-all-${anchor}`}
      aria-busy={members.loading || undefined}
      className="mt-2 border-l-4 border-gray-600 pl-3"
    >
      {members.loading && <p>Loading the hand-offs from the same network…</p>}
      {members.error !== null && (
        <p role="alert" className={ALERT}>
          {members.error}
        </p>
      )}
      {members.empty && <p>No hand-offs from this network are open now.</p>}
      {members.orderNote !== null && <p className="mb-2 text-sm text-gray-800">{members.orderNote}</p>}
      {members.items.length > 0 && (
        <ul aria-label={GROUP_LIST_LABEL} className="flex flex-col gap-2">
          {members.items.map((member) => (
            <li key={member.id}>
              <RowButton item={member} domId={`vp-member-${anchor}-${member.id}`} actions={actions} enabled={enabled} />
            </li>
          ))}
        </ul>
      )}
      {members.showLoadMore && (
        <div className="mt-2">
          <Button onClick={() => actions.groupMore(anchor)} enabled={members.canLoadMore}>
            {members.moreText}
          </Button>
        </div>
      )}
      {members.loadingMore && <p className="mt-2">Loading more…</p>}
    </div>
  );
}

function QueueRow({ item, actions, enabled }: { item: ItemView; actions: StaffActions; enabled: boolean }) {
  const showAll = item.group?.showAll ?? null;
  const expanded = item.group?.expanded === true;
  return (
    <li>
      <RowButton item={item} domId={`vp-item-${item.id}`} actions={actions} enabled={enabled} />
      {showAll !== null && (
        <div className="mt-1">
          {/* A disclosure: its state is `aria-expanded` and the arrow (hidden from readers), the
              list below it while open. Never a group action: claim and resolve stay per item. */}
          <button
            type="button"
            id={`vp-show-all-${item.id}`}
            aria-expanded={expanded}
            aria-controls={expanded ? `vp-group-${item.id}` : undefined}
            onClick={() => actions.toggleGroup(item.id)}
            className={SECONDARY}
          >
            <span aria-hidden="true">{expanded ? "▾ " : "▸ "}</span>
            {showAll}
            <span className="sr-only">{GROUP_SHOW_ALL_SUFFIX}</span>
          </button>
        </div>
      )}
      {item.members !== null && <Members anchor={item.id} members={item.members} actions={actions} enabled={enabled} />}
    </li>
  );
}

function Queue({ queue, actions }: { queue: QueueView; actions: StaffActions }) {
  return (
    <section aria-labelledby="vp-queue-heading" data-vp-focus-home="vp-queue-heading" className="min-w-0">
      {/* tabIndex -1: where focus goes when a control in this section goes away (StaffRoot). */}
      <h2 id="vp-queue-heading" tabIndex={-1} className="text-xl font-semibold">
        Hand-off queue
      </h2>
      {queue.summary !== null && <p className="mt-1 text-sm text-gray-800">{queue.summary}</p>}
      <Radios
        legend="Status"
        name="vp-status"
        options={STATUS_FILTERS}
        value={queue.status}
        onChange={actions.setStatusFilter}
        describedBy="vp-filter-note"
      />
      <Radios
        legend="System hand-offs"
        name="vp-system"
        options={SYSTEM_FILTERS}
        value={queue.system}
        onChange={actions.setSystemFilter}
        describedBy="vp-filter-note"
      />
      <p id="vp-filter-note" className="mt-2 text-sm text-gray-800">
        {FILTER_NOTE}
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button onClick={actions.reloadQueue} enabled={!queue.loading && !queue.loadingMore}>
          Refresh the queue
        </Button>
      </div>
      {queue.error !== null && (
        <p role="alert" className={`mt-3 ${ALERT}`}>
          {queue.error}
        </p>
      )}
      {queue.note !== null && (
        // Not an alert (zara's N5 UI review, S3): what happened, said once in the polite region.
        <p id="vp-queue-note" className={`mt-3 ${NOTE}`}>
          {queue.note}
        </p>
      )}
      {queue.skipped !== null && (
        // S2: someone else's resolve or an expiry during a walk in the fair order; said politely.
        <div className={`mt-3 ${NOTE}`}>
          <p id="vp-queue-skipped">{queue.skipped}</p>
          <div className="mt-2">
            <Button onClick={actions.reloadQueue} describedBy="vp-queue-skipped">
              Reload from the first page
            </Button>
          </div>
        </div>
      )}
      {queue.stale && (
        <div className={`mt-3 ${NOTE}`}>
          <p>The queue changed since these pages were loaded.</p>
          <div className="mt-2">
            <Button onClick={actions.reloadQueue}>Reload from the first page</Button>
          </div>
        </div>
      )}
      {queue.orderNote !== null && (
        // N5's cost redesign: why the network groups are not shown (or are again). Seen here,
        // said once in the polite region when the order changes; not a live region itself.
        <p id="vp-queue-order" data-order={queue.orderNote.kind} className={`mt-3 ${NOTE} font-semibold`}>
          <span aria-hidden="true">ⓘ </span>
          {queue.orderNote.text}
        </p>
      )}
      {queue.loading && <p className="mt-3">Loading the queue…</p>}
      {queue.empty && <p className="mt-3">No hand-offs match these filters.</p>}
      {queue.items.length > 0 && (
        <ul aria-label="Hand-offs, most urgent first" className="mt-3 flex flex-col gap-2">
          {queue.items.map((item) => (
            <QueueRow key={item.id} item={item} actions={actions} enabled={queue.openEnabled} />
          ))}
        </ul>
      )}
      {queue.pastFirstPage !== null && (
        // M9 PR 6b (sofia's review): what the assertive alert said about news past the first
        // page, seen too; not a live region, and it describes the button it names.
        <p id="vp-past-first-page" className={`mt-3 ${NOTE}`}>
          {queue.pastFirstPage}
        </p>
      )}
      {queue.showLoadMore && (
        // Kept while its page loads (aria-disabled), so keyboard focus stays on it.
        <div className="mt-3">
          <Button
            onClick={actions.loadMore}
            enabled={queue.canLoadMore}
            describedBy={queue.pastFirstPage !== null ? "vp-past-first-page" : undefined}
          >
            Load more hand-offs
          </Button>
        </div>
      )}
      {queue.loadingMore && <p className="mt-3">Loading more…</p>}
    </section>
  );
}

// ── One hand-off ────────────────────────────────────────────────────────────────────────────

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="mt-2">
      <dt className="text-sm font-semibold text-gray-800">{term}</dt>
      <dd className="mt-0.5">{children}</dd>
    </div>
  );
}

function ResolveForm({ detail, actions }: { detail: DetailView; actions: StaffActions }) {
  const busy = detail.busy !== null;
  const problemsId = detail.problems.length > 0 ? "vp-resolve-problems" : undefined;
  const labels = LABELS.map((value: StaffLabel) => ({ value, label: LABEL_WORDS[value] }));
  return (
    <section aria-labelledby="vp-resolve-heading" className="mt-4 rounded-md border border-gray-400 p-3">
      <h3 id="vp-resolve-heading" className="text-lg font-semibold">
        Resolve
      </h3>
      {detail.showLabel && (
        <Radios
          legend="Was a person needed? (required)"
          name="vp-label"
          options={labels}
          value={detail.label as StaffLabel | null}
          onChange={actions.setLabel}
          describedBy={problemsId}
          hint={{ id: "vp-label-definition", text: LABEL_DEFINITION }}
        />
      )}
      {detail.noLabelNote !== null && <p className="mt-2 text-sm text-gray-800">{detail.noLabelNote}</p>}
      {detail.showReply && (
        <div className="mt-3">
          <label htmlFor="vp-reply" className="block text-sm font-semibold">
            Reply to the customer (optional; shown once in their chat)
          </label>
          <textarea
            id="vp-reply"
            value={detail.reply}
            rows={4}
            readOnly={busy}
            aria-describedby={["vp-reply-count", problemsId].filter(Boolean).join(" ")}
            onChange={(event) => actions.setReply(event.target.value)}
            className="mt-1 block w-full rounded-md border border-gray-600 p-2"
            dir="auto"
          />
          <p id="vp-reply-count" className="mt-1 text-sm text-gray-800">
            {detail.replyCount}
          </p>
        </div>
      )}
      {detail.noReplyNote !== null && <p className="mt-2 text-sm text-gray-800">{detail.noReplyNote}</p>}
      {detail.problems.length > 0 && (
        // The alert wraps the list: `role` on the `<ul>` itself would drop its list semantics.
        <div id="vp-resolve-problems" role="alert" className={`mt-3 ${ALERT}`}>
          <ul>
            {detail.problems.map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="mt-3">
        <Button primary onClick={actions.resolve} enabled={detail.resolveEnabled} id="vp-resolve">
          {detail.busy === "resolve" ? "Resolving…" : "Resolve hand-off"}
        </Button>
      </div>
    </section>
  );
}

function Detail({ detail, actions }: { detail: DetailView; actions: StaffActions }) {
  const item = detail.item;
  return (
    <section
      id="vp-detail"
      aria-labelledby="vp-detail-heading"
      data-vp-focus-home="vp-detail"
      aria-busy={detail.loading || undefined}
      data-vp-focus-return=""
      tabIndex={-1}
      className="min-w-0 rounded-md border-2 border-gray-700 p-3"
    >
      <h2 id="vp-detail-heading" tabIndex={-1} className="text-xl font-semibold">
        Hand-off
      </h2>
      <div className="mt-2">
        <Button onClick={actions.closeHandoff} enabled={detail.closeEnabled} id="vp-close-detail">
          Back to the queue
        </Button>
      </div>
      {detail.error !== null && (
        <p role="alert" className={`mt-3 ${ALERT}`}>
          {detail.error}
        </p>
      )}
      {detail.notice !== null && <p className={`mt-3 ${NOTE}`}>{detail.notice}</p>}
      {detail.changed && (
        <div className={`mt-3 ${NOTE}`}>
          <p>This hand-off changed since you opened it (another message, a raise, or a claim).</p>
          <div className="mt-2">
            <Button onClick={actions.reloadHandoff}>Reload this hand-off</Button>
          </div>
        </div>
      )}
      {detail.loading && item === null && <p className="mt-3">Loading the hand-off…</p>}
      {item !== null && (
        <>
          <p className="mt-3 flex flex-wrap items-center gap-2">
            <Priority priority={item.heading.priority} />
            <span className="font-semibold">{item.heading.status}</span>
            {item.heading.claim !== null && <span className="text-sm">{item.heading.claim}</span>}
          </p>
          {item.heading.notice !== null && (
            <p className="mt-2">
              <Notice text={item.heading.notice} />
            </p>
          )}
          {item.heading.systemTag !== null && <p className="mt-2 text-sm">{item.heading.systemTag}</p>}
          <dl className="mt-2">
            <Fact term="Reason">{item.heading.reason}</Fact>
            <Fact term="How it reached staff">{item.origin}</Fact>
            <Fact term="Intent">{item.intent}</Fact>
            <Fact term="Hand-offs merged into this item (count)">{item.count}</Fact>
            <Fact term="Chat language at the start">{item.uiLanguage}</Fact>
            <Fact term="Times">
              <ul>
                {item.times.map((time) => (
                  <li key={time}>{time}</li>
                ))}
              </ul>
            </Fact>
            <Fact term="Trace id">
              <span className="flex flex-wrap items-center gap-2">
                <code id="vp-trace" className="break-all rounded bg-gray-100 px-1 font-mono text-sm">
                  {item.traceId}
                </code>
                <Button onClick={actions.copyTraceId}>Copy trace id</Button>
                <span role="status" className="text-sm">
                  {detail.copied === "copied"
                    ? "Copied."
                    : detail.copied === "failed"
                      ? "Could not copy: select the trace id to copy it."
                      : ""}
                </span>
              </span>
            </Fact>
          </dl>

          <h3 className="mt-4 text-lg font-semibold">The customer&apos;s message (masked)</h3>
          {item.message !== null ? (
            <blockquote
              id="vp-message"
              tabIndex={-1}
              dir="auto"
              className="mt-1 whitespace-pre-wrap rounded-md border-l-4 border-gray-600 bg-gray-50 p-2"
            >
              {item.message}
            </blockquote>
          ) : (
            <p id="vp-message" tabIndex={-1} className="mt-1 text-gray-800">
              Not available: masking failed, the message was too long, or its text was purged after retention. It is
              never kept unmasked.
            </p>
          )}

          <h3 className="mt-4 text-lg font-semibold">Guidance the customer was shown</h3>
          {item.guidance.length > 0 ? (
            <ul lang="en" className="mt-1 list-disc pl-6">
              {item.guidance.map((line, index) => (
                <li key={index}>{line}</li>
              ))}
            </ul>
          ) : (
            <p className="mt-1 text-gray-800">No guidance was shown.</p>
          )}

          <h3 className="mt-4 text-lg font-semibold">Actions in this session (read-only)</h3>
          {item.actions.length > 0 ? (
            <ul className="mt-1 flex flex-col gap-2">
              {item.actions.map((action, index) => (
                <li key={index} className="rounded-md border border-gray-400 p-2">
                  <p className="font-semibold">{action.tool}</p>
                  <p>{action.state}</p>
                  {action.summary !== null ? (
                    <p lang="en" className="mt-1 whitespace-pre-line">
                      {action.summary}
                    </p>
                  ) : (
                    <p className="mt-1 text-gray-800">No summary available.</p>
                  )}
                  {action.failure !== null && <p className="mt-1">Why: {action.failure}</p>}
                  {action.result.length > 0 && (
                    <p className="mt-1 break-all font-mono text-sm">{action.result.join(" · ")}</p>
                  )}
                  <p className="mt-1 text-sm text-gray-800">{action.times.join(" · ")}</p>
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-1 text-gray-800">No actions in this session.</p>
          )}

          {(item.resolvedLabel !== null || item.reply !== null) && (
            <>
              <h3 className="mt-4 text-lg font-semibold">How it was resolved</h3>
              {item.resolvedLabel !== null && <p className="mt-1">Label: {item.resolvedLabel}</p>}
              {item.reply !== null && (
                <p className="mt-1 whitespace-pre-wrap" dir="auto">
                  Reply: {item.reply}
                </p>
              )}
            </>
          )}

          {detail.canClaim && (
            <div className="mt-4">
              <Button primary onClick={actions.claim} enabled={detail.busy === null} id="vp-claim">
                {detail.busy === "claim" ? "Claiming…" : "Claim this hand-off"}
              </Button>
            </div>
          )}
          {detail.canResolve && <ResolveForm detail={detail} actions={actions} />}
        </>
      )}
    </section>
  );
}

// ── Extraction review ───────────────────────────────────────────────────────────────────────

/** What is kept, as it is (ananya's PR 5 review): the file's hash, pages, the trace id and every
 * decision too; rows are hidden at expiry and deleted only when the owner purges them (ADR 0017). */
export const NOT_STORED =
  "The document itself is not stored. Kept: the values and short quotes below, page numbers, a fingerprint (hash) of the file, " +
  "the trace id and staff decisions. All are hidden when the extraction expires and deleted when the owner purges them.";

function Review({ review, actions }: { review: ReviewView; actions: StaffActions }) {
  return (
    <section aria-labelledby="vp-review-heading" data-vp-focus-home="vp-review-heading" className="min-w-0">
      <h2 id="vp-review-heading" tabIndex={-1} className="text-xl font-semibold">
        Extraction review
      </h2>
      <Radios legend="Show" name="vp-review-status" options={REVIEW_FILTERS} value={review.status} onChange={actions.setReviewFilter} />
      <div className="mt-3">
        <Button onClick={actions.reloadReview} enabled={!review.loading && !review.loadingMore}>
          Refresh the list
        </Button>
      </div>
      {review.error !== null && (
        <p role="alert" className={`mt-3 ${ALERT}`}>
          {review.error}
        </p>
      )}
      {review.loading && <p className="mt-3">Loading the extractions…</p>}
      {review.empty && <p className="mt-3">No extractions here.</p>}
      {review.items.length > 0 && (
        <ul aria-label="Extractions, oldest first" className="mt-3 flex flex-col gap-2">
          {review.items.map((item) => (
            <li key={item.id}>
              <button
                type="button"
                id={`vp-extraction-${item.id}`}
                aria-disabled={review.openEnabled ? undefined : true}
                onClick={review.openEnabled ? () => actions.openExtraction(item.id) : undefined}
                className="block min-h-11 w-full rounded-md border border-gray-400 bg-white p-3 text-left"
              >
                <span className="block font-semibold">
                  {item.kind} · {item.status}
                </span>
                <span className="block">{item.counts}</span>
                <span className="block text-sm text-gray-700">{item.meta}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {review.showLoadMore && (
        <div className="mt-3">
          <Button onClick={actions.reviewMore} enabled={review.canLoadMore}>
            Load more extractions
          </Button>
        </div>
      )}
      {review.loadingMore && <p className="mt-3">Loading more…</p>}
    </section>
  );
}

function FieldCard({ field, actions }: { field: FieldView; actions: StaffActions }) {
  const id = `vp-field-${field.field}`;
  const draft = field.draft;
  const problemsId = draft.problems.length > 0 ? `${id}-problems` : undefined;
  const hidden = <span className="sr-only"> {field.field}</span>;
  const enabled = !field.anyBusy;
  return (
    <section id={id} aria-labelledby={`${id}-heading`} aria-busy={field.busy || undefined} className="rounded-md border border-gray-500 p-3">
      <h3 id={`${id}-heading`} className="font-mono text-base font-semibold">
        {field.field}
      </h3>
      <dl>
        <Fact term="Status">{field.status}</Fact>
        <Fact term="Level">{field.level}</Fact>
        <Fact term="Reasons">
          {field.reasons.length > 0 ? (
            <ul className="list-disc pl-6">
              {field.reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : (
            "None"
          )}
        </Fact>
        <Fact term="Value">
          {/* pre-wrap: a double space, tab or line break is seen as stored (ananya's review). */}
          {field.value !== null ? (
            <span dir="auto" className="whitespace-pre-wrap">
              {field.value}
            </span>
          ) : (
            "No value"
          )}
          {field.valueHidden !== null && (
            <span className="mt-1 block font-semibold text-red-900" data-hidden-characters="">
              {field.valueHidden}
            </span>
          )}
          {field.noValueHelp !== null && <span className="mt-1 block text-sm text-gray-800">{field.noValueHelp}</span>}
        </Fact>
        <Fact term="Quote from the document">
          {field.span !== null ? (
            <q dir="auto" className="whitespace-pre-wrap">
              {field.span}
            </q>
          ) : (
            "No quote"
          )}
          {field.spanHidden !== null && (
            <span className="mt-1 block font-semibold text-red-900" data-hidden-characters="">
              {field.spanHidden}
            </span>
          )}
        </Fact>
        <Fact term="Page">{field.page}</Fact>
        <Fact term="Decisions so far">{field.decisions}</Fact>
        <Fact term="Current decision">
          {field.current === null ? (
            "None yet"
          ) : (
            <>
              {field.current}
              {field.currentValue !== null && (
                <>
                  {": "}
                  <span dir="auto" className="whitespace-pre-wrap font-semibold">
                    {field.currentValue}
                  </span>
                </>
              )}
              {field.currentValueHidden !== null && (
                <span className="mt-1 block font-semibold text-red-900" data-hidden-characters="">
                  {field.currentValueHidden}
                </span>
              )}
            </>
          )}
        </Fact>
      </dl>
      {draft.error !== null && (
        <p role="alert" className={`mt-3 ${ALERT}`}>
          {draft.error}
        </p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {field.canConfirm && (
          <Button onClick={() => actions.decide(field.field, "confirmed")} enabled={enabled}>
            Confirm{hidden}
          </Button>
        )}
        <Button onClick={() => actions.toggleCorrection(field.field)} enabled={enabled}>
          {draft.correcting ? "Cancel correction" : "Correct"}
          {hidden}
        </Button>
        <Button onClick={() => actions.decide(field.field, "rejected")} enabled={enabled}>
          Reject{hidden}
        </Button>
        {field.canWithdraw && (
          <Button onClick={() => actions.decide(field.field, "withdrawn")} enabled={enabled}>
            Withdraw decision{hidden}
          </Button>
        )}
      </div>
      {draft.correcting && (
        <div className="mt-3">
          <label htmlFor={`${id}-value`} className="block text-sm font-semibold">
            Corrected value for {field.field} (one line, at most 200 characters)
          </label>
          <input
            id={`${id}-value`}
            type="text"
            dir="auto"
            value={draft.value}
            readOnly={!enabled}
            aria-invalid={draft.problems.length > 0 || undefined}
            aria-describedby={problemsId}
            onChange={(event) => actions.setCorrection(field.field, event.target.value)}
            onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => {
              if (!submitsOnEnter({ key: event.key, isComposing: event.nativeEvent.isComposing, keyCode: event.nativeEvent.keyCode })) return;
              event.preventDefault();
              actions.decide(field.field, "corrected");
            }}
            className="mt-1 block min-h-11 w-full rounded-md border border-gray-600 px-2"
          />
          {draft.problems.length > 0 && (
            <div id={problemsId} role="alert" className={`mt-2 ${ALERT}`}>
              <ul>
                {draft.problems.map((problem) => (
                  <li key={problem}>{problem}</li>
                ))}
              </ul>
            </div>
          )}
          <div className="mt-2">
            <Button primary onClick={() => actions.decide(field.field, "corrected")} enabled={enabled}>
              Save correction{hidden}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}

function Extraction({ extraction, actions }: { extraction: ExtractionView; actions: StaffActions }) {
  const item = extraction.item;
  return (
    <section
      id="vp-extraction"
      aria-labelledby="vp-extraction-heading"
      data-vp-focus-home="vp-extraction"
      aria-busy={extraction.loading || undefined}
      tabIndex={-1}
      className="min-w-0 rounded-md border-2 border-gray-700 p-3"
    >
      <h2 id="vp-extraction-heading" tabIndex={-1} className="text-xl font-semibold">
        Extraction{item !== null ? `: ${item.kind}` : ""}
      </h2>
      <div className="mt-2">
        <Button onClick={actions.closeExtraction} enabled={!extraction.busy} id="vp-close-extraction">
          Back to the list
        </Button>
      </div>
      <p className={`mt-3 ${NOTE}`} id="vp-not-stored">
        {NOT_STORED}
      </p>
      {extraction.error !== null && (
        <p role="alert" className={`mt-3 ${ALERT}`}>
          {extraction.error}
        </p>
      )}
      {extraction.notice !== null && <p className={`mt-3 ${NOTE}`}>{extraction.notice}</p>}
      {extraction.loading && item === null && <p className="mt-3">Loading the extraction…</p>}
      {item !== null && (
        <>
          <p className="mt-3 font-semibold">{item.status}</p>
          <p className="mt-1 text-sm text-gray-800">{item.meta.join(" · ")}</p>
          {item.imagePages !== null && <p className="mt-1 text-sm">{item.imagePages}</p>}
          <div className="mt-3 flex flex-col gap-3">
            {item.fields.map((field) => (
              <FieldCard key={field.field} field={field} actions={actions} />
            ))}
          </div>
        </>
      )}
    </section>
  );
}

// ── The page ────────────────────────────────────────────────────────────────────────────────

const SIGNED_OUT: Readonly<Record<string, string>> = {
  not_signed_in: "You are not logged in. Open the one-time login link the owner gave you.",
  expired: "Your session has ended. Log in again: open a new one-time login link from the owner.",
  logged_out: "You have logged out. To log in again, open a new one-time login link from the owner.",
};

function Live({ view }: { view: DashboardView }) {
  return (
    <>
      {/* Always present, so assistive technology hears what is put in them (4.1.3). */}
      {/* Screen-reader only (zara's Z3): emptied when a count falls, so nothing stale is read;
          what is seen is the counts line below, which is never emptied by an unrelated fall. */}
      <div id="vp-urgent-live" aria-live="assertive" aria-atomic="true" className="sr-only">
        {/* Keyed by the announcement's number: each is a new node, as well as a new text. */}
        <span key={view.announcements.urgentSeq}>{view.phase === "ready" ? view.announcements.urgent : ""}</span>
      </div>
      <div id="vp-polite-live" role="status" aria-atomic="true" className="sr-only">
        {view.phase === "ready" ? view.announcements.polite : ""}
      </div>
    </>
  );
}

/** Outside the sections, so it is seen on the review page too (zara's Z1 and Z3). */
function QueueStatus({ status }: { status: QueueStatusView }) {
  return (
    <>
      {status.problem !== null && (
        // Keyed by its number: a member's own reload that fails again is said again; a poll that
        // fails again is not (the same node, the same text).
        <p key={status.problemSeq} id="vp-queue-problem" role="alert" className={`mt-3 ${ALERT}`}>
          {status.problem}
        </p>
      )}
      {status.counts !== null && (
        // Drawn as an alert for either count: an unscreened item reads "treat as a possible emergency".
        <p id="vp-queue-counts" className={`mt-3 ${ALERT} font-semibold`}>
          {status.counts}
        </p>
      )}
      {status.burst !== null && (
        // Ledger N5 (Q-N5-5 (a)): a flood is on, and nothing was dropped. Seen, not live: each
        // new urgent hand-off is still announced on its own.
        <p id="vp-queue-burst" className={`mt-3 ${ALERT}`}>
          {status.burst}
        </p>
      )}
    </>
  );
}

export function StaffView({ view, actions }: { view: DashboardView; actions: StaffActions }) {
  return (
    <div className="mx-auto max-w-6xl px-4 py-4 [overflow-wrap:anywhere]">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-400 pb-3">
        <h1 className="text-2xl font-semibold">Staff dashboard</h1>
        {view.phase === "ready" && view.me !== null && (
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-sm">
              <span className="font-semibold">{view.me.name}</span> · {view.me.role} ·{" "}
              <span className="font-mono">{view.me.business}</span>
            </p>
            <Button onClick={actions.logout} enabled={!view.loggingOut} id="vp-logout">
              {view.loggingOut ? "Logging out…" : "Log out"}
            </Button>
          </div>
        )}
      </header>
      <Live view={view} />
      {view.logoutError !== null && view.phase === "ready" && (
        <p role="alert" className={`mt-3 ${ALERT}`}>
          {view.logoutError}
        </p>
      )}
      {view.phase === "loading" && (
        <main className="mt-4">
          <p>Loading…</p>
        </main>
      )}
      {view.phase === "signed_out" && (
        <main className="mt-4">
          <p role="alert" className={ALERT} id="vp-signed-out" tabIndex={-1}>
            {SIGNED_OUT[view.signedOut ?? "not_signed_in"]}
          </p>
        </main>
      )}
      {view.phase === "unavailable" && (
        <main className="mt-4">
          {/* Keyed by its number: a member's own Try again that fails is said again; an automatic
              retry that fails again is not (the same node, the same text). */}
          <p key={view.startProblemSeq} id="vp-start-problem" role="alert" className={ALERT}>
            {view.startProblem}
          </p>
          <div className="mt-3">
            <Button primary onClick={actions.retryStart}>
              Try again
            </Button>
          </div>
        </main>
      )}
      {view.phase === "ready" && (
        <>
          <QueueStatus status={view.queueStatus} />
          <nav aria-label="Dashboard sections" className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              aria-current={view.section === "queue" ? "page" : undefined}
              onClick={() => actions.setSection("queue")}
              className={view.section === "queue" ? PRIMARY : SECONDARY}
            >
              Hand-offs
            </button>
            <button
              type="button"
              aria-current={view.section === "review" ? "page" : undefined}
              onClick={() => actions.setSection("review")}
              className={view.section === "review" ? PRIMARY : SECONDARY}
            >
              Extraction review
            </button>
            {view.metricsLink && (
              // A whole page load, not a client navigation: the API serves `staff/metrics.html`
              // only (no RSC payload), and the metrics page reads who is signed in itself.
              <a href={METRICS_PATH} className={SECONDARY}>
                {METRICS_WORDS.metricsLink}
              </a>
            )}
          </nav>
          <main className="mt-4">
            {view.section === "queue" ? (
              <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
                <Queue queue={view.queue} actions={actions} />
                {view.detail !== null && <Detail detail={view.detail} actions={actions} />}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
                <Review review={view.review} actions={actions} />
                {view.extraction !== null && <Extraction extraction={view.extraction} actions={actions} />}
              </div>
            )}
          </main>
        </>
      )}
    </div>
  );
}
