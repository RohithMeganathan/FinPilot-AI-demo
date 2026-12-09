"""FastAPI surface of the AI service.  Run:  uvicorn app.main:app --reload --port 8000

Identity headers (`X-User`, `X-Tenant`) are only trustworthy in secure mode, where SERVICE_API_KEY is set and the
.NET gateway, which derives them from the verified JWT, is the only caller.
"""
from __future__ import annotations

import json
import os

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import approvals, db, documents
from .config import ROOT
from .llmops import compare_retrieval_modes
from .security import api_key_ok
from .services import build_services

app = FastAPI(title="FinPilot AI service", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
svc = build_services()


@app.middleware("http")
async def require_api_key(request: Request, call_next):
    # Secure mode (SERVICE_API_KEY set): only the gateway, which holds the key, may call this service.
    if request.method != "OPTIONS" and request.url.path != "/health" and not api_key_ok(
        svc.settings.service_api_key, request.headers.get("x-api-key")
    ):
        return JSONResponse({"detail": "invalid or missing API key"}, status_code=401)
    return await call_next(request)


def tenant_of(x_tenant: str | None) -> str:
    try:
        return db.validate_tenant(x_tenant)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class ChatRequest(BaseModel):
    question: str


class PromptRequest(BaseModel):
    name: str
    template: str
    activate: bool = True


class RejectRequest(BaseModel):
    reason: str = ""


def _check_count(files: list[UploadFile]) -> None:
    if len(files) > documents.MAX_FILES_PER_REQUEST:
        raise HTTPException(413, f"Too many files: the limit is {documents.MAX_FILES_PER_REQUEST} per upload")


async def _read_limited(f: UploadFile) -> bytes:
    data = await f.read(documents.MAX_FILE_BYTES + 1)  # never buffer more than the limit
    if len(data) > documents.MAX_FILE_BYTES:
        raise ValueError(f"{f.filename} is larger than {documents.MAX_FILE_BYTES // (1024 * 1024)} MB")
    return data


@app.get("/health")
def health():
    return {"status": "ok", "provider": svc.settings.llm_provider, "chat_model": getattr(svc.llm, "chat_model", None),
            "embed_model": svc.llm.embed_model, "secure_mode": bool(svc.settings.service_api_key),
            "limits": {"max_file_mb": documents.MAX_FILE_BYTES // (1024 * 1024), "max_files": documents.MAX_FILES_PER_REQUEST,
                       "extensions": list(documents.ALLOWED_EXTENSIONS)}}


@app.get("/overview")
def overview(x_tenant: str | None = Header(default=None)):
    return svc.orchestrator.overview(tenant_of(x_tenant))


@app.post("/chat")
def chat(req: ChatRequest, x_user: str = Header(default="demo"), x_tenant: str | None = Header(default=None)):
    if not req.question.strip():
        raise HTTPException(400, "question is empty")
    return svc.orchestrator.handle(req.question.strip(), x_user, tenant_of(x_tenant)).to_dict()


@app.post("/documents/invoices")
async def upload_invoices(files: list[UploadFile] = File(...), x_user: str = Header(default="demo"),
                          x_tenant: str | None = Header(default=None)):
    tenant = tenant_of(x_tenant)
    _check_count(files)
    out = []
    for f in files:
        name = os.path.basename(f.filename or "upload.txt")
        try:
            text, meta = documents.extract_text_with_meta(name, await _read_limited(f))
            out.append(svc.orchestrator.process_document(name, text, x_user, tenant, ocr_used=meta["ocr"]))
        except (ValueError, documents.OCRUnavailable) as exc:
            out.append({"file": name, "stored": False, "error": str(exc)})
    return out


@app.post("/documents/policies")
async def upload_policies(files: list[UploadFile] = File(...), x_tenant: str | None = Header(default=None)):
    tenant = tenant_of(x_tenant)
    _check_count(files)
    out = []
    for f in files:
        name = os.path.basename(f.filename or "policy.txt")
        try:
            text = documents.extract_text(name, await _read_limited(f))
            with db.session(svc.settings.db_path) as c:
                out.append({"file": name, "chunks": svc.rag.add_document(c, name, text, tenant)})
        except (ValueError, documents.OCRUnavailable) as exc:
            out.append({"file": name, "error": str(exc)})
    return out


@app.get("/documents/policies")
def list_policies(x_tenant: str | None = Header(default=None)):
    with db.session(svc.settings.db_path) as c:
        return svc.rag.list_documents(c, tenant_of(x_tenant))


@app.delete("/documents/policies/{doc_id}")
def delete_policy(doc_id: int, x_user: str = Header(default="demo"), x_tenant: str | None = Header(default=None)):
    tenant = tenant_of(x_tenant)
    with db.session(svc.settings.db_path) as c:
        if not svc.rag.delete_document(c, doc_id, tenant):
            raise HTTPException(404, "document not found")
        approvals.audit(c, x_user, "policy.deleted", f"policy:{doc_id}", "", tenant)
    return {"deleted": doc_id}


@app.post("/documents/policies/{doc_id}/reindex")
def reindex_policy(doc_id: int, x_user: str = Header(default="demo"), x_tenant: str | None = Header(default=None)):
    tenant = tenant_of(x_tenant)
    try:
        with db.session(svc.settings.db_path) as c:
            n = svc.rag.reindex_document(c, doc_id, tenant)
            approvals.audit(c, x_user, "policy.reindexed", f"policy:{doc_id}", {"chunks": n}, tenant)
    except KeyError:
        raise HTTPException(404, "document not found")
    return {"reindexed": doc_id, "chunks": n}


@app.get("/invoices")
def invoices(limit: int = 100, x_tenant: str | None = Header(default=None)):
    with db.session(svc.settings.db_path) as c:
        return [dict(r) for r in c.execute("SELECT * FROM invoices WHERE tenant_id = ? ORDER BY id DESC LIMIT ?",
                                           (tenant_of(x_tenant), limit))]


@app.get("/approvals")
def list_approvals(status: str | None = None, x_tenant: str | None = Header(default=None)):
    with db.session(svc.settings.db_path) as c:
        return approvals.list_proposals(c, status, tenant=tenant_of(x_tenant))


@app.post("/approvals/{pid}/approve")
def approve(pid: int, x_user: str = Header(default="demo"), x_tenant: str | None = Header(default=None)):
    try:
        with db.session(svc.settings.db_path) as c:
            return approvals.approve(c, pid, x_user, tenant_of(x_tenant))
    except approvals.ApprovalError as exc:
        raise HTTPException(409, str(exc))


@app.post("/approvals/{pid}/reject")
def reject(pid: int, body: RejectRequest, x_user: str = Header(default="demo"), x_tenant: str | None = Header(default=None)):
    try:
        with db.session(svc.settings.db_path) as c:
            return approvals.reject(c, pid, x_user, body.reason, tenant_of(x_tenant))
    except approvals.ApprovalError as exc:
        raise HTTPException(409, str(exc))


@app.get("/audit")
def audit(limit: int = 100, x_tenant: str | None = Header(default=None)):
    with db.session(svc.settings.db_path) as c:
        return approvals.recent_audit(c, limit, tenant_of(x_tenant))


@app.get("/llmops/summary")
def llmops_summary(x_tenant: str | None = Header(default=None)):
    return svc.tracer.summary(tenant_of(x_tenant))


@app.get("/llmops/traces")
def llmops_traces(limit: int = 20, failed_only: bool = False, x_tenant: str | None = Header(default=None)):
    return svc.tracer.recent(limit, tenant_of(x_tenant), failed_only)


@app.post("/llmops/eval/rag")
def llmops_eval_rag(x_tenant: str | None = Header(default=None)):
    cases = json.loads((ROOT / "data" / "eval" / "rag_eval.json").read_text(encoding="utf-8"))
    with db.session(svc.settings.db_path) as c:
        return compare_retrieval_modes(svc.rag, c, cases, tenant=tenant_of(x_tenant))


@app.get("/prompts")
def prompts():
    return svc.prompts.list()


@app.post("/prompts")
def register_prompt(req: PromptRequest):
    return {"name": req.name, "version": svc.prompts.register(req.name, req.template, req.activate)}


@app.post("/prompts/{name}/activate/{version}")
def activate_prompt(name: str, version: int):
    try:
        svc.prompts.activate(name, version)
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    return {"name": name, "active_version": version}
