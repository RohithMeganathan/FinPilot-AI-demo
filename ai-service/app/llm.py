"""LLM + embedding clients. Only free options are wired in:

* OllamaLLM        - local models (llama3.2, qwen2.5, nomic-embed-text ...), no API key, no cost
* OpenAICompatLLM  - any OpenAI-compatible endpoint with a free tier (Groq, OpenRouter, Gemini)
* FakeLLM          - no model at all; the system falls back to templates / extractive answers

Everything uses only the standard library so the core stays easy to test.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from typing import Callable, Sequence

from .config import Settings


class LLMUnavailable(RuntimeError):
    """The model server cannot be reached or is not configured."""


@dataclass
class LLMResult:
    text: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0


def _post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 180) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as exc:
        raise LLMUnavailable(f"{url}: {exc}") from exc


# --------------------------------------------------------------------------- embeddings
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an the of and or to in on for is are be by with from as at it this that what which who how do does can i we you your our".split()
)


def _stem(word: str) -> str:
    for suffix in ("ing", "es", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def hashing_embed(text: str, dims: int = 1024) -> list[float]:
    """Deterministic bag-of-words embedding. Used offline and in tests (no model needed)."""
    vec = [0.0] * dims
    for word in _WORD.findall(text.lower()):
        if word in _STOP:
            continue
        vec[zlib.crc32(_stem(word).encode()) % dims] += 1.0
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec] if norm else vec


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


# --------------------------------------------------------------------------- clients
class OllamaLLM:
    def __init__(self, base_url: str, chat_model: str, embed_model: str):
        self.base_url = base_url.rstrip("/")
        self.chat_model = chat_model
        self.embed_model = embed_model

    def chat(self, messages: list[dict], json_mode: bool = False, label: str = "chat", prompt_version: str | None = None) -> LLMResult:
        payload = {"model": self.chat_model, "messages": messages, "stream": False, "options": {"temperature": 0}}
        if json_mode:
            payload["format"] = "json"
        t0 = time.perf_counter()
        data = _post_json(f"{self.base_url}/api/chat", payload)
        return LLMResult(
            text=data.get("message", {}).get("content", ""),
            model=self.chat_model,
            prompt_tokens=int(data.get("prompt_eval_count", 0)),
            completion_tokens=int(data.get("eval_count", 0)),
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        data = _post_json(f"{self.base_url}/api/embed", {"model": self.embed_model, "input": texts})
        return data["embeddings"]


class OpenAICompatLLM:
    """Chat via an OpenAI-compatible API (free tiers: Groq, OpenRouter, Gemini). Embeddings come from `embedder`."""

    def __init__(self, base_url: str, api_key: str, model: str, embedder):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.chat_model = model
        self.embedder = embedder
        self.embed_model = embedder.embed_model

    def chat(self, messages: list[dict], json_mode: bool = False, label: str = "chat", prompt_version: str | None = None) -> LLMResult:
        if not self.api_key:
            raise LLMUnavailable("OPENAI_API_KEY is empty")
        payload: dict = {"model": self.chat_model, "messages": messages, "temperature": 0}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        t0 = time.perf_counter()
        data = _post_json(f"{self.base_url}/chat/completions", payload, {"Authorization": f"Bearer {self.api_key}"})
        usage = data.get("usage", {})
        return LLMResult(
            text=data["choices"][0]["message"]["content"],
            model=self.chat_model,
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self.embedder.embed(texts)


class FakeLLM:
    """Offline stand-in. With no responder it raises LLMUnavailable so fallbacks are exercised.

    `responder` may be a callable(messages, json_mode) -> str, or a list of strings consumed in order.
    """

    embed_model = "hashing-1024"
    chat_model = "fake"

    def __init__(self, responder: Callable[[list[dict], bool], str] | list[str] | None = None):
        self.responder = responder
        self.calls: list[list[dict]] = []

    def chat(self, messages: list[dict], json_mode: bool = False, label: str = "chat", prompt_version: str | None = None) -> LLMResult:
        self.calls.append(messages)
        if self.responder is None:
            raise LLMUnavailable("no LLM configured (LLM_PROVIDER=fake)")
        text = self.responder.pop(0) if isinstance(self.responder, list) else self.responder(messages, json_mode)
        return LLMResult(text=text, model="fake", prompt_tokens=sum(len(m["content"]) for m in messages) // 4, completion_tokens=len(text) // 4)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [hashing_embed(t) for t in texts]


def get_llm(settings: Settings):
    if settings.llm_provider == "fake":
        return FakeLLM()
    ollama = OllamaLLM(settings.ollama_url, settings.chat_model, settings.embed_model)
    if settings.llm_provider == "openai_compat":
        return OpenAICompatLLM(settings.openai_base_url, settings.openai_api_key, settings.openai_model, ollama)
    return ollama
