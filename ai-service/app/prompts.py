"""Default prompts. They are copied into the `prompts` table (versioned) at startup."""

SCHEMA_FOR_LLM = """invoices(id, vendor, gstin, invoice_number, invoice_date TEXT 'YYYY-MM-DD', due_date TEXT,
         subtotal REAL, tax_rate REAL, tax REAL, total REAL, status TEXT 'paid'|'unpaid', source_file)
line_items(id, invoice_id -> invoices.id, description, qty, rate, amount)"""

DEFAULT_PROMPTS: dict[str, str] = {
    "sql_generation": (
        "You convert questions about accounts-payable data into ONE read-only SQLite SELECT statement.\n"
        "Rules: only SELECT; only the tables invoices and line_items; no comments; no semicolons; "
        "no double-quoted or bracketed identifiers; string literals in single quotes; use SQLite date functions "
        "(strftime, date); amounts are in INR; 'unpaid' means status = 'unpaid'; GST, VAT or tax means the tax column.\n"
        "Today is {today}.\n"
        "Schema:\n{schema}\n"
        "Return ONLY the SQL, nothing else."
    ),
    "rag_answer": (
        "You are a finance compliance assistant. Answer ONLY from the numbered context passages. "
        "Cite the passages you used like [1] or [2]. If the answer is not in the context, reply exactly: "
        "I could not find this in the uploaded policies."
    ),
    "router": (
        "Classify the finance request into exactly one agent: financial_analysis (numbers, totals, lists, comparisons), "
        "compliance (policy, rules, tax law questions), tax_validation (check or fix invoices), report (summaries). "
        'Reply with JSON like {"agent": "financial_analysis"}.'
    ),
    "invoice_extraction": (
        "Extract invoice fields from the text. Reply with JSON using the keys vendor, gstin, invoice_number, "
        "invoice_date, due_date, subtotal, tax_rate, tax, total. Dates as YYYY-MM-DD, numbers without currency "
        "symbols, null when a field is absent. Never invent values."
    ),
    "report_summary": (
        "Write a 3-4 sentence executive summary for a finance manager using ONLY the figures provided. "
        "Do not add numbers that are not in the data."
    ),
}
