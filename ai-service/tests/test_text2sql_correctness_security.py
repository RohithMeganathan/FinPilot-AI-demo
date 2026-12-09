"""Regression tests for the issues found in the audit (live VAT query was answered with SUM(total) + invented filters)."""
import pytest

from app import db, documents
from app.llm import FakeLLM
from app.security import api_key_ok
from app.sql_guard import GuardError
from app.text2sql import ask, canonical_sql, check_intent

BAD_VAT_SQL = "SELECT SUM(total) FROM invoices WHERE status = 'unpaid' AND tax = 'VAT'"  # exact audit finding


def test_audit_bad_vat_query_is_rejected_by_intent_check():
    with pytest.raises(GuardError):
        check_intent("What was our total VAT last month?", BAD_VAT_SQL)


@pytest.mark.parametrize("question,sql", [
    ("gst charged by Kaveri last month", "SELECT SUM(total) FROM invoices WHERE vendor = 'Kaveri'"),            # wrong column
    ("total invoices", "SELECT COUNT(*) FROM invoices WHERE status = 'unpaid'"),                                # invented filter
    ("unpaid invoices from Kaveri", "SELECT * FROM invoices WHERE vendor = 'Kaveri'"),                          # dropped filter
    ("duplicate invoices from Kaveri", "SELECT vendor FROM invoices WHERE vendor = 'Kaveri'"),                  # no HAVING
    ("spend last month by Kaveri", "SELECT SUM(total) FROM invoices WHERE vendor = 'Kaveri'"),                  # no month filter
])
def test_intent_check_rejects_mismatches(question, sql):
    with pytest.raises(GuardError):
        check_intent(question, sql)


def test_intent_check_accepts_correct_sql():
    check_intent("gst charged by Kaveri last month",
                 "SELECT SUM(tax) FROM invoices WHERE vendor = 'Kaveri' AND strftime('%Y-%m', invoice_date) = '2026-11'")


def test_canonical_only_when_no_extra_qualifier():
    assert canonical_sql("What was our total VAT last month?")
    assert canonical_sql("Show unpaid invoices above ₹1 lakh")
    assert canonical_sql("Show unpaid invoices from Kaveri above 1 lakh") is None   # vendor filter would be dropped
    assert canonical_sql("total gst for Orion Software last month") is None
    assert "strftime" in canonical_sql("unpaid invoices last month")                 # period is honoured, not ignored
    assert "due_date < date('now')" not in canonical_sql("unpaid invoices above 1 lakh")


def test_wrong_llm_sql_is_repaired_then_accepted(svc):
    good = ("SELECT ROUND(SUM(tax), 2) AS gst FROM invoices WHERE vendor = 'Kaveri Cloud Services' "
            "AND strftime('%Y-%m', invoice_date) = strftime('%Y-%m', 'now', 'start of month', '-1 month')")
    llm = FakeLLM([BAD_VAT_SQL, good])
    out = ask("What was the GST charged by Kaveri Cloud Services last month?", svc.settings.db_path, llm, "sys {schema} {today}")
    assert out["source"] == "llm" and out["attempts"] == 2 and "SUM(tax)" in out["sql"]


def test_unverifiable_answer_is_refused_not_guessed(svc):
    llm = FakeLLM(lambda m, j: BAD_VAT_SQL)
    with pytest.raises(GuardError, match="could not build a query I can verify"):
        ask("What was the GST charged by Kaveri Cloud Services last month?", svc.settings.db_path, llm, "sys {schema} {today}")


def test_offline_fallback_is_labelled(svc):
    out = ask("how much did we spend this month on stuff", svc.settings.db_path, FakeLLM(), "sys")
    assert out["source"] == "template_offline"


def test_readme_questions_through_orchestrator(svc):
    gst = svc.orchestrator.handle("What was our total VAT last month?")
    assert gst.status == "ok" and "SUM(tax)" in gst.sql and gst.source == "template"


# ---------------------------------------------------------------- uploads
@pytest.mark.parametrize("name,data", [
    ("x.exe", b"MZ"), ("x.pdf", b"not a pdf"), ("x.xlsx", b"not a zip"), ("x.txt", b"\x00\x01binary"), ("x.txt", b""),
    ("x.txt", b"a" * (documents.MAX_FILE_BYTES + 1)),
])
def test_bad_uploads_are_rejected(name, data):
    with pytest.raises(ValueError):
        documents.validate_upload(name, data)


def test_good_uploads_pass():
    documents.validate_upload("a.txt", b"Vendor: X")
    documents.validate_upload("a.pdf", b"%PDF-1.7 ...")
    documents.validate_upload("a.xlsx", b"PK\x03\x04...")


# ---------------------------------------------------------------- service key
def test_api_key_check():
    assert api_key_ok("", None)                      # dev mode, no key configured
    assert api_key_ok("secret", "secret")
    assert not api_key_ok("secret", None)
    assert not api_key_ok("secret", "wrong")
