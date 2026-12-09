"""Multi-agent orchestration (all tenant-scoped).

Orchestrator -> routes the request to one specialised agent. Each agent only has the tools it needs:

  financial_analysis  guarded text-to-SQL (read-only, tenant views)
  compliance          hybrid RAG over policy documents, with citations
  tax_validation      deterministic validators + PROPOSES corrections (never writes)
  invoice processing  extract -> validate -> store (called on upload)
  report              fixed SQL + optional LLM narrative
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import date

from . import approvals, db, documents, text2sql, validation
from .llm import LLMUnavailable
from .llmops import PromptRegistry, TracedLLM, Tracer
from .rag import RagStore
from .sql_guard import GuardError, execute_readonly

AGENTS = ("compliance", "tax_validation", "report", "financial_analysis")  # order = tie-break priority

KEYWORDS = {
    "report": ("report", "summary", "summarize", "summarise", "overview", "monthly", "digest"),
    "compliance": ("policy", "policies", "rule", "rules", "allowed", "eligible", "itc", "input tax credit", "e-invoice",
                   "tds", "deadline", "compliance", "mandatory", "penalty", "approv", "payment terms"),
    "tax_validation": ("validate", "validation", "check invoices", "verify", "tax error", "wrong tax", "tax mismatch",
                       "errors in", "discrepanc", "audit invoices", "fix", "correction", "scan"),
    "financial_analysis": ("total", "sum", "how many", "how much", "show", "list", "compare", "unpaid", "paid", "duplicate",
                           "vendor", "expense", "spend", "average", "top", "last month", "this month", "quarter",
                           "above", "below", "invoices"),
}


def keyword_route(question: str) -> str:
    q = question.lower()
    scores = {a: sum(1 for k in KEYWORDS[a] if k in q) for a in AGENTS}
    best = max(scores.values())
    if best == 0:
        return "financial_analysis"
    return next(a for a in AGENTS if scores[a] == best)


@dataclass
class AgentResult:
    agent: str
    answer: str
    status: str = "ok"  # ok | blocked | error
    sql: str | None = None
    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    truncated: bool = False
    citations: list = field(default_factory=list)
    grounded: bool | None = None
    proposals: list = field(default_factory=list)
    data: dict | None = None
    trace_id: str | None = None
    source: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _fmt(v) -> str:
    return f"{v:,.2f}" if isinstance(v, float) else str(v)


def _last_months(n: int, today: date | None = None) -> list[str]:
    t = today or date.today()
    y, m, out = t.year, t.month, []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out[::-1]


class Orchestrator:
    def __init__(self, db_path: str, llm, rag: RagStore, prompts: PromptRegistry, tracer: Tracer,
                 max_rows: int = 200, route_with_llm: bool = True):
        self.db_path, self.llm, self.rag = db_path, llm, rag
        self.prompts, self.tracer = prompts, tracer
        self.max_rows, self.route_with_llm = max_rows, route_with_llm

    # ------------------------------------------------------------------ entry point
    def handle(self, question: str, user: str = "demo", tenant: str = "default") -> AgentResult:
        t0 = time.perf_counter()
        tid = self.tracer.start(question, user, tenant)
        llm = TracedLLM(self.llm, self.tracer, tid)
        agent, error = "unrouted", None
        try:
            agent = self.route(question, llm)
            with self.tracer.span(tid, f"agent:{agent}", "agent"):
                result = getattr(self, f"_run_{agent}")(question, user, llm, tid, tenant)
        except GuardError as exc:
            result, error = AgentResult(agent, f"I could not run that safely: {exc}", status="blocked"), str(exc)
        except Exception as exc:  # never leak a stack trace to the UI; the trace keeps the detail
            result, error = AgentResult(agent, f"Something went wrong while handling this request: {exc}", status="error"), str(exc)
        result.trace_id = tid
        self.tracer.finish(tid, agent, result.status, int((time.perf_counter() - t0) * 1000), error)
        return result

    def route(self, question: str, llm) -> str:
        if self.route_with_llm:
            try:
                p = self.prompts.get("router")
                reply = llm.chat([{"role": "system", "content": p.template}, {"role": "user", "content": question}],
                                 json_mode=True, label="router", prompt_version=p.label).text
                agent = json.loads(reply).get("agent")
                if agent in AGENTS:
                    return agent
            except (LLMUnavailable, json.JSONDecodeError, AttributeError, TypeError):
                pass
        return keyword_route(question)

    # ------------------------------------------------------------------ agents
    def _run_financial_analysis(self, question, user, llm, tid, tenant) -> AgentResult:
        p = self.prompts.get("sql_generation")
        with self.tracer.span(tid, "tool:text_to_sql", "tool"):
            res = text2sql.ask(question, self.db_path, llm, p.template, self.max_rows, prompt_version=p.label, tenant=tenant)
        rows, cols = res["rows"], res["columns"]
        if not rows:
            answer = "The query ran but returned no rows."
        elif len(rows) == 1 and len(cols) <= 3:
            answer = ", ".join(f"{c}: {_fmt(v)}" for c, v in zip(cols, rows[0]))
        else:
            answer = f"Found {len(rows)}{'+' if res['truncated'] else ''} rows."
        return AgentResult("financial_analysis", answer, sql=res["sql"], columns=cols, rows=rows,
                           truncated=res["truncated"], source=res["source"])

    def _run_compliance(self, question, user, llm, tid, tenant) -> AgentResult:
        p = self.prompts.get("rag_answer")
        rag = RagStore(llm, self.rag.min_score, self.rag.min_coverage)  # same settings, traced LLM
        with self.tracer.span(tid, "tool:rag_retrieve", "tool"), db.session(self.db_path) as c:
            res = rag.answer(c, question, p.template, tenant=tenant)
        return AgentResult("compliance", res["answer"], citations=res["citations"], grounded=res["grounded"], source=res["mode"])

    def _run_tax_validation(self, question, user, llm, tid, tenant) -> AgentResult:
        with self.tracer.span(tid, "tool:scan_invoices", "tool"):
            summary = self.scan_invoices(tenant)
        answer = (f"Scanned {summary['scanned']} invoices. {summary['with_issues']} have issues; "
                  f"{len(summary['proposals'])} correction proposals were created and wait for your approval.")
        if summary["by_code"]:
            answer += " Issues: " + ", ".join(f"{k} x{v}" for k, v in sorted(summary["by_code"].items())) + "."
        return AgentResult("tax_validation", answer, proposals=summary["proposals"], data=summary)

    def _run_report(self, question, user, llm, tid, tenant) -> AgentResult:
        with self.tracer.span(tid, "tool:build_report", "tool"):
            data = self.build_report_data(tenant)
        md = self._report_markdown(data)
        try:
            p = self.prompts.get("report_summary")
            narrative = llm.chat([{"role": "system", "content": p.template},
                                  {"role": "user", "content": json.dumps(data, default=str)}],
                                 label="report_summary", prompt_version=p.label).text.strip()
            md = f"{narrative}\n\n{md}"
        except LLMUnavailable:
            pass
        return AgentResult("report", md, data=data)

    # ------------------------------------------------------------------ document pipeline (on upload)
    def process_document(self, filename: str, text: str, user: str = "demo", tenant: str = "default", ocr_used: bool = False) -> dict:
        tid = self.tracer.start(f"process_document:{filename}", user, tenant)
        llm = TracedLLM(self.llm, self.tracer, tid)
        t0 = time.perf_counter()
        status, error = "ok", None
        try:
            p = self.prompts.get("invoice_extraction")
            with self.tracer.span(tid, "agent:invoice_processing", "agent"):
                inv = documents.extract_invoice(text, llm, p.template, ocr_used=ocr_used)
                with db.session(self.db_path) as c:
                    issues = validation.validate_invoice(inv, c, tenant=tenant)
                    blocking = [i for i in issues if i.code in ("MISSING_FIELD", "DUPLICATE")]
                    out = {"file": filename, "stored": False, "invoice_id": None, "proposal_id": None,
                           "invoice": {k: v for k, v in inv.items() if k != "line_items"},
                           "line_items": inv.get("line_items", []), "issues": [i.to_dict() for i in issues],
                           "proposed_fixes": validation.merge_fixes(issues), "trace_id": tid}
                    if blocking:
                        approvals.audit(c, user, "invoice.rejected", filename, [i.code for i in blocking], tenant)
                        return out
                    invoice_id = self._insert_invoice(c, inv, filename, tenant)
                    approvals.audit(c, user, "invoice.stored", f"invoice:{invoice_id}", {"file": filename, "ocr": ocr_used}, tenant)
                    out.update(stored=True, invoice_id=invoice_id)
                    # no tracer span here: it would open a second connection while this write transaction is open
                    out["proposal_id"] = self._propose_fixes(c, invoice_id, inv["invoice_number"], issues, tenant)
                    if out["proposal_id"]:
                        out["originals"] = {k: inv.get(k) for k in out["proposed_fixes"]}
                    return out
        except Exception as exc:
            status, error = "error", str(exc)
            raise
        finally:
            self.tracer.finish(tid, "invoice_processing", status, int((time.perf_counter() - t0) * 1000), error)

    @staticmethod
    def _insert_invoice(c, inv: dict, filename: str, tenant: str) -> int:
        iid = c.execute(
            "INSERT INTO invoices(tenant_id,vendor,gstin,invoice_number,invoice_date,due_date,subtotal,tax_rate,tax,total,source_file) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (tenant, inv["vendor"], inv.get("gstin"), inv["invoice_number"], inv["invoice_date"], inv.get("due_date"),
             inv["subtotal"], inv.get("tax_rate"), inv["tax"], inv["total"], filename),
        ).lastrowid
        c.executemany(
            "INSERT INTO line_items(invoice_id, description, qty, rate, amount) VALUES (?,?,?,?,?)",
            [(iid, i["description"], i["qty"], i["rate"], i["amount"]) for i in inv.get("line_items", [])],
        )
        return iid

    @staticmethod
    def _propose_fixes(c, invoice_id: int, number: str, issues, tenant: str) -> int | None:
        fixes = validation.merge_fixes(issues)
        if not fixes or approvals.find_pending(c, "update_invoice_fields", invoice_id, tenant):
            return None
        why = "; ".join(i.message for i in issues if i.suggested_fix)
        return approvals.create_proposal(
            c, agent="tax_validation", action="update_invoice_fields",
            payload={"invoice_id": invoice_id, "fields": fixes}, summary=f"Correct invoice {number}: {why}", tenant=tenant,
        )

    def scan_invoices(self, tenant: str = "default", create_proposals: bool = True) -> dict:
        by_code: dict[str, int] = {}
        proposals, with_issues, details = [], 0, []
        with db.session(self.db_path) as c:
            rows = c.execute("SELECT * FROM invoices WHERE tenant_id = ? ORDER BY id", (tenant,)).fetchall()
            for r in rows:
                inv = dict(r)
                inv["missing"] = []
                inv["line_items"] = [dict(x) for x in c.execute("SELECT * FROM line_items WHERE invoice_id = ?", (r["id"],))]
                issues = validation.validate_invoice(inv, c, invoice_id=r["id"], tenant=tenant)
                if not issues:
                    continue
                with_issues += 1
                for i in issues:
                    by_code[i.code] = by_code.get(i.code, 0) + 1
                pid = self._propose_fixes(c, r["id"], r["invoice_number"], issues, tenant) if create_proposals else None
                if pid:
                    proposals.append(pid)
                details.append({"invoice_id": r["id"], "invoice_number": r["invoice_number"], "vendor": r["vendor"],
                                "issues": [i.to_dict() for i in issues], "proposal_id": pid})
        return {"scanned": len(rows), "with_issues": with_issues, "by_code": by_code, "proposals": proposals, "details": details}

    # ------------------------------------------------------------------ reporting / overview
    def _q(self, sql: str, tenant: str):
        return execute_readonly(self.db_path, sql, 100, tenant=tenant)["rows"]

    def build_report_data(self, tenant: str = "default") -> dict:
        q = lambda sql: self._q(sql, tenant)  # noqa: E731
        month = lambda off: f"strftime('%Y-%m', invoice_date) = strftime('%Y-%m', 'now', 'start of month', '{off} month')"
        this = q(f"SELECT COUNT(*), ROUND(COALESCE(SUM(total),0),2), ROUND(COALESCE(SUM(tax),0),2) FROM invoices WHERE {month(0)}")[0]
        last = q(f"SELECT COUNT(*), ROUND(COALESCE(SUM(total),0),2), ROUND(COALESCE(SUM(tax),0),2) FROM invoices WHERE {month(-1)}")[0]
        unpaid = q("SELECT COUNT(*), ROUND(COALESCE(SUM(total),0),2) FROM invoices WHERE status = 'unpaid'")[0]
        top = q("SELECT vendor, ROUND(SUM(total),2) FROM invoices GROUP BY vendor ORDER BY SUM(total) DESC LIMIT 5")
        dups = q("SELECT COUNT(*) FROM (SELECT 1 FROM invoices GROUP BY lower(trim(vendor)), invoice_number HAVING COUNT(*) > 1)")[0][0]
        with db.session(self.db_path) as c:
            pending = c.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending' AND tenant_id = ?", (tenant,)).fetchone()[0]
        change = round((this[1] - last[1]) / last[1] * 100, 1) if last[1] else None
        return {"this_month": {"invoices": this[0], "spend": this[1], "gst": this[2]},
                "last_month": {"invoices": last[0], "spend": last[1], "gst": last[2]},
                "spend_change_pct": change, "unpaid": {"invoices": unpaid[0], "value": unpaid[1]},
                "top_vendors": [{"vendor": v, "spend": s} for v, s in top],
                "duplicate_groups": dups, "pending_approvals": pending}

    def overview(self, tenant: str = "default") -> dict:
        """Everything the Overview page shows. Real data only; empty tenants get zeros, never placeholder numbers."""
        data = self.build_report_data(tenant)
        months = _last_months(6)
        series = {m: (0.0, 0) for m in months}
        for m, spend, n in self._q("SELECT strftime('%Y-%m', invoice_date), ROUND(SUM(total),2), COUNT(*) FROM invoices "
                                   "WHERE invoice_date >= date('now', 'start of month', '-5 months') GROUP BY 1", tenant):
            if m in series:
                series[m] = (spend, n)
        status = [{"status": s, "invoices": n, "value": v} for s, n, v in
                  self._q("SELECT status, COUNT(*), ROUND(SUM(total),2) FROM invoices GROUP BY status", tenant)]
        total_invoices = self._q("SELECT COUNT(*) FROM invoices", tenant)[0][0]
        checks = self.scan_invoices(tenant, create_proposals=False)
        with db.session(self.db_path) as c:
            activity = approvals.recent_audit(c, 8, tenant)
            policy_docs = c.execute("SELECT COUNT(*) FROM rag_documents WHERE tenant_id = ?", (tenant,)).fetchone()[0]
        return {**data, "total_invoices": total_invoices,
                "monthly": [{"month": m, "spend": series[m][0], "invoices": series[m][1]} for m in months],
                "status_split": status, "invoices_with_issues": checks["with_issues"], "issue_codes": checks["by_code"],
                "policy_documents": policy_docs, "recent_activity": activity}

    @staticmethod
    def _report_markdown(d: dict) -> str:
        change = "n/a" if d["spend_change_pct"] is None else f"{d['spend_change_pct']:+.1f}%"
        lines = [
            "### Finance report",
            "| Metric | This month | Last month |", "|---|---|---|",
            f"| Invoices | {d['this_month']['invoices']} | {d['last_month']['invoices']} |",
            f"| Spend (INR) | {d['this_month']['spend']:,.2f} | {d['last_month']['spend']:,.2f} |",
            f"| GST (INR) | {d['this_month']['gst']:,.2f} | {d['last_month']['gst']:,.2f} |",
            "", f"- Spend change vs last month: **{change}**",
            f"- Unpaid: **{d['unpaid']['invoices']}** invoices worth INR {d['unpaid']['value']:,.2f}",
            f"- Duplicate invoice groups: **{d['duplicate_groups']}**",
            f"- Pending approvals: **{d['pending_approvals']}**",
            "", "Top vendors by spend: " + (", ".join(f"{v['vendor']} ({v['spend']:,.0f})" for v in d["top_vendors"]) or "none yet"),
        ]
        return "\n".join(lines)
