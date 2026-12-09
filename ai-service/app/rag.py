"""Grounded hybrid RAG: chunk -> embed -> store -> (BM25 + vector) fused with RRF -> light rerank -> cited answer or refusal.

All reads and writes are tenant-scoped.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass

from .llm import LLMUnavailable, cosine

NOT_FOUND = "I could not find this in the uploaded policies."
RRF_K = 60
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset("a an the of and or to in on for is are be by with from as at it this that what which who how do does can i we you your our".split())


@dataclass
class Hit:
    document: str
    chunk_index: int
    text: str
    score: float                 # cosine similarity (dense)
    keyword_score: float = 0.0   # BM25
    coverage: float = 0.0        # fraction of query terms present in the chunk
    matched: int = 0             # number of distinct query terms present in the chunk
    fused: float = 0.0           # final ranking score

    def to_dict(self) -> dict:
        return {"document": self.document, "chunk_index": self.chunk_index, "text": self.text,
                "score": round(self.score, 3), "keyword_score": round(self.keyword_score, 3), "coverage": round(self.coverage, 2)}


def _terms(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower()):
        if w in _STOP:
            continue
        for suf in ("ing", "es", "s"):
            if len(w) > len(suf) + 2 and w.endswith(suf):
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


def chunk_text(text: str, max_chars: int = 600) -> list[str]:
    """Paragraph-aware chunks. A heading is kept together with the paragraph after it."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[str] = []
    current = ""
    for p in paragraphs:
        if current and len(current) + len(p) + 2 > max_chars:
            chunks.append(current)
            current = ""
        if len(p) > max_chars:  # very long paragraph: split on sentence boundaries
            for sentence in re.split(r"(?<=[.!?])\s+", p):
                if current and len(current) + len(sentence) + 1 > max_chars:
                    chunks.append(current)
                    current = ""
                current = f"{current} {sentence}".strip()
        else:
            current = f"{current}\n\n{p}".strip()
    if current:
        chunks.append(current)
    return chunks


def bm25_scores(query_terms: list[str], docs_terms: list[list[str]], k1: float = 1.5, b: float = 0.75) -> list[float]:
    n = len(docs_terms)
    if not n or not query_terms:
        return [0.0] * n
    avg = sum(len(d) for d in docs_terms) / n or 1.0
    df = Counter(t for d in docs_terms for t in set(d))
    scores = []
    for d in docs_terms:
        tf, s = Counter(d), 0.0
        for t in set(query_terms):
            if t in tf:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(d) / avg))
        scores.append(s)
    return scores


def _ranks(values: list[float]) -> list[int]:
    order = sorted(range(len(values)), key=lambda i: values[i], reverse=True)
    r = [0] * len(values)
    for rank, i in enumerate(order, 1):
        r[i] = rank
    return r


class RagStore:
    def __init__(self, llm, min_score: float = 0.2, min_coverage: float = 0.6):
        self.llm = llm
        self.min_score = min_score
        self.min_coverage = min_coverage

    # ---------------------------------------------------------------- documents
    def add_document(self, conn: sqlite3.Connection, name: str, text: str, tenant: str = "default") -> int:
        chunks = chunk_text(text)
        embeddings = self.llm.embed(chunks) if chunks else []
        conn.execute("DELETE FROM rag_documents WHERE tenant_id = ? AND name = ?", (tenant, name))  # re-upload replaces
        doc_id = conn.execute("INSERT INTO rag_documents(tenant_id, name) VALUES (?,?)", (tenant, name)).lastrowid
        conn.executemany(
            "INSERT INTO rag_chunks(document_id, chunk_index, text, embed_model, embedding) VALUES (?,?,?,?,?)",
            [(doc_id, i, c, self.llm.embed_model, json.dumps([round(x, 5) for x in e])) for i, (c, e) in enumerate(zip(chunks, embeddings))],
        )
        return len(chunks)

    def list_documents(self, conn: sqlite3.Connection, tenant: str = "default") -> list[dict]:
        rows = conn.execute(
            "SELECT d.id, d.name, d.created_at, COUNT(c.id) AS chunks, MIN(c.embed_model) AS embed_model "
            "FROM rag_documents d LEFT JOIN rag_chunks c ON c.document_id = d.id WHERE d.tenant_id = ? GROUP BY d.id ORDER BY d.name",
            (tenant,),
        ).fetchall()
        return [{**dict(r), "stale": bool(r["embed_model"]) and r["embed_model"] != self.llm.embed_model} for r in rows]

    def delete_document(self, conn: sqlite3.Connection, doc_id: int, tenant: str = "default") -> bool:
        return conn.execute("DELETE FROM rag_documents WHERE id = ? AND tenant_id = ?", (doc_id, tenant)).rowcount == 1

    def reindex_document(self, conn: sqlite3.Connection, doc_id: int, tenant: str = "default") -> int:
        """Re-embed the stored chunks with the CURRENT embedding model (needed after switching models)."""
        if not conn.execute("SELECT 1 FROM rag_documents WHERE id = ? AND tenant_id = ?", (doc_id, tenant)).fetchone():
            raise KeyError("document not found")
        rows = conn.execute("SELECT id, text FROM rag_chunks WHERE document_id = ? ORDER BY chunk_index", (doc_id,)).fetchall()
        embeddings = self.llm.embed([r["text"] for r in rows]) if rows else []
        for r, e in zip(rows, embeddings):
            conn.execute("UPDATE rag_chunks SET embed_model = ?, embedding = ? WHERE id = ?",
                         (self.llm.embed_model, json.dumps([round(x, 5) for x in e]), r["id"]))
        return len(rows)

    # ---------------------------------------------------------------- retrieval
    def search(self, conn: sqlite3.Connection, query: str, k: int = 4, tenant: str = "default", mode: str = "hybrid") -> list[Hit]:
        """mode: 'vector' (dense only) or 'hybrid' (BM25 + dense, reciprocal-rank fusion, lexical rerank bonus)."""
        q_vec = self.llm.embed([query])[0]
        rows = conn.execute(
            "SELECT d.name, c.chunk_index, c.text, c.embedding FROM rag_chunks c JOIN rag_documents d ON d.id = c.document_id "
            "WHERE d.tenant_id = ? AND c.embed_model = ?",
            (tenant, self.llm.embed_model),
        ).fetchall()
        if not rows:
            return []
        q_terms = _terms(query)
        q_set = set(q_terms)
        chunk_terms = [_terms(r["text"]) for r in rows]
        bm25 = bm25_scores(q_terms, chunk_terms)
        hits = []
        for r, ct, bm in zip(rows, chunk_terms, bm25):
            matched = len(q_set & set(ct))
            hits.append(Hit(r["name"], r["chunk_index"], r["text"], cosine(q_vec, json.loads(r["embedding"])), bm,
                            matched / len(q_set) if q_set else 0.0, matched))
        if mode == "vector":
            for h in hits:
                h.fused = h.score
        else:
            vr, kr = _ranks([h.score for h in hits]), _ranks([h.keyword_score for h in hits])
            for h, a, b in zip(hits, vr, kr):
                h.fused = 1 / (RRF_K + a) + 1 / (RRF_K + b) + 0.01 * h.coverage  # RRF + small lexical-coverage rerank bonus
        return sorted(hits, key=lambda h: h.fused, reverse=True)[:k]

    def is_relevant(self, h: Hit) -> bool:
        """Relevance gate: dense similarity OR strong lexical coverage (at least 2 matching query terms)."""
        return h.score >= self.min_score or (h.matched >= 2 and h.coverage >= self.min_coverage)

    def answer(self, conn: sqlite3.Connection, question: str, system_prompt: str, k: int = 4, tenant: str = "default") -> dict:
        hits = self.search(conn, question, k, tenant)
        relevant = [h for h in hits if self.is_relevant(h)]
        if not relevant:  # refuse BEFORE calling the LLM: cheapest hallucination guard
            return {"answer": NOT_FOUND, "citations": [], "grounded": False, "mode": "refused"}

        context = "\n\n".join(f"[{i}] ({h.document}) {h.text}" for i, h in enumerate(relevant, 1))
        try:
            reply = self.llm.chat(
                [{"role": "system", "content": system_prompt},
                 {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"}],
                label="rag_answer",
            ).text.strip()
            mode = "llm"
        except LLMUnavailable:
            top = relevant[0]  # extractive fallback: show the best passage instead of generating
            reply = f"{top.text} [1]"
            mode = "extractive"

        cited = sorted({int(n) for n in re.findall(r"\[(\d+)\]", reply) if 0 < int(n) <= len(relevant)})
        citations = [{"n": n, **relevant[n - 1].to_dict()} for n in cited]
        grounded = bool(citations) and NOT_FOUND not in reply
        return {"answer": reply, "citations": citations, "grounded": grounded, "mode": mode}
