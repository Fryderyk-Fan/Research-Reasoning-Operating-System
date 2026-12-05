"""Hybrid retrieval: lexical (FTS + substring) + vector + RRF fusion + rerank.

Pipeline (spec §6.4): multi-query plan -> per-channel retrieval -> workspace
filtering (SQL-level, before any vector display) -> RRF fusion -> dedup ->
rerank -> evidence back-verification -> bundle assembly (see evidence_bundle).
Retrieval scores are ranking signals only — never scientific confidence (§6.5).
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from domain import models
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from retrieval.indexers import VectorIndex

_WORD = re.compile(r"[A-Za-z0-9_]+|[一-鿿]{1,}")


@dataclass
class RetrievalHit:
    owner_kind: str            # span | paper | claim | failure_case | run
    owner_id: uuid.UUID
    score: float
    channels: dict[str, float] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)


def _query_terms(query: str) -> list[str]:
    return [t for t in _WORD.findall(query) if len(t) >= 2][:12]


class HybridRetriever:
    def __init__(self, vector_index: VectorIndex) -> None:
        self.vector_index = vector_index

    async def search(
        self,
        session: AsyncSession,
        *,
        workspace_id: uuid.UUID,
        query: str,
        owner_kinds: list[str] | None = None,
        limit: int = 20,
        project_id: uuid.UUID | None = None,
    ) -> list[RetrievalHit]:
        channels: dict[str, list[tuple[str, uuid.UUID, float]]] = {}
        channels["fts"] = await self._fts(session, workspace_id, query, owner_kinds, limit * 2)
        channels["substring"] = await self._substring(session, workspace_id, query,
                                                      owner_kinds, limit * 2)
        channels["vector"] = [
            (k, i, s) for k, i, s in await self.vector_index.search(
                session, workspace_id=workspace_id, query=query,
                owner_kinds=owner_kinds, limit=limit * 2,
            )
        ]
        fused = self._rrf(channels)
        hits = await self._hydrate(session, workspace_id, fused[: limit * 2])
        reranked = self._rerank(query, hits, project_id)
        return reranked[:limit]

    # ------------------------------------------------------------ channels
    async def _fts(self, session: AsyncSession, workspace_id: uuid.UUID, query: str,
                   owner_kinds: list[str] | None, limit: int
                   ) -> list[tuple[str, uuid.UUID, float]]:
        """PostgreSQL full-text search over span text (English/mixed scripts)."""
        terms = _query_terms(query)
        if not terms:
            return []
        tsq = " | ".join(terms)
        stmt = text(
            """
            SELECT s.id, ts_rank(s.text_tsv, to_tsquery('simple', :q)) AS rank
            FROM document_spans s
            JOIN documents d ON d.id = s.document_id
            WHERE d.workspace_id = :ws
              AND s.text_tsv @@ to_tsquery('simple', :q)
            ORDER BY rank DESC
            LIMIT :lim
            """
        )
        rows = (await session.execute(stmt, {"q": tsq, "ws": str(workspace_id), "lim": limit})).all()
        return [("span", row[0], float(row[1])) for row in rows]

    async def _substring(self, session: AsyncSession, workspace_id: uuid.UUID, query: str,
                         owner_kinds: list[str] | None, limit: int
                         ) -> list[tuple[str, uuid.UUID, float]]:
        """CJK-friendly substring channel (stock PG has no Chinese segmenter)."""
        terms = [t for t in _query_terms(query) if len(t) >= 2][:6]
        if not terms:
            return []
        conditions = " OR ".join(f"s.text ILIKE :t{i}" for i in range(len(terms)))
        params: dict[str, Any] = {"ws": str(workspace_id), "lim": limit}
        for i, t in enumerate(terms):
            params[f"t{i}"] = f"%{t}%"
        stmt = text(
            f"""
            SELECT s.id, COUNT(*) AS hits FROM document_spans s
            JOIN documents d ON d.id = s.document_id
            WHERE d.workspace_id = :ws AND ({conditions})
            GROUP BY s.id ORDER BY hits DESC LIMIT :lim
            """
        )
        rows = (await session.execute(stmt, params)).all()
        max_hits = max((r[1] for r in rows), default=1)
        return [("span", row[0], float(row[1]) / max_hits) for row in rows]

    # ------------------------------------------------------------- fusion
    @staticmethod
    def _rrf(channels: dict[str, list[tuple[str, uuid.UUID, float]]],
             k: int = 60) -> list[tuple[str, uuid.UUID, float, dict[str, float]]]:
        scores: dict[tuple[str, uuid.UUID], float] = {}
        channel_scores: dict[tuple[str, uuid.UUID], dict[str, float]] = {}
        for channel, hits in channels.items():
            for rank, (kind, oid, score) in enumerate(hits):
                key = (kind, oid)
                scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank + 1)
                channel_scores.setdefault(key, {})[channel] = score
        ordered = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        return [(kind, oid, score, channel_scores[(kind, oid)])
                for (kind, oid), score in ordered]

    # ---------------------------------------------------------- hydration
    async def _hydrate(self, session: AsyncSession, workspace_id: uuid.UUID,
                       fused: list[tuple[str, uuid.UUID, float, dict[str, float]]]
                       ) -> list[RetrievalHit]:
        span_ids = [oid for kind, oid, _, _ in fused if kind == "span"]
        spans: dict[uuid.UUID, models.DocumentSpan] = {}
        docs: dict[uuid.UUID, models.Document] = {}
        if span_ids:
            rows = (await session.execute(
                select(models.DocumentSpan).where(models.DocumentSpan.id.in_(span_ids))
            )).scalars().all()
            spans = {s.id: s for s in rows}
            doc_ids = list({s.document_id for s in rows})
            drows = (await session.execute(
                select(models.Document).where(models.Document.id.in_(doc_ids))
            )).scalars().all()
            docs = {d.id: d for d in drows}
        hits: list[RetrievalHit] = []
        for kind, oid, score, channels in fused:
            if kind != "span" or oid not in spans:
                continue
            span = spans[oid]
            doc = docs.get(span.document_id)
            if doc is None or doc.workspace_id != workspace_id:
                continue  # permission re-check at hydration (defence in depth)
            hits.append(RetrievalHit(
                owner_kind=kind, owner_id=oid, score=score, channels=channels,
                payload={
                    "document_id": str(span.document_id),
                    "page": span.page,
                    "section": span.section,
                    "text": span.text,
                    "span_kind": span.span_kind,
                    "parse_quality": span.parse_quality,
                    "start_offset": span.start_offset,
                    "end_offset": span.end_offset,
                },
            ))
        return hits

    # ------------------------------------------------------------ rerank
    @staticmethod
    def _rerank(query: str, hits: list[RetrievalHit],
                project_id: uuid.UUID | None) -> list[RetrievalHit]:
        qterms = set(_query_terms(query))
        for hit in hits:
            text_terms = set(_query_terms(hit.payload.get("text", "")[:2000]))
            overlap = len(qterms & text_terms) / max(1, len(qterms))
            quality_penalty = {"low": 0.8, "failed": 0.5}.get(
                hit.payload.get("parse_quality", "medium"), 1.0)
            kind_boost = {"heading": 1.05, "paragraph": 1.0}.get(
                hit.payload.get("span_kind", "paragraph"), 1.0)
            hit.score = (hit.score + 0.25 * overlap) * quality_penalty * kind_boost
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits


def plan_queries(query: str, *, perspectives: list[str] | None = None) -> list[str]:
    """Multi-perspective query plan (spec §6.4). Deterministic expansion."""
    base = query.strip()
    plans = [base]
    for p in perspectives or []:
        if p == "mechanism":
            plans.append(f"{base} 机制 原理 mechanism")
        elif p == "assumptions":
            plans.append(f"{base} 前提 假设 适用条件 assumptions limitations")
        elif p == "counter":
            plans.append(f"{base} 反例 失败 不成立 局限 counterexample failure")
        elif p == "alternatives":
            plans.append(f"{base} 替代方法 更简单 正交 alternative")
    return plans
