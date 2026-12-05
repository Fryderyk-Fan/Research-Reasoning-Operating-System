"""Vector index backends (ADR-02): pg_numpy default, Qdrant optional.

Both implement the same protocol so the hybrid retriever is backend-agnostic.
The Qdrant adapter is real HTTP code; live verification requires a Qdrant
server (see docs/deployment.md). pg_numpy is exact kNN over stored embeddings —
appropriate for personal-library scale, rebuildable from PostgreSQL at any time.
"""
from __future__ import annotations

import os
import uuid
from typing import Any, Protocol

import httpx
import numpy as np
from domain import models
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrieval.embeddings import EmbeddingProvider, cosine_topk


class VectorIndex(Protocol):
    async def upsert(
        self, session: AsyncSession, *, owner_kind: str, owner_id: uuid.UUID,
        workspace_id: uuid.UUID, text: str,
    ) -> None: ...

    async def search(
        self, session: AsyncSession, *, workspace_id: uuid.UUID, query: str,
        owner_kinds: list[str] | None = None, limit: int = 20,
    ) -> list[tuple[str, uuid.UUID, float]]: ...

    async def delete_owner(self, session: AsyncSession, *, owner_kind: str,
                           owner_id: uuid.UUID) -> None: ...


class PgNumpyVectorIndex:
    """Vectors stored in embedding_records; exact cosine kNN via numpy."""

    def __init__(self, embedder: EmbeddingProvider) -> None:
        self.embedder = embedder

    async def upsert(
        self, session: AsyncSession, *, owner_kind: str, owner_id: uuid.UUID,
        workspace_id: uuid.UUID, text: str,
    ) -> None:
        vectors = await self.embedder.embed([text])
        if vectors.size == 0:
            return
        await self.delete_owner(session, owner_kind=owner_kind, owner_id=owner_id)
        session.add(models.EmbeddingRecord(
            owner_kind=owner_kind, owner_id=owner_id, workspace_id=workspace_id,
            model=self.embedder.name, dim=int(vectors.shape[1]),
            vector=vectors[0].tolist(),
        ))
        await session.flush()

    async def search(
        self, session: AsyncSession, *, workspace_id: uuid.UUID, query: str,
        owner_kinds: list[str] | None = None, limit: int = 20,
    ) -> list[tuple[str, uuid.UUID, float]]:
        stmt = select(models.EmbeddingRecord).where(
            models.EmbeddingRecord.workspace_id == workspace_id,
            models.EmbeddingRecord.model == self.embedder.name,
        )
        if owner_kinds:
            stmt = stmt.where(models.EmbeddingRecord.owner_kind.in_(owner_kinds))
        rows = list((await session.execute(stmt)).scalars().all())
        if not rows:
            return []
        matrix = np.asarray([r.vector for r in rows], dtype=np.float32)
        qv = (await self.embedder.embed([query]))[0]
        hits = cosine_topk(qv, matrix, limit)
        return [(rows[i].owner_kind, rows[i].owner_id, score) for i, score in hits]

    async def delete_owner(self, session: AsyncSession, *, owner_kind: str,
                           owner_id: uuid.UUID) -> None:
        await session.execute(
            delete(models.EmbeddingRecord).where(
                models.EmbeddingRecord.owner_kind == owner_kind,
                models.EmbeddingRecord.owner_id == owner_id,
            )
        )


class QdrantVectorIndex:
    """Qdrant REST adapter. Contract-tested; live use needs QDRANT_URL."""

    def __init__(self, embedder: EmbeddingProvider, *, base_url: str | None = None,
                 collection: str = "researchos") -> None:
        self.embedder = embedder
        self.base_url = (base_url or os.environ.get("QDRANT_URL", "")).rstrip("/")
        self.collection = collection
        if not self.base_url:
            from domain.errors import SourceUnavailableError

            raise SourceUnavailableError(
                "Qdrant 未配置（QDRANT_URL 为空）",
                suggested_action="configure_qdrant_or_use_pg_numpy",
            )

    async def ensure_collection(self) -> None:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.put(
                f"{self.base_url}/collections/{self.collection}",
                json={"vectors": {"size": self.embedder.dim, "distance": "Cosine"}},
            )
            if resp.status_code not in (200, 201):
                from domain.errors import SourceUnavailableError

                raise SourceUnavailableError(
                    f"Qdrant 集合创建失败: {resp.status_code}", details={"body": resp.text[:300]}
                )

    @staticmethod
    def _point_id(owner_kind: str, owner_id: uuid.UUID) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{owner_kind}:{owner_id}"))

    async def upsert(
        self, session: AsyncSession, *, owner_kind: str, owner_id: uuid.UUID,
        workspace_id: uuid.UUID, text: str,
    ) -> None:
        vectors = await self.embedder.embed([text])
        if vectors.size == 0:
            return
        point = {
            "id": self._point_id(owner_kind, owner_id),
            "vector": vectors[0].tolist(),
            "payload": {"owner_kind": owner_kind, "owner_id": str(owner_id),
                        "workspace_id": str(workspace_id)},
        }
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.put(
                f"{self.base_url}/collections/{self.collection}/points?wait=true",
                json={"points": [point]},
            )
            resp.raise_for_status()

    async def search(
        self, session: AsyncSession, *, workspace_id: uuid.UUID, query: str,
        owner_kinds: list[str] | None = None, limit: int = 20,
    ) -> list[tuple[str, uuid.UUID, float]]:
        qv = (await self.embedder.embed([query]))[0]
        must: list[dict[str, Any]] = [
            {"key": "workspace_id", "match": {"value": str(workspace_id)}}
        ]
        if owner_kinds:
            must.append({"key": "owner_kind", "match": {"any": owner_kinds}})
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self.base_url}/collections/{self.collection}/points/search",
                json={"vector": qv.tolist(), "limit": limit, "with_payload": True,
                      "filter": {"must": must}},
            )
            resp.raise_for_status()
            hits = resp.json().get("result", [])
        return [(h["payload"]["owner_kind"], uuid.UUID(h["payload"]["owner_id"]),
                 float(h["score"])) for h in hits]

    async def delete_owner(self, session: AsyncSession, *, owner_kind: str,
                           owner_id: uuid.UUID) -> None:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self.base_url}/collections/{self.collection}/points/delete",
                json={"points": [self._point_id(owner_kind, owner_id)]},
            )
            resp.raise_for_status()


def get_vector_index(embedder: EmbeddingProvider) -> VectorIndex:
    backend = os.environ.get("VECTOR_INDEX_BACKEND", "pg_numpy")
    if backend == "qdrant":
        return QdrantVectorIndex(embedder)
    return PgNumpyVectorIndex(embedder)
