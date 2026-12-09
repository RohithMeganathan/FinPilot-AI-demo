"""LLMOps: tracing, token/cost tracking, prompt versioning, retrieval evaluation."""
from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

from . import db
from .prompts import DEFAULT_PROMPTS

# USD per 1M tokens (input, output). Local models cost 0; the "cloud equivalent" shows what the same
# traffic would cost on a paid API, which is a useful number to quote in an interview.
CLOUD_REFERENCE = ("gpt-4o-mini (reference)", 0.15, 0.60)


def cloud_equivalent_usd(prompt_tokens: int, completion_tokens: int) -> float:
    return (prompt_tokens * CLOUD_REFERENCE[1] + completion_tokens * CLOUD_REFERENCE[2]) / 1_000_000


@dataclass
class Prompt:
    name: str
    version: int
    template: str

    @property
    def label(self) -> str:
        return f"{self.name}@v{self.version}"


class PromptRegistry:
    def __init__(self, db_path: str):
        self.db_path = db_path

    def seed_defaults(self) -> None:
        with db.session(self.db_path) as c:
            for name, template in DEFAULT_PROMPTS.items():
                if not c.execute("SELECT 1 FROM prompts WHERE name = ?", (name,)).fetchone():
                    c.execute("INSERT INTO prompts(name, version, template, active) VALUES (?,1,?,1)", (name, template))

    def get(self, name: str) -> Prompt:
        with db.session(self.db_path) as c:
            r = c.execute("SELECT * FROM prompts WHERE name = ? AND active = 1", (name,)).fetchone()
        if not r:
            raise KeyError(f"no active prompt '{name}'")
        return Prompt(r["name"], r["version"], r["template"])

    def register(self, name: str, template: str, activate: bool = True) -> int:
        with db.session(self.db_path) as c:
            version = (c.execute("SELECT COALESCE(MAX(version), 0) FROM prompts WHERE name = ?", (name,)).fetchone()[0]) + 1
            if activate:
                c.execute("UPDATE prompts SET active = 0 WHERE name = ?", (name,))
            c.execute("INSERT INTO prompts(name, version, template, active) VALUES (?,?,?,?)", (name, version, template, int(activate)))
        return version

    def activate(self, name: str, version: int) -> None:  # roll back / forward a prompt without a deploy
        with db.session(self.db_path) as c:
            if not c.execute("SELECT 1 FROM prompts WHERE name = ? AND version = ?", (name, version)).fetchone():
                raise KeyError("unknown prompt version")
            c.execute("UPDATE prompts SET active = (version = ?) WHERE name = ?", (version, name))

    def list(self) -> list[dict]:
        with db.session(self.db_path) as c:
            return [dict(r) for r in c.execute("SELECT * FROM prompts ORDER BY name, version DESC")]


class Tracer:
    def __init__(self, db_path: str):
        self.db_path = db_path

    def start(self, question: str, user: str, tenant: str = "default") -> str:
        tid = uuid.uuid4().hex[:12]
        with db.session(self.db_path) as c:
            c.execute("INSERT INTO traces(id, tenant_id, question, user, status) VALUES (?,?,?,?, 'running')", (tid, tenant, question, user))
        return tid

    def finish(self, trace_id: str, agent: str, status: str, latency_ms: int, error: str | None = None) -> None:
        with db.session(self.db_path) as c:
            c.execute("UPDATE traces SET agent=?, status=?, latency_ms=?, error=? WHERE id=?", (agent, status, latency_ms, error, trace_id))

    def record(self, trace_id: str, name: str, kind: str, latency_ms: int, status: str = "ok", error: str | None = None,
               model: str | None = None, prompt_tokens: int = 0, completion_tokens: int = 0, prompt_version: str | None = None) -> None:
        with db.session(self.db_path) as c:
            c.execute(
                "INSERT INTO spans(trace_id,name,kind,latency_ms,prompt_tokens,completion_tokens,model,prompt_version,status,error) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (trace_id, name, kind, latency_ms, prompt_tokens, completion_tokens, model, prompt_version, status, error),
            )

    @contextmanager
    def span(self, trace_id: str, name: str, kind: str = "tool"):
        t0, status, err = time.perf_counter(), "ok", None
        try:
            yield
        except Exception as exc:
            status, err = "error", str(exc)[:500]
            raise
        finally:
            self.record(trace_id, name, kind, int((time.perf_counter() - t0) * 1000), status, err)

    # ---- read side (dashboard), always scoped to one tenant ----
    def summary(self, tenant: str = "default") -> dict:
        with db.session(self.db_path) as c:
            t = c.execute("SELECT COUNT(*) n, COALESCE(AVG(latency_ms),0) lat, COALESCE(SUM(status IN ('error','blocked')),0) err FROM traces "
                          "WHERE tenant_id = ? AND status != 'running'", (tenant,)).fetchone()
            tok = c.execute("SELECT COALESCE(SUM(s.prompt_tokens),0) p, COALESCE(SUM(s.completion_tokens),0) c, COUNT(*) calls "
                            "FROM spans s JOIN traces t ON t.id = s.trace_id WHERE s.kind='llm' AND t.tenant_id = ?", (tenant,)).fetchone()
            by_span = [dict(r) for r in c.execute(
                "SELECT s.name, s.kind, COUNT(*) calls, ROUND(AVG(s.latency_ms),1) avg_latency_ms, SUM(s.status='error') errors, "
                "SUM(s.prompt_tokens+s.completion_tokens) tokens FROM spans s JOIN traces t ON t.id = s.trace_id "
                "WHERE t.tenant_id = ? GROUP BY s.name, s.kind ORDER BY calls DESC", (tenant,))]
            by_agent = [dict(r) for r in c.execute(
                "SELECT COALESCE(agent,'unrouted') agent, COUNT(*) n, ROUND(AVG(latency_ms),1) avg_latency_ms, SUM(status IN ('error','blocked')) failed "
                "FROM traces WHERE tenant_id = ? GROUP BY agent ORDER BY n DESC", (tenant,))]
            by_model = [dict(r) for r in c.execute(
                "SELECT COALESCE(s.model,'unknown') model, COUNT(*) calls, ROUND(AVG(s.latency_ms),1) avg_latency_ms, "
                "SUM(s.prompt_tokens) prompt_tokens, SUM(s.completion_tokens) completion_tokens FROM spans s JOIN traces t ON t.id = s.trace_id "
                "WHERE s.kind='llm' AND t.tenant_id = ? GROUP BY s.model ORDER BY calls DESC", (tenant,))]
        n = t["n"]
        return {
            "traces": n,
            "avg_latency_ms": round(t["lat"], 1),
            "error_rate": round(t["err"] / n, 3) if n else 0.0,
            "llm_calls": tok["calls"],
            "prompt_tokens": tok["p"],
            "completion_tokens": tok["c"],
            "cloud_equivalent_usd": round(cloud_equivalent_usd(tok["p"], tok["c"]), 5),
            "actual_cost_usd": 0.0,
            "by_span": by_span,
            "by_agent": by_agent,
            "by_model": by_model,
        }

    def recent(self, limit: int = 20, tenant: str = "default", failed_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM traces WHERE tenant_id = ?" + (" AND status IN ('error','blocked')" if failed_only else "")
        with db.session(self.db_path) as c:
            traces = [dict(r) for r in c.execute(sql + " ORDER BY started_at DESC, rowid DESC LIMIT ?", (tenant, limit))]
            for tr in traces:
                tr["spans"] = [dict(r) for r in c.execute("SELECT * FROM spans WHERE trace_id = ? ORDER BY id", (tr["id"],))]
        return traces


class TracedLLM:
    """Wraps any LLM so every call becomes a span (latency, tokens, model, prompt version, errors)."""

    def __init__(self, llm, tracer: Tracer, trace_id: str):
        self._llm, self._tracer, self._tid = llm, tracer, trace_id
        self.embed_model = llm.embed_model

    def chat(self, messages, json_mode: bool = False, label: str = "chat", prompt_version: str | None = None):
        t0 = time.perf_counter()
        try:
            res = self._llm.chat(messages, json_mode=json_mode, label=label, prompt_version=prompt_version)
        except Exception as exc:
            self._tracer.record(self._tid, f"llm:{label}", "llm", int((time.perf_counter() - t0) * 1000), "error", str(exc)[:500],
                                getattr(self._llm, "chat_model", None), prompt_version=prompt_version)
            raise
        self._tracer.record(self._tid, f"llm:{label}", "llm", int((time.perf_counter() - t0) * 1000), "ok", None,
                            res.model, res.prompt_tokens, res.completion_tokens, prompt_version)
        return res

    def embed(self, texts):
        with self._tracer.span(self._tid, "embed", "tool"):
            return self._llm.embed(texts)


def evaluate_retrieval(rag, conn, cases: list[dict], k: int = 4, tenant: str = "default", mode: str = "hybrid") -> dict:
    """Answerable cases: {"question", "expected_contains"} -> hit rate and MRR.
    Refusal cases:   {"question", "expect_refusal": true} -> counted correct when NOTHING relevant is retrieved."""
    details, hits, rr, answerable, refuse_total, refuse_ok = [], 0, 0.0, 0, 0, 0
    for case in cases:
        results = rag.search(conn, case["question"], k, tenant, mode)
        top = round(results[0].score, 3) if results else 0
        if case.get("expect_refusal"):
            refuse_total += 1
            ok = not any(rag.is_relevant(h) for h in results)
            refuse_ok += ok
            details.append({"question": case["question"], "kind": "refusal", "hit": ok, "rank": None, "top_score": top})
            continue
        answerable += 1
        rank = next((i for i, h in enumerate(results, 1) if case["expected_contains"].lower() in h.text.lower()), None)
        hits += rank is not None
        rr += 1 / rank if rank else 0.0
        details.append({"question": case["question"], "kind": "answerable", "hit": rank is not None, "rank": rank, "top_score": top})
    return {
        "mode": mode, "k": k, "cases": len(cases), "answerable": answerable, "refusal_cases": refuse_total,
        "hit_rate": round(hits / answerable, 3) if answerable else 0.0,
        "mrr": round(rr / answerable, 3) if answerable else 0.0,
        "refusal_accuracy": round(refuse_ok / refuse_total, 3) if refuse_total else None,
        "details": details,
    }


def compare_retrieval_modes(rag, conn, cases: list[dict], k: int = 4, tenant: str = "default") -> dict:
    """Dense-only vs hybrid on the same questions: the before/after table you quote in interviews."""
    return {m: evaluate_retrieval(rag, conn, cases, k, tenant, m) for m in ("vector", "hybrid")}
