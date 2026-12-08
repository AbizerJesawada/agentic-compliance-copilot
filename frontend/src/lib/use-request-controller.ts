"use client";

import { useEffect, useRef } from "react";

// Latest request wins, and navigation aborts outstanding network work.
export function useRequestController() {
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  return {
    start() {
      active.current?.abort();
      const controller = new AbortController();
      active.current = controller;
      return controller.signal;
    },
    cancel() { active.current?.abort(); },
  };
}
