import sqlite3

import pytest

from app import approvals, db
from app.agents import keyword_route
from app.llm import FakeLLM
from conftest import sample


@pytest.mark.parametrize("question,agent", [
    ("What was our total VAT last month?", "financial_analysis"),
    ("Which vendors have duplicate invoices?", "financial_analysis"),
    ("Show unpaid invoices above ₹1 lakh", "financial_analysis"),
    ("Compare this quarter's expenses with last quarter", "financial_analysis"),
    ("Who approves invoices above 5 lakh according to our policy?", "compliance"),
    ("Check invoices for tax errors", "tax_validation"),
    ("Generate the monthly report", "report"),
])
def test_keyword_routing(question, agent):
    assert keyword_route(question) == agent


def test_sql_questions_work_offline(svc):
    r = svc.orchestrator.handle("Show unpaid invoices above ₹1 lakh")
    assert r.agent == "financial_analysis" and r.source == "template" and r.rows
    assert all(row[5] > 100000 for row in r.rows)  # total column

    r = svc.orchestrator.handle("Which vendors have duplicate invoices?")
    assert r.rows and r.rows[0][2] >= 2

    r = svc.orchestrator.handle("What was our total VAT last month?")
    assert r.columns[0] == "total_gst" and r.status == "ok"

    r = svc.orchestrator.handle("Compare this quarter's expenses with last quarter")
    assert {row[0] for row in r.rows} <= {"this_quarter", "last_quarter"} and r.rows


def test_llm_sql_is_guarded_and_self_repairs(svc):
    replies = ["DELETE FROM invoices", "```sql\nSELECT COUNT(*) AS n FROM invoices\n```"]
    svc.orchestrator.llm = FakeLLM(replies)
    r = svc.orchestrator.handle("how many invoices do we have?")
    assert r.status == "ok" and r.source == "llm" and r.rows[0][0] >= 30
    with db.session(svc.settings.db_path) as c:
        assert c.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] >= 30  # nothing was deleted


def test_unsafe_llm_output_falls_back_to_blocked(svc):
    svc.orchestrator.llm = FakeLLM(lambda m, j: "DROP TABLE invoices")
    r = svc.orchestrator.handle("tell me something unanswerable zzz")
    assert r.status == "blocked"


def test_upload_pipeline_creates_proposal_not_a_write(svc):
    out = svc.orchestrator.process_document("INV-wrong-tax.txt", sample("INV-wrong-tax.txt"), user="rohith")
    assert out["stored"] and out["proposal_id"]
    with db.session(svc.settings.db_path) as c:
        before = c.execute("SELECT tax, total FROM invoices WHERE id = ?", (out["invoice_id"],)).fetchone()
        assert (before["tax"], before["total"]) == (16000, 116000)  # unchanged until a human approves
        res = approvals.approve(c, out["proposal_id"], "finance.manager")
        assert res["status"] == "executed"
        after = c.execute("SELECT tax, total FROM invoices WHERE id = ?", (out["invoice_id"],)).fetchone()
        assert (after["tax"], after["total"]) == (18000, 118000)
        events = [r["event"] for r in approvals.recent_audit(c)]
        assert "proposal.created" in events and "proposal.approved" in events


def test_duplicate_upload_is_blocked(svc):
    first = svc.orchestrator.process_document("a.txt", sample("INV-clean.txt"))
    again = svc.orchestrator.process_document("b.txt", sample("INV-clean.txt"))
    assert first["stored"] and not again["stored"]
    assert any(i["code"] == "DUPLICATE" for i in again["issues"])


def test_approval_is_single_use_and_whitelisted(svc):
    with db.session(svc.settings.db_path) as c:
        pid = approvals.create_proposal(c, agent="t", action="update_invoice_fields",
                                        payload={"invoice_id": 1, "fields": {"total": 1.0}}, summary="x")
        assert approvals.approve(c, pid, "u1")["status"] == "executed"
        with pytest.raises(approvals.ApprovalError):
            approvals.approve(c, pid, "u2")  # second approval must not execute again
        with pytest.raises(approvals.ApprovalError):
            approvals.create_proposal(c, agent="t", action="update_invoice_fields",
                                      payload={"invoice_id": 1, "fields": {"vendor": "hacked"}}, summary="x")
        with pytest.raises(approvals.ApprovalError):
            approvals.create_proposal(c, agent="t", action="drop_database", payload={}, summary="x")


def test_reject_leaves_data_alone(svc):
    with db.session(svc.settings.db_path) as c:
        old = c.execute("SELECT total FROM invoices WHERE id = 2").fetchone()[0]
        pid = approvals.create_proposal(c, agent="t", action="update_invoice_fields",
                                        payload={"invoice_id": 2, "fields": {"total": 1.0}}, summary="x")
        approvals.reject(c, pid, "u1", "not correct")
        assert c.execute("SELECT total FROM invoices WHERE id = 2").fetchone()[0] == old


def test_scan_proposes_fixes_without_duplicating(svc):
    r1 = svc.orchestrator.handle("Check invoices for tax errors")
    assert r1.agent == "tax_validation" and len(r1.proposals) >= 2  # seeded wrong tax + wrong total
    r2 = svc.orchestrator.handle("Check invoices for tax errors")
    assert r2.proposals == []  # already pending, no duplicates


def test_report_and_compliance_agents(svc):
    rep = svc.orchestrator.handle("Generate the monthly report")
    assert rep.agent == "report" and "Finance report" in rep.answer and rep.data["unpaid"]["invoices"] > 0
    comp = svc.orchestrator.handle("Who approves invoices above 5 lakh according to our policy?")
    assert comp.agent == "compliance" and comp.citations


def test_traces_are_recorded(svc):
    svc.orchestrator.handle("What was our total VAT last month?")
    s = svc.tracer.summary()
    assert s["traces"] == 1 and s["error_rate"] == 0 and any(x["name"] == "tool:text_to_sql" for x in s["by_span"])
    assert svc.tracer.recent(1)[0]["spans"]


def test_llm_router_with_bad_output_falls_back(svc):
    svc.orchestrator.route_with_llm = True
    svc.orchestrator.llm = FakeLLM(lambda m, j: "not json")
    assert svc.orchestrator.route("monthly report", svc.orchestrator.llm) == "report"
