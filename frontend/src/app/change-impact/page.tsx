"use client";

import { useSessionUser } from "@/lib/use-session";

import { useEffect, useState, type FormEvent } from "react";
import { GitCompareArrows, ClipboardCheck } from "lucide-react";
import { API_BASE_URL, apiFetch, errorDetail } from "@/lib/api";

type PolicyDocument = { id: string; original_filename: string; version: number };
type Passage = { quote: string; start_line: number; end_line: number };
type Evidence = Passage & { document_id: string; document_name: string; signal: string };
type Change = {
  kind: "added" | "modified" | "removed";
  before: Passage | null;
  after: Passage | null;
  evidence: Evidence[];
  omitted_evidence: number;
  retrieval_pass: "direct" | "expanded";
};
type Summary = { id: string; status: string; before_name: string; after_name: string; change_count: number };
type Report = {
  id: string;
  status: string;
  reviewer: string | null;
  note: string | null;
  analysis: { before: { name: string }; after: { name: string }; changes: Change[] };
};

async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await apiFetch(API_BASE_URL + path, options);
  if (!response.ok) throw new Error(await errorDetail(response, "Request failed."));
  return response.json() as Promise<T>;
}

function post(body: object): RequestInit {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

function Excerpt({ passage, title }: { passage: Passage; title: string }) {
  return (
    <div className="min-w-0 border-l border-zinc-700 pl-3">
      <p className="text-xs font-medium text-zinc-400">{title} · Lines {passage.start_line}–{passage.end_line}</p>
      <blockquote className="mt-1 whitespace-pre-wrap break-words text-sm text-zinc-200">{passage.quote}</blockquote>
    </div>
  );
}

export default function ChangeImpactPage() {
  const user = useSessionUser();
  const [documents, setDocuments] = useState<PolicyDocument[]>([]);
  const [history, setHistory] = useState<Summary[]>([]);
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const [policies, setPolicies] = useState<string[]>([]);
  const [report, setReport] = useState<Report | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const canReview = ["reviewer", "admin"].includes(user?.role ?? "");

  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    const selected = new URLSearchParams(window.location.search).get("report");
    Promise.all([
      api<{ documents: PolicyDocument[] }>("/documents", options),
      api<{ reports: Summary[] }>("/change-impact", options),
      selected ? api<Report>("/change-impact/" + encodeURIComponent(selected), options) : null,
    ]).then(([library, saved, linked]) => {
      if (controller.signal.aborted) return;
      setDocuments(library.documents);
      setHistory(saved.reports);
      if (linked) setReport(linked);
    }).catch((failure: Error) => {
      if (!controller.signal.aborted) setError(failure.message);
    }).finally(() => {
      if (!controller.signal.aborted) setBusy(false);
    });
    return () => controller.abort();
  }, []);

  const selectedPolicies = policies.filter((id) => id !== before && id !== after);

  async function run(task: () => Promise<Report>) {
    setBusy(true);
    setError("");
    try {
      setReport(await task());
      setNote("");
      const saved = await api<{ reports: Summary[] }>("/change-impact");
      setHistory(saved.reports);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void run(() => api("/change-impact", post({
      before_id: before, after_id: after, policy_ids: selectedPolicies,
    })));
  }

  return (
    <main className="mx-auto max-w-6xl px-4 py-8 sm:px-6">
      <h1 className="text-2xl font-semibold">Regulatory change impact</h1>
      <div className="mt-6 grid gap-8 lg:grid-cols-[minmax(260px,1fr)_minmax(0,2fr)]">
        <div className="min-w-0">
          <form onSubmit={submit} className="space-y-4 border-b border-zinc-800 pb-6">
            <label className="block text-sm">Previous version
              <select required value={before} onChange={(event) => setBefore(event.target.value)} className="mt-1 block w-full rounded border border-zinc-700 bg-zinc-900 p-2">
                <option value="">Select a document</option>
                {documents.filter((doc) => doc.id !== after).map((doc) => <option key={doc.id} value={doc.id}>{doc.original_filename} · v{doc.version}</option>)}
              </select>
            </label>
            <label className="block text-sm">Updated version
              <select required value={after} onChange={(event) => setAfter(event.target.value)} className="mt-1 block w-full rounded border border-zinc-700 bg-zinc-900 p-2">
                <option value="">Select a document</option>
                {documents.filter((doc) => doc.id !== before).map((doc) => <option key={doc.id} value={doc.id}>{doc.original_filename} · v{doc.version}</option>)}
              </select>
            </label>
            <fieldset>
              <legend className="text-sm">Internal policies ({selectedPolicies.length}/8)</legend>
              <div className="mt-2 max-h-52 space-y-2 overflow-auto">
                {documents.filter((doc) => doc.id !== before && doc.id !== after).map((doc) => (
                  <label key={doc.id} className="flex items-start gap-2 text-sm">
                    <input type="checkbox" checked={selectedPolicies.includes(doc.id)}
                      disabled={!selectedPolicies.includes(doc.id) && selectedPolicies.length >= 8}
                      onChange={(event) => setPolicies((ids) => event.target.checked ? [...new Set([...ids, doc.id])] : ids.filter((id) => id !== doc.id))} />
                    <span className="break-all">{doc.original_filename} · v{doc.version}</span>
                  </label>
                ))}
              </div>
            </fieldset>
            <button disabled={busy || !before || !after || !selectedPolicies.length} className="inline-flex min-h-10 items-center gap-2 rounded bg-teal-400 px-3 text-sm font-semibold text-zinc-950 disabled:opacity-50">
              <GitCompareArrows size={16} /> Analyze impact
            </button>
          </form>
          <h2 className="mt-5 text-sm font-semibold">Saved reports</h2>
          <ul className="mt-2 divide-y divide-zinc-800">
            {history.map((item) => (
              <li key={item.id}>
                <button disabled={busy} className="w-full break-words py-2 text-left text-sm hover:text-teal-300" onClick={() => void run(() => api("/change-impact/" + item.id))}>
                  {item.before_name} → {item.after_name}
                  <span className="block text-xs text-zinc-400">{item.change_count} changes · {item.status.replaceAll("_", " ")}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
        <section className="min-w-0" aria-busy={busy}>
          {error && <p role="alert" className="mb-4 text-sm text-rose-300">{error}</p>}
          {busy && <p role="status" className="mb-4 text-sm text-zinc-400">Working…</p>}
          {report && (
            <>
              <h2 className="break-words text-lg font-semibold">{report.analysis.before.name} → {report.analysis.after.name}</h2>
              <p className="mt-1 text-sm text-zinc-400">{report.status.replaceAll("_", " ")} · {report.analysis.changes.length} changes</p>
              {report.analysis.changes.length === 0 && <p className="mt-4 text-sm">No passage changes detected.</p>}
              <ol className="mt-4 divide-y divide-zinc-800 border-y border-zinc-800">
                {report.analysis.changes.map((change, index) => (
                  <li className="space-y-3 py-4" key={index}>
                    <h3 className="text-sm font-semibold capitalize">{change.kind} passage</h3>
                    <div className="grid gap-3 sm:grid-cols-2">
                      {change.before && <Excerpt passage={change.before} title="Previous version" />}
                      {change.after && <Excerpt passage={change.after} title="Updated version" />}
                    </div>
                    <div className="space-y-2">
                      {change.evidence.length === 0 && <p className="text-sm text-zinc-400">No matching passage in the selected policies.</p>}
                      {change.evidence.map((evidence) => (
                        <Excerpt key={evidence.document_id + ":" + evidence.start_line} passage={evidence}
                          title={evidence.document_name + (evidence.signal === "different_time_limit" ? " · Different time limit" : " · Related passage")} />
                      ))}
                      {change.omitted_evidence > 0 && <p className="text-xs text-zinc-400">{change.omitted_evidence} lower-ranked passages omitted</p>}
                      {change.retrieval_pass === "expanded" && <p className="text-xs text-zinc-400">Expanded policy search</p>}
                    </div>
                  </li>
                ))}
              </ol>
              {report.reviewer && <p className="mt-4 break-words text-sm"><strong>{report.reviewer}</strong> {report.note}</p>}
              {canReview && report.status === "pending_review" && (
                <div className="mt-5 space-y-2">
                  <label className="block text-sm">Reviewer note
                    <textarea value={note} maxLength={2000} onChange={(event) => setNote(event.target.value)} className="mt-1 block w-full rounded border border-zinc-700 bg-zinc-900 p-2" />
                  </label>
                  <div className="flex flex-wrap gap-2">
                    {(["reviewed", "changes_requested"] as const).map((decision) => (
                      <button type="button" disabled={busy || !note.trim()} key={decision}
                        onClick={() => void run(() => api("/change-impact/" + report.id + "/review", post({ decision, note })))}
                        className="inline-flex min-h-10 items-center gap-2 rounded border border-zinc-700 px-3 text-sm disabled:opacity-50">
                        <ClipboardCheck size={16} /> {decision === "reviewed" ? "Mark reviewed" : "Request changes"}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </main>
  );
}
