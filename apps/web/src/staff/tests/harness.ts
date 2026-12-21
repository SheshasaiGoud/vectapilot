/**
 * Test doubles for the staff dashboard's unit tests (`npm run test:unit`): the widget's scripted
 * API, manual timers and `settle` (`src/widget/tests/harness.ts`), the fixtures in
 * `apps/web/fixtures/staff/`, and a dashboard under test. No network, no browser, $0.
 */

import { readFileSync } from "node:fs";

import { DashboardController } from "../core/controller.ts";
import type { DashboardState } from "../core/state.ts";
import { deriveView } from "../core/view.ts";
import type { DashboardView } from "../core/view.ts";
import { FakeApi, Held, ManualTimers, settle } from "../../widget/tests/harness.ts";
import type { FixtureCase, Reply } from "../../widget/tests/harness.ts";

export { FakeApi, Held, ManualTimers, settle };
export type { FixtureCase, Reply };

const cache = new Map<string, Record<string, FixtureCase>>();

/** Every case of `fixtures/staff/<file>.json`. */
export function allCases(file: string): Record<string, FixtureCase> {
  let cases = cache.get(file);
  if (cases === undefined) {
    const url = new URL(`../../../fixtures/staff/${file}.json`, import.meta.url);
    cases = (JSON.parse(readFileSync(url, "utf8")) as { cases: Record<string, FixtureCase> }).cases;
    cache.set(file, cases);
  }
  return cases;
}

/** `fixtures/staff/requests/<file>.json`: what the dashboard sends and types, checked against the
 * API's request models by the fixture guard (noah's and ananya's PR 5 reviews). */
export function requestFixture<T>(file: "bodies" | "texts"): T {
  const url = new URL(`../../../fixtures/staff/requests/${file}.json`, import.meta.url);
  return JSON.parse(readFileSync(url, "utf8")) as T;
}

export function fixture(file: string, name: string): FixtureCase {
  const found = allCases(file)[name];
  if (found === undefined) throw new Error(`no fixture ${file}:${name}`);
  return structuredClone(found);
}

/** A fixture's body, as a mutable record (to make a variant of it). */
export function body<T = Record<string, unknown>>(file: string, name: string): T {
  return fixture(file, name).body as T;
}

/** A queue page variant as the API would send it (ledger N5): after a test changes
 * `urgent_open`, `urgent_groups` and `urgent_recent` are kept within it, with at least one network
 * while any urgent hand-off is open (the parser refuses anything else, as the fixture guard
 * does). A variant that sets them itself, within those bounds, keeps its values. */
export function withBurstNumbers<T extends { urgent_open: number }>(value: T): T {
  const page = value as T & { urgent_groups: number; urgent_recent: number };
  page.urgent_groups = Math.min(Math.max(page.urgent_groups, page.urgent_open > 0 ? 1 : 0), page.urgent_open);
  page.urgent_recent = Math.min(page.urgent_recent, page.urgent_open);
  return value;
}

export const ME = "5b0e1c3a-7d2f-4e8a-9c61-0f3b2a4d5e6f";
export const H = (n: number) => `a1000000-0000-4000-8000-00000000000${n}`;
export const E1 = "e2000000-0000-4000-8000-000000000001";

export const ROUTE = {
  me: "GET /v1/staff/me",
  logout: "POST /v1/staff/logout",
  queue: (query = "") => `GET /v1/staff/handoffs${query}`,
  handoff: (id: string) => `GET /v1/staff/handoffs/${id}`,
  claim: (id: string) => `POST /v1/staff/handoffs/${id}/claim`,
  resolve: (id: string) => `POST /v1/staff/handoffs/${id}/resolve`,
  extractions: (query = "") => `GET /v1/staff/extractions${query}`,
  extraction: (id: string) => `GET /v1/staff/extractions/${id}`,
  decide: (id: string, field: string) => `POST /v1/staff/extractions/${id}/fields/${field}/decisions`,
} as const;

export interface Dashboard {
  controller: DashboardController;
  api: FakeApi;
  timers: ManualTimers;
  titles: string[];
  copied: string[];
  state(): DashboardState;
  view(): DashboardView;
}

/** A dashboard started against `api`: `me` and the queue's first page answered by default. */
export async function openDashboard(
  options: { api?: FakeApi; me?: Reply; queue?: Reply | null; copy?: (text: string) => Promise<boolean> } = {},
): Promise<Dashboard> {
  const api = options.api ?? new FakeApi();
  const timers = new ManualTimers();
  const titles: string[] = [];
  const copied: string[] = [];
  api.on(ROUTE.me, options.me ?? fixture("me", "reviewer"));
  if (options.queue !== null) api.on(ROUTE.queue(), options.queue ?? fixture("queue", "first-page"));
  const controller = new DashboardController({
    fetch: api.fetch,
    timers,
    setTitle: (title) => titles.push(title),
    copy:
      options.copy ??
      (async (text) => {
        copied.push(text);
        return true;
      }),
  });
  controller.start();
  await settle();
  return {
    controller,
    api,
    timers,
    titles,
    copied,
    state: () => controller.getSnapshot(),
    view: () => deriveView(controller.getSnapshot()),
  };
}

/** Runs `action` and lets every request it makes be answered. */
export async function act(action: () => unknown): Promise<void> {
  const done = action();
  await settle();
  if (done instanceof Promise) await done;
  await settle();
}

/** Every string anywhere in a value (to check that a text appears nowhere). */
export function allStrings(value: unknown): string[] {
  const found: string[] = [];
  const walk = (item: unknown): void => {
    if (typeof item === "string") found.push(item);
    else if (Array.isArray(item)) item.forEach(walk);
    else if (item !== null && typeof item === "object") Object.values(item as Record<string, unknown>).forEach(walk);
  };
  walk(value);
  return found;
}
