from app.documents import extract_invoice, norm_date, parse_invoice_text, to_number
from app.llm import FakeLLM
from app.validation import merge_fixes, validate_invoice
from conftest import sample


def codes(issues):
    return {i.code for i in issues}


def test_number_and_date_parsing():
    assert to_number("Rs. 1,00,000.50") == 100000.5
    assert to_number("₹ 2,500") == 2500
    assert norm_date("03/12/2026") == "2026-12-03"
    assert norm_date("5 Jan 2026") == "2026-01-05"
    assert norm_date("garbage") is None


def test_clean_invoice_has_no_issues():
    inv = extract_invoice(sample("INV-clean.txt"))
    assert inv["vendor"] == "Orion Software Licensing"
    assert (inv["subtotal"], inv["tax"], inv["total"], inv["tax_rate"]) == (50000, 9000, 59000, 18)
    assert len(inv["line_items"]) == 2 and inv["missing"] == []
    assert validate_invoice(inv) == []


def test_cgst_sgst_split_and_wrong_tax_detected_with_fix():
    inv = extract_invoice(sample("INV-wrong-tax.txt"))
    assert inv["tax"] == 16000 and inv["tax_rate"] == 18 and inv["invoice_date"] == "2026-12-03"
    issues = validate_invoice(inv)
    assert "TAX_AMOUNT_MISMATCH" in codes(issues)
    assert merge_fixes(issues) == {"tax": 18000.0, "total": 118000.0}


def test_bad_gstin_and_date_order():
    issues = validate_invoice(extract_invoice(sample("INV-bad-gstin.txt")))
    assert {"GSTIN_FORMAT", "DATE_ORDER"} <= codes(issues)


def test_missing_fields_reported_and_llm_fills_gaps():
    text = "Vendor: ACME\nInvoice No: A-1\nSubtotal: 100\nGST (18%): 18\nTotal: 118\n"
    assert extract_invoice(text)["missing"] == ["invoice_date"]
    llm = FakeLLM(['{"invoice_date": "04/12/2026"}'])
    inv = extract_invoice(text, llm, "extract")
    assert inv["invoice_date"] == "2026-12-04" and inv["extraction"] == "rules+llm" and inv["missing"] == []


def test_llm_outage_does_not_break_extraction():
    inv = extract_invoice("Vendor: ACME\nTotal: 10\n", FakeLLM(), "extract")
    assert "invoice_number" in inv["missing"]


def test_duplicate_detection(svc):
    from app import db
    with db.session(svc.settings.db_path) as c:
        row = c.execute("SELECT vendor, invoice_number FROM invoices LIMIT 1").fetchone()
        inv = parse_invoice_text(sample("INV-clean.txt")) | {"vendor": row["vendor"], "invoice_number": row["invoice_number"], "missing": []}
        assert "DUPLICATE" in codes(validate_invoice(inv, c))
