export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000";

import { getSessionRevision, setStoredUser } from "./session";
export { getStoredUser } from "./session";

export type ApiRequestOptions = RequestInit & { timeoutMs?: number };

// Reverse proxies may expose the API under /api. Session handling must compare
// resource paths, not the deployment prefix (otherwise /me can redirect itself).
export function apiResourcePath(url: string, base = API_BASE_URL): string {
  const root = new URL(base);
  const resolved = new URL(url, root);
  const prefix = root.pathname.replace(/\/+$/, "");
  return resolved.origin === root.origin && prefix
    && (resolved.pathname === prefix || resolved.pathname.startsWith(`${prefix}/`))
    ? resolved.pathname.slice(prefix.length) || "/"
    : resolved.pathname;
}

export async function apiFetch(url: string, options: ApiRequestOptions = {}): Promise<Response> {
  const sessionRevision = getSessionRevision();
  const { timeoutMs = 120_000, signal, ...init } = options;
  const timeout = AbortSignal.timeout(timeoutMs);
  const combined = signal ? AbortSignal.any([signal, timeout]) : timeout;
  const headers = new Headers(init.headers);
  // Browser sessions use HttpOnly cookies, never a JavaScript-readable bearer.
  headers.delete("Authorization");
  const response = await fetch(url, { ...init, headers, credentials: "include", signal: combined });
  const path = apiResourcePath(url);
  if (response.status === 401 && path !== "/documents/auth/login" && sessionRevision === getSessionRevision()) {
    setStoredUser(null);
    if (typeof window !== "undefined" && !["/documents/auth/me", "/documents/auth/logout", "/health", "/ready"].includes(path)
      && window.location.pathname !== "/login") window.location.replace("/login");
  }
  return response;
}

export async function downloadExport(url: string, filename: string): Promise<void> {
  const response = await apiFetch(url);
  if (!response.ok) throw new Error("Could not download the export.");
  const objectUrl = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

export async function request<T>(path: string, options?: ApiRequestOptions): Promise<T> {
  const headers = new Headers(options?.headers);
  if (!(options?.body instanceof FormData) && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const response = await apiFetch(`${API_BASE_URL}${path}`, { ...options, headers });
  if (!response.ok) {
    throw new Error(await errorDetail(response, `Request to ${path} failed.`));
  }
  return response.status === 204 ? undefined as T : response.json();
}

export async function getPendingControls(status?: string, search?: string) {
  const parameters = new URLSearchParams();

  if (status) {
    parameters.set("status", status);
  }

  if (search) {
    parameters.set("search", search);
  }

  const query = parameters.toString();
  const suffix = query ? `?${query}` : "";

  return request<{ controls: ControlRecord[] }>(`/documents/controls/review${suffix}`);
}

export async function reviewControl(
  controlId: string,
  decision: string,
  reviewNote?: string,
) {
  return request<{ control: ControlRecord }>("/documents/controls/review", {
    method: "POST",
    body: JSON.stringify({
      control_id: controlId,
      decision,
      review_note: reviewNote?.trim() || null,
    }),
  });
}

export async function login(username: string, password: string, signal?: AbortSignal) {
  setStoredUser(null);
  const result = await request<{ user: { username: string; role: string } }>(
    "/documents/auth/login",
    {
      method: "POST",
      body: JSON.stringify({ username, password }),
      signal,
    }
  );
  signal?.throwIfAborted();
  setStoredUser(result.user);
  return { user: result.user };
}

export async function logout() {
  setStoredUser(null);
  try { await request("/documents/auth/logout", { method: "POST" }); }
  finally { setStoredUser(null); }
}

export async function restoreSession(signal?: AbortSignal) {
  const revision = getSessionRevision();
  const result = await request<{ user: unknown }>("/documents/auth/me", { signal });
  if (!signal?.aborted && revision === getSessionRevision()) setStoredUser(result.user);
}

export async function getDashboardStats() {
  return request<{
    document_count: number;
    indexed_document_count: number;
    total_character_count: number;
    control_count: number;
    pending_control_count: number;
    approved_control_count: number;
    rejected_control_count: number;
    audit_entry_count: number;
    evaluation_report_count: number;
  }>("/documents/stats/dashboard");
}

export async function getDocumentContent(documentId: string, previewChars = 0) {
  const suffix = previewChars ? `?preview_chars=${previewChars}` : "";
  return request<{ content: string; original_filename: string }>(
    `/documents/${documentId}/content${suffix}`
  );
}

export async function getAuditLog(limit = 100) {
  return request<{ entries: { id: string; timestamp: string; action: string; username: string; details: Record<string, unknown> }[] }>(`/documents/audit-log?limit=${limit}`);
}

export async function compareDocuments(documentAId: string, documentBId: string) {
  return request<{
    conflicts: Conflict[]; document_a: string; document_b: string;
    assessment_status: "completed" | "insufficient_evidence" | "rejected_evidence";
    rejected_count: number;
  }>(
    "/documents/compare",
    {
      method: "POST",
      body: JSON.stringify({ document_a_id: documentAId, document_b_id: documentBId }),
    }
  );
}

export async function runGapAnalysis(contractText: string, checklist: string) {
  return request<{
    total_requirements: number;
    present_count: number;
    missing_count: number;
    needs_review_count: number;
    results: {
      requirement: string;
      status: "present" | "needs_review";
      evidence: string;
      recommendation: string;
    }[];
  }>("/documents/gap-analysis", {
    method: "POST",
    body: JSON.stringify({ contract_text: contractText, checklist }),
  });
}

export function exportControlsUrl(status?: string) {
  const query = status ? `?status=${status}` : "";
  return `${API_BASE_URL}/documents/export/controls${query}`;
}

export function exportRiskReportUrl(format: "csv" | "pdf") {
  return `${API_BASE_URL}/documents/export/risk-report?format=${format}`;
}

export async function getHealth(signal?: AbortSignal): Promise<{
  status: string;
  service: string;
  version: string;
}> {
  const response = await apiFetch(`${API_BASE_URL}/health`, { cache: "no-store", signal, timeoutMs: 10_000 });
  if (!response.ok) throw new Error("Backend health check failed.");
  return response.json();
}

export async function getReadiness(signal?: AbortSignal): Promise<{
  status: string;
  environment: string;
  checked: Record<string, boolean>;
}> {
  const response = await apiFetch(`${API_BASE_URL}/ready`, { cache: "no-store", signal, timeoutMs: 10_000 });
  if (!response.ok) throw new Error("Backend is not ready.");
  return response.json();
}

// --- Obligation graph -------------------------------------------------------

export type ObligationModality =
  | "mandatory"
  | "prohibited"
  | "permissive"
  | "recommended";

export type EvidenceTest = {
  test_type:
    | "document_inspection"
    | "configuration_review"
    | "sample_testing"
    | "observation"
    | "attestation"
    | "reperformance";
  procedure: string;
  evidence_request: string;
  acceptance_criteria: string;
  sample_size: number | null;
  frequency: string | null;
  priority: "low" | "medium" | "high";
};

export type Obligation = {
  id: string;
  document_id: string;
  document_name: string;
  quote: string;
  start_line: number;
  end_line: number;
  modality: ObligationModality;
  actor: string | null;
  action: string;
  object: string | null;
  deadline: string | null;
  deadline_hours: number | null;
  condition: string | null;
  exception: string | null;
  scope: string | null;
  confidence: number;
  needs_review: boolean;
};

export type ObligationConflict = {
  id: string;
  kind: "deadline" | "modality" | "semantic" | "scope";
  severity: "low" | "medium" | "high";
  obligation_a: string;
  obligation_b: string;
  explanation: string;
  confidence: number;
};

export type ObligationEdge = {
  id: string;
  kind: "dependency" | "exception" | "condition";
  source_id: string;
  source_quote: string;
  target_id: string;
  target_quote: string;
  document_id: string;
  rationale: string;
  confidence: number;
};

export type ObligationSummary = {
  document_count: number;
  obligation_count: number;
  needs_review_count: number;
  conflict_count: number;
  high_severity_conflict_count: number;
  edge_count: number;
  high_priority_test_count: number;
  obligations_with_evidence_test: number;
  by_modality: Record<string, number>;
  by_action: Record<string, number>;
  by_document: Record<string, number>;
  conflicts_by_kind: Record<string, number>;
  conflicts_by_severity: Record<string, number>;
  edges_by_kind: Record<string, number>;
  coverage: {
    obligations_with_owner: number;
    obligations_with_deadline: number;
    obligations_with_exception: number;
    obligations_with_scope: number;
  };
};

export type ObligationAnalysis = {
  method: string;
  documents: { id: string; name: string; sha256: string; characters: number }[];
  obligations: Obligation[];
  conflicts: ObligationConflict[];
  evidence_tests: (EvidenceTest & { obligation_id: string })[];
  edges: ObligationEdge[];
  summary: ObligationSummary;
  trace: { elapsed_ms: number; nli_requested: boolean; method: string };
};

export type ObligationReportRecord = {
  id: string;
  owner: string;
  created_at: string;
  status: "pending_review" | "accepted" | "changes_requested";
  document_count: number;
  obligation_count: number;
  conflict_count: number;
  high_priority_test_count: number;
  reviewer: string | null;
  reviewed_at: string | null;
  note: string | null;
  analysis?: ObligationAnalysis;
};

export function analyseObligations(documentIds: string[], useNli = false) {
  return request<ObligationReportRecord>("/obligations/analyze", {
    method: "POST",
    body: JSON.stringify({ document_ids: documentIds, use_nli: useNli }),
  });
}

export function listObligationReports(signal?: AbortSignal) {
  return request<{ reports: ObligationReportRecord[] }>("/obligations", { signal });
}

export function getObligationReport(id: string) {
  return request<ObligationReportRecord>(`/obligations/${id}`);
}

export function reviewObligationReport(
  id: string,
  decision: "accepted" | "changes_requested",
  note: string,
) {
  return request<ObligationReportRecord>(`/obligations/${id}/review`, {
    method: "POST",
    body: JSON.stringify({ decision, note }),
  });
}

export function obligationExportUrl(id: string, format: "json" | "csv") {
  return `${API_BASE_URL}/obligations/${id}/export?format=${format}`;
}

// --- Evidence agent ---------------------------------------------------------

export type AgentTraceStep = {
  step: number;
  tool: string;
  arguments: Record<string, unknown>;
  ok: boolean;
  summary: string;
  duration_ms: number;
};

export type AgentRun = {
  id: string;
  owner: string;
  created_at: string;
  goal: string;
  verdict:
    | "supported"
    | "contradicted"
    | "needs_review"
    | "insufficient_evidence";
  sufficiency: number;
  requires_review: boolean;
  steps: number;
  termination: string;
  elapsed_ms: number;
  status: "pending_review" | "accepted" | "changes_requested";
  reviewer: string | null;
  reviewed_at: string | null;
  note: string | null;
  result?: {
    plan: string[];
    trace: AgentTraceStep[];
    sufficiency: {
      coverage: number;
      source_diversity: number;
      support: number;
      contradiction: number;
      score: number;
      score_kind?: "heuristic_not_probability";
      verified_passages?: number;
    };
    evidence: {
      id?: string;
      text: string;
      metadata?: { source_path?: string; chunk_index?: number };
    }[];
    comparison?: {
      agent: { verdict: string; tool_calls: number; elapsed_ms: number };
      single_shot: {
        verdict: string;
        tool_calls: number;
        elapsed_ms: number;
        sufficiency: { score: number };
      };
    };
  };
};

export function investigate(goal: string, compare = false, maxSteps = 8, signal?: AbortSignal) {
  return request<AgentRun>("/agent/investigate", {
    method: "POST",
    body: JSON.stringify({ goal, compare, max_steps: maxSteps }),
    signal,
  });
}

export function listAgentRuns(signal?: AbortSignal) {
  return request<{ runs: AgentRun[] }>("/agent/runs", { signal });
}

export function getAgentRun(id: string, signal?: AbortSignal) {
  return request<AgentRun>(`/agent/runs/${id}`, { signal });
}

export function reviewAgentRun(
  id: string,
  decision: "accepted" | "changes_requested",
  note: string,
  signal?: AbortSignal,
) {
  return request<AgentRun>(`/agent/runs/${id}/review`, {
    signal,
    method: "POST",
    body: JSON.stringify({ decision, note }),
  });
}

export function agentExportUrl(id: string) {
  return `${API_BASE_URL}/agent/runs/${id}/export`;
}
 
export type ControlRecord = {
  id: string;
  control_name: string;
  evidence: string;
  recommendation: string;
  status: string;
  discovered_from_query: string;
  created_at: string;
  reviewed_at: string | null;
  reviewer: string | null;
  review_note: string | null;
  source?: { chunk_id: string | null; source_path: string | null; chunk_index: number | null } | null;
};

export type Conflict = {
  topic: string;
  explanation: string;
  document_a_excerpt: string;
  document_b_excerpt: string;
};

export async function errorDetail(response: Response, fallback: string): Promise<string> {
  const payload: unknown = await response.json().catch(() => null);
  return payload && typeof payload === "object" && "detail" in payload
    && typeof payload.detail === "string" ? payload.detail : fallback;
}
