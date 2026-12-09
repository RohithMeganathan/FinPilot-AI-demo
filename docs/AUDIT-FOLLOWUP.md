# Audit follow-up (audit dated 7 December 2026)

| Audit item | Status | What changed |
|---|---|---|
| P1 Wrong live SQL for "total VAT last month" | **Fixed + regression tests** | Canonical questions use tested SQL (only when no extra qualifier). Model SQL goes through `check_intent`. Unverifiable questions are refused with guidance. `ai-service/app/text2sql.py`, `tests/test_text2sql_correctness_security.py` |
| P1 Upload validation | **Fixed** | 10 MB per file, 20 files per request, extension allow-list, PDF/XLSX signature checks, binary-text rejection, filename sanitised. `documents.validate_upload` |
| P0 Unauthenticated AI service | **Partly fixed** | Optional `SERVICE_API_KEY` makes the service gateway-only. Docker Compose no longer publishes port 8000. Default local dev mode is still open on purpose |
| P0 Known demo JWT key | **Fixed** | Gateway refuses to start with a key under 32 chars, or the sample key outside Development. Dev-token restricted to known roles |
| P1 Browser-supplied X-User | **Partly fixed** | In secure mode the gateway sets `X-User` from the verified JWT and the service only trusts the gateway. `X-Tenant` is also set from the token's `tenant` claim and every query is scoped to it |
| P2 UI responsive layout | **Fixed** | Tablet and phone breakpoints in `styles.css` |
| P2 Hidden errors in LLMOps, no busy state | **Fixed** | Errors shown, loading and eval busy states |
| UI: no URL routing, accessibility | **Partly fixed** | Hash routing (`#/approvals`), `aria-current`, visible focus, upload `accept` filters. A full accessibility pass is still needed |
| Gateway not live-verified | **Open** | Needs `dotnet build` and a run on your machine |
| Full workflow verification (upload, approve, policy upload) | **Open** | Do the demo script in `docs/INTERVIEW.md` and report problems |
| Per-tenant data separation | **Built + tests** | `tenant_id` on all tables, per-tenant SQL views, authorizer blocks real tables, auto-migration. `tests/test_tenancy_hybrid_ocr_overview.py` |
| Hybrid RAG | **Built + eval** | BM25 + vectors with RRF; on the sample set hit rate 0.9 to 1.0, refusal accuracy 1.0. Document list, reindex, delete |
| OCR | **Built (optional dependency)** | Tesseract; per-field confidence. Tested with an injected engine and one real Tesseract run |
| Dashboard overview page | **Built** | `/overview` endpoint and `#/overview` page, honest empty states |
| Design changes brief | **Implemented** | Guided and Control Room Ask, new shell, dark mode, accessibility pass; needs a visual check |
| Reranking, rate limiting, OpenTelemetry, Azure deploy | **Open (roadmap)** | See `docs/ROADMAP.md` |
