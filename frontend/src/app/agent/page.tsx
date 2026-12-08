"use client";

import Link from "next/link";
import { useRequestController } from "@/lib/use-request-controller";
import { useSessionUser } from "@/lib/use-session";

import { useEffect, useState, type FormEvent } from "react";
import {
  ArrowRight,
  Bot,
  CheckCircle2,
  Download,
  GitCompareArrows,
  LoaderCircle,
  Route,
  ShieldAlert,
  Wrench,
} from "lucide-react";
import {
  agentExportUrl,
  getAgentRun,
  investigate,
  listAgentRuns,
  reviewAgentRun,
  type AgentRun,
} from "@/lib/api";
import {
  Badge,
  Card,
  Empty,
  ErrorBanner,
  Field,
  Page,
  PageHeader,
  buttonGhost,
  buttonPrimary,
  cx,
  inputClass,
  muted,
  type Tone,
} from "@/components/ui";

const verdictTone: Record<AgentRun["verdict"], Tone> = {
  supported: "teal",
  contradicted: "rose",
  needs_review: "amber",
  insufficient_evidence: "neutral",
};

const verdictLabel: Record<AgentRun["verdict"], string> = {
  supported: "Supported by evidence",
  contradicted: "Contradicted by evidence",
  needs_review: "Needs human review",
  insufficient_evidence: "Insufficient evidence",
};

function Metric({ label, value, danger }: { label: string; value: number; danger?: boolean }) {
  return (
    <div>
      <div className="flex items-center justify-between text-xs">
        <span className="text-zinc-400">{label}</span>
        <span className={cx("tabular-nums", danger && value > 0.5 ? "text-rose-300" : "text-zinc-200")}>
          {(value * 100).toFixed(0)}%
        </span>
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-zinc-800">
        <div
          className={cx(
            "h-full rounded-full",
            danger && value > 0.5 ? "bg-rose-400" : "bg-teal-400",
          )}
          style={{ width: `${Math.min(100, Math.max(0, value * 100))}%` }}
        />
      </div>
    </div>
  );
}

export default function AgentPage() {
  const user = useSessionUser();
  const task = useRequestController();
  const [goal, setGoal] = useState("");
  const [compareBaseline, setCompareBaseline] = useState(false);
  const [maxSteps, setMaxSteps] = useState(8);
  const [runs, setRuns] = useState<AgentRun[]>([]);
  const [run, setRun] = useState<AgentRun | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [decision, setDecision] = useState<"accepted" | "changes_requested">("accepted");
  const [note, setNote] = useState("");
  const canReview = ["reviewer", "admin"].includes(user?.role ?? "");
  const result = run?.result;

  useEffect(() => {
    const controller = new AbortController();
    listAgentRuns(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setRuns(data.runs);
      })
      .catch((failure: Error) => {
        if (!controller.signal.aborted) setError(failure.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, []);

  async function start(event: FormEvent) {
    const signal = task.start();
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const created = await investigate(goal.trim(), compareBaseline, maxSteps, signal);
      if (signal.aborted) return;
      setRun(created);
      setRuns((items) => [created, ...items].slice(0, 50));
      setNote("");
    } catch (failure) {
      if (signal.aborted) return;
      setError(failure instanceof Error ? failure.message : "The agent run failed.");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  async function open(id: string) {
    const signal = task.start();
    setBusy(true);
    setError("");
    try {
      const selected = await getAgentRun(id, signal);
      if (signal.aborted) return;
      setRun(selected);
      setNote("");
    } catch (failure) {
      if (signal.aborted) return;
      setError(failure instanceof Error ? failure.message : "Could not open the run.");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  async function submitReview(event: FormEvent) {
    const signal = task.start();
    event.preventDefault();
    if (!run) return;
    setBusy(true);
    setError("");
    try {
      const updated = await reviewAgentRun(run.id, decision, note.trim(), signal);
      if (signal.aborted) return;
      setRun(updated);
      setRuns((items) => items.map((item) => (item.id === updated.id ? updated : item)));
    } catch (failure) {
      if (signal.aborted) return;
      setError(failure instanceof Error ? failure.message : "Review could not be saved.");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  return (
    <Page>
      <PageHeader
        eyebrow="Evidence agent"
        title="Autonomous evidence investigation"
        description="The agent plans sub-questions, selects tools, verifies passages, searches for exceptions when it finds a contradiction, and stops on sufficiency or budget. Every step is recorded."
        actions={
          run && (
            <a className={buttonGhost} href={agentExportUrl(run.id)} download>
              <Download size={14} /> Export run
            </a>
          )
        }
      />

      <p className={muted}>Use this agent for adaptive, corpus-wide exploration. For selected documents, dated evidence and a review-period decision, use <Link className="text-teal-300 underline" href="/investigations">Evidence investigations</Link>.</p>
      {busy && <button type="button" className={buttonGhost} onClick={() => { task.cancel(); setBusy(false); }}>Cancel waiting</button>}
      {busy && <p role="status" className={muted}>Waiting for the agent. Cancelling stops this request; server work may already have been saved. Check recent runs before retrying.</p>}
      {error && <ErrorBanner>{error}</ErrorBanner>}

      <div className="grid gap-6 lg:grid-cols-[minmax(280px,1fr)_minmax(0,2.2fr)]">
        <div className="space-y-6">
          <Card title="New investigation">
            <form className="space-y-4" onSubmit={start}>
              <Field
                label="Claim or question"
                hint="State one testable compliance claim. The agent will look for supporting and contradicting evidence."
              >
                <textarea
                  className={inputClass}
                  rows={4}
                  required
                  minLength={3}
                  maxLength={2000}
                  value={goal}
                  onChange={(event) => setGoal(event.target.value)}
                  placeholder="The controller notifies the supervisory authority within 72 hours of a personal data breach."
                />
              </Field>
              <Field label="Step budget" hint="Upper bound on tool calls.">
                <input
                  type="number"
                  className={inputClass}
                  min={1}
                  max={20}
                  value={maxSteps}
                  onChange={(event) => setMaxSteps(Number(event.target.value))}
                />
              </Field>
              <label className="flex items-start gap-2 text-sm text-zinc-400">
                <input type="checkbox" checked={compareBaseline} onChange={(event) => setCompareBaseline(event.target.checked)} />
                Compare with single-shot baseline (extra tool calls)
              </label>
              <button className={buttonPrimary + " w-full"} disabled={busy || goal.trim().length < 3}>
                {busy ? (
                  <>
                    <LoaderCircle size={15} className="animate-spin" /> Investigating…
                  </>
                ) : (
                  <>
                    <Bot size={15} /> Run agent
                  </>
                )}
              </button>
            </form>
          </Card>

          <Card title="Recent runs">
            {loading ? (
              <p className={muted}>Loading runs…</p>
            ) : runs.length === 0 ? (
              <Empty>No agent runs yet.</Empty>
            ) : (
              <ul className="max-h-96 space-y-1 overflow-auto">
                {runs.map((item) => (
                  <li key={item.id}>
                    <button
                      type="button"
                      disabled={busy}
                      aria-current={run?.id === item.id ? "true" : undefined}
                      onClick={() => void open(item.id)}
                      className="w-full rounded-md p-2 text-left hover:bg-zinc-800 aria-current:bg-zinc-800"
                    >
                      <span className="flex items-center justify-between gap-2">
                        <span className="min-w-0 truncate text-sm">{item.goal}</span>
                        <Badge tone={verdictTone[item.verdict]}>
                          {item.verdict.replaceAll("_", " ")}
                        </Badge>
                      </span>
                      <span className="mt-1 block text-xs text-zinc-500">
                        {item.steps} steps · {Math.round(item.elapsed_ms)} ms ·{" "}
                        {new Date(item.created_at).toLocaleString()}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>

        <div className="space-y-6">
          {!run || !result ? (
            <Card>
              <Empty>
                {busy ? "The agent is working…" : "Run the agent or open a previous run."}
              </Empty>
            </Card>
          ) : (
            <>
              <Card>
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="flex items-center gap-2 text-sm font-semibold">
                      {run.verdict === "contradicted" ? (
                        <ShieldAlert size={16} className="text-rose-300" />
                      ) : (
                        <CheckCircle2
                          size={16}
                          className={run.verdict === "supported" ? "text-teal-300" : "text-amber-300"}
                        />
                      )}
                      <span className={verdictTone[run.verdict] === "teal" ? "text-teal-300" : undefined}>
                        {verdictLabel[run.verdict]}
                      </span>
                    </p>
                    <h2 className="mt-2 break-words text-lg font-medium">{run.goal}</h2>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={verdictTone[run.verdict]}>{run.verdict}</Badge>
                    {run.requires_review && <Badge tone="amber">requires review</Badge>}
                    <Badge>{run.termination.replaceAll("_", " ")}</Badge>
                  </div>
                </div>

                <div className="mt-4 grid gap-3 sm:grid-cols-2">
                  <Metric label="Heuristic sufficiency (not probability)" value={result.sufficiency.score} />
                  <Metric label="Goal term coverage" value={result.sufficiency.coverage} />
                  <Metric label="Source diversity" value={result.sufficiency.source_diversity} />
                  <Metric label="Support" value={result.sufficiency.support} />
                  <Metric
                    label="Contradiction"
                    value={result.sufficiency.contradiction}
                    danger
                  />
                  <div className="text-xs text-zinc-500">
                    <p>{run.steps} tool calls · {Math.round(run.elapsed_ms)} ms</p>
                    <p>{result.evidence.length} unique passages · {result.sufficiency.verified_passages ?? "unknown"} verified</p>
                  </div>
                </div>
              </Card>

              {result.comparison && (
                <Card
                  title="Agent vs single-shot"
                  description="Same goal, one search plus one verification versus the adaptive loop."
                  actions={<GitCompareArrows size={16} className="text-zinc-500" />}
                >
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="rounded-lg border border-teal-800 bg-teal-950/30 p-3">
                      <p className="text-xs font-semibold uppercase tracking-wide text-teal-300">
                        Agent
                      </p>
                      <p className="mt-1 text-sm">{result.comparison.agent.verdict}</p>
                      <p className="text-xs text-zinc-400">
                        {result.comparison.agent.tool_calls} tool calls ·{" "}
                        {Math.round(result.comparison.agent.elapsed_ms)} ms
                      </p>
                    </div>
                    <div className="rounded-lg border border-zinc-800 p-3">
                      <p className="text-xs font-semibold uppercase tracking-wide text-zinc-400">
                        Single-shot baseline
                      </p>
                      <p className="mt-1 text-sm">{result.comparison.single_shot.verdict}</p>
                      <p className="text-xs text-zinc-400">
                        {result.comparison.single_shot.tool_calls} tool calls ·{" "}
                        {Math.round(result.comparison.single_shot.elapsed_ms)} ms · score{" "}
                        {(result.comparison.single_shot.sufficiency.score * 100).toFixed(0)}%
                      </p>
                    </div>
                  </div>
                </Card>
              )}

              <Card
                title="Reasoning trace"
                description="Plan, tool calls, and observations in order."
                actions={<Route size={16} className="text-zinc-500" />}
              >
                <ol className="mb-4 flex flex-wrap items-center gap-2 text-xs text-zinc-400">
                  {result.plan.map((step, index) => (
                    <li key={index} className="flex items-center gap-2">
                      {index > 0 && <ArrowRight size={12} className="text-zinc-600" />}
                      <span className="rounded-full border border-zinc-700 px-2 py-0.5">
                        {step}
                      </span>
                    </li>
                  ))}
                </ol>
                <ol className="space-y-2">
                  {result.trace.map((step) => (
                    <li
                      key={step.step}
                      className={cx(
                        "rounded-lg border p-3 text-sm",
                        step.ok ? "border-zinc-800" : "border-rose-900 bg-rose-950/20",
                      )}
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="grid size-6 place-items-center rounded-full bg-zinc-800 text-xs tabular-nums">
                          {step.step}
                        </span>
                        <Badge tone={step.tool === "verify" ? "violet" : "neutral"}>
                          <Wrench size={11} /> {step.tool}
                        </Badge>
                        <span className="text-xs text-zinc-500">
                          {Math.round(step.duration_ms)} ms
                        </span>
                      </div>
                      <p className="mt-1.5 break-words text-zinc-300">{step.summary}</p>
                      <p className="mt-1 break-all font-mono text-[11px] text-zinc-500">
                        {JSON.stringify(step.arguments)}
                      </p>
                    </li>
                  ))}
                </ol>
              </Card>

              <Card title="Evidence considered">
                {result.evidence.length === 0 ? (
                  <Empty>No passages were retained.</Empty>
                ) : (
                  <ul className="space-y-2">
                    {result.evidence.map((item, index) => (
                      <li key={item.id ?? index} className="rounded-lg border border-zinc-800 p-3">
                        <p className="text-xs text-zinc-500">
                          {item.metadata?.source_path ?? "unknown source"}
                          {item.metadata?.chunk_index != null &&
                            ` · chunk ${item.metadata.chunk_index}`}
                        </p>
                        <blockquote className="mt-1 border-l-2 border-teal-700 pl-3 text-sm text-zinc-300">
                          {item.text}
                        </blockquote>
                      </li>
                    ))}
                  </ul>
                )}
              </Card>

              <Card title="Review" description="Agent verdicts are advisory until reviewed.">
                {run.status !== "pending_review" ? (
                  <div className="space-y-1">
                    <p className="text-sm font-medium text-zinc-200">
                      {run.status.replaceAll("_", " ")} by {run.reviewer}
                    </p>
                    <p className="whitespace-pre-wrap break-words text-sm text-zinc-400">
                      {run.note}
                    </p>
                  </div>
                ) : canReview ? (
                  <form className="space-y-3" onSubmit={submitReview}>
                    <Field label="Decision">
                      <select
                        className={inputClass}
                        value={decision}
                        onChange={(event) =>
                          setDecision(event.target.value as typeof decision)
                        }
                      >
                        <option value="accepted">Accept</option>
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
                    <button className={buttonPrimary} disabled={busy || !note.trim()}>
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
