"""Settings read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # ai-service/


@dataclass(frozen=True)
class Settings:
    # "ollama" (free, local) | "openai_compat" (Groq / OpenRouter / Gemini free tiers) | "fake" (offline demo)
    llm_provider: str
    ollama_url: str
    chat_model: str
    embed_model: str
    openai_base_url: str
    openai_api_key: str
    openai_model: str
    db_path: str
    max_rows: int
    rag_min_score: float
    route_with_llm: bool
    service_api_key: str = ""  # secure mode: require X-Api-Key on every request except /health


def get_settings() -> Settings:
    e = os.getenv
    return Settings(
        llm_provider=e("LLM_PROVIDER", "ollama").lower(),
        ollama_url=e("OLLAMA_URL", "http://localhost:11434"),
        chat_model=e("CHAT_MODEL", "llama3.2:3b"),
        embed_model=e("EMBED_MODEL", "nomic-embed-text"),
        openai_base_url=e("OPENAI_BASE_URL", "https://api.groq.com/openai/v1"),
        openai_api_key=e("OPENAI_API_KEY", ""),
        openai_model=e("OPENAI_MODEL", "llama-3.1-8b-instant"),
        db_path=e("DB_PATH", str(ROOT / "data" / "finpilot.db")),
        max_rows=int(e("MAX_ROWS", "200")),
        rag_min_score=float(e("RAG_MIN_SCORE", "0.2")),
        route_with_llm=e("ROUTE_WITH_LLM", "true").lower() == "true",
        service_api_key=e("SERVICE_API_KEY", ""),
    )
