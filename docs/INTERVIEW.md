# Interview guide for FinPilot AI

## 30-second pitch
"I built FinPilot, an AI platform for finance teams. Agents extract and validate invoices, answer policy questions with citations,
and turn plain-English questions into guarded read-only SQL. Agents can only propose changes; a human approves them and every action is audited.
The gateway is ASP.NET Core, the AI layer is FastAPI with open models running locally, and every request is traced for latency, tokens and cost."

## Questions you should be ready for

| Question | Short answer from this project |
|---|---|
| Why not let the LLM do the tax maths? | LLMs make arithmetic mistakes and cannot explain them to an auditor. Totals, GST and duplicates are deterministic code; the LLM only fills fields the rules could not find. (`validation.py`) |
| How do you stop a dangerous SQL query? | Four layers: static check, read-only connection, SQLite authorizer allowing two tables only, row limit and timeout. Covered by hostile-query unit tests (a larger red-team set is on the roadmap). (`sql_guard.py`, `test_sql_guard.py`) |
| How do you reduce hallucinations in RAG? | Retrieval threshold with refusal before calling the model, answer only from numbered context, citations required, extractive fallback, and an eval set with hit rate and MRR. (`rag.py`) |
| What is human-in-the-loop here? | Agents call `create_proposal`; only `approve()` executes a whitelisted action. Approval is an atomic claim so two approvers cannot double-execute; every step writes an audit row. (`approvals.py`) |
| How do you evaluate it? | Retrieval eval (hit rate, MRR) as a regression gate in CI, validators with unit tests, routing tests, SQL red-team set. Next step: extraction accuracy on labelled invoices. |
| How do you monitor it? | Every LLM call is a span with latency, tokens, model and prompt version; dashboard shows error rate and cloud-equivalent cost. Production: OpenTelemetry to Application Insights. |
| How would you scale it? | Queue bulk uploads (Service Bus + Hangfire), pgvector with HNSW, cache embeddings and frequent SQL in Redis, model routing: small model first, bigger model on low confidence. |
| What about prompt injection? | Invoice text is untrusted. The extraction LLM has no tools, outputs JSON only, and its output is validated by code. Agents that write can only create proposals. Phase 3 adds an injection test set. |
| Why Ollama / local models? | Financial data stays on the machine, zero cost, reproducible. The `LLM` interface also supports any OpenAI-compatible endpoint, so switching to Azure OpenAI is a config change. |
| What would you change for production? | Entra ID auth, Azure OpenAI with content filters, SQL Server/PostgreSQL, pgvector, secrets in Key Vault, per-tenant data isolation, PII redaction in traces. |

## Be honest about limits (it builds trust)
- Small local models (3B) are weaker at SQL and JSON than GPT-4 class models; that is why templates, guards and retries exist.
- Rule-based extraction works on template-like invoices; messy scans need OCR / Document Intelligence (Phase 1).
- The sample policy and data are fictional; GST rules must be verified against official sources.

## Demo script (3 minutes)
1. Ask "Show unpaid invoices above ₹1 lakh": show the table and the SQL that ran.
2. Ask a policy question: show citations; ask an unrelated one: show the refusal.
3. Upload `INV-wrong-tax.txt`: show the issue and the proposal; approve it; show the corrected invoice and audit log.
4. Open LLMOps: show a trace with spans, token counts, and the RAG eval score.
