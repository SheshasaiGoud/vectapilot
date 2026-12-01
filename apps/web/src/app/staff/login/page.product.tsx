import type { Metadata } from "next";

import { LoginRoot } from "@/staff/ui/LoginRoot.tsx";

/**
 * The staff login page (M8 PR 5; D4 (a)): opened from the owner's one-time link
 * `/staff/login#b=<business_id>&t=<token>` (`staff/login.html`, served at `/staff/login`). It
 * reads the fragment, clears it from the address bar, logs in and goes to `/staff/`. Nothing to
 * type (WCAG 3.3.8).
 */
export const metadata: Metadata = { title: "Staff login" };

export default function StaffLoginPage() {
  return <LoginRoot />;
}
