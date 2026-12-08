"use client";
import { useEffect, useRef, useState } from "react";
import { fetchPublicRoom, fragmentCredentials } from "@/lib/assurance-api";

type PublicRoom = { label: string; items: { title: string; text: string; source_sha256: string }[] };
function safeRoom(value: unknown): PublicRoom {
  if (!value || typeof value !== "object") throw new Error("Invalid public room response.");
  const data = value as Record<string, unknown>;
  if (typeof data.label !== "string" || !Array.isArray(data.items)) throw new Error("Invalid public room response.");
  return { label: data.label, items: data.items.map(item => {
    if (!item || typeof item !== "object" || typeof item.title !== "string" || typeof item.text !== "string" || typeof item.source_sha256 !== "string") throw new Error("Invalid public evidence response.");
    return { title: item.title, text: item.text, source_sha256: item.source_sha256 };
  }) };
}
export default function PublicAuditorAccess() {
  const credentials = useRef<{ id: string; token: string } | null>(null), captured = useRef(false);
  const [room, setRoom] = useState<PublicRoom | null>(null), [error, setError] = useState(""), [loading, setLoading] = useState(true);
  const active = useRef<AbortController | null>(null);
  useEffect(() => {
    if (!captured.current) {
      captured.current = true;
      credentials.current = fragmentCredentials(window.location.hash);
      // Remove the secret before any network request. Queries are never used as credentials.
      window.history.replaceState(null, "", window.location.pathname);
    }
    const controller = new AbortController(); active.current = controller;
    const access = credentials.current;
    if (!access) { queueMicrotask(() => { if (!controller.signal.aborted) { setLoading(false); setError("Open a valid fragment-only access link. Query-string credentials are not accepted."); } }); return () => controller.abort(); }
    // Defer the request one task so React's development effect replay cannot consume two views.
    const timer = window.setTimeout(() => {
      void fetchPublicRoom(access.id, access.token, controller.signal).then(value => { if (!controller.signal.aborted) setRoom(safeRoom(value)); }).catch(() => { if (!controller.signal.aborted) setError("This auditor room is unavailable, expired, revoked, or invalid."); }).finally(() => { if (!controller.signal.aborted) { credentials.current = null; setLoading(false); } });
    }, 0);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, []);
  return <main className="mx-auto max-w-3xl space-y-5 px-5 py-10"><meta name="referrer" content="no-referrer" /><h1 className="text-2xl font-semibold">Auditor room</h1><p className="text-sm text-amber-200">Read-only, manually redacted evidence. Approval is not a guarantee that all sensitive information was removed. Access may expire or be revoked; do not redistribute copies.</p>{loading && <p role="status">Loading redacted evidence… <button className="underline" onClick={() => { active.current?.abort(); credentials.current = null; setLoading(false); setError("Access request cancelled. Reopen the original access link to retry."); }}>Cancel</button></p>}{error && <p role="alert" className="text-rose-300">{error}</p>}{room && <><p>{room.label}</p>{room.items.map((item, index) => <article className="space-y-3 rounded-xl border border-zinc-700 p-5" key={index}><h2 className="font-semibold">{item.title}</h2><pre className="whitespace-pre-wrap break-words text-sm leading-relaxed">{item.text}</pre><p className="break-all text-xs text-zinc-500">Source SHA-256: {item.source_sha256}</p></article>)}</>}</main>;
}
