import type { Metadata } from "next";

import { StaffRoot } from "@/staff/ui/StaffRoot.tsx";

/**
 * The staff dashboard (M8 PR 5; ADR 0019, D4 (a), D7 (a)): the hand-off queue and extraction
 * review for the signed-in member's business. Built only for the API's `ui_dir`
 * (`npm run build:ui`, `staff.html`), never for GitHub Pages. The API serves it at `/staff/` with
 * `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `connect-src 'self'` and COOP (PR 2b).
 */
export const metadata: Metadata = { title: "Staff dashboard" };

export default function StaffPage() {
  return <StaffRoot />;
}
