"use client";

/**
 * The staff login page's client root (M8 PR 5): creates the login controller in the browser and
 * starts it in an effect (it reads and clears the fragment, then logs in). Prerendered at build
 * time as "Opening your login link…" (the server snapshot), which the first client render matches.
 */

import { useEffect, useState, useSyncExternalStore } from "react";

import { LoginController } from "../core/login.ts";
import type { LoginState } from "../core/login.ts";
import { loginDeps } from "./browser.ts";
import { LoginView } from "./LoginView.tsx";

const BOOT: LoginState = { phase: "starting", businessId: null };
const bootSnapshot = () => BOOT;
const noSubscription = () => () => {};

export function LoginRoot() {
  const [controller] = useState(() => (typeof window === "undefined" ? null : new LoginController(loginDeps())));
  const state = useSyncExternalStore(
    controller?.subscribe ?? noSubscription,
    controller?.getSnapshot ?? bootSnapshot,
    bootSnapshot,
  );
  useEffect(() => {
    if (controller === null) return;
    controller.start();
    return () => controller.dispose();
  }, [controller]);
  return <LoginView state={state} retry={() => controller?.retry()} />;
}
