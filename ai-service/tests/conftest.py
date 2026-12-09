import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.llm import FakeLLM  # noqa: E402
from app.seed import seed_invoices, seed_policies  # noqa: E402
from app.services import build_services  # noqa: E402


@pytest.fixture
def settings(tmp_path):
    return Settings(llm_provider="fake", ollama_url="", chat_model="fake", embed_model="hashing", openai_base_url="",
                    openai_api_key="", openai_model="", db_path=str(tmp_path / "t.db"), max_rows=200,
                    rag_min_score=0.2, route_with_llm=False)


@pytest.fixture
def svc(settings):
    """Offline services (no LLM) with demo invoices and policies loaded."""
    s = build_services(settings, llm=FakeLLM())
    seed_invoices(settings.db_path)
    seed_policies(s)
    return s


SAMPLES = Path(__file__).resolve().parent.parent / "data" / "sample_invoices"


def sample(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")
