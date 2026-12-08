"use client";

import { useSessionUser } from "@/lib/use-session";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { API_BASE_URL, downloadExport, request } from "@/lib/api";

const path = "/control-monitors";
const field = "block w-full rounded border border-zinc-700 bg-zinc-950 p-2 text-sm";
const button = "rounded bg-teal-400 px-3 py-2 text-sm font-medium text-zinc-950 disabled:opacity-50";
type Investigation = { id: string; claim: string; decision: string | null };
type Impact = { id: string; before_name: string; after_name: string };
type Monitor = {
  id: string; control_name: string; claim: string; active_baseline_id: string;
  baseline_decision: string; impact_id: string | null; max_age_days: number; overdue: boolean;
  evidence_signals: { document_id: string; name: string; signals: string[] }[];
  forecast: { document_id: string; name: string; expires_on: string }[];
  cited_sources: { id: string; name: string }[];
  remediation: { id: string; plan: string; due_on: string; closed_at: string | null; note: string | null } | null;
};
type Simulation = { baseline_id: string; effective_on: string; introduced: Monitor["evidence_signals"] };

export default function ControlMonitoringPage() {
  const user = useSessionUser();
  const [queue, setQueue] = useState<{ alerts: { monitor_id: string; kind: string; subject: string; control_name: string }[]; next_scan: string | null; consecutive_failures: number } | null>(null);
  const [monitors, setMonitors] = useState<Monitor[]>([]);
  const [simulations, setSimulations] = useState<Record<string, Simulation>>({});
  const [reports, setReports] = useState<Investigation[]>([]);
  const [impacts, setImpacts] = useState<Impact[]>([]);
  const [offset, setOffset] = useState(0);
  const [horizon, setHorizon] = useState(30);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const allowed = user ? ["reviewer", "admin"].includes(user.role) : null;

  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    const options = { signal: controller.signal };
    let cancelled = false;
    Promise.resolve().then(async () => {
      if (cancelled) return;
      const [rows, evidence, changes, alerts] = await Promise.all([
        request<{ monitors: Monitor[] }>(path, options),
        request<{ investigations: Investigation[] }>("/evidence-investigations", options),
        request<{ reports: Impact[] }>("/change-impact", options),
        request<NonNullable<typeof queue>>(path + "/alerts", options),
      ]);
      if (cancelled) return;
      setMonitors(rows.monitors);
      setReports(evidence.investigations);
      setImpacts(changes.reports);
      setQueue(alerts);
    }).catch((failure: Error) => { if (!cancelled) setError(failure.message); });
    return () => { cancelled = true; controller.abort(); };
  }, [allowed]);

  async function refresh(nextOffset: number, nextHorizon = horizon) {
    const result = await request<{ monitors: Monitor[] }>(`${path}?offset=${nextOffset}&horizon_days=${nextHorizon}`);
    setMonitors(result.monitors);
    setOffset(nextOffset);
    setHorizon(nextHorizon);
  }

  async function act(work: () => Promise<void>) {
    setError("");
    setBusy(true);
    try { await work(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "Request failed."); }
    finally { setBusy(false); }
  }

  function submit(event: FormEvent<HTMLFormElement>, endpoint: string, payload: (form: FormData) => object) {
    event.preventDefault();
    const form = event.currentTarget;
    const body = payload(new FormData(form));
    void act(async () => {
      await request(endpoint, { method: "POST", body: JSON.stringify(body) });
      form.reset();
      await refresh(endpoint === path ? 0 : offset);
    });
  }

  return (
    <main className="mx-auto max-w-5xl space-y-6 p-5">
      <header>
        <h1 className="text-3xl font-semibold">Control monitoring</h1>
        <p className="mt-1 text-sm text-zinc-400">Track evidence freshness and verify remediation with a follow-up investigation.</p>
      </header>
      {error && <p role="alert" className="rounded border border-rose-800 p-3 text-rose-200">{error}</p>}
      {allowed === null ? <p><Link className="text-teal-300 underline" href="/login">Sign in</Link> to check reviewer access. Your session is restored automatically when available.</p> : !allowed ? <p role="status">Reviewer access is required. Contact your administrator if your role has changed.</p> : <>
        <section className="space-y-2 rounded-xl border border-zinc-800 bg-zinc-900 p-4">
          <h2 className="font-semibold">Background alerts</h2>
          <button className={button} disabled={busy} onClick={() => void act(async () => {
            setQueue(await request<NonNullable<typeof queue>>(path + "/alerts"));
          })}>Refresh alerts</button>
          {queue && <p className="text-sm text-zinc-400">{queue.next_scan ? `Scheduled scan: ${new Date(queue.next_scan).toLocaleString()}` : "No scan has run yet"}{queue.consecutive_failures > 0 ? " · Retrying after a scan error" : ""}</p>}
          <ul className="space-y-1 text-sm text-amber-300">
            {queue?.alerts.map((alert) => <li key={`${alert.monitor_id}/${alert.subject}/${alert.kind}`}>
              {alert.control_name} · {alert.kind.replaceAll("_", " ")}
            </li>)}
          </ul>
        </section>
        <form className="space-y-3 rounded-xl border border-zinc-800 bg-zinc-900 p-4" onSubmit={(event) => submit(event, path, (form) => ({
          control_name: form.get("control_name"), investigation_id: form.get("investigation_id"),
          impact_id: form.get("impact_id") || null, max_age_days: Number(form.get("max_age_days")),
        }))}>
          <h2 className="font-semibold">Monitor a reviewed investigation</h2>
          <label className="block text-sm">Control name<input name="control_name" className={field} required minLength={3} maxLength={160} /></label>
          <label className="block text-sm">Baseline investigation
            <select name="investigation_id" className={field} required defaultValue="">
              <option value="">Select a reviewed investigation</option>
              {reports.filter((report) => report.decision).map((report) => <option key={report.id} value={report.id}>{report.claim}</option>)}
            </select>
          </label>
          <label className="block text-sm">Related regulatory change
            <select name="impact_id" className={field}>
              <option value="">None</option>
              {impacts.map((impact) => <option key={impact.id} value={impact.id}>{impact.before_name} → {impact.after_name}</option>)}
            </select>
          </label>
          <label className="block text-sm">Maximum evidence age in days<input name="max_age_days" className={field} type="number" min={1} max={3650} defaultValue={90} required /></label>
          <button disabled={busy} className={button}>Create monitor</button>
        </form>
        <label className="flex flex-wrap items-center gap-2 text-sm">Forecast evidence expiry
          <select value={horizon} disabled={busy} className="rounded border border-zinc-700 bg-zinc-950 p-2"
            onChange={(event) => {
              const next = Number(event.target.value);
              void act(() => refresh(offset, next));
            }}>
            <option value={7}>Next 7 days</option><option value={30}>Next 30 days</option>
            <option value={90}>Next 90 days</option>
          </select>
        </label>
        {monitors.length === 0 && <p className="text-zinc-400">No monitors on this page.</p>}
        {monitors.map((monitor) => {
          const action = monitor.remediation;
          const simulation = simulations[monitor.id];
          const endpoint = `${path}/${monitor.id}/remediation`;
          return <section className="space-y-3 rounded-xl border border-zinc-800 bg-zinc-900 p-4" key={monitor.id}>
            <h2 className="text-lg font-semibold">{monitor.control_name}</h2>
            <button type="button" className="text-sm text-teal-300 underline" disabled={busy}
              onClick={() => void act(() => downloadExport(
                `${API_BASE_URL}${path}/${monitor.id}/audit-package`, `monitor-${monitor.id}.json`,
              ))}>Export audit package</button>
            <p className="break-words">{monitor.claim}</p>
            <p className="text-sm text-zinc-400">
              <Link className="underline" href={`/investigations?report=${encodeURIComponent(monitor.active_baseline_id)}`}>Current investigation</Link>
              {monitor.impact_id && <> · <Link className="underline" href={`/change-impact?report=${encodeURIComponent(monitor.impact_id)}`}>Regulatory change</Link></>}
              {" · "}{monitor.max_age_days}-day evidence window
            </p>
            {monitor.baseline_decision !== "supported" && <p className="text-sm text-amber-300">Baseline requires follow-up.</p>}
            <ul className="space-y-1 text-sm text-amber-300">
              {monitor.evidence_signals.map((signal) => <li key={signal.document_id}>{signal.name} · {signal.signals.join(", ").replaceAll("_", " ")}</li>)}
            </ul>
            {monitor.forecast.length > 0 && <ul className="space-y-1 text-sm text-zinc-300">
              {monitor.forecast.map((item) => <li key={item.document_id}>{item.name} becomes stale on {item.expires_on}</li>)}
            </ul>}
            <details>
              <summary className="cursor-pointer text-sm font-medium text-teal-300">Simulate an evidence policy change</summary>
              <form className="mt-2 space-y-2" onSubmit={(event) => {
                event.preventDefault();
                const form = new FormData(event.currentTarget);
                void act(async () => {
                  const result = await request<Simulation>(`${path}/${monitor.id}/simulate`, {
                    method: "POST",
                    body: JSON.stringify({
                      effective_on: form.get("effective_on"), max_age_days: Number(form.get("max_age_days")),
                      retire_document_ids: form.getAll("retired"),
                    }),
                  });
                  setSimulations((previous) => ({ ...previous, [monitor.id]: result }));
                });
              }}>
                <label className="block text-sm">Proposed effective date<input name="effective_on" type="date" required className={field} /></label>
                <label className="block text-sm">Proposed maximum evidence age in days
                  <input name="max_age_days" type="number" min={1} max={3650} defaultValue={monitor.max_age_days} required className={field} />
                </label>
                {monitor.cited_sources.length > 0 && <fieldset className="space-y-1 text-sm">
                  <legend>Evidence to retire in the simulation</legend>
                  {monitor.cited_sources.map((source) => <label className="flex items-center gap-2 break-all" key={source.id}>
                    <input type="checkbox" name="retired" value={source.id} /> {source.name}
                  </label>)}
                </fieldset>}
                <button type="submit" className={button} disabled={busy}>Run simulation</button>
              </form>
              {simulation?.baseline_id === monitor.active_baseline_id && <div role="status" className="mt-3 text-sm">
                <p>New evidence risks on {simulation.effective_on}</p>
                {simulation.introduced.length ? <ul className="text-amber-300">
                  {simulation.introduced.map((signal) => <li key={signal.document_id}>{signal.name} · {signal.signals.join(", ")}</li>)}
                </ul> : <p className="text-zinc-400">No additional evidence risks were found.</p>}
              </div>}
            </details>
            {action && <div className="space-y-1 text-sm">
              <p className="font-medium">{action.closed_at ? "Latest remediation verified" : monitor.overdue ? "Remediation overdue" : "Remediation open"} · Due {action.due_on}</p>
              <p className="whitespace-pre-wrap break-words">{action.plan}</p>
              {action.note && <p className="whitespace-pre-wrap break-words text-zinc-400">{action.note}</p>}
            </div>}
            {action && !action.closed_at ? <form className="space-y-2" onSubmit={(event) => submit(event, `${endpoint}/${action.id}/verify`, (form) => ({
              investigation_id: form.get("investigation_id"), note: form.get("note"),
            }))}>
              <Link className="text-sm text-teal-300 underline"
                href={`/investigations?follow_up=${encodeURIComponent(monitor.active_baseline_id)}`}>
                Start a follow-up investigation for this claim
              </Link>
              <label className="block text-sm">Verification investigation
                <select name="investigation_id" required defaultValue="" className={field}>
                  <option value="">Select a supported follow-up</option>
                  {reports.filter((report) => report.decision === "supported" && report.claim === monitor.claim && report.id !== monitor.active_baseline_id)
                    .map((report) => <option value={report.id} key={report.id}>{report.id.slice(0, 8)} · {report.claim}</option>)}
                </select>
              </label>
              <label className="block text-sm">Verification note<textarea name="note" className={field} required minLength={5} maxLength={2000} /></label>
              <button className={button} disabled={busy}>Verify remediation</button>
            </form> : <details>
              <summary className="cursor-pointer text-sm font-medium text-teal-300">Open remediation</summary>
              <form className="mt-2 space-y-2" onSubmit={(event) => submit(event, endpoint, (form) => ({ plan: form.get("plan"), due_on: form.get("due_on") }))}>
                <label className="block text-sm">Remediation plan<textarea name="plan" className={field} required minLength={5} maxLength={2000} /></label>
                <label className="block text-sm">Due date<input name="due_on" className={field} type="date" required /></label>
                <button className={button} disabled={busy}>Save remediation</button>
              </form>
            </details>}
          </section>;
        })}
        <div className="flex gap-3">
          {offset > 0 && <button className={button} disabled={busy} onClick={() => void act(() => refresh(offset - 25))}>Previous page</button>}
          {monitors.length === 25 && <button className={button} disabled={busy} onClick={() => void act(() => refresh(offset + 25))}>Next page</button>}
        </div>
      </>}
    </main>
  );
}
