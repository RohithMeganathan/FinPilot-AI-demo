"""SQLite schema, migrations and connection helpers (swap for SQL Server / PostgreSQL + pgvector in production).

Multi-tenancy: every business table carries `tenant_id`. Application code ALWAYS filters by it, and the
text-to-SQL path additionally runs on per-request TEMP VIEWS that only expose one tenant's rows.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DEFAULT_TENANT = "default"
_TENANT_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")


def validate_tenant(tenant: str | None) -> str:
    t = tenant or DEFAULT_TENANT
    if not _TENANT_RE.fullmatch(t):
        raise ValueError("invalid tenant id (use 1-40 letters, digits, '-' or '_')")
    return t


SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id      TEXT NOT NULL DEFAULT 'default',
    vendor         TEXT NOT NULL,
    gstin          TEXT,
    invoice_number TEXT NOT NULL,
    invoice_date   TEXT NOT NULL,          -- ISO yyyy-mm-dd
    due_date       TEXT,
    subtotal       REAL NOT NULL,
    tax_rate       REAL,
    tax            REAL NOT NULL,
    total          REAL NOT NULL,
    status         TEXT NOT NULL DEFAULT 'unpaid' CHECK (status IN ('paid','unpaid')),
    source_file    TEXT,
    created_at     TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS line_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id  INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    description TEXT,
    qty         REAL,
    rate        REAL,
    amount      REAL
);
CREATE TABLE IF NOT EXISTS rag_documents (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id  TEXT NOT NULL DEFAULT 'default',
    name       TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (tenant_id, name)
);
CREATE TABLE IF NOT EXISTS rag_chunks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id  INTEGER NOT NULL REFERENCES rag_documents(id) ON DELETE CASCADE,
    chunk_index  INTEGER NOT NULL,
    text         TEXT NOT NULL,
    embed_model  TEXT NOT NULL,
    embedding    TEXT NOT NULL              -- JSON array; pgvector column in production
);
CREATE TABLE IF NOT EXISTS approvals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id  TEXT NOT NULL DEFAULT 'default',
    agent      TEXT NOT NULL,
    action     TEXT NOT NULL,
    payload    TEXT NOT NULL,
    summary    TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',   -- pending | approving | executed | rejected | failed
    created_by TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    result     TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    ts        TEXT DEFAULT CURRENT_TIMESTAMP,
    actor     TEXT NOT NULL,
    event     TEXT NOT NULL,
    entity    TEXT,
    detail    TEXT
);
CREATE TABLE IF NOT EXISTS traces (
    id         TEXT PRIMARY KEY,
    tenant_id  TEXT NOT NULL DEFAULT 'default',
    question   TEXT,
    agent      TEXT,
    user       TEXT,
    started_at TEXT DEFAULT CURRENT_TIMESTAMP,
    latency_ms INTEGER,
    status     TEXT,
    error      TEXT
);
CREATE TABLE IF NOT EXISTS spans (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id          TEXT NOT NULL,
    name              TEXT NOT NULL,
    kind              TEXT NOT NULL,        -- llm | tool | agent
    latency_ms        INTEGER,
    prompt_tokens     INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    model             TEXT,
    prompt_version    TEXT,
    status            TEXT,
    error             TEXT
);
CREATE TABLE IF NOT EXISTS prompts (
    name       TEXT NOT NULL,
    version    INTEGER NOT NULL,
    template   TEXT NOT NULL,
    active     INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (name, version)
);
"""


def connect(path: str) -> sqlite3.Connection:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def migrate(path: str) -> None:
    """Upgrade databases created before multi-tenancy. Idempotent; existing rows become tenant 'default'."""
    conn = sqlite3.connect(path, isolation_level=None)  # autocommit: we control the transaction
    try:
        for table in ("invoices", "approvals", "audit_log", "traces"):
            if "tenant_id" not in _columns(conn, table):
                conn.execute(f"ALTER TABLE {table} ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default'")
        if "tenant_id" not in _columns(conn, "rag_documents"):  # UNIQUE(name) must become UNIQUE(tenant_id, name)
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute("BEGIN")
            conn.execute("""CREATE TABLE rag_documents_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL DEFAULT 'default', name TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE (tenant_id, name))""")
            conn.execute("INSERT INTO rag_documents_new(id, name, created_at) SELECT id, name, created_at FROM rag_documents")
            conn.execute("DROP TABLE rag_documents")
            conn.execute("ALTER TABLE rag_documents_new RENAME TO rag_documents")
            conn.execute("COMMIT")
            conn.execute("PRAGMA foreign_keys = ON")
        for stmt in (
            "CREATE INDEX IF NOT EXISTS ix_invoices_tenant ON invoices(tenant_id, invoice_date)",
            "CREATE INDEX IF NOT EXISTS ix_approvals_tenant ON approvals(tenant_id, status)",
            "CREATE INDEX IF NOT EXISTS ix_audit_tenant ON audit_log(tenant_id, id)",
            "CREATE INDEX IF NOT EXISTS ix_traces_tenant ON traces(tenant_id, started_at)",
            "CREATE INDEX IF NOT EXISTS ix_docs_tenant ON rag_documents(tenant_id)",
        ):
            conn.execute(stmt)
    finally:
        conn.close()


def init_db(path: str) -> None:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    with session(path) as conn:
        conn.executescript(SCHEMA)
    migrate(path)


@contextmanager
def session(path: str):
    """Short-lived connection: commit on success, roll back on error."""
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
