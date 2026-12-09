"""Wires settings -> LLM -> RAG -> agents. Kept separate from FastAPI so it can be tested without a web server."""
from __future__ import annotations

from dataclasses import dataclass

from . import db
from .agents import Orchestrator
from .config import Settings, get_settings
from .llm import get_llm
from .llmops import PromptRegistry, Tracer
from .rag import RagStore


@dataclass
class Services:
    settings: Settings
    llm: object
    rag: RagStore
    prompts: PromptRegistry
    tracer: Tracer
    orchestrator: Orchestrator


def build_services(settings: Settings | None = None, llm=None) -> Services:
    s = settings or get_settings()
    db.init_db(s.db_path)
    llm = llm or get_llm(s)
    prompts = PromptRegistry(s.db_path)
    prompts.seed_defaults()
    tracer = Tracer(s.db_path)
    rag = RagStore(llm, s.rag_min_score)
    orch = Orchestrator(s.db_path, llm, rag, prompts, tracer, s.max_rows, s.route_with_llm)
    return Services(s, llm, rag, prompts, tracer, orch)
