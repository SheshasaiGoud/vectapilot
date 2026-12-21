"use client";

/**
 * The staff dashboard's client root (M8 PR 5): creates the controller in the browser, subscribes
 * with `useSyncExternalStore`, and hands the derived view to `StaffView`. Prerendered at build
 * time as the loading state (the server snapshot), which the first client render matches; the
 * controller starts in an effect (it reads who is signed in, then the queue).
 *
 * Keyboard focus (WCAG 2.4.3): opening a hand-off or an extraction moves focus to its heading;
 * closing it returns focus to the row that opened it (a row in a listed network group included,
 * ledger N5), or to the hand-off's own row; a reload that shows a new version of the
 * open hand-off moves focus to its message; a control that goes away (Claim after a
 * claim, "Load more" once the last page is read, a row the queue no longer has) hands focus to its
 * section (`data-vp-focus-home`: the section, or its heading, each `tabIndex={-1}`), never to the
 * page. A move counts only when focus really landed (`focusById`), so a fallback that cannot take
 * focus is never taken for done (the pre-ship review).
 */

import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { DashboardController } from "../core/controller.ts";
import { initialState } from "../core/state.ts";
import type { DashboardState } from "../core/state.ts";
import { deriveView } from "../core/view.ts";
import { dashboardDeps } from "./browser.ts";
import { StaffView } from "./StaffView.tsx";
import type { StaffActions } from "./StaffView.tsx";

const BOOT: DashboardState = initialState();
const bootSnapshot = () => BOOT;
const noSubscription = () => () => {};
const noop = () => {};

const NO_ACTIONS: StaffActions = {
  logout: noop,
  retryStart: noop,
  setSection: noop,
  setStatusFilter: noop,
  setSystemFilter: noop,
  reloadQueue: noop,
  loadMore: noop,
  openHandoff: noop,
  toggleGroup: noop,
  groupMore: noop,
  closeHandoff: noop,
  reloadHandoff: noop,
  claim: noop,
  setLabel: noop,
  setReply: noop,
  resolve: noop,
  copyTraceId: noop,
  setReviewFilter: noop,
  reloadReview: noop,
  reviewMore: noop,
  openExtraction: noop,
  closeExtraction: noop,
  toggleCorrection: noop,
  setCorrection: noop,
  decide: noop,
};

/** Focuses the element with `id`; true only when focus is really there (an element that cannot
 * take focus, such as a heading without `tabIndex`, leaves it where it was). */
function focusById(id: string): boolean {
  const element = document.getElementById(id);
  if (element === null) return false;
  element.focus();
  if (document.activeElement !== element) return false;
  element.scrollIntoView({ block: "nearest" }); // never smooth (reduced motion)
  return true;
}

export function StaffRoot() {
  const [controller] = useState(() => (typeof window === "undefined" ? null : new DashboardController(dashboardDeps())));
  const state = useSyncExternalStore(
    controller?.subscribe ?? noSubscription,
    controller?.getSnapshot ?? bootSnapshot,
    bootSnapshot,
  );
  const view = useMemo(() => deriveView(state), [state]);

  useEffect(() => {
    if (controller === null) return;
    controller.start();
    return () => controller.dispose();
  }, [controller]);

  // Open → the heading; close → the row that opened it (its id is read when it is pressed: the
  // same hand-off can be a row on the page and in a listed group), else the hand-off's own row.
  const detailId = view.detail?.id ?? null;
  const lastDetail = useRef<string | null>(null);
  const opener = useRef<string | null>(null);
  useEffect(() => {
    const previous = lastDetail.current;
    lastDetail.current = detailId;
    if (detailId !== null && detailId !== previous) focusById("vp-detail-heading");
    else if (detailId === null && previous !== null) {
      const from = opener.current;
      opener.current = null;
      if (from === null || !focusById(from)) focusById(`vp-item-${previous}`);
    }
  }, [detailId]);

  // A reload that showed a new version of the open hand-off (409 `handoff_changed`, or "Reload
  // this hand-off"): focus the customer's message, so what changed is read first (zara's review).
  const changedSeq = view.detail?.changedSeq ?? 0;
  const lastChanged = useRef(0);
  useEffect(() => {
    const previous = lastChanged.current;
    lastChanged.current = changedSeq;
    if (changedSeq !== 0 && changedSeq !== previous && !focusById("vp-message")) focusById("vp-detail-heading");
  }, [changedSeq]);

  const extractionId = view.extraction?.id ?? null;
  const lastExtraction = useRef<string | null>(null);
  useEffect(() => {
    const previous = lastExtraction.current;
    lastExtraction.current = extractionId;
    if (extractionId !== null && extractionId !== previous) focusById("vp-extraction-heading");
    else if (extractionId === null && previous !== null) focusById(`vp-extraction-${previous}`);
  }, [extractionId]);

  // A focused control that went away: focus its section (or the sign-out notice), never the page.
  // Its section is read when focus arrives (`data-vp-focus-home`): once the control is gone, its
  // ancestors may be gone too.
  const lastFocus = useRef<{ element: Element; home: string | null } | null>(null);
  useEffect(() => {
    const remember = (event: FocusEvent) => {
      if (!(event.target instanceof Element)) return;
      const home = event.target.closest("[data-vp-focus-home]")?.getAttribute("data-vp-focus-home") ?? null;
      lastFocus.current = { element: event.target, home };
    };
    document.addEventListener("focusin", remember);
    return () => document.removeEventListener("focusin", remember);
  }, []);
  useEffect(() => {
    const last = lastFocus.current;
    if (last === null || last.element.isConnected) return;
    const active = document.activeElement;
    if (active !== null && active !== document.body) return;
    const homes = last.home === null ? [] : [last.home];
    for (const id of ["vp-signed-out", ...homes, "vp-detail", "vp-extraction", "vp-queue-heading", "vp-review-heading"]) {
      if (focusById(id)) return;
    }
  }, [view]);

  const actions = useMemo<StaffActions>(
    () =>
      controller === null
        ? NO_ACTIONS
        : {
            logout: () => void controller.logout(),
            retryStart: () => controller.retryStart(),
            setSection: (section) => controller.setSection(section),
            setStatusFilter: (status) => controller.setStatusFilter(status),
            setSystemFilter: (system) => controller.setSystemFilter(system),
            reloadQueue: () => controller.reloadQueue(),
            loadMore: () => controller.loadMore(),
            openHandoff: (id) => {
              const pressed = document.activeElement;
              opener.current = pressed instanceof HTMLElement && pressed.id !== "" ? pressed.id : null;
              controller.openHandoff(id);
            },
            toggleGroup: (anchor) => controller.toggleGroup(anchor),
            groupMore: (anchor) => controller.groupMore(anchor),
            closeHandoff: () => controller.closeHandoff(),
            reloadHandoff: () => controller.reloadHandoff(),
            claim: () => void controller.claim(),
            setLabel: (label) => controller.setLabel(label),
            setReply: (reply) => controller.setReply(reply),
            resolve: () => void controller.resolve(),
            copyTraceId: () => void controller.copyTraceId(),
            setReviewFilter: (status) => controller.setReviewFilter(status),
            reloadReview: () => controller.reloadReview(),
            reviewMore: () => controller.reviewMore(),
            openExtraction: (id) => controller.openExtraction(id),
            closeExtraction: () => controller.closeExtraction(),
            toggleCorrection: (field) => controller.toggleCorrection(field),
            setCorrection: (field, value) => controller.setCorrection(field, value),
            decide: (field, decision) => void controller.decide(field, decision),
          },
    [controller],
  );

  return <StaffView view={view} actions={actions} />;
}
