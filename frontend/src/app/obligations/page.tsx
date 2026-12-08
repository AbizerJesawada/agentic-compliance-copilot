"use client";

import { useSessionUser } from "@/lib/use-session";

import { useEffect, useMemo, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardList,
  Download,
  FileWarning,
  GitBranch,
  LoaderCircle,
  Search,
} from "lucide-react";
import {
  analyseObligations,
  getObligationReport,
  listObligationReports,
  obligationExportUrl,
  request,
  reviewObligationReport,
  type Obligation,
  type ObligationAnalysis,
  type ObligationEdge,
  type ObligationReportRecord,
} from "@/lib/api";
import {
  Badge,
  Card,
  Empty,
  ErrorBanner,
  Field,
  Page,
  PageHeader,
  Stat,
  buttonGhost,
  buttonPrimary,
  cx,
  inputClass,
  muted,
} from "@/components/ui";

type Document = { id: string; original_filename: string; version: number };

const modalityTone = {
  mandatory: "teal",
  prohibited: "rose",
  permissive: "violet",
  recommended: "neutral",
} as const;

const severityTone = { high: "rose", medium: "amber", low: "neutral" } as const;

const edgeTone = {
  dependency: "violet",
  exception: "amber",
  condition: "teal",
} as const;

const edgeLabel = {
  dependency: "depends on",
  exception: "narrowed by",
  condition: "triggered by",
} as const;

function download(url: string, filename: string) {
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
}

export default function ObligationsPage() {
  const user = useSessionUser();
  const [documents, setDocuments] = useState<Document[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [useNli, setUseNli] = useState(false);
  const [history, setHistory] = useState<ObligationReportRecord[]>([]);
  const [report, setReport] = useState<ObligationReportRecord | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [query, setQuery] = useState("");
  const [modality, setModality] = useState("all");
  const [reviewOnly, setReviewOnly] = useState(false);
  const [openObligation, setOpenObligation] = useState<string | null>(null);

  const [decision, setDecision] = useState<"accepted" | "changes_requested">("accepted");
  const [note, setNote] = useState("");
  const canReview = ["reviewer", "admin"].includes(user?.role ?? "");
  const analysis = report?.analysis;

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      request<{ documents: Document[] }>("/documents", { signal: controller.signal }),
      listObligationReports(controller.signal),
    ])
      .then(([library, saved]) => {
        if (controller.signal.aborted) return;
        setDocuments(library.documents);
        setHistory(saved.reports);
      })
      .catch((failure: Error) => {
        if (!controller.signal.aborted) setError(failure.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, []);

  function toggleDocument(id: string) {
    setSelected((previous) =>
      previous.includes(id)
        ? previous.filter((value) => value !== id)
        : previous.length >= 12
          ? previous
          : [...previous, id],
    );
  }

  async function run(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const created = await analyseObligations(selected, useNli);
      setReport(created);
      setHistory((items) => [created, ...items].slice(0, 50));
      setNote("");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Analysis failed.");
    } finally {
      setBusy(false);
    }
  }

  async function open(id: string) {
    setBusy(true);
    setError("");
    try {
      setReport(await getObligationReport(id));
      setNote("");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not open the report.");
    } finally {
      setBusy(false);
    }
  }

  async function submitReview(event: FormEvent) {
    event.preventDefault();
    if (!report) return;
    setBusy(true);
    setError("");
    try {
      const updated = await reviewObligationReport(report.id, decision, note.trim());
      setReport(updated);
      setHistory((items) => items.map((item) => (item.id === updated.id ? updated : item)));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Review could not be saved.");
    } finally {
      setBusy(false);
    }
  }

  const testsByObligation = useMemo(() => {
    const map = new Map<string, ObligationAnalysis["evidence_tests"][number]>();
    for (const test of analysis?.evidence_tests ?? []) {
      map.set(test.obligation_id, test);
    }
    return map;
  }, [analysis]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (analysis?.obligations ?? []).filter((obligation) => {
      if (reviewOnly && !obligation.needs_review) return false;
      if (modality !== "all" && obligation.modality !== modality) return false;
      if (!needle) return true;
      return [
        obligation.actor,
        obligation.action,
        obligation.object,
        obligation.quote,
        obligation.document_name,
      ]
        .filter(Boolean)
        .some((value) => String(value).toLowerCase().includes(needle));
    });
  }, [analysis, modality, query, reviewOnly]);

  const edgesByObligation = useMemo(() => {
    const map = new Map<string, ObligationEdge[]>();
    for (const edge of analysis?.edges ?? []) {
      const list = map.get(edge.source_id) ?? [];
      list.push(edge);
      map.set(edge.source_id, list);
    }
    return map;
  }, [analysis]);

  const summary = analysis?.summary;

  return (
    <Page>
      <PageHeader
        eyebrow="Obligation graph"
        title="Obligations and evidence tests"
        description="Extract typed obligations from your documents, surface conflicts between them, and compile the evidence tests an auditor would run."
        actions={
          report && (
            <>
              <button
                type="button"
                className={buttonGhost}
                onClick={() =>
                  download(
                    obligationExportUrl(report.id, "csv"),
                    `obligations-${report.id}.csv`,
                  )
                }
              >
                <Download size={14} /> CSV
              </button>
              <button
                type="button"
                className={buttonGhost}
                onClick={() =>
                  download(
                    obligationExportUrl(report.id, "json"),
                    `obligations-${report.id}.json`,
                  )
                }
              >
                <Download size={14} /> JSON
              </button>
            </>
          )
        }
      />

      {error && <ErrorBanner>{error}</ErrorBanner>}

      <div className="grid gap-6 lg:grid-cols-[minmax(280px,1fr)_minmax(0,2.4fr)]">
        <div className="space-y-6">
          <Card title="New analysis" description="Select up to 12 documents.">
            <form className="space-y-4" onSubmit={run}>
              <fieldset className="space-y-2">
                <legend className="text-sm font-medium text-zinc-300">
                  Documents ({selected.length}/12)
                </legend>
                {loading && <p className={muted}>Loading library…</p>}
                {!loading && documents.length === 0 && (
                  <Empty>Upload documents before running an analysis.</Empty>
                )}
                <div className="max-h-64 space-y-1 overflow-auto pr-1">
                  {documents.map((document) => (
                    <label
                      key={document.id}
                      className="flex cursor-pointer items-start gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-zinc-800/60"
                    >
                      <input
                        type="checkbox"
                        className="mt-1"
                        checked={selected.includes(document.id)}
                        disabled={!selected.includes(document.id) && selected.length >= 12}
                        onChange={() => toggleDocument(document.id)}
                      />
                      <span className="min-w-0 break-all">
                        {document.original_filename}
                        <span className="ml-1 text-xs text-zinc-500">
                          v{document.version}
                        </span>
                      </span>
                    </label>
                  ))}
                </div>
              </fieldset>

              <label className="flex items-start gap-2 text-sm text-zinc-300">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={useNli}
                  onChange={(event) => setUseNli(event.target.checked)}
                />
                <span>
                  Add NLI semantic conflict detection
                  <span className="block text-xs text-zinc-500">
                    Downloads a local cross-encoder on first use and is slower.
                  </span>
                </span>
              </label>

              <button
                type="submit"
                className={buttonPrimary + " w-full"}
                disabled={busy || selected.length === 0}
              >
                {busy ? (
                  <>
                    <LoaderCircle size={15} className="animate-spin" /> Analysing…
                  </>
                ) : (
                  <>
                    <ClipboardList size={15} /> Build obligation graph
                  </>
                )}
              </button>
            </form>
          </Card>

          <Card title="Saved reports">
            {history.length === 0 ? (
              <Empty>No reports yet.</Empty>
            ) : (
              <ul className="max-h-80 space-y-1 overflow-auto">
                {history.map((item) => (
                  <li key={item.id}>
                    <button
                      type="button"
                      disabled={busy}
                      aria-current={report?.id === item.id ? "true" : undefined}
                      onClick={() => void open(item.id)}
                      className="w-full rounded-md p-2 text-left text-sm hover:bg-zinc-800 aria-current:bg-zinc-800"
                    >
                      <span className="flex items-center justify-between gap-2">
                        <span className="truncate">
                          {item.document_count} document{item.document_count === 1 ? "" : "s"}
                        </span>
                        <Badge
                          tone={
                            item.status === "accepted"
                              ? "teal"
                              : item.status === "changes_requested"
                                ? "amber"
                                : "neutral"
                          }
                        >
                          {item.status.replaceAll("_", " ")}
                        </Badge>
                      </span>
                      <span className="mt-1 block text-xs text-zinc-500">
                        {new Date(item.created_at).toLocaleString()} ·{" "}
                        {item.obligation_count} obligations · {item.conflict_count} conflicts
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>

        <div className="space-y-6">
          {!analysis || !summary ? (
            <Card>
              <Empty>
                {busy
                  ? "Analysing documents…"
                  : "Run an analysis or open a saved report to inspect obligations."}
              </Empty>
            </Card>
          ) : (
            <>
              <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                <Stat label="Obligations" value={summary.obligation_count} tone="teal" />
                <Stat
                  label="Conflicts"
                  value={summary.conflict_count}
                  hint={`${summary.high_severity_conflict_count} high severity`}
                  tone={summary.high_severity_conflict_count ? "rose" : "neutral"}
                />
                <Stat
                  label="High-priority tests"
                  value={summary.high_priority_test_count}
                />
                <Stat
                  label="Needs review"
                  value={summary.needs_review_count}
                  tone={summary.needs_review_count ? "amber" : "neutral"}
                />
              </div>

              {summary.conflict_count > 0 && (
                <Card
                  title="Cross-document conflicts"
                  description="Obligations that disagree on deadlines, modality, or scope."
                >
                  <ul className="space-y-2">
                    {analysis.conflicts.map((conflict) => {
                      const left = analysis.obligations.find(
                        (item) => item.id === conflict.obligation_a,
                      );
                      const right = analysis.obligations.find(
                        (item) => item.id === conflict.obligation_b,
                      );
                      return (
                        <li
                          key={conflict.id}
                          className="rounded-lg border border-zinc-800 p-3"
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge tone={severityTone[conflict.severity]}>
                              {conflict.severity} severity
                            </Badge>
                            <Badge>{conflict.kind}</Badge>
                            <span className="text-xs text-zinc-500">
                              confidence {(conflict.confidence * 100).toFixed(0)}%
                            </span>
                          </div>
                          <p className="mt-2 text-sm text-zinc-300">
                            {conflict.explanation}
                          </p>
                          <div className="mt-2 grid gap-2 sm:grid-cols-2">
                            {[left, right].map((item, index) =>
                              item ? (
                                <blockquote
                                  key={item.id}
                                  className="rounded-md border-l-2 border-zinc-700 bg-zinc-950/50 p-2 text-xs text-zinc-400"
                                >
                                  <span className="mb-1 block font-medium text-zinc-500">
                                    {index === 0 ? "A" : "B"} · {item.document_name}
                                  </span>
                                  {item.quote}
                                </blockquote>
                              ) : null,
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </Card>
              )}

              {(analysis.edges?.length ?? 0) > 0 && (
                <Card
                  title="Obligation relationships"
                  description="Dependencies, exceptions, and conditions extracted with verbatim provenance."
                  actions={
                    <span className="text-xs text-zinc-500">
                      {analysis.edges.length} edge{analysis.edges.length === 1 ? "" : "s"}
                    </span>
                  }
                >
                  <ul className="space-y-2">
                    {analysis.edges.map((edge) => (
                      <li
                        key={edge.id}
                        className="rounded-lg border border-zinc-800 p-3"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge tone={edgeTone[edge.kind]}>
                            <GitBranch size={11} /> {edge.kind}
                          </Badge>
                          <span className="text-xs text-zinc-500">
                            {edgeLabel[edge.kind]} · confidence{" "}
                            {(edge.confidence * 100).toFixed(0)}%
                          </span>
                        </div>
                        <div className="mt-2 space-y-2">
                          <blockquote className="rounded-md border-l-2 border-zinc-600 bg-zinc-950/50 p-2 text-xs text-zinc-300">
                            <span className="mb-1 block font-medium text-zinc-500">
                              Obligation
                            </span>
                            {edge.source_quote}
                          </blockquote>
                          {edge.target_quote !== edge.source_quote && (
                            <blockquote className="rounded-md border-l-2 border-teal-700 bg-zinc-950/50 p-2 text-xs text-zinc-300">
                              <span className="mb-1 block font-medium text-zinc-500">
                                {edgeLabel[edge.kind]}
                              </span>
                              {edge.target_quote}
                            </blockquote>
                          )}
                        </div>
                        <p className="mt-2 text-xs text-zinc-400">{edge.rationale}</p>
                      </li>
                    ))}
                  </ul>
                </Card>
              )}

              <Card
                title="Obligation register"
                description={`${filtered.length} of ${analysis.obligations.length} obligations shown`}
                actions={
                  <div className="flex flex-wrap items-center gap-2">
                    <div className="relative">
                      <Search
                        size={14}
                        className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-zinc-500"
                      />
                      <input
                        className={inputClass + " w-48 pl-8"}
                        placeholder="Search obligations"
                        value={query}
                        onChange={(event) => setQuery(event.target.value)}
                      />
                    </div>
                    <select
                      className={inputClass + " w-36"}
                      value={modality}
                      onChange={(event) => setModality(event.target.value)}
                      aria-label="Filter by modality"
                    >
                      <option value="all">All modalities</option>
                      <option value="mandatory">Mandatory</option>
                      <option value="prohibited">Prohibited</option>
                      <option value="permissive">Permissive</option>
                      <option value="recommended">Recommended</option>
                    </select>
                    <label className="flex items-center gap-2 text-xs text-zinc-400">
                      <input
                        type="checkbox"
                        checked={reviewOnly}
                        onChange={(event) => setReviewOnly(event.target.checked)}
                      />
                      Needs review
                    </label>
                  </div>
                }
              >
                {filtered.length === 0 ? (
                  <Empty>No obligations match the current filters.</Empty>
                ) : (
                  <ul className="space-y-2">
                    {filtered.map((obligation) => (
                      <ObligationRow
                        key={obligation.id}
                        obligation={obligation}
                        test={testsByObligation.get(obligation.id)}
                        edges={edgesByObligation.get(obligation.id) ?? []}
                        open={openObligation === obligation.id}
                        onToggle={() =>
                          setOpenObligation((current) =>
                            current === obligation.id ? null : obligation.id,
                          )
                        }
                      />
                    ))}
                  </ul>
                )}
              </Card>

              <Card title="Review" description="Reviewer decisions are recorded in the audit trail.">
                {report?.status !== "pending_review" ? (
                  <div className="space-y-1">
                    <p className="flex items-center gap-2 text-sm font-medium text-zinc-200">
                      <CheckCircle2 size={15} className="text-teal-400" />
                      {report?.status.replaceAll("_", " ")} by {report?.reviewer}
                    </p>
                    <p className="whitespace-pre-wrap break-words text-sm text-zinc-400">
                      {report?.note}
                    </p>
                  </div>
                ) : canReview ? (
                  <form className="space-y-3" onSubmit={(event) => void submitReview(event)}>
                    <Field label="Decision">
                      <select
                        className={inputClass}
                        value={decision}
                        onChange={(event) =>
                          setDecision(event.target.value as typeof decision)
                        }
                      >
                        <option value="accepted">Accept report</option>
                        <option value="changes_requested">Request changes</option>
                      </select>
                    </Field>
                    <Field label="Review note">
                      <textarea
                        className={inputClass}
                        rows={3}
                        required
                        maxLength={2000}
                        value={note}
                        onChange={(event) => setNote(event.target.value)}
                      />
                    </Field>
                    <button
                      className={buttonPrimary}
                      disabled={busy || !note.trim()}
                    >
                      Save decision
                    </button>
                  </form>
                ) : (
                  <p className={muted}>Awaiting a reviewer decision.</p>
                )}
              </Card>
            </>
          )}
        </div>
      </div>
    </Page>
  );
}

function ObligationRow({
  obligation,
  test,
  edges,
  open,
  onToggle,
}: {
  obligation: Obligation;
  test?: ObligationAnalysis["evidence_tests"][number];
  edges: ObligationEdge[];
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <li className="rounded-lg border border-zinc-800">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="flex w-full flex-wrap items-start justify-between gap-2 p-3 text-left hover:bg-zinc-800/40"
      >
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-2">
            <Badge tone={modalityTone[obligation.modality]}>{obligation.modality}</Badge>
            {obligation.needs_review && (
              <Badge tone="amber">
                <FileWarning size={11} /> review
              </Badge>
            )}
            {test?.priority === "high" && (
              <Badge tone="rose">
                <AlertTriangle size={11} /> high priority test
              </Badge>
            )}
            <span className="text-xs text-zinc-500">
              {(obligation.confidence * 100).toFixed(0)}% confidence
            </span>
          </span>
          <span className="mt-1.5 block text-sm font-medium text-zinc-100">
            {obligation.actor ? `${obligation.actor} · ` : ""}
            {obligation.action}
            {obligation.object ? ` ${obligation.object}` : ""}
          </span>
          <span className="mt-0.5 block text-xs text-zinc-500">
            {obligation.document_name} · lines {obligation.start_line}–{obligation.end_line}
            {obligation.deadline ? ` · ${obligation.deadline}` : ""}
          </span>
        </span>
        <span
          className={cx(
            "text-xs text-zinc-500 transition",
            open && "rotate-180",
          )}
          aria-hidden
        >
          ▾
        </span>
      </button>

      {open && (
        <div className="space-y-3 border-t border-zinc-800 p-3 text-sm">
          <blockquote className="border-l-2 border-teal-700 pl-3 text-zinc-300">
            {obligation.quote}
          </blockquote>

          <dl className="grid gap-x-4 gap-y-1 text-xs sm:grid-cols-2">
            {(
              [
                ["Condition", obligation.condition],
                ["Exception", obligation.exception],
                ["Scope", obligation.scope],
                ["Deadline", obligation.deadline],
              ] as const
            )
              .filter(([, value]) => value)
              .map(([label, value]) => (
                <div key={label} className="flex gap-1">
                  <dt className="text-zinc-500">{label}:</dt>
                  <dd className="text-zinc-300">{value}</dd>
                </div>
              ))}
          </dl>

          {edges.length > 0 && (
            <div className="space-y-1.5">
              <p className="text-xs font-medium text-zinc-400">Graph edges</p>
              {edges.map((edge) => (
                <div
                  key={edge.id}
                  className="rounded-md border border-zinc-800 bg-zinc-950/50 p-2 text-xs"
                >
                  <span className="flex flex-wrap items-center gap-2">
                    <Badge tone={edgeTone[edge.kind]}>{edge.kind}</Badge>
                    <span className="text-zinc-500">
                      {edgeLabel[edge.kind]} · {(edge.confidence * 100).toFixed(0)}%
                    </span>
                  </span>
                  <p className="mt-1 text-zinc-300">{edge.target_quote}</p>
                </div>
              ))}
            </div>
          )}

          {test ? (
            <div className="rounded-md border border-zinc-800 bg-zinc-950/50 p-3">
              <p className="flex flex-wrap items-center gap-2 text-xs">
                <Badge tone={test.priority === "high" ? "rose" : "neutral"}>
                  {test.priority} priority
                </Badge>
                <Badge>{test.test_type.replaceAll("_", " ")}</Badge>
                {test.frequency && <span className="text-zinc-500">{test.frequency}</span>}
                {test.sample_size && (
                  <span className="text-zinc-500">sample {test.sample_size}</span>
                )}
              </p>
              <dl className="mt-2 space-y-1.5 text-xs">
                <div>
                  <dt className="font-medium text-zinc-400">Procedure</dt>
                  <dd className="text-zinc-300">{test.procedure}</dd>
                </div>
                <div>
                  <dt className="font-medium text-zinc-400">Evidence to request</dt>
                  <dd className="text-zinc-300">{test.evidence_request}</dd>
                </div>
                <div>
                  <dt className="font-medium text-zinc-400">Acceptance criteria</dt>
                  <dd className="text-zinc-300">{test.acceptance_criteria}</dd>
                </div>
              </dl>
            </div>
          ) : (
            <p className={muted}>No evidence test compiled for this obligation.</p>
          )}
        </div>
      )}
    </li>
  );
}
