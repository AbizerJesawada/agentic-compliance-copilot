import { API_BASE_URL, request } from "./api";
import type { StoredUser } from "./session";

export type AssuranceRecord<T = Record<string, unknown>> = {
  id: string; kind: string; owner: string; created_at: string; updated_at: string;
  revision: number; data: T;
};
export type RecordList<T = Record<string, unknown>> = { records: AssuranceRecord<T>[] };
export type UploadedDocument = { id: string; original_filename: string };
export type AssuranceScope = string | { repository: string; branch: string };
export type EvidenceCheck = { control_key: string; status: "pass" | "fail" | "unknown"; explanation: string; evidence_ids: string[] };
export type LiveEvidenceData = { scope: { repository: string; branch: string }; source_type: "github_api" | "imported_unverified"; coverage_complete: boolean; checks: EvidenceCheck[]; evidence: Record<string, unknown>[]; errors: string[] };
export type ExceptionDraft = { control_key: string; scope: AssuranceScope; reason: string; compensating_control: string; source_document_id: string; source_quote: string; valid_from: string; expires_on: string; renews_exception_id?: string };
export type ReplayRequest = { as_of: string; known_at?: string; scope: AssuranceScope };
export type AuditPreviewItem = { document_id: string; original_text: string; redacted_text: string; source_sha256: string; redactions: string[]; email_suggestions: string[] };
export type AuditRoomData = { status: "draft" | "published" | "revoked"; items: AuditPreviewItem[]; expires_at?: string; max_views?: number };
export type VendorEvaluationData = { checks: Record<string, unknown>[]; rows: Record<string, unknown>[]; totals: Record<string, unknown>; period: Record<string, unknown>; scope: string; source: Record<string, unknown>; provenance: "imported_unverified" };
export type VendorPromise = { vendor_name: string; title: string; metric: "response_hours" | "resolution_hours" | "delivery_date"; threshold_hours?: number; due_at?: string; scope: string; contract_document_id: string; contract_quote: string; status?: string };
export const recordPath = (base: string, id: string) => `${base}/${encodeURIComponent(id)}`;
export function canReview(user: StoredUser | null, record: AssuranceRecord) {
  return !!user && ["reviewer", "admin"].includes(user.role) && user.username !== record.owner;
}
export function awareISO(value: string): string {
  const calendar = value.slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/.test(value) || !Number.isFinite(Date.parse(value)) || new Date(`${calendar}T00:00:00Z`).toISOString().slice(0, 10) !== calendar) {
    throw new Error("Enter a timestamp with an explicit timezone, for example 2026-12-01T09:00:00Z.");
  }
  return new Date(value).toISOString();
}
export function dateRange(start: string, end: string) {
  const valid = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
  if (!valid(start) || !valid(end) || start > end) throw new Error("Choose a valid period with the end on or after the start.");
  return { period_start: start, period_end: end };
}
export function vendorPayload(fields: VendorPromise): VendorPromise {
  const { vendor_name, title, metric, scope, contract_document_id, contract_quote } = fields;
  if (![vendor_name, title, scope, contract_document_id, contract_quote].every(v => v.trim())) throw new Error("Complete the vendor, promise, scope and contract source.");
  const base = { vendor_name, title, metric, scope, contract_document_id, contract_quote };
  if (metric === "delivery_date") return { ...base, due_at: awareISO(fields.due_at ?? "") };
  if (!["response_hours", "resolution_hours"].includes(metric) || !Number.isFinite(fields.threshold_hours) || (fields.threshold_hours ?? 0) <= 0) throw new Error("Set a positive threshold in hours.");
  return { ...base, threshold_hours: fields.threshold_hours };
}
// Never present a source aggregate's raw verdict as the replay day's normalized result.
export function replayDisplayData(data: Record<string, unknown>): Record<string, unknown> {
  const sources = Array.isArray(data.source_states) ? data.source_states : [];
  return { ...data, source_states: sources.map(value => {
    if (!value || typeof value !== "object") return { state: "unknown" };
    const source = value as Record<string, unknown>;
    const result: Record<string, unknown> = {};
    for (const key of ["id", "kind", "revision", "recorded_at", "state", "reason", "checks", "projection_as_of", "data_semantics"]) {
      if (source[key] !== undefined) result[key] = source[key];
    }
    if (!result.state) result.state = "unknown";
    const original = source.data && typeof source.data === "object" ? source.data as Record<string, unknown> : {};
    result.original_source_period_not_day_verdict = { period_start: original.period_start, period_end: original.period_end, period: original.period, source_type: original.source_type };
    return result;
  }) };
}
export const assuranceList = (path: string, signal?: AbortSignal) => request<RecordList>(path, { signal });
export const assurancePost = <T = AssuranceRecord>(path: string, data: unknown, signal?: AbortSignal) => request<T>(path, { method: "POST", body: JSON.stringify(data), signal });
export function fragmentCredentials(fragment: string): { id: string; token: string } | null {
  const values = new URLSearchParams(fragment.replace(/^#/, ""));
  const id = values.get("id"), token = values.get("token");
  return id && token && values.getAll("id").length === 1 && values.getAll("token").length === 1 ? { id, token } : null;
}
// Public access deliberately bypasses apiFetch: it strips Authorization and attaches cookies.
export async function fetchPublicRoom(id: string, token: string, signal?: AbortSignal): Promise<unknown> {
  const response = await fetch(`${API_BASE_URL}/auditor-room/public/${encodeURIComponent(id)}`, {
    headers: { Authorization: `Bearer ${token}` }, credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer", signal,
  });
  if (!response.ok) throw new Error("This auditor room is unavailable, expired, or revoked.");
  return response.json();
}
