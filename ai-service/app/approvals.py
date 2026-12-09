"""Human-in-the-loop: agents PROPOSE, people APPROVE, only then does code write. Everything is audited and tenant-scoped."""
from __future__ import annotations

import json
import sqlite3


class ApprovalError(RuntimeError):
    pass


EDITABLE_INVOICE_FIELDS = {"subtotal", "tax", "tax_rate", "total", "due_date", "status"}


def audit(conn: sqlite3.Connection, actor: str, event: str, entity: str = "", detail: dict | str = "", tenant: str = "default") -> None:
    conn.execute(
        "INSERT INTO audit_log(tenant_id, actor, event, entity, detail) VALUES (?,?,?,?,?)",
        (tenant, actor, event, entity, detail if isinstance(detail, str) else json.dumps(detail, default=str)),
    )


# ---- executable actions (the ONLY code path that can modify business data) ----------------
def _check_update_invoice(payload: dict) -> None:
    fields = payload.get("fields") or {}
    if not isinstance(payload.get("invoice_id"), int) or not fields:
        raise ApprovalError("payload needs invoice_id (int) and fields")
    bad = set(fields) - EDITABLE_INVOICE_FIELDS
    if bad:
        raise ApprovalError(f"fields not editable: {sorted(bad)}")


def _run_update_invoice(conn: sqlite3.Connection, payload: dict, tenant: str) -> dict:
    _check_update_invoice(payload)
    fields = payload["fields"]
    row = conn.execute("SELECT * FROM invoices WHERE id = ? AND tenant_id = ?", (payload["invoice_id"], tenant)).fetchone()
    if row is None:
        raise ApprovalError(f"invoice {payload['invoice_id']} not found")
    before = {k: row[k] for k in fields}
    sets = ", ".join(f"{k} = ?" for k in fields)  # keys are whitelisted above
    conn.execute(f"UPDATE invoices SET {sets} WHERE id = ? AND tenant_id = ?", (*fields.values(), payload["invoice_id"], tenant))
    return {"invoice_id": payload["invoice_id"], "before": before, "after": dict(fields)}


ACTIONS = {"update_invoice_fields": (_check_update_invoice, _run_update_invoice)}


# ---- lifecycle -----------------------------------------------------------------------------
def create_proposal(conn: sqlite3.Connection, *, agent: str, action: str, payload: dict, summary: str,
                    created_by: str = "agent", tenant: str = "default") -> int:
    if action not in ACTIONS:
        raise ApprovalError(f"unknown action '{action}'")
    ACTIONS[action][0](payload)  # reject malformed proposals up front
    if "invoice_id" in payload and not conn.execute(
        "SELECT 1 FROM invoices WHERE id = ? AND tenant_id = ?", (payload["invoice_id"], tenant)
    ).fetchone():
        raise ApprovalError("invoice does not belong to this tenant")
    pid = conn.execute(
        "INSERT INTO approvals(tenant_id, agent, action, payload, summary, created_by) VALUES (?,?,?,?,?,?)",
        (tenant, agent, action, json.dumps(payload), summary, created_by),
    ).lastrowid
    audit(conn, agent, "proposal.created", f"approval:{pid}", {"action": action, "summary": summary}, tenant)
    return pid


def find_pending(conn: sqlite3.Connection, action: str, invoice_id: int, tenant: str = "default") -> int | None:
    for r in conn.execute("SELECT id, payload FROM approvals WHERE status = 'pending' AND action = ? AND tenant_id = ?", (action, tenant)):
        if json.loads(r["payload"]).get("invoice_id") == invoice_id:
            return r["id"]
    return None


def list_proposals(conn: sqlite3.Connection, status: str | None = None, limit: int = 100, tenant: str = "default") -> list[dict]:
    sql = "SELECT * FROM approvals WHERE tenant_id = ?" + (" AND status = ?" if status else "") + " ORDER BY id DESC LIMIT ?"
    args = (tenant, status, limit) if status else (tenant, limit)
    out = []
    for r in conn.execute(sql, args):
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        inv = conn.execute("SELECT * FROM invoices WHERE id = ? AND tenant_id = ?",
                           (d["payload"].get("invoice_id"), tenant)).fetchone()
        if inv:
            d["invoice"] = {"vendor": inv["vendor"], "invoice_number": inv["invoice_number"], "source_file": inv["source_file"]}
            d["current"] = {k: inv[k] for k in d["payload"].get("fields", {})}
        try:
            d["outcome"] = json.loads(d["result"]) if d.get("result") else None
        except (TypeError, ValueError):
            d["outcome"] = {"message": d["result"]}
        out.append(d)
    return out


def approve(conn: sqlite3.Connection, proposal_id: int, user: str, tenant: str = "default") -> dict:
    # Atomic claim: two people clicking Approve cannot both execute the action.
    claimed = conn.execute(
        "UPDATE approvals SET status = 'approving', decided_by = ?, decided_at = CURRENT_TIMESTAMP "
        "WHERE id = ? AND status = 'pending' AND tenant_id = ?",
        (user, proposal_id, tenant),
    ).rowcount
    if claimed != 1:
        raise ApprovalError(f"proposal {proposal_id} is not pending")
    row = conn.execute("SELECT * FROM approvals WHERE id = ?", (proposal_id,)).fetchone()
    payload = json.loads(row["payload"])
    try:
        result = ACTIONS[row["action"]][1](conn, payload, tenant)
        conn.execute("UPDATE approvals SET status = 'executed', result = ? WHERE id = ?", (json.dumps(result), proposal_id))
        audit(conn, user, "proposal.approved", f"approval:{proposal_id}", result, tenant)
        return {"id": proposal_id, "status": "executed", "result": result}
    except Exception as exc:
        conn.execute("UPDATE approvals SET status = 'failed', result = ? WHERE id = ?", (json.dumps({"error": str(exc)}), proposal_id))
        audit(conn, user, "proposal.failed", f"approval:{proposal_id}", str(exc), tenant)
        return {"id": proposal_id, "status": "failed", "result": {"error": str(exc)}}


def reject(conn: sqlite3.Connection, proposal_id: int, user: str, reason: str = "", tenant: str = "default") -> dict:
    n = conn.execute(
        "UPDATE approvals SET status = 'rejected', decided_by = ?, decided_at = CURRENT_TIMESTAMP, result = ? "
        "WHERE id = ? AND status = 'pending' AND tenant_id = ?",
        (user, json.dumps({"reason": reason}), proposal_id, tenant),
    ).rowcount
    if n != 1:
        raise ApprovalError(f"proposal {proposal_id} is not pending")
    audit(conn, user, "proposal.rejected", f"approval:{proposal_id}", reason, tenant)
    return {"id": proposal_id, "status": "rejected"}


def recent_audit(conn: sqlite3.Connection, limit: int = 100, tenant: str = "default") -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM audit_log WHERE tenant_id = ? ORDER BY id DESC LIMIT ?", (tenant, limit))]
