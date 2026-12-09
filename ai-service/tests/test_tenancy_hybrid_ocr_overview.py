import json
import sqlite3
from pathlib import Path

import pytest

from app import approvals, db, documents
from app.config import Settings
from app.llm import FakeLLM
from app.llmops import compare_retrieval_modes
from app.rag import RagStore
from app.seed import seed_invoices, seed_policies
from app.services import build_services
from app.sql_guard import GuardError, execute_readonly
from conftest import sample

EVAL = json.loads((Path(__file__).resolve().parent.parent / "data" / "eval" / "rag_eval.json").read_text(encoding="utf-8"))


def count(svc, tenant):
    return execute_readonly(svc.settings.db_path, "SELECT COUNT(*) FROM invoices", tenant=tenant)["rows"][0][0]


# ---------------------------------------------------------------- tenant isolation
def test_sql_sees_only_own_tenant(svc):
    base = count(svc, "default")
    svc.orchestrator.process_document("a.txt", sample("INV-clean.txt"), tenant="acme")
    assert count(svc, "acme") == 1 and count(svc, "default") == base


@pytest.mark.parametrize("sql", [
    "SELECT * FROM main.invoices", "SELECT * FROM temp.invoices", "SELECT * FROM approvals", "SELECT name FROM sqlite_master",
    "SELECT * FROM audit_log", "SELECT * FROM rag_chunks",
])
def test_sql_cannot_escape_tenant_view(svc, sql):
    with pytest.raises(GuardError):
        execute_readonly(svc.settings.db_path, sql, tenant="acme")


def test_line_items_are_tenant_scoped(svc):
    svc.orchestrator.process_document("a.txt", sample("INV-clean.txt"), tenant="acme")
    rows = execute_readonly(svc.settings.db_path, "SELECT COUNT(*) FROM line_items", tenant="acme")["rows"]
    assert rows[0][0] == 2
    assert execute_readonly(svc.settings.db_path, "SELECT COUNT(*) FROM line_items", tenant="nobody")["rows"][0][0] == 0


def test_bad_tenant_id_rejected(svc):
    with pytest.raises(ValueError):
        db.validate_tenant("x'; DROP TABLE invoices; --")
    with pytest.raises(ValueError):
        execute_readonly(svc.settings.db_path, "SELECT 1", tenant="a b")


def test_same_invoice_allowed_in_two_tenants_but_not_twice_in_one(svc):
    o = svc.orchestrator
    assert o.process_document("a.txt", sample("INV-clean.txt"), tenant="t1")["stored"]
    assert o.process_document("a.txt", sample("INV-clean.txt"), tenant="t2")["stored"]
    assert not o.process_document("a.txt", sample("INV-clean.txt"), tenant="t1")["stored"]


def test_approvals_cannot_cross_tenants(svc):
    out = svc.orchestrator.process_document("w.txt", sample("INV-wrong-tax.txt"), tenant="t1")
    pid = out["proposal_id"]
    with db.session(svc.settings.db_path) as c:
        assert approvals.list_proposals(c, tenant="t2") == []
        with pytest.raises(approvals.ApprovalError):
            approvals.approve(c, pid, "mallory", tenant="t2")
        with pytest.raises(approvals.ApprovalError):
            approvals.create_proposal(c, agent="x", action="update_invoice_fields", tenant="t2",
                                      payload={"invoice_id": out["invoice_id"], "fields": {"total": 1.0}}, summary="x")
        assert approvals.approve(c, pid, "alice", tenant="t1")["status"] == "executed"


def test_rag_and_traces_and_audit_are_tenant_scoped(svc):
    with db.session(svc.settings.db_path) as c:
        assert svc.rag.search(c, "approval limit invoices", tenant="other") == []
        assert svc.rag.answer(c, "Who approves invoices above 5 lakh?", "sys", tenant="other")["mode"] == "refused"
        assert svc.rag.list_documents(c, "other") == []
    svc.orchestrator.handle("What was our total VAT last month?", tenant="t1")
    assert svc.tracer.summary("t1")["traces"] == 1 and svc.tracer.summary("t2")["traces"] == 0
    assert svc.tracer.recent(5, "t2") == []


def test_migration_from_pre_tenant_database(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE invoices (id INTEGER PRIMARY KEY AUTOINCREMENT, vendor TEXT NOT NULL, gstin TEXT, invoice_number TEXT NOT NULL,
            invoice_date TEXT NOT NULL, due_date TEXT, subtotal REAL NOT NULL, tax_rate REAL, tax REAL NOT NULL, total REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'unpaid', source_file TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE rag_documents (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE rag_chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL REFERENCES rag_documents(id) ON DELETE CASCADE,
            chunk_index INTEGER NOT NULL, text TEXT NOT NULL, embed_model TEXT NOT NULL, embedding TEXT NOT NULL);
        CREATE TABLE approvals (id INTEGER PRIMARY KEY, agent TEXT, action TEXT, payload TEXT, summary TEXT, status TEXT, created_by TEXT,
            decided_by TEXT, decided_at TEXT, result TEXT, created_at TEXT);
        CREATE TABLE audit_log (id INTEGER PRIMARY KEY, ts TEXT, actor TEXT, event TEXT, entity TEXT, detail TEXT);
        CREATE TABLE traces (id TEXT PRIMARY KEY, question TEXT, agent TEXT, user TEXT, started_at TEXT, latency_ms INTEGER, status TEXT, error TEXT);
        INSERT INTO invoices(vendor, invoice_number, invoice_date, subtotal, tax, total) VALUES ('V', 'N1', '2026-01-01', 100, 18, 118);
        INSERT INTO rag_documents(name) VALUES ('policy.md');
        INSERT INTO rag_chunks(document_id, chunk_index, text, embed_model, embedding) VALUES (1, 0, 'hello world policy', 'm', '[1]');
    """)
    old.commit(); old.close()

    db.init_db(path)
    db.init_db(path)  # idempotent
    c = sqlite3.connect(path)
    assert c.execute("SELECT tenant_id FROM invoices").fetchone()[0] == "default"
    assert c.execute("SELECT tenant_id, name FROM rag_documents").fetchone() == ("default", "policy.md")
    assert c.execute("SELECT COUNT(*) FROM rag_chunks").fetchone()[0] == 1  # chunks survived the table rebuild
    c.execute("INSERT INTO rag_documents(tenant_id, name) VALUES ('other', 'policy.md')")  # same name, other tenant: now allowed
    assert execute_readonly(path, "SELECT COUNT(*) FROM invoices")["rows"][0][0] == 1


# ---------------------------------------------------------------- hybrid RAG + lifecycle
def test_hybrid_not_worse_than_vector_and_refuses_off_topic(svc):
    with db.session(svc.settings.db_path) as c:
        report = compare_retrieval_modes(svc.rag, c, EVAL)
    v, h = report["vector"], report["hybrid"]
    assert h["hit_rate"] >= v["hit_rate"] and h["hit_rate"] >= 0.85, report
    assert h["refusal_accuracy"] == 1.0 and h["refusal_cases"] >= 4


def test_keyword_match_rescues_exact_terms(svc):
    with db.session(svc.settings.db_path) as c:
        hits = svc.rag.search(c, "CGST SGST IGST split intra-state", k=1)
    assert "CGST" in hits[0].text


def test_document_lifecycle(svc):
    class Other(FakeLLM):
        embed_model = "other-model"
    with db.session(svc.settings.db_path) as c:
        docs = svc.rag.list_documents(c)
        assert docs and docs[0]["name"] == "finance_policy.md" and docs[0]["chunks"] > 0 and docs[0]["stale"] is False
        store2 = RagStore(Other())
        assert store2.list_documents(c)[0]["stale"] is True            # embedded with a different model: needs reindex
        assert store2.search(c, "payment terms") == []                  # and invisible to the new model until reindexed
        assert store2.reindex_document(c, docs[0]["id"]) == docs[0]["chunks"]
        assert store2.list_documents(c)[0]["stale"] is False
        assert store2.search(c, "payment terms")
        with pytest.raises(KeyError):
            svc.rag.reindex_document(c, docs[0]["id"], tenant="other")
        assert svc.rag.delete_document(c, docs[0]["id"], tenant="other") is False
        assert svc.rag.delete_document(c, docs[0]["id"]) is True
        assert svc.rag.list_documents(c) == []


# ---------------------------------------------------------------- OCR + confidence
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def test_image_upload_uses_ocr_and_lowers_confidence():
    text, meta = documents.extract_text_with_meta("scan.png", PNG, ocr=lambda b: sample("INV-clean.txt"))
    assert meta == {"ocr": True}
    clean = documents.extract_invoice(text)
    scanned = documents.extract_invoice(text, ocr_used=True)
    assert scanned["ocr_used"] and scanned["confidence"] < clean["confidence"]
    assert all(v < 0.9 for v in scanned["field_confidence"].values())


def test_llm_filled_fields_have_low_confidence():
    llm = FakeLLM(['{"invoice_date": "2026-12-04"}'])
    inv = documents.extract_invoice("Vendor: A\nInvoice No: X1\nSubtotal: 100\nGST (18%): 18\nTotal: 118\n", llm, "p")
    assert inv["field_confidence"]["invoice_date"] < inv["field_confidence"]["vendor"]


def test_missing_ocr_engine_gives_clear_error():
    try:
        import pytesseract  # noqa: F401
        pytest.skip("pytesseract installed")
    except ImportError:
        with pytest.raises(documents.OCRUnavailable, match="pytesseract"):
            documents.extract_text_with_meta("scan.jpg", b"\xff\xd8\xff" + b"0" * 32)


def test_fake_image_is_rejected():
    with pytest.raises(ValueError):
        documents.validate_upload("x.png", b"not an image")


def test_scanned_invoice_end_to_end(svc):
    out = svc.orchestrator.process_document("scan.png", sample("INV-wrong-tax.txt"), tenant="t9", ocr_used=True)
    assert out["stored"] and out["invoice"]["ocr_used"] is True and out["proposal_id"]
    assert out["proposed_fixes"] == {"tax": 18000.0, "total": 118000.0} and out["originals"]["tax"] == 16000


# ---------------------------------------------------------------- overview + approval before/after
def test_overview_uses_real_data(svc):
    o = svc.orchestrator.overview()
    assert o["total_invoices"] >= 30 and len(o["monthly"]) == 6 and o["invoices_with_issues"] >= 2
    assert sum(m["invoices"] for m in o["monthly"]) > 0 and o["policy_documents"] == 1
    assert {s["status"] for s in o["status_split"]} == {"paid", "unpaid"}


def test_overview_for_empty_tenant_has_zeros_not_fake_numbers(svc):
    o = svc.orchestrator.overview("brand-new")
    assert o["total_invoices"] == 0 and o["this_month"]["spend"] == 0 and o["unpaid"]["invoices"] == 0
    assert all(m["spend"] == 0 for m in o["monthly"]) and o["recent_activity"] == [] and o["policy_documents"] == 0


def test_proposal_shows_current_values_then_before_after_when_done(svc):
    out = svc.orchestrator.process_document("w.txt", sample("INV-wrong-tax.txt"), tenant="t1")
    with db.session(svc.settings.db_path) as c:
        p = approvals.list_proposals(c, "pending", tenant="t1")[0]
        assert p["current"] == {"tax": 16000.0, "total": 116000.0} and p["invoice"]["vendor"] == "Kaveri Cloud Services"
        approvals.approve(c, p["id"], "alice", tenant="t1")
        done = approvals.list_proposals(c, "executed", tenant="t1")[0]
        assert done["outcome"]["before"] == {"tax": 16000.0, "total": 116000.0} and done["outcome"]["after"]["tax"] == 18000.0
        assert done["decided_by"] == "alice"
