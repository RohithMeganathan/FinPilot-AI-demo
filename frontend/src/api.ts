// Two modes:
//  * Direct (default, local dev): VITE_API_URL or http://localhost:8000, no login. DO NOT expose this setup.
//  * Secure: set VITE_GATEWAY_URL=http://localhost:5000. Requests go through the .NET gateway with a JWT that carries
//    the user, role and tenant; the AI service (started with SERVICE_API_KEY) refuses anything not sent by the gateway.
const GATEWAY = import.meta.env.VITE_GATEWAY_URL as string | undefined;
const BASE = GATEWAY ? `${GATEWAY}/api` : ((import.meta.env.VITE_API_URL as string | undefined) ?? "http://localhost:8000");

export const SECURE_MODE = Boolean(GATEWAY);
export const USER = "finance.manager";
export const ROLE = "approver"; // dev-token only; real login (Entra ID) replaces this
export const canDecide = ROLE === "approver";

// ---- workspace (tenant) state, remembered in the browser ------------------------------------
const store = {
  get(key: string): string | null { try { return window.localStorage.getItem(key); } catch { return null; } },
  set(key: string, value: string) { try { window.localStorage.setItem(key, value); } catch { /* storage may be blocked */ } },
};
export { store };

let tenant = store.get("fp.tenant") ?? "default";
let token: string | null = null;
export const getTenant = () => tenant;
export function setTenant(t: string) { tenant = t; token = null; store.set("fp.tenant", t); }
export const validTenant = (t: string) => /^[A-Za-z0-9_-]{1,40}$/.test(t);

async function getToken(): Promise<string> {
  if (token) return token;
  const r = await fetch(`${GATEWAY}/auth/dev-token`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ user: USER, role: ROLE, tenant }),
  });
  if (!r.ok) throw new Error("Gateway login failed. Is the gateway running in Development mode?");
  token = (await r.json()).token as string;
  return token;
}

async function call<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
  const auth: Record<string, string> = GATEWAY ? { Authorization: `Bearer ${await getToken()}` } : { "X-User": USER, "X-Tenant": tenant };
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { ...auth, ...(init.body instanceof FormData ? {} : { "Content-Type": "application/json" }), ...init.headers },
  });
  if (res.status === 401 && GATEWAY && retry) { token = null; return call<T>(path, init, false); }
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error((body && (body.detail ?? body.error)) || `${res.status} ${res.statusText}`);
  }
  return res.json();
}

// ---- types ----------------------------------------------------------------------------------
export type Health = {
  provider: string; chat_model: string | null; embed_model: string; secure_mode: boolean;
  limits: { max_file_mb: number; max_files: number; extensions: string[] };
};
export type Citation = { n: number; document: string; text: string; score: number; keyword_score?: number };
export type ChatResult = {
  agent: string; answer: string; status: string; sql: string | null; columns: string[]; rows: unknown[][];
  truncated: boolean; citations: Citation[]; grounded: boolean | null; proposals: number[]; trace_id: string; source: string | null;
};
export type Issue = { code: string; severity: "high" | "medium" | "low"; field: string; message: string };
export type UploadResult = {
  file: string; stored: boolean; invoice_id: number | null; proposal_id: number | null; error?: string; chunks?: number;
  invoice?: Record<string, unknown> & { field_confidence?: Record<string, number>; confidence?: number; ocr_used?: boolean; extraction?: string };
  line_items?: { description: string; qty: number; rate: number; amount: number }[];
  issues?: Issue[]; proposed_fixes?: Record<string, number>; originals?: Record<string, unknown>;
};
export type Outcome = { before?: Record<string, unknown>; after?: Record<string, unknown>; reason?: string; error?: string; message?: string };
export type Proposal = {
  id: number; agent: string; action: string; summary: string; status: string; decided_by: string | null; decided_at: string | null; created_at: string;
  payload: { invoice_id: number; fields: Record<string, unknown> };
  invoice?: { vendor: string; invoice_number: string; source_file: string | null };
  current?: Record<string, unknown>; outcome?: Outcome | null;
};
export type AuditEntry = { id: number; ts: string; actor: string; event: string; entity: string; detail: string };
export type Span = { id: number; name: string; kind: string; latency_ms: number; prompt_tokens: number; completion_tokens: number; model: string | null; prompt_version: string | null; status: string; error: string | null };
export type Trace = { id: string; question: string; agent: string | null; latency_ms: number | null; status: string; error: string | null; started_at: string; spans: Span[] };
export type Summary = {
  traces: number; avg_latency_ms: number; error_rate: number; llm_calls: number; prompt_tokens: number; completion_tokens: number;
  cloud_equivalent_usd: number; actual_cost_usd: number;
  by_agent: { agent: string; n: number; avg_latency_ms: number; failed: number }[];
  by_model: { model: string; calls: number; avg_latency_ms: number; prompt_tokens: number; completion_tokens: number }[];
  by_span: { name: string; calls: number; avg_latency_ms: number; errors: number }[];
};
export type EvalReport = {
  mode: string; k: number; cases: number; answerable: number; refusal_cases: number; hit_rate: number; mrr: number; refusal_accuracy: number | null;
  details: { question: string; kind: string; hit: boolean; rank: number | null }[];
};
export type PolicyDoc = { id: number; name: string; created_at: string; chunks: number; embed_model: string | null; stale: boolean };
export type InvoiceRow = { id: number; vendor: string; invoice_number: string; invoice_date: string; total: number; status: string; source_file: string | null };
export type Overview = {
  this_month: { invoices: number; spend: number; gst: number }; last_month: { invoices: number; spend: number; gst: number };
  spend_change_pct: number | null; unpaid: { invoices: number; value: number }; top_vendors: { vendor: string; spend: number }[];
  duplicate_groups: number; pending_approvals: number; total_invoices: number; monthly: { month: string; spend: number; invoices: number }[];
  status_split: { status: string; invoices: number; value: number }[]; invoices_with_issues: number; issue_codes: Record<string, number>;
  policy_documents: number; recent_activity: AuditEntry[];
};

export const api = {
  health: () => call<Health>("/health"),
  overview: () => call<Overview>("/overview"),
  chat: (question: string) => call<ChatResult>("/chat", { method: "POST", body: JSON.stringify({ question }) }),
  upload: (kind: "invoices" | "policies", files: File[]) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    return call<UploadResult[]>(`/documents/${kind}`, { method: "POST", body: fd });
  },
  policies: () => call<PolicyDoc[]>("/documents/policies"),
  deletePolicy: (id: number) => call(`/documents/policies/${id}`, { method: "DELETE" }),
  reindexPolicy: (id: number) => call(`/documents/policies/${id}/reindex`, { method: "POST" }),
  invoices: () => call<InvoiceRow[]>("/invoices?limit=15"),
  proposals: () => call<Proposal[]>("/approvals"),
  approve: (id: number) => call(`/approvals/${id}/approve`, { method: "POST" }),
  reject: (id: number, reason: string) => call(`/approvals/${id}/reject`, { method: "POST", body: JSON.stringify({ reason }) }),
  audit: () => call<AuditEntry[]>("/audit?limit=200"),
  summary: () => call<Summary>("/llmops/summary"),
  traces: (failedOnly = false) => call<Trace[]>(`/llmops/traces?limit=25${failedOnly ? "&failed_only=true" : ""}`),
  evalRag: () => call<{ vector: EvalReport; hybrid: EvalReport }>("/llmops/eval/rag", { method: "POST" }),
};
