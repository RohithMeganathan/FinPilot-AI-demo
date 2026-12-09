"""Natural language -> guarded SQL.

Correctness strategy (a SAFE query is not automatically a CORRECT query):
  1. Canonical intents (VAT total, duplicates, unpaid above X, quarter comparison, top vendors) are answered by
     hand-written, tested SQL, but only when the question has NO extra qualifiers we could silently ignore.
  2. Everything else goes to the LLM, then `check_intent` compares the SQL with the question
     (right column? invented filters? text compared to a number?). Mismatches trigger one repair attempt.
  3. If a verifiable query cannot be produced the user gets a clear refusal instead of a confident wrong number.
  4. With no LLM at all, loose templates are used as a clearly labelled offline fallback.
"""
from __future__ import annotations

import re
from datetime import date

from .llm import LLMUnavailable
from .prompts import SCHEMA_FOR_LLM
from .sql_guard import GuardError, execute_readonly

_LAST_MONTH = "strftime('%Y-%m', invoice_date) = strftime('%Y-%m', 'now', 'start of month', '-1 month')"
_THIS_MONTH = "strftime('%Y-%m', invoice_date) = strftime('%Y-%m', 'now')"
_QUARTER = "(CAST(strftime('%Y', invoice_date) AS INTEGER) * 4 + (CAST(strftime('%m', invoice_date) AS INTEGER) - 1) / 3)"
_NOW_QUARTER = "(CAST(strftime('%Y', 'now') AS INTEGER) * 4 + (CAST(strftime('%m', 'now') AS INTEGER) - 1) / 3)"

_UNITS = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "crore": 1e7, "crores": 1e7, "cr": 1e7, "k": 1e3, "thousand": 1e3}

# Words that carry no extra constraint. If a question contains any OTHER word, it is not "canonical".
_FILLER = frozenset(
    "what was is our the of a an show me give list all total for in which have has are do we with compare vs versus and to s "
    "this last month quarter quarters expense expenses spend vendors vendor invoices invoice unpaid above over than more rs inr "
    "lakh lakhs lac crore k thousand duplicate duplicates vat gst tax amount how much top most highest biggest by".split()
)


def parse_amount(text: str) -> float | None:
    m = re.search(r"(?:above|over|more than|greater than|exceeding|>)\s*(?:₹|rs\.?|inr)?\s*([\d,]*\.?\d+)\s*(lakhs?|lac|crores?|cr|k|thousand)?", text.lower())
    if not m:
        return None
    return float(m.group(1).replace(",", "")) * _UNITS.get(m.group(2) or "", 1)


def _period_cond(q: str) -> str | None:
    return _LAST_MONTH if "last month" in q else _THIS_MONTH if "this month" in q else None


def template_sql(question: str) -> str | None:
    q = question.lower()
    cond = _period_cond(q)
    and_cond = f" AND {cond}" if cond else ""
    where_cond = f" WHERE {cond}" if cond else ""
    if "duplicate" in q:
        return ("SELECT vendor, invoice_number, COUNT(*) AS copies, ROUND(SUM(total), 2) AS total_value "
                f"FROM invoices{where_cond} GROUP BY lower(trim(vendor)), invoice_number HAVING COUNT(*) > 1 ORDER BY copies DESC")
    if "unpaid" in q or "outstanding" in q or "overdue" in q:
        amount = parse_amount(q)
        where = "status = 'unpaid'"
        if "overdue" in q:
            where += " AND due_date < date('now')"
        if amount:
            where += f" AND total > {amount:.0f}"
        return f"SELECT id, vendor, invoice_number, invoice_date, due_date, total FROM invoices WHERE {where}{and_cond} ORDER BY total DESC"
    if "quarter" in q:
        return (
            "SELECT period, ROUND(SUM(total), 2) AS total_expense, COUNT(*) AS invoices FROM ("
            f"SELECT CASE WHEN {_QUARTER} = {_NOW_QUARTER} THEN 'this_quarter' "
            f"WHEN {_QUARTER} = {_NOW_QUARTER} - 1 THEN 'last_quarter' END AS period, total FROM invoices"
            ") WHERE period IS NOT NULL GROUP BY period"
        )
    if "vendor" in q and any(w in q for w in ("top", "most", "highest", "biggest")):
        return f"SELECT vendor, ROUND(SUM(total), 2) AS spend, COUNT(*) AS invoices FROM invoices{where_cond} GROUP BY vendor ORDER BY spend DESC LIMIT 5"
    if re.search(r"\b(vat|gst|tax)\b", q):
        return f"SELECT ROUND(SUM(tax), 2) AS total_gst, COUNT(*) AS invoices FROM invoices WHERE {cond or '1 = 1'}"
    if any(w in q for w in ("expense", "spend", "total", "how much")):
        return f"SELECT ROUND(SUM(total), 2) AS total_spend, COUNT(*) AS invoices FROM invoices WHERE {cond or '1 = 1'}"
    return None


def canonical_sql(question: str) -> str | None:
    """Hand-written SQL, but ONLY if every word is a known filler/intent word (so no qualifier is silently dropped)."""
    q = question.lower().replace("’", "").replace("'", "")
    tokens = re.findall(r"[a-z]+|\d[\d,.]*|₹", q)
    if any(t not in _FILLER and not t[0].isdigit() and t != "₹" for t in tokens):
        return None
    if "quarter" in q and "month" in q:
        return None  # mixed periods: let the LLM + intent check handle it
    return template_sql(question)


def _strip_literals(sql: str) -> str:
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def check_intent(question: str, sql: str) -> None:
    """Cheap semantic checks between question and SQL. Raises GuardError with a message the LLM can act on."""
    q, s = question.lower(), _strip_literals(sql).lower()
    if re.search(r"\b(vat|gst|tax)\b", q) and not re.search(r"\btax\b", s):
        raise GuardError("the question is about tax/VAT/GST, so the query must aggregate the tax column")
    if re.search(r"\b(tax|total|subtotal|tax_rate|qty|rate|amount)\s*(?:=|!=|<>|like)\s*''", s):
        raise GuardError("a numeric column is compared with text; VAT/GST is the tax column, not a text value")
    asks_status = re.search(r"\b(paid|unpaid|outstanding|overdue|pending|status)\b", q)
    if re.search(r"\bstatus\b", s) and not asks_status:
        raise GuardError("the query filters on status but the question does not mention payment status")
    if re.search(r"\b(unpaid|outstanding|overdue)\b", q) and not re.search(r"\bstatus\b", s):
        raise GuardError("the question is about unpaid invoices, so the query must filter on status = 'unpaid'")
    if "duplicate" in q and not re.search(r"\bhaving\b", s):
        raise GuardError("duplicates need GROUP BY vendor, invoice_number with HAVING COUNT(*) > 1")
    if re.search(r"\b(last|this) month\b", q) and not re.search(r"\bmonth\b|strftime|date\(", s):
        raise GuardError("the question names a month, so the query must filter invoice_date")
    if "quarter" in q and "strftime" not in s:
        raise GuardError("the question compares quarters, so the query must group by quarter of invoice_date")


def clean_sql(text: str) -> str:
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S | re.I)
    s = (m.group(1) if m else text).strip()
    return re.sub(r"^sql\s*:\s*", "", s, flags=re.I).strip()


def ask(question: str, db_path: str, llm, prompt_template: str, max_rows: int = 200, today: date | None = None,
        prompt_version: str | None = None, tenant: str = "default") -> dict:
    """Returns {sql, columns, rows, truncated, source, attempts}. Raises GuardError when no VERIFIABLE query exists.

    source: 'template' (canonical, tested SQL) | 'llm' (passed safety + intent checks) | 'template_offline' (no model available)
    """
    canon = canonical_sql(question)
    if canon:
        return {**execute_readonly(db_path, canon, max_rows, tenant=tenant), "source": "template", "attempts": 0}

    system = prompt_template.replace("{today}", (today or date.today()).isoformat()).replace("{schema}", SCHEMA_FOR_LLM)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": question}]
    last_error = "no query produced"

    try:
        for attempt in (1, 2):
            reply = llm.chat(messages, label="text_to_sql", prompt_version=prompt_version).text
            sql = clean_sql(reply)
            try:
                check_intent(question, sql)
                result = execute_readonly(db_path, sql, max_rows, tenant=tenant)
                return {**result, "source": "llm", "attempts": attempt}
            except GuardError as exc:
                last_error = str(exc)
                messages += [
                    {"role": "assistant", "content": reply},
                    {"role": "user", "content": f"That query was rejected: {exc}. Return a corrected single SELECT statement only."},
                ]
    except LLMUnavailable:
        sql = template_sql(question)  # offline mode: loose templates, clearly labelled
        if sql:
            return {**execute_readonly(db_path, sql, max_rows, tenant=tenant), "source": "template_offline", "attempts": 0}
        last_error = "no language model is available"

    raise GuardError(
        f"I could not build a query I can verify for this question ({last_error}). "
        "Try naming the metric and period, e.g. 'total GST last month' or 'unpaid invoices above 1 lakh'."
    )
