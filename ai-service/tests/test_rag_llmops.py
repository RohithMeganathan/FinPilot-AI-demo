import json
from pathlib import Path

from app import db
from app.llm import FakeLLM
from app.llmops import evaluate_retrieval
from app.rag import NOT_FOUND, RagStore, chunk_text

EVAL = json.loads((Path(__file__).resolve().parent.parent / "data" / "eval" / "rag_eval.json").read_text(encoding="utf-8"))


def test_chunking_respects_size():
    text = "\n\n".join(f"Paragraph {i}. " + "word " * 60 for i in range(10))
    chunks = chunk_text(text, max_chars=600)
    assert len(chunks) > 1 and all(len(c) <= 700 for c in chunks)


def test_retrieval_quality_on_eval_set(svc):
    with db.session(svc.settings.db_path) as c:
        report = evaluate_retrieval(svc.rag, c, EVAL)
    assert report["hit_rate"] >= 0.75, report  # regression gate for the (offline) embedder
    assert report["mrr"] > 0.5


def test_refuses_when_nothing_relevant(svc):
    with db.session(svc.settings.db_path) as c:
        out = svc.rag.answer(c, "What is the weather in Paris tomorrow?", "sys")
    assert out["answer"] == NOT_FOUND and out["grounded"] is False and out["citations"] == []


def test_answer_has_citations_from_llm(svc):
    llm = FakeLLM(lambda msgs, js: "The CFO must approve invoices above INR 5,00,000 [1].")
    store = RagStore(llm, 0.2)
    with db.session(svc.settings.db_path) as c:
        out = store.answer(c, "Who approves invoices above 5 lakh?", "sys")
    assert out["grounded"] and out["citations"][0]["document"] == "finance_policy.md" and out["mode"] == "llm"


def test_extractive_fallback_when_llm_down(svc):
    with db.session(svc.settings.db_path) as c:
        out = svc.rag.answer(c, "What is the standard payment term?", "sys")
    assert out["mode"] == "extractive" and "30 days" in out["answer"] and out["grounded"]


def test_prompt_versioning(svc):
    v1 = svc.prompts.get("router")
    v2 = svc.prompts.register("router", "new router prompt")
    assert (v1.version, v2) == (1, 2) and svc.prompts.get("router").template == "new router prompt"
    svc.prompts.activate("router", 1)
    assert svc.prompts.get("router").version == 1
