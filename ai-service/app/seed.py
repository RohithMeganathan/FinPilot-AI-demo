"""Demo data: synthetic vendors/invoices (with deliberate problems) + the sample policy document.

    python -m app.seed
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path

from . import db
from .config import ROOT
from .services import Services, build_services

VENDORS = [
    ("Sharma Office Supplies Pvt Ltd", "33AAACS1234A1Z5"),
    ("Kaveri Cloud Services", "33AABCK5678B1Z2"),
    ("Metro Logistics India", "27AAACM9012C1Z7"),
    ("BrightPrint Solutions", "29AABCB3456D1Z9"),
    ("Nila Facility Management", "33AAACN7890E1Z3"),
    ("Orion Software Licensing", "07AAACO2345F1Z6"),
]


def seed_invoices(db_path: str, today: date | None = None, tenant: str = "default") -> int:
    rnd = random.Random(42)
    today = today or date.today()
    with db.session(db_path) as c:
        if c.execute("SELECT COUNT(*) FROM invoices WHERE tenant_id = ?", (tenant,)).fetchone()[0]:
            return 0
        rows = []
        for i in range(30):
            vendor, gstin = VENDORS[i % len(VENDORS)]
            inv_date = today - timedelta(days=i * 8 + 2)
            subtotal = float(rnd.choice([12000, 25000, 48000, 75000, 96000, 125000, 180000, 240000]))
            rate = rnd.choice([18, 18, 18, 12, 5])
            tax = round(subtotal * rate / 100, 2)
            rows.append([tenant, vendor, gstin, f"INV-{inv_date.year}-{1000 + i}", inv_date.isoformat(),
                         (inv_date + timedelta(days=30)).isoformat(), subtotal, rate, tax, round(subtotal + tax, 2),
                         "paid" if i % 3 == 0 else "unpaid", "seed"])
        rows[4][8] = round(rows[4][8] - 500, 2)        # wrong tax amount (total left consistent with the wrong tax)
        rows[4][9] = round(rows[4][6] + rows[4][8], 2)
        rows[11][9] = round(rows[11][9] + 1000, 2)     # total does not equal subtotal + tax
        dup = list(rows[7])                            # exact duplicate invoice number from the same vendor
        rows.append(dup)
        c.executemany(
            "INSERT INTO invoices(tenant_id,vendor,gstin,invoice_number,invoice_date,due_date,subtotal,tax_rate,tax,total,status,source_file) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
    return len(rows)


def seed_policies(svc: Services, tenant: str = "default") -> int:
    folder = ROOT / "data" / "policies"
    total = 0
    with db.session(svc.settings.db_path) as c:
        for f in sorted(folder.glob("*.md")):
            total += svc.rag.add_document(c, f.name, f.read_text(encoding="utf-8"), tenant)
    return total


if __name__ == "__main__":
    svc = build_services()
    print(f"invoices inserted: {seed_invoices(svc.settings.db_path)}")
    print(f"policy chunks indexed: {seed_policies(svc)} (using embedder: {svc.llm.embed_model})")
