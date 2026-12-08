"use client";

/**
 * The staff metrics page's client root (M9 PR 6): creates the controller in the browser,
 * subscribes with `useSyncExternalStore`, and hands the derived view to `MetricsView`.
 * Prerendered at build time as the loading state (the server snapshot), which the first client
 * render matches; the controller starts in an effect (who is signed in, then the metrics).
 *
 * Keyboard focus (WCAG 2.4.3): the window `<select>` and "Refresh the metrics" stay on the page
 * while a read is in flight, so focus stays where it was. A control that goes away (Try again once
 * the page starts, Log out once signed out) hands focus to the sign-out notice or the page's
 * heading (`tabIndex={-1}`), never to the page itself.
 */

import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { MetricsController, initialMetricsState } from "../core/metrics.ts";
import type { MetricsState } from "../core/metrics.ts";
import { deriveMetricsView } from "../core/metrics-view.ts";
import { metricsDeps } from "./browser.ts";
import { MetricsView } from "./MetricsView.tsx";
import type { MetricsActions } from "./MetricsView.tsx";

const BOOT: MetricsState = initialMetricsState();
const bootSnapshot = () => BOOT;
const noSubscription = () => () => {};
const noop = () => {};

const NO_ACTIONS: MetricsActions = { setWindow: noop, refresh: noop, retryStart: noop, logout: noop };

function focusById(id: string): boolean {
  const element = document.getElementById(id);
  if (element === null) return false;
  element.focus();
  return document.activeElement === element;
}

export function MetricsRoot() {
  const [controller] = useState(() => (typeof window === "undefined" ? null : new MetricsController(metricsDeps())));
  const state = useSyncExternalStore(
    controller?.subscribe ?? noSubscription,
    controller?.getSnapshot ?? bootSnapshot,
    bootSnapshot,
  );
  const view = useMemo(() => deriveMetricsView(state), [state]);

  useEffect(() => {
    if (controller === null) return;
    controller.start();
    return () => controller.dispose();
  }, [controller]);

  // A focused control that went away: the sign-out notice, else the heading.
  const lastFocus = useRef<Element | null>(null);
  useEffect(() => {
    const remember = (event: FocusEvent) => {
      if (event.target instanceof Element) lastFocus.current = event.target;
    };
    document.addEventListener("focusin", remember);
    return () => document.removeEventListener("focusin", remember);
  }, []);
  useEffect(() => {
    const last = lastFocus.current;
    if (last === null || last.isConnected) return;
    const active = document.activeElement;
    if (active !== null && active !== document.body) return;
    for (const id of ["vp-signed-out", "vp-metrics-heading"]) {
      if (focusById(id)) return;
    }
  }, [view]);

  const actions = useMemo<MetricsActions>(
    () =>
      controller === null
        ? NO_ACTIONS
        : {
            setWindow: (span) => controller.setWindow(span),
            refresh: () => controller.refresh(),
            retryStart: () => controller.retryStart(),
            logout: () => void controller.logout(),
          },
    [controller],
  );

  return <MetricsView view={view} actions={actions} />;
}
