# FinPilot AI: Intelligent Finance & Compliance Platform

An AI platform for finance teams. It reads invoices, validates the maths, answers policy questions with citations,
turns plain-English questions into **safe read-only SQL**, and lets agents *propose* corrections that a human approves.
Every request is traced, so you can see latency, tokens and cost.

**Everything runs free.** The default stack is Ollama (local open models), SQLite, FastAPI and React. No paid API key is needed.

| Layer | What is in this repo |
|---|---|
| `ai-service/` | Python AI layer: agents, orchestrator, RAG, guarded text-to-SQL, approvals, LLMOps. 69 offline tests |
| `gateway-dotnet/` | ASP.NET Core gateway: JWT auth, role check for approvals, proxy to the AI service |
| `frontend/` | React + TypeScript UI: Ask, Documents, Approvals, LLMOps |
| `docs/` | Architecture, roadmap, interview guide |

## Quick start (Windows)

1. Install [Ollama](https://ollama.com/download), Python 3.11+, Node 20+.
2. From this folder: `powershell -ExecutionPolicy Bypass -File scripts\setup.ps1`
   (pulls `llama3.2:3b` and `nomic-embed-text`, creates the venv, seeds demo data, runs tests).
3. `powershell -File scripts\run-dev.ps1`, then open http://localhost:5173.

Try these in **Ask FinPilot**:
- What was our total VAT last month?
- Which vendors have duplicate invoices?
- Show unpaid invoices above ₹1 lakh
- Compare this quarter's expenses with last quarter
- Who approves invoices above 5 lakh?
- Check invoices for tax errors, then open **Approvals**

Upload the files in `ai-service/data/sample_invoices/` on the **Documents** page to see extraction, validation and proposals.

## Scanned documents (OCR, optional)

Images (`.png`, `.jpg`) and scanned PDFs are read with Tesseract. Install the program from https://github.com/UB-Mannheim/tesseract/wiki, then `pip install pytesseract pillow pypdfium2` in the venv. Without it, text invoices still work and scans get a clear error. OCR results are marked and each field shows a confidence score, so low-confidence values are checked by a person.

## Retrieval

Policy search is hybrid: BM25 keyword scores and embedding similarity are fused (reciprocal rank fusion). Questions with no relevant policy text are refused. The LLMOps page compares vector-only vs hybrid on your saved test questions, including ones that must be refused. Policies can be reindexed or deleted on the Documents page.

## Free model options

| Option | Setup | Notes |
|---|---|---|
| **Ollama local** (default) | `ollama pull llama3.2:3b` | Private, offline, about 2 GB. Use `qwen2.5:7b-instruct` for better SQL/JSON if you have 8+ GB RAM |
| **Free cloud tier** | `LLM_PROVIDER=openai_compat` + Groq / OpenRouter key | Faster than CPU inference; embeddings still local |
| **No model** | `LLM_PROVIDER=fake` | Templates + extractive answers, handy for demos and CI |

## How the safety design works (say this in interviews)

- **Money maths is never done by the LLM.** Extraction is rules-first; totals, GST and duplicates are deterministic code.
- **Text-to-SQL is untrusted input, and a safe query is not always a correct one.** Safety: static check, read-only connection, a SQLite authorizer that only allows two tables, row limit, timeout. Correctness: common questions use hand-written tested SQL (only when the question has no extra qualifiers), model SQL must pass an intent check (right column, no invented filters), and if nothing verifiable can be built the app says so instead of guessing.
- **Agents cannot write.** They create a proposal; only `approvals.approve()` runs the whitelisted action, atomically and once, with an audit entry.
- **RAG refuses instead of guessing.** Below the similarity threshold it answers "I could not find this" without calling the model.

## Secure mode (gateway + service key)

Default local mode has **no login**: the UI calls the AI service directly. Do not expose that setup to a network.
For the secure path:

1. In `ai-service/.env` set `SERVICE_API_KEY=<long random value>`. The AI service then rejects any request without it (except `/health`).
2. Start the gateway with the same value: `cd gateway-dotnet`, then set `AiService__ApiKey` and a real `Jwt__Key` (32+ characters), then `dotnet run`.
   Outside Development the gateway refuses to start with the sample key.
3. Start the UI with `VITE_GATEWAY_URL=http://localhost:5000` so requests carry a JWT. Only the `approver` role can approve or reject.
4. `docker compose up` already uses this layout and does not publish the AI service port.

The dev-token endpoint only exists in Development. Replace it with Entra ID (or another identity provider) for real use.
**Workspaces (tenants).** Every invoice, policy document, approval, audit entry and trace belongs to a workspace. In secure mode the gateway puts the `tenant` claim from the signed token into `X-Tenant`; the UI's workspace switcher requests a dev token for that name. SQL written by the model runs against per-tenant views, so it cannot read another workspace even by guessing table names. Existing databases are migrated automatically on start.

Not done yet: rate limiting and real user login.

## Free portfolio demo on Render

The root `render.yaml` defines a static frontend, .NET gateway, and FastAPI service. To deploy, push this project to a Git repository you control, then create a Blueprint in Render and connect that repository. Render generates the service API key and JWT signing key; they are passed between services without committing them to source.

This Blueprint intentionally uses `LLM_PROVIDER=fake`, seeds synthetic invoices and the sample policy at startup, and enables the Development token endpoint so the portfolio UI can be explored without setting up an identity provider or model API key. Anyone with the public URL can obtain the demo approver role and change the fictional demo data. **Do not use real invoices or expose real financial information.** The free web services sleep when idle, and their local SQLite filesystem is temporary, so uploaded changes and approval decisions can reset after a restart or deploy.

## Tests

```
cd ai-service
python -m pytest -q       # 92 tests, no model or network needed
```

## Status

| Area | State |
|---|---|
| AI service logic, SQL guard, approvals, RAG, tracing | Built and tested (offline) |
| Live Ollama chat, React UI | Running locally; an independent audit found and we fixed the wrong-VAT-SQL bug (see `docs/AUDIT-FOLLOWUP.md`) |
| Tenant isolation, hybrid RAG, OCR, overview page | Built; backend covered by offline tests |
| React UI redesign (`docs/` design brief) | Written and type-checked against the API types; **needs a visual check on your machine** |
| FastAPI endpoints, .NET gateway | Written; **gateway not yet built or run, upload to approve flow not yet clicked through live** |
| Azure deployment, pgvector, OpenTelemetry | See `docs/ROADMAP.md` |

Sample policy text and invoices are fictional. This is a learning/portfolio project, not tax or legal advice.
