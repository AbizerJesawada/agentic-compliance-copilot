"use client";

import { useCallback, useEffect, useState } from "react";
import { CircleAlert, CircleCheck, LoaderCircle, WifiOff } from "lucide-react";
import { getHealth, getReadiness } from "@/lib/api";
import { cx } from "@/components/ui";

type State =
  | { kind: "checking" }
  | { kind: "connected"; version: string; environment: string }
  | { kind: "degraded"; detail: string }
  | { kind: "offline" };

export function HealthStatus() {
  const [state, setState] = useState<State>({ kind: "checking" });

  const check = useCallback(async (signal?: AbortSignal) => {
    try {
      const [health, ready] = await Promise.all([
        getHealth(signal),
        getReadiness(signal).catch(() => null),
      ]);
      if (signal?.aborted) return;
      if (!ready) {
        setState({ kind: "degraded", detail: "Workspace storage unavailable" });
        return;
      }
      setState({
        kind: "connected",
        version: health.version,
        environment: ready.environment,
      });
    } catch {
      if (!signal?.aborted) setState({ kind: "offline" });
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => void check(controller.signal), 0);
    const interval = window.setInterval(
      () => void check(controller.signal),
      30_000,
    );
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.clearInterval(interval);
    };
  }, [check]);

  const styles: Record<State["kind"], string> = {
    checking: "text-zinc-400",
    connected: "text-teal-300",
    degraded: "text-amber-300",
    offline: "text-rose-300",
  };

  const label =
    state.kind === "checking"
      ? "Checking backend"
      : state.kind === "connected"
        ? `Backend ${state.version} · ${state.environment}`
        : state.kind === "degraded"
          ? state.detail
          : "Backend offline";

  return (
    <button
      type="button"
      onClick={() => void check()}
      title="Re-check backend health"
      aria-live="polite"
      className={cx(
        "flex items-center gap-2 rounded-full border border-zinc-800 px-3 py-1 text-xs transition hover:bg-zinc-800/60",
        styles[state.kind],
      )}
    >
      {state.kind === "checking" && <LoaderCircle size={13} className="animate-spin" />}
      {state.kind === "connected" && <CircleCheck size={13} />}
      {state.kind === "degraded" && <CircleAlert size={13} />}
      {state.kind === "offline" && <WifiOff size={13} />}
      <span className="max-w-56 truncate">{label}</span>
    </button>
  );
}
