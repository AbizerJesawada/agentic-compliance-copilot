"use client";

import { useMemo, useSyncExternalStore } from "react";
import { getUserSnapshot, subscribeToUser, validateUser } from "./session";

// Identical null server/initial hydration snapshots; updates on login and across tabs.
export function useSessionUser() {
  const snapshot = useSyncExternalStore(subscribeToUser, getUserSnapshot, () => null);
  return useMemo(() => {
    try { return validateUser(JSON.parse(snapshot ?? "null")); }
    catch { return null; }
  }, [snapshot]);
}
