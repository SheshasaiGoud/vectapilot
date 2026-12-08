import type { Metadata } from "next";

import { METRICS_TITLE } from "@/staff/core/words.ts";
import { MetricsRoot } from "@/staff/ui/MetricsRoot.tsx";

/**
 * The staff metrics page (M9 PR 6; ADR 0020 decision 6, D9 (a), D20 (a)): a business's turn
 * counts, hand-offs, abstentions and server-side latency for a fixed window, read-only, for its
 * `admin` staff (a reviewer meets the refused state). Built only for the API's `ui_dir`
 * (`npm run build:ui`, `staff/metrics.html`), never for GitHub Pages. The API serves it at
 * `/staff/metrics` with the dashboard's headers (`frame-ancestors 'none'`, `connect-src 'self'`).
 * Its title is fixed: no window, count or name in it (S18).
 */
export const metadata: Metadata = { title: METRICS_TITLE };

export default function StaffMetricsPage() {
  return <MetricsRoot />;
}
