"use client";
import { useState, type FormEvent } from "react";
import { useSessionUser } from "@/lib/use-session";
import { assurancePost, awareISO } from "@/lib/assurance-api";
import { buttonClass, Field, formString, inputClass, OperationStatus, Panel, PlainData, RecordsState, RecordSummary, TextField, useOperation, useRecords } from "./shared";

export default function LiveEvidenceTab() {
  const user = useSessionUser(), runs = useRecords("/live-evidence/runs"), op = useOperation();
  const [demo, setDemo] = useState(false);
  const allowed = !!user && ["reviewer", "admin"].includes(user.role);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const form = new FormData(event.currentTarget);
    void op.run(signal => {
      const period_start = awareISO(formString(form, "period_start")), period_end = awareISO(formString(form, "period_end"));
      if (period_start >= period_end) throw new Error("Period end must be after period start.");
      return assurancePost(`/live-evidence/${demo ? "import" : "collect"}`, { repository: formString(form, "repository"), branch: formString(form, "branch"), period_start, period_end, required_approvals: Number(form.get("required_approvals")), ...(demo ? { fixture: JSON.parse(formString(form, "fixture")) } : {}) }, signal);
    }, runs.refresh);
  }
  return <div className="space-y-6"><Panel title="Connect GitHub evidence"><p className="text-sm text-zinc-400">GitHub credentials are configured on the server only (COMPLIANCE_GITHUB_TOKEN). Never enter a token in this browser. Missing credentials or incomplete collection produce unknown, not a verified pass.</p>{!allowed && <p className="text-amber-200 text-sm">Only reviewers and admins can collect or import evidence.</p>}<form onSubmit={submit} className="grid gap-4 md:grid-cols-2"><TextField label="GitHub repository (owner/name)" name="repository" placeholder="organisation/service" pattern="[^/\s]+/[^/\s]+" /><TextField label="Branch" name="branch" defaultValue="main" /><TextField label="Period start (with timezone)" name="period_start" placeholder="2026-11-01T00:00:00Z" /><TextField label="Period end (with timezone)" name="period_end" placeholder="2026-12-01T00:00:00Z" /><TextField label="Required approvals" name="required_approvals" type="number" min="1" max="10" defaultValue="2" /><Field label="Evidence source"><select className={inputClass} value={demo ? "demo" : "live"} onChange={event => setDemo(event.target.value === "demo")}><option value="live">Collect from GitHub API</option><option value="demo">Demo / imported unverified fixture</option></select></Field>{demo && <Field label="Demo fixture JSON" hint="Paste the demo fixture supplied with the sample data. Synthetic imports are never verified live evidence."><textarea name="fixture" className={inputClass} required rows={7} /></Field>}<div><button className={buttonClass} disabled={op.busy || !allowed}>{demo ? "Import demo (unverified)" : "Collect live evidence"}</button></div></form><OperationStatus op={op} /></Panel><Panel title="Evidence runs"><RecordsState state={runs} />{runs.records.map(record => <article className="space-y-2 border-t border-zinc-700 pt-4" key={record.id}><RecordSummary record={record} /><p className={record.data.source_type === "imported_unverified" ? "text-amber-200" : "text-teal-200"}>{record.data.source_type === "imported_unverified" ? "Demo / imported unverified — not live verification" : "GitHub API collection — review completeness and unknown checks"}</p><PlainData value={record.data} /></article>)}</Panel></div>;
}
