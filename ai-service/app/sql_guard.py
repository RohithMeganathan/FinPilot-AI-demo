"""Safe natural-language-to-SQL execution.

Defence in depth (an LLM-written query is untrusted input):
  1. Static check   - one SELECT/WITH statement, no comments, no write/DDL keywords, no schema qualifiers
  2. Read-only DB   - connection opened with mode=ro
  3. Tenant views   - TEMP VIEWS named `invoices` / `line_items` expose ONLY the caller's tenant; they shadow the real tables
  4. Authorizer     - SQLite denies any direct read of real tables or any other table
  5. Limits         - max rows returned and a wall-clock timeout
"""
from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

from .db import validate_tenant

ALLOWED_TABLES = frozenset({"invoices", "line_items"})
_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|replace|vacuum|reindex|truncate|"
    r"exec|execute|load_extension|begin|commit|rollback|savepoint|grant|revoke)\b",
    re.I,
)
_SCHEMA_QUALIFIER = re.compile(r"\b(main|temp|temporary)\s*\.", re.I)


class GuardError(ValueError):
    """The query was rejected before or during execution."""


def _strip_strings(sql: str) -> str:
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def validate_sql(sql: str, max_len: int = 2000) -> str:
    s = (sql or "").strip().rstrip(";").strip()
    if not s:
        raise GuardError("empty query")
    if len(s) > max_len:
        raise GuardError("query too long")
    scan = _strip_strings(s)
    if '"' in scan or "`" in scan or "[" in scan:
        raise GuardError("quoted identifiers are not allowed; use single quotes for text values")
    if "--" in scan or "/*" in scan:
        raise GuardError("comments are not allowed")
    if ";" in scan:
        raise GuardError("only one statement is allowed")
    if not re.match(r"^(select|with)\b", scan, re.I):
        raise GuardError("only SELECT queries are allowed")
    bad = _FORBIDDEN.search(scan)
    if bad:
        raise GuardError(f"keyword '{bad.group(1).upper()}' is not allowed")
    if _SCHEMA_QUALIFIER.search(scan):
        raise GuardError("schema-qualified names (main., temp.) are not allowed")
    return s


def _authorizer(action, arg1, arg2, db_name, source):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        if db_name == "main" and source is None:  # a top-level query touching a REAL table: only tenant views may do that
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK if arg1 in ALLOWED_TABLES else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_DENY if (arg2 or "").lower() == "load_extension" else sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _open_tenant_connection(db_path: str, tenant: str) -> sqlite3.Connection:
    t = validate_tenant(tenant)  # strict charset, so embedding it as a literal below is safe
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.execute(f"CREATE TEMP VIEW invoices AS SELECT * FROM main.invoices WHERE tenant_id = '{t}'")
    conn.execute(
        "CREATE TEMP VIEW line_items AS SELECT li.* FROM main.line_items li "
        f"JOIN main.invoices i ON i.id = li.invoice_id WHERE i.tenant_id = '{t}'"
    )
    conn.set_authorizer(_authorizer)  # installed AFTER the views exist
    return conn


def execute_readonly(db_path: str, sql: str, max_rows: int = 200, timeout_s: float = 5.0, tenant: str = "default") -> dict:
    safe = validate_sql(sql)
    conn = _open_tenant_connection(db_path, tenant)
    try:
        deadline = time.monotonic() + timeout_s
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        try:
            cur = conn.execute(safe)
            columns = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(max_rows + 1)
        except sqlite3.Error as exc:
            raise GuardError(f"SQL error: {exc}") from exc
    finally:
        conn.close()
    truncated = len(rows) > max_rows
    return {"sql": safe, "columns": columns, "rows": [list(r) for r in rows[:max_rows]], "truncated": truncated}
