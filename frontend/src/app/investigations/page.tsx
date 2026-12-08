"use client";

import Link from "next/link";
import { useRequestController } from "@/lib/use-request-controller";
import { useSessionUser } from "@/lib/use-session";

import { useEffect, useState, type FormEvent } from "react";
import { API_BASE_URL, downloadExport, request } from "@/lib/api";

const endpoint = "/evidence-investigations";
const field = "w-full rounded-md border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm";
const muted = "text-sm text-zinc-400";
const card = "min-w-0 rounded-xl border border-zinc-800 bg-zinc-900 p-5";
const action = "rounded-md bg-teal-400 px-4 py-2 text-sm font-semibold text-zinc-950 disabled:opacity-50";

const labels: Record<string, string> = {
  conflicting_evidence: "Conflicting evidence",
  potential_contradiction: "Potential contradiction",
  potential_support: "Potential support",
  no_dated_evidence_in_period: "No dated evidence in period",
  insufficient_evidence: "Insufficient evidence",
  in_period: "In review period",
  out_of_period: "Outside review period",
  undated: "Undated",
  supports: "Supports claim",
  contradicts: "Contradicts claim",
  insufficient: "Insufficient to assess claim",
  irrelevant: "Irrelevant to claim",
  ambiguous: "Ambiguous evidence",
  scope_exception: "Scope or exception requires review",
  unassessed: "Not assessed",
  supported: "Supported",
  contradicted: "Contradicted",
  more_evidence_needed: "More evidence needed",
  assessed: "Semantic assessment completed",
  assessed_with_screening: "Semantic assessment completed after screening",
  not_requested: "Local retrieval only",
  unconfigured: "Model credentials unavailable",
  input_blocked: "Model input screened out",
  invalid_response: "Model response failed validation",
  provider_error: "Model provider unavailable",
  provider_unavailable: "Model capacity limit or cooldown",
  no_candidates: "No passages to assess",
};

type Document = { id: string; original_filename: string; version: number };
type Summary = { id: string; claim: string; finding: string; decision: string | null };
type Evidence = {
  candidate_id: number; document_name: string; start_line: number; end_line: number;
  start_column: number; observed_on: string | null; period: string; relation: string;
  quote: string; counter_signal: boolean; retrieval: string;
  verification?: string; verification_quote?: string;
  jurisdiction_mismatch?: { claim: string; evidence: string };
};
type Investigation = Summary & {
  reviewer: string | null; note: string | null;
  analysis: {
    period_start: string; period_end: string; evidence: Evidence[];
    sources: { id: string; name: string; sha256: string; observed_on: string | null; applicability?: string }[];
    trace: {
      sources_scanned: number; excerpts_scanned: number; matched: number; selected: number;
      model_status: string; model_calls: number; elapsed_ms: number;
      screened_excerpts?: number;
      scope_filtered?: number;
      verification_status?: string;
      provider_attempts?: { stage: string; provider: string; status: string }[];
      plan?: { action: string; candidate_ids: number[]; status: string }[];
    };
  };
};

function post(body: object): RequestInit {
  return { method: "POST", body: JSON.stringify(body) };
}

export default function InvestigationsPage() {
  const user = useSessionUser();
  const task = useRequestController();
  const [documents, setDocuments] = useState<Document[]>([]);
  const [history, setHistory] = useState<Summary[]>([]);
  const [report, setReport] = useState<Investigation | null>(null);
  const [claim, setClaim] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [sources, setSources] = useState<Record<string, { date: string; applicability: string }>>({});
  const [useModel, setUseModel] = useState(false);
  const [provider, setProvider] = useState("gemini");
  const [localModel, setLocalModel] = useState("qwen3.5:4b");
  const [adaptivePlan, setAdaptivePlan] = useState(false);
  const [verifyPolar, setVerifyPolar] = useState(false);
  const [decision, setDecision] = useState("more_evidence_needed");
  const [note, setNote] = useState("");
  const canReview = ["reviewer", "admin"].includes(user?.role ?? "");
  const [busy, setBusy] = useState(true);
  const [initialLoading, setInitialLoading] = useState(true);
  const [error, setError] = useState("");
  const selectedCount = Object.keys(sources).length;
  const analysis = report?.analysis;

  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    const params = new URLSearchParams(window.location.search);
    const followUp = params.get("follow_up");
    const selected = followUp || params.get("report");
    Promise.all([
      request<{ documents: Document[] }>("/documents", options),
      request<{ investigations: Summary[] }>(endpoint, options),
      selected ? request<Investigation>(endpoint + "/" + encodeURIComponent(selected), options) : null,
    ]).then(([library, saved, linked]) => {
      if (controller.signal.aborted) return;
      setDocuments(library.documents);
      setHistory(saved.investigations);
      if (linked) {
        if (followUp) setClaim(linked.claim);
        else setReport(linked);
      }
    }).catch((failure: Error) => {
      if (!controller.signal.aborted) setError(failure.message);
    }).finally(() => {
      if (!controller.signal.aborted) { setBusy(false); setInitialLoading(false); }
    });
    return () => controller.abort();
  }, []);

  function toggleSource(id: string) {
    setSources((previous) => {
      const next = { ...previous };
      if (id in next) delete next[id];
      else next[id] = { date: "", applicability: "unclassified" };
      return next;
    });
  }

  async function loadReport(path: string, options?: RequestInit) {
    const signal = task.start();
    setBusy(true);
    setError("");
    try {
      const result = await request<Investigation>(path, { ...options, signal });
      if (signal.aborted) return;
      setReport(result);
      setNote("");
      setDecision("more_evidence_needed");
      if (path === endpoint) setHistory((items) => [result, ...items].slice(0, 50));
      else if (options?.method === "POST") {
        setHistory((items) => items.map((item) => item.id === result.id ? result : item));
      }
    } catch (failure) {
      if (signal.aborted) return;
      setError(failure instanceof Error ? failure.message : "The investigation request failed.");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void loadReport(endpoint, post({
      claim, period_start: start, period_end: end, use_model: useModel, verify_polar: useModel && verifyPolar,
      provider, local_model: localModel, adaptive_plan: adaptivePlan,
      sources: Object.entries(sources).map(([document_id, source]) => ({
        document_id, observed_on: source.date || null, applicability: source.applicability,
      })),
    }));
  }

  return (
    <main className="mx-auto w-full max-w-7xl space-y-5 p-4 sm:p-8">
      <header>
        <h1 className="text-3xl font-semibold">Evidence investigations</h1>
        <p className={muted}>Test a claim against selected documents for a specific review period. These reports support reviewer decisions and control monitoring.</p>
        <p className={muted}>For exploratory, corpus-wide tool-driven research instead, use the <Link className="text-teal-300 underline" href="/agent">Evidence agent</Link>.</p>
      </header>
      {busy && <p role="status" className={muted}>Loading investigation…</p>}
      {busy && !initialLoading && <button type="button" className={action} onClick={() => { task.cancel(); setBusy(false); }}>Cancel waiting</button>}
      {error && <p role="alert" className="rounded-md border border-rose-800 p-3 text-rose-200">{error}</p>}
      <div className="grid gap-5 lg:grid-cols-[minmax(270px,1fr)_minmax(0,2fr)]">
        <div className="space-y-5">
          <form className={card + " space-y-4"} onSubmit={submit}>
            <h2 className="font-semibold">New investigation</h2>
            <label className="block space-y-1 text-sm">
              <span>Claim to test</span>
              <textarea className={field} required minLength={12} maxLength={700} rows={3}
                value={claim} onChange={(event) => setClaim(event.target.value)}
                placeholder="All terminated accounts were disabled within 24 hours." />
            </label>
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1 text-sm">Period start
                <input type="date" className={field} required value={start}
                  onChange={(event) => setStart(event.target.value)} />
              </label>
              <label className="space-y-1 text-sm">Period end
                <input type="date" className={field} required min={start} value={end}
                  onChange={(event) => setEnd(event.target.value)} />
              </label>
            </div>
            <fieldset className="space-y-2">
              <legend className="text-sm font-medium">Evidence documents ({selectedCount}/8)</legend>
              <p className={muted}>Use the date the evidence describes. Leave it blank if unknown.</p>
              <div className="max-h-64 space-y-2 overflow-auto">
                {documents.length === 0 && <p className={muted}>Upload documents first.</p>}
                {documents.map((document) => (
                  <div key={document.id} className="rounded-md border border-zinc-800 p-2">
                    <label className="flex items-start gap-2 break-all text-sm">
                      <input type="checkbox" checked={document.id in sources}
                        disabled={!(document.id in sources) && selectedCount === 8}
                        onChange={() => toggleSource(document.id)} />
                      {document.original_filename} · v{document.version}
                    </label>
                    {document.id in sources && (<>
                      <label className="mt-2 block text-xs text-zinc-400">Observation date
                        <input className={field} type="date" value={sources[document.id].date}
                          onChange={(event) => setSources({ ...sources, [document.id]: { ...sources[document.id], date: event.target.value } })} />
                      </label>
                      <label className="mt-2 block text-xs text-zinc-400">Applicability to this claim
                        <select className={field}
                          value={sources[document.id].applicability}
                          onChange={(event) => setSources({ ...sources, [document.id]: { ...sources[document.id], applicability: event.target.value } })}>
                          <option value="unclassified">Let investigation assess</option>
                          <option value="applicable">Applies to claim</option>
                          <option value="excluded">Outside scope or exception applies</option>
                          <option value="unconfirmed">Applicability unresolved</option>
                        </select>
                      </label>
                    </>)}
                  </div>
                ))}
              </div>
            </fieldset>
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" checked={useModel} onChange={(event) => setUseModel(event.target.checked)} />
              Assess the claim, dates and shortlisted excerpts with a model
            </label>
            {useModel && <>
              <label className="block text-sm">Model provider
                <select className={field} value={provider} onChange={(event) => setProvider(event.target.value)}>
                  <option value="gemini">Gemini (sends evidence externally)</option>
                  <option value="ollama">Local Ollama</option>
                  <option value="gemini_then_ollama">Gemini (external) with local fallback</option>
                </select>
              </label>
              {provider !== "gemini" && <label className="block text-sm">Local model
                <select className={field} value={localModel} onChange={(event) => setLocalModel(event.target.value)}>
                  <option value="qwen3.5:4b">Qwen 3.5 4B</option>
                  <option value="granite4.2:8b">Granite 4.2 8B</option>
                </select>
              </label>}
              <label className="flex items-start gap-2 text-sm">
                <input type="checkbox" checked={adaptivePlan} onChange={(event) => setAdaptivePlan(event.target.checked)} />
                Run a targeted follow-up when the first review is inconclusive or one-sided
              </label>
            </>}
            {useModel && <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" checked={verifyPolar} onChange={(event) => setVerifyPolar(event.target.checked)} />
              Require a second-pass matching excerpt (experimental)
            </label>}
            <button className={action} disabled={busy || !selectedCount}>Run and save investigation</button>
          </form>
          <section className={card + " space-y-2"}>
            <h2 className="font-semibold">Saved investigations</h2>
            {!history.length && <p className={muted}>No saved investigations.</p>}
            <ul className="max-h-96 space-y-1 overflow-auto">
              {history.map((item) => (
                <li key={item.id}>
                  <button type="button" disabled={busy} aria-current={report?.id === item.id ? "true" : undefined}
                    onClick={() => void loadReport(endpoint + "/" + item.id)}
                    className="w-full break-words rounded-md p-2 text-left text-sm hover:bg-zinc-800 aria-current:bg-zinc-800">
                    {item.claim}
                    <span className="block text-xs text-zinc-400">{labels[item.decision ?? item.finding]}</span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        </div>
        <section className={card + " space-y-4"} aria-busy={busy}>
          {!report || !analysis ? <p className={muted}>{busy ? "Working…" : "Run or open an investigation to inspect its evidence."}</p> : (
            <>
              <header className="space-y-1">
                <p className="text-sm font-semibold text-teal-300">{labels[report.finding]}</p>
                <h2 className="break-words text-xl font-semibold">{report.claim}</h2>
                <p className={muted}>{analysis.period_start} to {analysis.period_end}</p>
                <button type="button" className="text-sm text-teal-300 underline"
                  onClick={() => {
                    void downloadExport(`${API_BASE_URL}${endpoint}/${report.id}/export`, `investigation-${report.id}.json`)
                      .catch((failure: Error) => setError(failure.message));
                  }}>Export investigation JSON</button>
              </header>
              <details className="rounded-md border border-zinc-800 p-3 text-sm">
                <summary className="cursor-pointer">{labels[analysis.trace.model_status]} · {analysis.trace.selected} of {analysis.trace.matched} matches examined</summary>
                <p className={muted}>{analysis.trace.excerpts_scanned} excerpts scanned across {analysis.trace.sources_scanned} documents · {analysis.trace.model_calls} model calls · {analysis.trace.elapsed_ms} ms</p>
                {!!analysis.trace.screened_excerpts && <p className={muted}>{analysis.trace.screened_excerpts} excerpts excluded from model input.</p>}
                {!!analysis.trace.scope_filtered && <p className={muted}>{analysis.trace.scope_filtered} excerpts withheld by the applicability check.</p>}
                {analysis.trace.verification_status === "withheld" && <p className={muted}>Verification was unavailable. Proposed conclusions were withheld.</p>}
                {analysis.trace.plan && analysis.trace.plan.length > 0 && <ol className="mt-2 space-y-1">
                  {analysis.trace.plan.map((step, index) => <li className={muted} key={index}>
                    {step.action.replaceAll("_", " ")} · {step.status} · {step.candidate_ids.length} excerpts
                  </li>)}
                </ol>}
                {analysis.trace.provider_attempts?.map((attempt, index) => <p className={muted} key={index}>
                  {attempt.provider} · {attempt.stage.replaceAll("_", " ")} · {attempt.status}
                </p>)}
                <ul className="mt-2 space-y-1">
                  {analysis.sources.map((source) => <li key={source.id} className="break-all">
                    {source.name} · {source.observed_on ?? "Undated"}
                    {source.applicability && source.applicability !== "unclassified" && ` · Declared scope: ${source.applicability}`}<br />
                    <span className="text-xs text-zinc-400">SHA-256 {source.sha256}</span>
                  </li>)}
                </ul>
              </details>
              {analysis.evidence.length === 0 && <p className={muted}>No matching passages found in the selected documents.</p>}
              {analysis.evidence.map((row) => (
                <article key={row.candidate_id} className="space-y-2 rounded-md border border-zinc-800 p-3">
                  <p className="text-sm font-semibold">{labels[row.relation]} · {labels[row.period]}</p>
                  <p className={muted}>{row.document_name} · Lines {row.start_line}–{row.end_line}
                    {row.start_column > 1 && `, column ${row.start_column}`}
                    {row.observed_on && ` · ${row.observed_on}`}</p>
                  <blockquote className="whitespace-pre-wrap break-words border-l-2 border-teal-700 pl-3 text-sm">{row.quote}</blockquote>
                  {row.jurisdiction_mismatch && <p className="text-sm text-amber-300">
                    Explicit scope mismatch · Claim {row.jurisdiction_mismatch.claim} · Evidence {row.jurisdiction_mismatch.evidence}
                  </p>}
                  <p className="text-xs text-zinc-400">{row.retrieval === "exception_search" ? "Targeted exception search" : row.retrieval === "direct" ? "Direct match" : "Vocabulary expansion"}
                    {row.counter_signal && " · Exception or failure terms detected"}</p>
                  {row.verification_quote && <p className="text-sm text-zinc-300">
                    {row.verification === "scope_mismatch" ? "Scope evidence" : "Verification excerpt"} · {row.verification_quote}
                  </p>}
                  {row.verification === "withheld" && <p className="text-sm text-amber-300">The second pass did not confirm the proposed conclusion with a matching excerpt.</p>}
                </article>
              ))}
              {report.decision ? <div className="space-y-1 border-t border-zinc-800 pt-3">
                <p className="font-semibold">{labels[report.decision]} · {report.reviewer}</p>
                <p className="whitespace-pre-wrap break-words text-sm">{report.note}</p>
              </div> : canReview ? (
                <form className="space-y-3 border-t border-zinc-800 pt-3" onSubmit={(event) => {
                  event.preventDefault();
                  void loadReport(`${endpoint}/${report.id}/review`, post({ decision, note }));
                }}>
                  <h3 className="font-semibold">Reviewer decision</h3>
                  <label className="block text-sm">Disposition
                    <select className={field} value={decision} onChange={(event) => setDecision(event.target.value)}>
                      <option value="more_evidence_needed">More evidence needed</option>
                      <option value="supported">Supported</option>
                      <option value="contradicted">Contradicted</option>
                    </select>
                  </label>
                  <label className="block text-sm">Review note
                    <textarea className={field} value={note} required maxLength={2000}
                      onChange={(event) => setNote(event.target.value)} />
                  </label>
                  <button disabled={busy || !note.trim()} className={action}>Save reviewer decision</button>
                </form>
              ) : <p className={muted}>Awaiting reviewer decision.</p>}
            </>
          )}
        </section>
      </div>
    </main>
  );
}
