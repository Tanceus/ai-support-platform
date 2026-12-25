"""Embedding and reranking models. The fakes are deterministic and need no download."""

import asyncio
import hashlib
import math
import re
from collections.abc import Sequence
from typing import Any, Protocol

from app.core.config import Settings

DIMENSIONS = 384


class EmbeddingModel(Protocol):
    name: str
    strong_match: float  # similarity that counts as relevant even if the reranker disagrees

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...
    async def embed_query(self, text: str) -> list[float]: ...


class Reranker(Protocol):
    name: str
    threshold: float  # results scoring below this are treated as irrelevant

    async def score(self, query: str, passages: Sequence[str]) -> list[float]: ...


STOP_WORDS = frozenset(
    "the a an is are do does i my to of for and you what how can in on it your be if or me we"
    " with".split()
)


def _words(text: str) -> list[str]:
    return [w.rstrip("s") for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP_WORDS]


class HashEmbedding:
    """Bag of hashed words. Similar wording gives similar vectors; it has no sense of meaning."""

    name = "fake-hash-384"
    strong_match = 2.0  # never

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vector = [0.0] * DIMENSIONS
            for word in _words(text) or ["empty"]:
                vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % DIMENSIONS] += 1.0
            norm = math.sqrt(sum(x * x for x in vector))
            out.append([x / norm for x in vector])
        return out

    async def embed_query(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]


class OverlapReranker:
    """Share of the query's words that appear in the passage."""

    name = "fake-overlap"
    threshold = 0.3

    async def score(self, query: str, passages: Sequence[str]) -> list[float]:
        wanted = set(_words(query))
        return [len(wanted & set(_words(p))) / max(1, len(wanted)) for p in passages]


class LocalEmbedding:
    def __init__(self, settings: Settings) -> None:
        self.name = settings.embedding_model
        self.strong_match = settings.semantic_threshold
        self._settings = settings
        self._model: Any = None
        self._lock = asyncio.Lock()

    async def _load(self) -> Any:
        async with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding

                self._model = await asyncio.to_thread(
                    TextEmbedding, self.name, cache_dir=self._settings.model_cache, threads=4
                )
        return self._model

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        model = await self._load()
        return await asyncio.to_thread(
            lambda: [v.tolist() for v in model.embed(list(texts), batch_size=16)]
        )

    async def embed_query(self, text: str) -> list[float]:
        model = await self._load()
        return await asyncio.to_thread(
            lambda: [float(x) for x in next(iter(model.query_embed(text)))]
        )


class LocalReranker:
    def __init__(self, settings: Settings) -> None:
        self.name = settings.rerank_model
        self.threshold = settings.rerank_threshold
        self._settings = settings
        self._model: Any = None
        self._lock = asyncio.Lock()

    async def score(self, query: str, passages: Sequence[str]) -> list[float]:
        async with self._lock:
            if self._model is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self._model = await asyncio.to_thread(
                    TextCrossEncoder, self.name, cache_dir=self._settings.model_cache, threads=4
                )
        logits = await asyncio.to_thread(lambda: list(self._model.rerank(query, list(passages))))
        return [1 / (1 + math.exp(-x)) for x in logits]


def build_models(settings: Settings) -> tuple[EmbeddingModel, Reranker]:
    if settings.retrieval_models == "fake":
        return HashEmbedding(), OverlapReranker()
    return LocalEmbedding(settings), LocalReranker(settings)
