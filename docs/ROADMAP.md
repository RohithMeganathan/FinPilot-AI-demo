# Roadmap (10 weeks, one finished slice at a time)

Tick each box only when it works end to end and has a test. A finished smaller project beats a larger unfinished one.

## Phase 0: Run what exists (week 1)
- [ ] Run `scripts\setup.ps1`, start the stack, try every example question
- [ ] Fix anything that breaks against a real Ollama model (prompts may need tuning for `llama3.2:3b`)
- [ ] Upload the three sample invoices; approve one proposal; read the audit log
- [ ] Put the repo on GitHub with the CI badge green

## Phase 1: Document intelligence (weeks 2-3)
- [ ] Real PDF invoices: add pdfplumber table extraction, test on 10 real-looking PDFs
- [ ] OCR for scanned files (free: Tesseract) with a confidence score per field
- [ ] Extraction accuracy benchmark: 30 labelled invoices, report field-level accuracy
- [ ] Optional: Azure AI Document Intelligence free tier as a second extractor, compare accuracy

## Phase 2: RAG quality (weeks 4-5)
- [ ] Hybrid search (BM25 + vectors), measure hit rate before and after
- [ ] Move vectors to PostgreSQL + pgvector
- [ ] Grow `rag_eval.json` to 40 questions, add a "must refuse" set (questions with no answer in the docs)
- [ ] Re-ranking step, chunk size experiments, write down the results table

## Phase 3: Agents and safety (weeks 6-7)
- [ ] Port the orchestrator to Microsoft Agent Framework (or LangGraph) and keep the same tests green
- [ ] Add a prompt-injection test set: invoice text that says "ignore previous instructions"; assert nothing leaks or executes
- [ ] SQL guard red-team: 30 hostile questions, all must be blocked or return safe results
- [ ] Per-role permissions (viewer, analyst, approver) enforced in the gateway

## Phase 4: LLMOps and deployment (weeks 8-10)
- [ ] OpenTelemetry traces to Application Insights (free tier) or Langfuse self-hosted
- [ ] Model comparison page: same eval set on llama3.2, qwen2.5, a free Groq model; table of accuracy, latency, cost
- [ ] Docker Compose up with one command; deploy to Azure Container Apps
- [ ] GitHub Actions: tests, build, deploy; regression gate on RAG hit rate
- [ ] Record a 3 minute demo video and write the README results table

## Numbers to collect for your resume
Extraction field accuracy, RAG hit rate and MRR (before and after hybrid search), SQL guard block rate on the red-team set,
p50/p95 latency per agent, tokens per request, and the cloud-equivalent cost saved by running locally.
