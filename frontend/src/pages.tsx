import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { api, canDecide, ChatResult, EvalReport, Health, Overview, PolicyDoc, Proposal, store, Summary, Trace, UploadResult, USER } from "./api";
import { Badge, ConfidenceBar, DataTable, Empty, ErrorBox, inr, Loading, PageHeader, StatusBadge, when } from "./ui";

const SUGGESTIONS = [
  "What was our total GST last month?",
  "Top 5 vendors by spend this year",
  "Which invoices are unpaid?",
  "Show duplicate invoices",
  "Who approves invoices above 5 lakh according to our policy?",
  "What is our policy on TDS deduction?",
];

// ---------------------------------------------------------------- Overview
export function OverviewPage({ go }: { go: (route: string) => void }) {
  const [data, setData] = useState<Overview | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => { setErr(""); api.overview().then(setData).catch((e) => setErr(e.message)); }, []);
  useEffect(load, [load]);

  if (err) return <><PageHeader title="Overview" /><ErrorBox>Could not load the overview: {err} <button className="link" onClick={load}>Retry</button></ErrorBox></>;
  if (!data) return <><PageHeader title="Overview" /><Loading label="Loading overview..." /></>;

  const empty = data.total_invoices === 0;
  const maxSpend = Math.max(1, ...data.monthly.map((m) => m.spend));
  const totalStatus = Math.max(1, data.status_split.reduce((s, x) => s + x.invoices, 0));
  const change = data.spend_change_pct;

  return (
    <>
      <PageHeader title="Overview" subtitle="Live figures from your invoices. Nothing here is estimated.">
        <button onClick={load}>Refresh</button>
      </PageHeader>

      {empty && (
        <div className="card callout">
          <h2>No invoices yet</h2>
          <p className="muted">Upload invoices to see spend, GST and issues here, and add your policy documents so FinPilot can answer compliance questions with citations.</p>
          <div className="row"><button className="primary" onClick={() => go("documents")}>Upload documents</button></div>
        </div>
      )}

      <section aria-label="Key figures" className="kpis">
        <div className="card kpi"><span className="kpi-label">Spend this month</span><span className="kpi-value">{inr(data.this_month.spend)}</span>
          <span className="muted small">{data.this_month.invoices} invoices{change != null && ` · ${change >= 0 ? "▲" : "▼"} ${Math.abs(change)}% vs last month`}</span></div>
        <div className="card kpi"><span className="kpi-label">GST this month</span><span className="kpi-value">{inr(data.this_month.gst)}</span>
          <span className="muted small">Last month {inr(data.last_month.gst)}</span></div>
        <div className="card kpi"><span className="kpi-label">Unpaid</span><span className="kpi-value">{inr(data.unpaid.value)}</span>
          <span className="muted small">{data.unpaid.invoices} invoices</span></div>
        <button className="card kpi kpi-link" onClick={() => go("approvals")}><span className="kpi-label">Pending approvals</span><span className="kpi-value">{data.pending_approvals}</span>
          <span className="muted small">Review queue →</span></button>
      </section>

      <div className="grid-2">
        <section className="card" aria-labelledby="h-monthly">
          <h2 id="h-monthly">Spend, last 6 months</h2>
          <div className="bars" role="img" aria-label={`Monthly spend: ${data.monthly.map((m) => `${m.month} ${inr(m.spend)}`).join(", ")}`}>
            {data.monthly.map((m) => (
              <div key={m.month} className="bar-col">
                <span className="small">{m.spend ? inr(Math.round(m.spend)) : "-"}</span>
                <div className="bar-track"><div className="bar-fill" style={{ height: `${(m.spend / maxSpend) * 100}%` }} /></div>
                <span className="muted small">{m.month.slice(2)}</span>
              </div>
            ))}
          </div>
        </section>

        <section className="card" aria-labelledby="h-status">
          <h2 id="h-status">Invoice status</h2>
          {data.status_split.length === 0 ? <Empty title="No data yet" /> : (
            <ul className="split">
              {data.status_split.map((s) => (
                <li key={s.status}>
                  <span className="split-head"><StatusBadge status={s.status} /><span>{s.invoices} · {inr(s.value)}</span></span>
                  <span className="meter" aria-hidden="true"><span style={{ width: `${(s.invoices / totalStatus) * 100}%` }} /></span>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="card" aria-labelledby="h-vendors">
          <h2 id="h-vendors">Top vendors by spend</h2>
          {data.top_vendors.length === 0 ? <Empty title="No vendors yet" /> :
            <DataTable label="Top vendors" columns={["Vendor", "Spend"]} rows={data.top_vendors.map((v) => [v.vendor, inr(v.spend)])} />}
        </section>

        <section className="card" aria-labelledby="h-issues">
          <h2 id="h-issues">Checks</h2>
          <ul className="plain">
            <li><strong>{data.invoices_with_issues}</strong> invoices with validation issues</li>
            <li><strong>{data.duplicate_groups}</strong> possible duplicate groups</li>
            <li><strong>{data.policy_documents}</strong> policy documents indexed</li>
          </ul>
          {Object.keys(data.issue_codes).length > 0 && (
            <p className="row wrap">{Object.entries(data.issue_codes).map(([c, n]) => <Badge key={c} tone="warn">{c.replace(/_/g, " ")} · {n}</Badge>)}</p>
          )}
          <button onClick={() => go("chat")}>Ask FinPilot about these</button>
        </section>
      </div>

      <section className="card" aria-labelledby="h-activity">
        <h2 id="h-activity">Recent activity</h2>
        {data.recent_activity.length === 0 ? <Empty title="No activity yet">Approvals, rejections and corrections will be listed here.</Empty> :
          <DataTable label="Recent activity" columns={["When", "Who", "Event", "Detail"]} rows={data.recent_activity.map((a) => [when(a.ts), a.actor, a.event, a.detail])} />}
      </section>
    </>
  );
}

// ---------------------------------------------------------------- Ask FinPilot
type Recent = { q: string; trace: string; agent: string; status: string };

export function ChatPage() {
  const [layout, setLayout] = useState<"guided" | "control">((store.get("fp.layout") as "guided" | "control") ?? "guided");
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [result, setResult] = useState<ChatResult | null>(null);
  const [asked, setAsked] = useState("");
  const [recent, setRecent] = useState<Recent[]>(() => { try { return JSON.parse(store.get("fp.recent") ?? "[]"); } catch { return []; } });
  const [ctx, setCtx] = useState<Overview | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  useEffect(() => { api.overview().then(setCtx).catch(() => setCtx(null)); }, [result]);
  const setLay = (l: "guided" | "control") => { setLayout(l); store.set("fp.layout", l); };

  async function ask(q: string) {
    const text = q.trim();
    if (!text || busy) return;
    setBusy(true); setErr(""); setResult(null); setAsked(text);
    try {
      const r = await api.chat(text);
      setResult(r);
      const next = [{ q: text, trace: r.trace_id, agent: r.agent, status: r.status }, ...recent.filter((x) => x.q !== text)].slice(0, 6);
      setRecent(next); store.set("fp.recent", JSON.stringify(next));
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  const submit = (e: FormEvent) => { e.preventDefault(); ask(question); };

  const composer = (
    <form className="composer" onSubmit={submit}>
      <label htmlFor="q" className="sr-only">Your question</label>
      <textarea id="q" ref={input} rows={2} value={question} placeholder="Ask about spend, GST, vendors, duplicates or your policies"
        onChange={(e) => setQuestion(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(question); } }} />
      <button className="primary" type="submit" disabled={busy || !question.trim()}>{busy ? "Working..." : "Ask"}</button>
    </form>
  );

  const suggestions = (
    <ul className="suggest" aria-label="Suggested questions">
      {SUGGESTIONS.map((s) => <li key={s}><button className="suggest-btn" onClick={() => { setQuestion(s); ask(s); }}>{s}</button></li>)}
    </ul>
  );

  const answer = (
    <div aria-live="polite" aria-busy={busy}>
      {busy && <Loading label="Working on it. Local models can take a little while." />}
      {err && <ErrorBox>{err}</ErrorBox>}
      {result && <AnswerCard q={asked} r={result} />}
    </div>
  );

  const rail = (
    <aside className="rail" aria-label="Context">
      <section className="card">
        <h2>Invoice checks</h2>
        {!ctx ? <p className="muted small">Unavailable.</p> : (
          <ul className="plain small">
            <li><strong>{ctx.invoices_with_issues}</strong> with issues</li>
            <li><strong>{ctx.duplicate_groups}</strong> duplicate groups</li>
          </ul>
        )}
      </section>
      <section className="card">
        <h2>Policy citations</h2>
        {result?.citations?.length ? (
          <ul className="plain small">{result.citations.map((c) => <li key={c.n}>[{c.n}] {c.document}</li>)}</ul>
        ) : <p className="muted small">Policy questions list their sources here.</p>}
      </section>
      <section className="card">
        <h2>Approvals</h2>
        <p className="small"><strong>{ctx?.pending_approvals ?? 0}</strong> waiting for review</p>
        <a href="#/approvals" className="small">Open queue →</a>
      </section>
      <section className="card">
        <h2>Recent questions</h2>
        {recent.length === 0 ? <p className="muted small">Your questions will appear here.</p> : (
          <ul className="plain small recent">
            {recent.map((r) => (
              <li key={r.trace}>
                <button className="link" onClick={() => { setQuestion(r.q); input.current?.focus(); }}>{r.q}</button>
                <span className="muted"> · <a href={`#/llmops?trace=${r.trace}`}>trace</a></span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </aside>
  );

  return (
    <>
      <PageHeader title="Ask FinPilot" subtitle="Questions about your invoices and your policies.">
        <div className="seg" role="group" aria-label="Layout">
          <button aria-pressed={layout === "guided"} onClick={() => setLay("guided")}>Guided</button>
          <button aria-pressed={layout === "control"} onClick={() => setLay("control")}>Control room</button>
        </div>
      </PageHeader>

      {layout === "guided" ? (
        <div className="ask-grid">
          <div>
            {!result && !busy && !err && (
              <div className="ask-empty">
                <h2 className="ask-title">What would you like to understand?</h2>
                {suggestions}
              </div>
            )}
            {answer}
            {composer}
            {(result || busy || err) && <details className="more"><summary>Suggested questions</summary>{suggestions}</details>}
          </div>
          {rail}
        </div>
      ) : (
        <div className="control-grid">
          <div>
            {composer}
            {!result && !busy && !err ? (
              <Empty title="No answer selected. Start with a finance question or choose a prompt.">{suggestions}</Empty>
            ) : answer}
          </div>
          {rail}
        </div>
      )}
    </>
  );
}

function AnswerCard({ q, r }: { q: string; r: ChatResult }) {
  const [showSql, setShowSql] = useState(false);
  const refused = r.status === "refused";
  const failed = r.status === "blocked" || r.status === "error";
  return (
    <article className="card answer" aria-label="Answer">
      <p className="muted small">You asked: {q}</p>
      <div className="row wrap">
        <Badge tone="soft">{r.agent.replace(/_/g, " ")}</Badge>
        {failed && <StatusBadge status={r.status} />}
        {refused && <Badge tone="warn">Not in your documents</Badge>}
        {r.sql && r.status === "ok" && r.source && <Badge tone="ok" title="Which verified route produced this SQL">✓ Checked: {r.source.replace(/_/g, " ")}</Badge>}
        {r.grounded === true && <Badge tone="ok">✓ Grounded in policy</Badge>}
      </div>
      <p className="answer-text">{r.answer}</p>
      {r.columns.length > 0 && <DataTable label="Query result" columns={r.columns} rows={r.rows} />}
      {r.truncated && <p className="muted small">Showing the first rows only.</p>}
      {r.citations.length > 0 && (
        <ul className="plain cites">{r.citations.map((c) => (
          <li key={c.n}><strong>[{c.n}] {c.document}</strong> <span className="muted small">relevance {c.score.toFixed(2)}</span><br /><span className="small">{c.text.slice(0, 220)}{c.text.length > 220 ? "..." : ""}</span></li>
        ))}</ul>
      )}
      {r.proposals.length > 0 && <p><Badge tone="warn">● {r.proposals.length} proposal(s) awaiting approval</Badge> <a href="#/approvals">Review →</a></p>}
      <div className="row wrap">
        {r.sql && <button onClick={() => setShowSql(!showSql)} aria-expanded={showSql}>{showSql ? "Hide" : "Show"} read-only SQL</button>}
        <a href={`#/llmops?trace=${r.trace_id}`} className="small">Trace {r.trace_id.slice(0, 8)}</a>
      </div>
      {showSql && r.sql && <pre className="code" tabIndex={0}>{r.sql}</pre>}
    </article>
  );
}

// ---------------------------------------------------------------- Documents
function FileSection({ kind, title, help, health, onDone }: { kind: "invoices" | "policies"; title: string; help: string; health: Health | null; onDone: () => void }) {
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [results, setResults] = useState<UploadResult[]>([]);
  const lim = health?.limits;
  const exts = kind === "invoices" ? (lim?.extensions ?? [".pdf", ".txt", ".png", ".jpg"]) : [".txt", ".md", ".pdf"];
  const id = `file-${kind}`;

  async function send() {
    setBusy(true); setErr(""); setResults([]);
    try { setResults(await api.upload(kind, files)); setFiles([]); onDone(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <section className="card" aria-labelledby={`${id}-h`}>
      <h2 id={`${id}-h`}>{title}</h2>
      <p className="muted small">{help}</p>
      <p className="small">Accepted: {exts.join(", ")}{lim && ` · up to ${lim.max_files} files, ${lim.max_file_mb} MB each`}</p>
      <label htmlFor={id} className="field-label">Choose {kind === "invoices" ? "invoice" : "policy"} files</label>
      <input id={id} type="file" multiple accept={exts.join(",")} onChange={(e) => setFiles(Array.from(e.target.files ?? []))} />
      {files.length > 0 && <ul className="plain small">{files.map((f) => <li key={f.name}>{f.name} · {(f.size / 1024).toFixed(0)} KB</li>)}</ul>}
      <div className="row"><button className="primary" onClick={send} disabled={busy || files.length === 0}>{busy ? "Processing..." : "Upload and process"}</button></div>
      <div aria-live="polite">
        {busy && <Loading label={kind === "invoices" ? "Reading invoices, extracting fields and running checks..." : "Indexing documents..."} />}
        {err && <ErrorBox>{err}</ErrorBox>}
        {results.map((r) => <UploadCard key={r.file} r={r} />)}
      </div>
    </section>
  );
}

function UploadCard({ r }: { r: UploadResult }) {
  if (!r.stored) return <ErrorBox><strong>{r.file}</strong>: {r.error ?? "Could not be processed."}</ErrorBox>;
  if (!r.invoice) return <div className="notice ok"><strong>{r.file}</strong> · <StatusBadge status="ok" /> indexed in {r.chunks} chunks.</div>;
  const inv = r.invoice;
  const fc = inv.field_confidence ?? {};
  const fields = Object.entries(fc);
  return (
    <div className="result">
      <div className="row wrap">
        <strong>{r.file}</strong>
        <StatusBadge status="ok" />
        {typeof inv.confidence === "number" && <ConfidenceBar value={inv.confidence} />}
        {inv.ocr_used && <Badge tone="soft" title="Text was read from an image, so check the values">OCR</Badge>}
        {inv.extraction === "llm_assisted" && <Badge tone="soft">AI-assisted</Badge>}
      </div>
      {fields.length > 0 && (
        <DataTable label={`Extracted fields for ${r.file}`} columns={["Field", "Value", "Confidence"]}
          rows={fields.map(([f, c]) => [f.replace(/_/g, " "), String(inv[f] ?? "-"), `${Math.round(c * 100)}%${c < 0.6 ? " · low" : c < 0.9 ? " · check" : ""}`])} />
      )}
      {r.issues && r.issues.length > 0 ? (
        <ul className="plain issues">{r.issues.map((i, k) => <li key={k}><Badge tone={i.severity === "high" ? "bad" : "warn"}>{i.severity === "high" ? "! " : "● "}{i.severity}</Badge> {i.message}</li>)}</ul>
      ) : <p className="small"><StatusBadge status="ok" /> No validation issues.</p>}
      {r.proposed_fixes && Object.keys(r.proposed_fixes).length > 0 && (
        <>
          <h3>Proposed correction</h3>
          <DataTable label="Proposed correction" columns={["Field", "Original", "Proposed", "Reason"]}
            rows={Object.entries(r.proposed_fixes).map(([f, v]) => [f.replace(/_/g, " "), String(r.originals?.[f] ?? "-"), String(v), "Recomputed from line items and the tax rate"])} />
          <p className="small">Awaiting your approval. <a href="#/approvals">Review →</a></p>
        </>
      )}
    </div>
  );
}

export function DocumentsPage() {
  const [health, setHealth] = useState<Health | null>(null);
  const [policies, setPolicies] = useState<PolicyDoc[] | null>(null);
  const [err, setErr] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);
  const load = useCallback(() => { api.policies().then(setPolicies).catch((e) => setErr(e.message)); }, []);
  useEffect(() => { api.health().then(setHealth).catch(() => setHealth(null)); load(); }, [load]);

  async function act(kind: "delete" | "reindex", p: PolicyDoc) {
    if (kind === "delete" && !window.confirm(`Delete "${p.name}" and its search index? This cannot be undone.`)) return;
    setBusyId(p.id); setErr("");
    try { await (kind === "delete" ? api.deletePolicy(p.id) : api.reindexPolicy(p.id)); load(); } catch (e) { setErr((e as Error).message); } finally { setBusyId(null); }
  }

  return (
    <>
      <PageHeader title="Documents" subtitle="Invoices are checked on upload. Policies become searchable with citations." />
      <div className="grid-2">
        <FileSection kind="invoices" title="Invoices" health={health} onDone={load}
          help="Fields are extracted, the arithmetic is verified, and anything wrong is proposed as a correction for you to approve." />
        <FileSection kind="policies" title="Policy documents" health={health} onDone={load}
          help="Used to answer compliance questions. Answers cite the document they came from." />
      </div>
      <section className="card" aria-labelledby="h-index">
        <h2 id="h-index">Indexed policy documents</h2>
        {err && <ErrorBox>{err}</ErrorBox>}
        {policies === null ? <Loading /> : policies.length === 0 ? <Empty title="No policy documents indexed">Upload a policy above to enable compliance answers.</Empty> : (
          <div className="table-wrap" role="region" aria-label="Indexed policy documents" tabIndex={0}>
            <table>
              <thead><tr><th scope="col">Document</th><th scope="col">Chunks</th><th scope="col">Added</th><th scope="col">Index</th><th scope="col">Actions</th></tr></thead>
              <tbody>{policies.map((p) => (
                <tr key={p.id}>
                  <td>{p.name}</td><td>{p.chunks}</td><td>{when(p.created_at)}</td>
                  <td>{p.stale ? <Badge tone="warn" title="Built with a different embedding model. Reindex to refresh.">● Stale</Badge> : <StatusBadge status="ok" />}</td>
                  <td className="row">
                    <button disabled={busyId === p.id} onClick={() => act("reindex", p)}>Reindex</button>
                    <button className="danger" disabled={busyId === p.id} onClick={() => act("delete", p)}>Delete</button>
                  </td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

// ---------------------------------------------------------------- Approvals
const show = (v: unknown) => (v === undefined || v === null ? "-" : typeof v === "number" ? v.toLocaleString("en-IN") : String(v));

function ApprovalCard({ p, onChanged }: { p: Proposal; onChanged: () => void }) {
  const [step, setStep] = useState<"idle" | "approve" | "reject">("idle");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const pending = p.status === "pending";
  const fields = Object.entries(p.payload?.fields ?? {});
  const before = (f: string) => (p.outcome?.before ? p.outcome.before[f] : p.current?.[f]);

  async function confirm() {
    setBusy(true); setErr("");
    try { if (step === "approve") await api.approve(p.id); else await api.reject(p.id, reason.trim()); setStep("idle"); onChanged(); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }

  return (
    <article className="card" aria-label={`Proposal ${p.id}`}>
      <div className="row wrap between">
        <h3>#{p.id} · {p.invoice ? `${p.invoice.vendor} · ${p.invoice.invoice_number}` : p.action}</h3>
        <StatusBadge status={p.status} />
      </div>
      <p className="muted small">Proposed by {p.agent.replace(/_/g, " ")} · {when(p.created_at)}{p.invoice?.source_file ? ` · from ${p.invoice.source_file}` : ""}</p>
      <p>{p.summary}</p>
      {fields.length > 0 && (
        <DataTable label={`Changes in proposal ${p.id}`} columns={["Field", p.status === "executed" ? "Before" : "Current", "Proposed"]}
          rows={fields.map(([f, v]) => [f.replace(/_/g, " "), show(before(f)), show(v)])} />
      )}
      {!pending && (
        <p className="small">
          <strong>{p.status}</strong> by {p.decided_by ?? "-"} on {when(p.decided_at)}
          {p.outcome?.reason ? ` · Reason: ${p.outcome.reason}` : ""}{p.outcome?.error ? ` · Error: ${p.outcome.error}` : ""}
          {p.status === "executed" && " · Recorded in the audit log."}
        </p>
      )}
      {pending && step === "idle" && (
        canDecide ? (
          <div className="row"><button className="primary" onClick={() => setStep("approve")}>Review and approve</button><button onClick={() => setStep("reject")}>Reject</button></div>
        ) : <p className="muted small">Only approvers can decide.</p>
      )}
      {pending && step !== "idle" && (
        <div className="confirm" role="group" aria-label="Confirm decision">
          {step === "approve" ? (
            <p>You are approving this change as <strong>{USER}</strong>. The invoice will be updated and the before and after values recorded.</p>
          ) : (
            <>
              <label htmlFor={`r${p.id}`} className="field-label">Reason for rejecting (optional)</label>
              <input id={`r${p.id}`} type="text" value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} />
            </>
          )}
          {err && <ErrorBox>{err}</ErrorBox>}
          <div className="row">
            <button className={step === "approve" ? "primary" : "danger"} disabled={busy} onClick={confirm}>{busy ? "Saving..." : step === "approve" ? "Confirm approval" : "Confirm rejection"}</button>
            <button disabled={busy} onClick={() => { setStep("idle"); setErr(""); }}>Cancel</button>
          </div>
        </div>
      )}
    </article>
  );
}

export function ApprovalsPage() {
  const [items, setItems] = useState<Proposal[] | null>(null);
  const [err, setErr] = useState("");
  const [scanMsg, setScanMsg] = useState("");
  const load = useCallback(() => { setErr(""); api.proposals().then(setItems).catch((e) => setErr(e.message)); }, []);
  useEffect(load, [load]);

  const counts = (s: string) => items?.filter((i) => i.status === s).length ?? 0;
  return (
    <>
      <PageHeader title="Approvals" subtitle="Agents only propose. Nothing changes until you approve it.">
        <button onClick={load}>Refresh</button>
      </PageHeader>
      <div aria-live="polite">{scanMsg && <div className="notice ok">{scanMsg}</div>}</div>
      {err && <ErrorBox>{err} <button className="link" onClick={load}>Retry</button></ErrorBox>}
      {items === null && !err && <Loading />}
      {items && (
        <>
          <p className="row wrap" aria-label="Queue summary">
            <Badge tone="warn">● {counts("pending")} pending</Badge>
            <Badge tone="ok">✓ {counts("executed")} executed</Badge>
            <Badge tone="bad">✕ {counts("rejected")} rejected</Badge>
            <Badge tone="bad">! {counts("failed")} failed</Badge>
          </p>
          {items.length === 0 ? <Empty title="Nothing to review">Upload an invoice with a mistake, or ask for an invoice scan, and proposals will appear here.</Empty> :
            items.map((p) => <ApprovalCard key={p.id} p={p} onChanged={() => { setScanMsg("Decision recorded."); load(); }} />)}
        </>
      )}
    </>
  );
}

// ---------------------------------------------------------------- LLMOps
export function LlmOpsPage() {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [traces, setTraces] = useState<Trace[] | null>(null);
  const [failedOnly, setFailedOnly] = useState(false);
  const [evalRes, setEvalRes] = useState<{ vector: EvalReport; hybrid: EvalReport } | null>(null);
  const [evalBusy, setEvalBusy] = useState(false);
  const [err, setErr] = useState("");
  const focus = new URLSearchParams(window.location.hash.split("?")[1] ?? "").get("trace");

  const load = useCallback(() => {
    setErr("");
    api.summary().then(setSummary).catch((e) => setErr(e.message));
    api.traces(failedOnly).then(setTraces).catch((e) => setErr(e.message));
  }, [failedOnly]);
  useEffect(load, [load]);

  async function runEval() {
    setEvalBusy(true);
    try { setEvalRes(await api.evalRag()); } catch (e) { setErr((e as Error).message); } finally { setEvalBusy(false); }
  }
  const pct = (n: number | null) => (n == null ? "-" : `${Math.round(n * 100)}%`);

  return (
    <>
      <PageHeader title="LLMOps" subtitle="How the AI is behaving: speed, failures, cost and answer quality.">
        <button onClick={load}>Refresh</button>
      </PageHeader>
      {err && <ErrorBox>{err}</ErrorBox>}
      {!summary && !err && <Loading />}
      {summary && summary.traces === 0 && <Empty title="No traces yet">Ask FinPilot a question and its trace will be recorded here.</Empty>}
      {summary && summary.traces > 0 && (
        <>
          <section className="kpis" aria-label="Summary">
            <div className="card kpi"><span className="kpi-label">Requests</span><span className="kpi-value">{summary.traces}</span></div>
            <div className="card kpi"><span className="kpi-label">Avg latency</span><span className="kpi-value">{(summary.avg_latency_ms / 1000).toFixed(1)}s</span></div>
            <div className="card kpi"><span className="kpi-label">Failure rate</span><span className="kpi-value">{pct(summary.error_rate)}</span></div>
            <div className="card kpi"><span className="kpi-label">Tokens</span><span className="kpi-value">{(summary.prompt_tokens + summary.completion_tokens).toLocaleString("en-IN")}</span>
              <span className="muted small">{summary.llm_calls} model calls</span></div>
          </section>
          <section className="card" aria-labelledby="h-cost">
            <h2 id="h-cost">Cost</h2>
            <DataTable label="Cost" columns={["Measure", "Amount"]} rows={[
              ["Actual cost (local model)", `$${summary.actual_cost_usd.toFixed(4)}`],
              ["Cloud-equivalent estimate (gpt-4o-mini rates)", `$${summary.cloud_equivalent_usd.toFixed(4)}`],
            ]} />
            <p className="muted small">The cloud figure is an estimate of what the same tokens would cost on a paid API. It is not money you spent.</p>
          </section>
          <div className="grid-2">
            <section className="card" aria-labelledby="h-agent"><h2 id="h-agent">By agent</h2>
              <DataTable label="By agent" columns={["Agent", "Requests", "Avg ms", "Failed"]} rows={summary.by_agent.map((a) => [a.agent, a.n, Math.round(a.avg_latency_ms), a.failed])} /></section>
            <section className="card" aria-labelledby="h-model"><h2 id="h-model">By model</h2>
              {summary.by_model.length === 0 ? <Empty title="No model calls yet" /> :
                <DataTable label="By model" columns={["Model", "Calls", "Avg ms", "Tokens"]} rows={summary.by_model.map((m) => [m.model, m.calls, Math.round(m.avg_latency_ms), m.prompt_tokens + m.completion_tokens])} />}</section>
          </div>
        </>
      )}

      <section className="card" aria-labelledby="h-traces">
        <div className="row wrap between">
          <h2 id="h-traces">Traces</h2>
          <label className="check"><input type="checkbox" checked={failedOnly} onChange={(e) => setFailedOnly(e.target.checked)} /> Failed only</label>
        </div>
        {traces === null ? <Loading /> : traces.length === 0 ? <Empty title={failedOnly ? "No failed traces" : "No traces yet"} /> :
          traces.map((t) => (
            <details key={t.id} className="trace" open={t.id === focus || t.status !== "ok"}>
              <summary>
                <StatusBadge status={t.status} /> {t.question.slice(0, 90)} <span className="muted small">· {t.agent ?? "-"} · {t.latency_ms ?? "-"} ms · {when(t.started_at)}</span>
              </summary>
              {t.error && <ErrorBox>{t.error}</ErrorBox>}
              <DataTable label={`Spans for trace ${t.id.slice(0, 8)}`} columns={["Span", "Kind", "Model", "Prompt", "ms", "Tokens", "Status"]}
                rows={t.spans.map((s) => [s.name, s.kind, s.model ?? "-", s.prompt_version ?? "-", s.latency_ms, s.prompt_tokens + s.completion_tokens, s.status + (s.error ? `: ${s.error}` : "")])} />
            </details>
          ))}
      </section>

      <section className="card" aria-labelledby="h-eval">
        <h2 id="h-eval">Retrieval evaluation</h2>
        <p className="muted small">Runs your saved test questions against the policy index and compares plain vector search with hybrid search. It includes questions that should be refused.</p>
        <button onClick={runEval} disabled={evalBusy}>{evalBusy ? "Running..." : "Run evaluation"}</button>
        <div aria-live="polite">
          {evalRes && (
            <DataTable label="Evaluation results" columns={["Method", "Hit rate", "MRR", "Refusal accuracy", "Cases"]}
              rows={(["vector", "hybrid"] as const).map((m) => [m, pct(evalRes[m].hit_rate), evalRes[m].mrr.toFixed(2), pct(evalRes[m].refusal_accuracy), evalRes[m].cases])} />
          )}
        </div>
      </section>
    </>
  );
}
