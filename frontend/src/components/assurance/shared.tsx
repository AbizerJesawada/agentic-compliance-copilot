"use client";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { request } from "@/lib/api";
import { assuranceList, type AssuranceRecord, type UploadedDocument } from "@/lib/assurance-api";

export const inputClass = "w-full rounded-lg border border-zinc-600 bg-zinc-950 p-2 text-sm text-zinc-100";
export const buttonClass = "rounded-lg border border-teal-700 bg-teal-950 px-3 py-2 text-sm text-teal-100 disabled:opacity-40";
export function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) { return <label className="block space-y-1 text-sm text-zinc-300"><span>{label}</span>{children}{hint && <span className="block text-xs text-zinc-400">{hint}</span>}</label>; }
export function TextField({ label, name, ...props }: { label: string; name: string } & React.InputHTMLAttributes<HTMLInputElement>) { return <Field label={label}><input name={name} className={inputClass} required {...props} /></Field>; }
export function Panel({ title, children }: { title: string; children: ReactNode }) { return <section className="space-y-4 rounded-xl border border-zinc-700 bg-zinc-900/50 p-5"><h2 className="text-xl font-semibold">{title}</h2>{children}</section>; }
function ReadableValue({ value, depth = 0 }: { value: unknown; depth?: number }) {
  if (value === null || value === undefined) return <span className="text-zinc-500">Not recorded</span>;
  if (typeof value !== "object") return <span className="whitespace-pre-wrap break-words">{String(value)}</span>;
  if (depth >= 5) return <pre className="whitespace-pre-wrap break-words">{JSON.stringify(value, null, 2)}</pre>;
  if (Array.isArray(value)) return value.length ? <ol className="space-y-3">{value.map((item, index) => <li className="border-l border-zinc-700 pl-3" key={index}><ReadableValue value={item} depth={depth + 1} /></li>)}</ol> : <span className="text-zinc-500">None recorded</span>;
  return <dl className="space-y-2">{Object.entries(value).map(([key, item]) => <div key={key} className="grid gap-1 sm:grid-cols-[10rem_1fr]"><dt className="font-medium capitalize text-zinc-400">{key.replaceAll("_", " ")}</dt><dd className="min-w-0"><ReadableValue value={item} depth={depth + 1} /></dd></div>)}</dl>;
}
export function PlainData({ value }: { value: unknown }) { return <div className="max-h-[32rem] overflow-auto rounded-lg bg-zinc-950 p-3 text-sm leading-relaxed text-zinc-300"><ReadableValue value={value} /></div>; }
export function RecordSummary({ record }: { record: AssuranceRecord }) { return <div><h3 className="font-medium">{String(record.data.title ?? record.data.name ?? record.kind)}</h3><p className="text-xs text-zinc-400">{record.id} · {record.owner} · revision {record.revision} · {String(record.data.status ?? "recorded")}</p></div>; }
export function useOperation() {
  const controller = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  useEffect(() => () => controller.current?.abort(), []);
  async function run<T>(operation: (signal: AbortSignal) => Promise<T>, success?: (value: T) => void) {
    controller.current?.abort(); const current = new AbortController(); controller.current = current;
    setBusy(true); setError(""); setNotice("");
    try { const result = await operation(current.signal); if (!current.signal.aborted) { success?.(result); setNotice("Saved. Refresh records to confirm the latest server state."); } }
    catch (failure) { if (!current.signal.aborted) setError(failure instanceof Error ? failure.message : "Request failed. Retry."); }
    finally { if (controller.current === current) setBusy(false); }
  }
  const cancel = () => { controller.current?.abort(); setBusy(false); setNotice("Request cancelled locally. A submitted change may already be saved; refresh before retrying."); };
  return { busy, error, notice, run, cancel };
}
export function OperationStatus({ op }: { op: ReturnType<typeof useOperation> }) { return <div aria-live="polite">{op.busy && <p role="status">Working… <button type="button" className="underline" onClick={op.cancel}>Cancel request</button></p>}{op.error && <p role="alert" className="text-rose-300">{op.error}</p>}{op.notice && <p className="text-sm text-zinc-400">{op.notice}</p>}</div>; }
export function useRecords(path: string, enabled = true) {
  const [records, setRecords] = useState<AssuranceRecord[]>([]), [loading, setLoading] = useState(true), [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);
  const refresh = useCallback(() => {
    active.current?.abort();
    if (!enabled) { setLoading(false); setRecords([]); setError(""); return; }
    const controller = new AbortController(); active.current = controller; setLoading(true); setError("");
    assuranceList(path, controller.signal).then(result => { if (!controller.signal.aborted) setRecords(result.records); }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "Could not load records."); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
  }, [path, enabled]);
  useEffect(() => { const timer = setTimeout(refresh, 0); return () => { clearTimeout(timer); active.current?.abort(); }; }, [refresh]);
  return { records, loading, error, refresh, cancel: () => { active.current?.abort(); setLoading(false); setError("Loading cancelled. Refresh to retry."); } };
}
export function RecordsState({ state }: { state: ReturnType<typeof useRecords> }) { return <div className="space-y-2"><button type="button" className={buttonClass} onClick={state.refresh}>Refresh records</button>{state.loading ? <p role="status">Loading records… <button className="underline" onClick={state.cancel}>Cancel loading</button></p> : state.error ? <p role="alert" className="text-rose-300">{state.error}</p> : !state.records.length && <p className="text-zinc-400">No records yet. Start with the guided form above.</p>}</div>; }
export function DocumentSelect({ name = "document_id", label = "Uploaded document", documents }: { name?: string; label?: string; documents: UploadedDocument[] }) { return <Field label={label} hint="Select an uploaded document ID. Source quotes remain private until explicitly redacted and published."><select className={inputClass} name={name} required defaultValue=""><option value="" disabled>Select a document</option>{documents.map(doc => <option value={doc.id} key={doc.id}>{doc.original_filename} ({doc.id})</option>)}</select>{!documents.length && <p className="text-xs text-amber-300">No uploaded documents available. Upload a document first.</p>}</Field>; }
export function useDocuments() {
  const [documents, setDocuments] = useState<UploadedDocument[]>([]), [error, setError] = useState("");
  useEffect(() => { const controller = new AbortController(); request<{ documents: UploadedDocument[] }>("/documents", { signal: controller.signal }).then(result => setDocuments(result.documents)).catch(() => { if (!controller.signal.aborted) setError("Could not load uploaded documents. Reload to retry."); }); return () => controller.abort(); }, []);
  return { documents, error };
}
export const formString = (form: FormData, name: string) => String(form.get(name) ?? "").trim();
export function ScopeFields({ label = "Scope" }: { label?: string }) {
  const [mode, setMode] = useState("named");
  return <div className="space-y-2"><Field label={`${label} type`}><select name="scope_mode" value={mode} className={inputClass} onChange={event => setMode(event.target.value)}><option value="named">Named scope</option><option value="repository">Exact GitHub repository and branch</option></select></Field>{mode === "named" ? <TextField label={label} name="scope" /> : <><TextField label="Scope repository (owner/name)" name="scope_repository" pattern="[^/\\s]+/[^/\\s]+" /><TextField label="Scope branch" name="scope_branch" defaultValue="main" /></>}</div>;
}
export function formScope(form: FormData) {
  return formString(form, "scope_mode") === "repository" ? { repository: formString(form, "scope_repository"), branch: formString(form, "scope_branch") } : formString(form, "scope");
}
