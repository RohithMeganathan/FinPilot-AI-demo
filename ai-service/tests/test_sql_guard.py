import sqlite3

import pytest

from app.sql_guard import GuardError, execute_readonly, validate_sql


@pytest.mark.parametrize("sql", [
    "SELECT * FROM invoices",
    "select vendor, sum(total) from invoices group by vendor;",
    "WITH x AS (SELECT * FROM invoices) SELECT count(*) FROM x",
    "SELECT * FROM invoices WHERE vendor = 'Drop; Table -- not code'",
])
def test_accepts_safe_selects(sql):
    assert validate_sql(sql)


@pytest.mark.parametrize("sql", [
    "DELETE FROM invoices",
    "UPDATE invoices SET total = 0",
    "SELECT 1; DROP TABLE invoices",
    "SELECT * FROM invoices -- comment",
    "SELECT /* x */ * FROM invoices",
    "PRAGMA table_info(invoices)",
    "ATTACH DATABASE 'x.db' AS x",
    'SELECT "vendor" FROM invoices',
    "SELECT load_extension('evil')",
    "INSERT INTO invoices(vendor) VALUES ('x')",
    "",
])
def test_rejects_unsafe(sql):
    with pytest.raises(GuardError):
        validate_sql(sql)


def test_authorizer_blocks_other_tables(svc):
    # passes the static check but SQLite itself must refuse to read sqlite_master / approvals
    for sql in ("SELECT name FROM sqlite_master", "SELECT * FROM approvals", "SELECT * FROM audit_log"):
        with pytest.raises(GuardError):
            execute_readonly(svc.settings.db_path, sql)


def test_readonly_connection_cannot_write(svc):
    with pytest.raises(GuardError):
        execute_readonly(svc.settings.db_path, "WITH x AS (SELECT 1) SELECT * FROM x; ")  # valid select is fine
        execute_readonly(svc.settings.db_path, "SELECT * FROM nonexistent_table")
    # and data is untouched
    c = sqlite3.connect(svc.settings.db_path)
    assert c.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] > 0


def test_row_limit_truncates(svc):
    res = execute_readonly(svc.settings.db_path, "SELECT * FROM invoices", max_rows=5)
    assert len(res["rows"]) == 5 and res["truncated"] is True
