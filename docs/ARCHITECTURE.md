# Architecture

```mermaid
flowchart TD
    UI[React + TypeScript<br/>Ask · Documents · Approvals · LLMOps] --> GW[ASP.NET Core gateway<br/>JWT · roles · proxy]
    GW --> API[FastAPI AI service]
    API --> ORCH{Orchestrator<br/>route request}
    ORCH --> FA[Financial analysis agent<br/>text-to-SQL]
    ORCH --> CO[Compliance agent<br/>RAG + citations]
    ORCH --> TX[Tax validation agent<br/>validators + proposals]
    ORCH --> RP[Report agent]
    UP[Upload] --> IP[Invoice processing agent<br/>extract · validate · store] --> TX
    FA --> GUARD[SQL guard<br/>static check · read-only · authorizer · limits]
    GUARD --> DB[(SQLite / SQL Server<br/>invoices · line_items)]
    CO --> VEC[(Chunks + embeddings<br/>pgvector in production)]
    TX --> APPR[(Approvals + audit log)]
    APPR -->|human approves| EXEC[Whitelisted action] --> DB
    ORCH -. every call .-> TRACE[(Traces · spans · tokens · prompt versions)]
    API --> LLM[Ollama / free cloud LLM]
```

## Request lifecycle (chat)

1. Gateway authenticates the user and forwards the request with `X-User`.
2. `Orchestrator.handle` opens a trace, then routes: LLM router first (JSON output validated against the allowed agent list), keyword router as fallback.
3. The chosen agent runs with only its own tools. Each LLM call is wrapped by `TracedLLM`, so latency, tokens, model and prompt version are stored.
4. The answer returns with SQL, citations, proposal ids and the trace id.

## Key design decisions

| Decision | Why |
|---|---|
| Rules first, LLM for gaps (invoice extraction) | Cheaper, deterministic, easy to test; the LLM only fills missing fields |
| Deterministic validation | Tax and totals must be exact and explainable to auditors |
| Propose, then approve | A wrong LLM answer becomes a rejected proposal, not corrupted books |
| SQLite authorizer on top of keyword checks | Keyword filters can be bypassed; the database engine enforcing the allow-list cannot |
| Refuse below similarity threshold | Cheapest hallucination control; no model call needed |
| Prompts stored in DB with versions | Roll back a bad prompt without redeploying; spans record the prompt version |
| Offline fallbacks (templates, extractive RAG) | Demo works with no model; tests run in CI without downloads |

## Data model

`invoices`, `line_items`, `rag_documents`, `rag_chunks`, `approvals`, `audit_log`, `traces`, `spans`, `prompts` (see `ai-service/app/db.py`).

## Production mapping

| Demo | Production |
|---|---|
| SQLite | SQL Server / PostgreSQL |
| JSON embeddings + Python cosine | PostgreSQL + pgvector (HNSW index) |
| Ollama | Azure OpenAI with content filters, or self-hosted vLLM |
| `traces` tables | OpenTelemetry to Application Insights, plus Langfuse for LLM-specific views |
| Dev JWT | Microsoft Entra ID |
| In-process pipeline | Hangfire / Azure Service Bus workers for bulk invoice batches |
