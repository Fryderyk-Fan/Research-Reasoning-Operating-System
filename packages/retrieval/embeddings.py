"""Embedding providers (ADR-02).

- HashingEmbedder: deterministic feature-hashing vectorizer (token + char-ngram
  features, sublinear tf, L2-normalized). A real lexical vector-space model that
  runs fully offline; semantic paraphrase recall requires a neural provider.
- OpenAIEmbeddingProvider: real HTTP embeddings for OpenAI-compatible endpoints.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Protocol

import httpx
import numpy as np

_TOKEN = re.compile(r"[A-Za-z0-9_]+|[一-鿿]")


class EmbeddingProvider(Protocol):
    name: str
    dim: int

    async def embed(self, texts: list[str]) -> np.ndarray: ...


class HashingEmbedder:
    name = "hashing-v1"

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def _features(self, text: str) -> list[str]:
        tokens = _TOKEN.findall(text.lower())
        feats: list[str] = []
        feats.extend(tokens)
        feats.extend(f"{a} {b}" for a, b in zip(tokens, tokens[1:], strict=False))  # bigrams
        # char trigrams for CJK robustness
        chars = [t for t in tokens if len(t) == 1 and "一" <= t <= "鿿"]
        joined = "".join(chars)
        feats.extend(joined[i:i + 3] for i in range(max(0, len(joined) - 2)))
        return feats

    def _embed_one(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        for feat in self._features(text):
            h = int(hashlib.blake2b(feat.encode(), digest_size=8).hexdigest(), 16)
            idx = h % self.dim
            sign = 1.0 if (h >> 8) % 2 == 0 else -1.0
            vec[idx] += sign
        # sublinear tf + L2 norm
        vec = np.sign(vec) * np.log1p(np.abs(vec))
        norm = np.linalg.norm(vec)
        return vec / norm if norm > 0 else vec

    async def embed(self, texts: list[str]) -> np.ndarray:
        return np.stack([self._embed_one(t) for t in texts]) if texts else np.zeros((0, self.dim))


class OpenAIEmbeddingProvider:
    name = "openai_compatible_embedding"

    def __init__(self, *, api_base_url: str, api_key: str, model: str, dim: int = 1536) -> None:
        self.api_base_url = api_base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.dim = dim

    async def embed(self, texts: list[str]) -> np.ndarray:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{self.api_base_url}/embeddings",
                json={"model": self.model, "input": texts},
                headers=headers,
            )
            resp.raise_for_status()
            data = resp.json()
        vectors = [np.asarray(item["embedding"], dtype=np.float32) for item in data["data"]]
        return np.stack(vectors)


def get_embedding_provider() -> EmbeddingProvider:
    if os.environ.get("EMBEDDING_PROVIDER") == "openai_compatible":
        return OpenAIEmbeddingProvider(
            api_base_url=os.environ.get("MODEL_API_BASE_URL", ""),
            api_key=os.environ.get("MODEL_API_KEY", ""),
            model=os.environ.get("EMBEDDING_MODEL", "text-embedding-3-small"),
            dim=int(os.environ.get("EMBEDDING_DIM", "1536")),
        )
    return HashingEmbedder()


def cosine_topk(query: np.ndarray, matrix: np.ndarray, k: int) -> list[tuple[int, float]]:
    if matrix.size == 0:
        return []
    qn = query / (np.linalg.norm(query) + 1e-12)
    mn = matrix / (np.linalg.norm(matrix, axis=1, keepdims=True) + 1e-12)
    sims = mn @ qn
    k = min(k, len(sims))
    idx = np.argpartition(-sims, k - 1)[:k]
    idx = idx[np.argsort(-sims[idx])]
    return [(int(i), float(sims[i])) for i in idx if sims[i] > 0]
