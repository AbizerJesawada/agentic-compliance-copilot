import { Page } from "@/components/ui";

export default function Loading() {
  return <Page><p role="status" aria-live="polite" className="text-sm text-zinc-400">Loading workspace…</p></Page>;
}
