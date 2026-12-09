"""Deterministic invoice validation. Money maths is NEVER left to an LLM."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import asdict, dataclass

GST_SLABS = (0.0, 0.25, 3.0, 5.0, 12.0, 18.0, 28.0)
GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
TOL = 0.011


@dataclass
class Issue:
    code: str
    severity: str  # high | medium | low
    field: str
    message: str
    suggested_fix: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def validate_invoice(inv: dict, conn: sqlite3.Connection | None = None, invoice_id: int | None = None,
                     tenant: str = "default") -> list[Issue]:
    issues: list[Issue] = []

    for key in inv.get("missing") or []:
        issues.append(Issue("MISSING_FIELD", "high", key, f"Required field '{key}' was not found"))
    if issues:
        return issues  # nothing else can be trusted

    subtotal, tax, total = float(inv["subtotal"]), float(inv["tax"]), float(inv["total"])
    rate = inv.get("tax_rate")

    if inv.get("gstin") and not GSTIN_RE.match(inv["gstin"]):
        issues.append(Issue("GSTIN_FORMAT", "medium", "gstin", f"GSTIN '{inv['gstin']}' is not a valid 15-character GSTIN"))
    elif not inv.get("gstin"):
        issues.append(Issue("GSTIN_MISSING", "low", "gstin", "Vendor GSTIN is missing (needed to claim input tax credit)"))

    items = inv.get("line_items") or []
    if items:
        line_sum = round(sum(i["amount"] for i in items), 2)
        if abs(line_sum - subtotal) > TOL:
            issues.append(Issue("LINE_SUM_MISMATCH", "high", "subtotal",
                                f"Line items add up to {line_sum:,.2f} but subtotal is {subtotal:,.2f}; needs human review"))

    if rate is not None:
        if not any(abs(rate - s) < 0.01 for s in GST_SLABS):
            issues.append(Issue("TAX_RATE_INVALID", "high", "tax_rate", f"GST rate {rate}% is not a standard slab"))
        else:
            expected = round(subtotal * rate / 100, 2)
            if abs(expected - tax) > TOL:
                issues.append(Issue("TAX_AMOUNT_MISMATCH", "high", "tax",
                                    f"Tax is {tax:,.2f} but {rate}% of {subtotal:,.2f} is {expected:,.2f}",
                                    {"tax": expected, "total": round(subtotal + expected, 2)}))
    elif subtotal:
        implied = round(tax / subtotal * 100, 2)
        if not any(abs(implied - s) < 0.05 for s in GST_SLABS):
            issues.append(Issue("TAX_RATE_INVALID", "high", "tax", f"Implied tax rate {implied}% is not a standard GST slab"))

    if not any(i.code == "TAX_AMOUNT_MISMATCH" for i in issues) and abs(subtotal + tax - total) > TOL:
        issues.append(Issue("TOTAL_MISMATCH", "high", "total",
                            f"Total is {total:,.2f} but subtotal + tax is {subtotal + tax:,.2f}",
                            {"total": round(subtotal + tax, 2)}))

    if inv.get("due_date") and inv["due_date"] < inv["invoice_date"]:
        issues.append(Issue("DATE_ORDER", "medium", "due_date", "Due date is earlier than invoice date"))

    if conn is not None:
        dup = conn.execute(
            "SELECT id FROM invoices WHERE tenant_id = ? AND lower(trim(vendor)) = lower(trim(?)) AND invoice_number = ? AND id != ?",
            (tenant, inv["vendor"], inv["invoice_number"], invoice_id or -1),
        ).fetchone()
        if dup:
            issues.append(Issue("DUPLICATE", "high", "invoice_number",
                                f"Invoice {inv['invoice_number']} from {inv['vendor']} already exists (id {dup['id']})"))
    return issues


def merge_fixes(issues: list[Issue]) -> dict:
    fixes: dict = {}
    for i in issues:
        if i.suggested_fix:
            fixes.update(i.suggested_fix)
    return fixes
