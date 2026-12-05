"""EvidenceBundle assembly (spec §6.5) with multi-perspective retrieval (§6.4).

Bundles carry supporting/challenging items, historical failures, alternative
explanations, unknowns and coverage. Every item links to a verifiable locator;
scores are ranking signals, never evidence strength.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from domain import models
from domain.schemas.agent_io import EvidenceBundle, EvidenceItem
from retrieval.hybrid import HybridRetriever, plan_queries
from retrieval.indexers import VectorIndex

_COUNTER_HINTS = ("不成立", "失败", "反例", "局限", "无法", "cannot", "fail", "limitation",
                  "does not", "negative")


def _looks_challenging(text: str) -> bool:
    low = text.lower()
    return any(h in low for h in _COUNTER_HINTS)


class EvidenceBundleBuilder:
    def __init__(self, retriever: HybridRetriever) -> None:
        self.retriever = retriever

    async def build(
        self,
        session: AsyncSession,
        *,
        workspace_id: uuid.UUID,
        query: str,
        project_id: uuid.UUID | None = None,
        scope: dict[str, bool] | None = None,
        limit: int = 12,
    ) -> EvidenceBundle:
        scope = scope or {"local": True, "external": False, "experiments": True}
        retrieval_notes: list[str] = []
        items: dict[uuid.UUID, EvidenceItem] = {}

        if scope.get("local", True):
            queries = plan_queries(query, perspectives=["mechanism", "assumptions", "counter"])
            for q in queries:
                hits = await self.retriever.search(
                    session, workspace_id=workspace_id, query=q, limit=limit,
                    owner_kinds=["span"],
                )
                for hit in hits:
                    if hit.owner_id in items:
                        continue
                    text = hit.payload.get("text", "")
                    challenging = _looks_challenging(text)
                    items[hit.owner_id] = EvidenceItem(
                        evidence_id=str(hit.owner_id),
                        source={
                            "type": "paper_span",
                            "document_id": hit.payload.get("document_id"),
                            "page": hit.payload.get("page"),
                            "section": hit.payload.get("section"),
                            "span_id": str(hit.owner_id),
                            "parse_quality": hit.payload.get("parse_quality"),
                        },
                        statement=text[:400],
                        relation="challenges" if challenging else "supports",
                        relevance_explanation=f"混合检索命中（channels={list(hit.channels)}）",
                        score=hit.score,
                    )
        else:
            retrieval_notes.append("本地索引未纳入本次检索范围")

        if not scope.get("external", False):
            retrieval_notes.append("外部学术服务未启用：结果仅来自本地索引")
        else:
            retrieval_notes.append("外部检索需通过 /sources 适配器单独执行并人工确认后入库")

        # claim-evidence graph expansion: attach reviewed claims linked to hits
        claim_items = await self._linked_claims(session, workspace_id, list(items.keys()))
        for ci in claim_items:
            items.setdefault(uuid.UUID(ci.evidence_id), ci)

        # historical failures (experiment memory, §11)
        failures: list[dict[str, Any]] = []
        if scope.get("experiments", True) and project_id:
            failures = await self._failure_matches(session, project_id, query)

        supporting = [i for i in items.values() if i.relation != "challenges"]
        challenging = [i for i in items.values() if i.relation == "challenges"]
        supporting.sort(key=lambda i: i.score, reverse=True)
        challenging.sort(key=lambda i: i.score, reverse=True)

        full_text_docs = len({i.source.get("document_id") for i in items.values()
                              if i.source.get("document_id")})
        coverage = {
            "full_text_available": full_text_docs,
            "abstract_only": 0,
            "failed_sources": [],
            "spans_total": len(items),
        }
        if not items:
            coverage["failed_sources"].append("local_index_no_hits")
            retrieval_notes.append("本地索引无命中：不能据此断言不存在相关研究")

        unknowns: list[str] = []
        if not supporting:
            unknowns.append("当前检索范围内没有支持性证据")
        if not challenging:
            unknowns.append("未检索到反例——可能是覆盖不足而非没有反例")

        alternatives = await self._alternative_explanations(session, workspace_id, query)

        return EvidenceBundle(
            bundle_id=f"evb_{uuid.uuid4().hex[:10]}",
            query=query,
            project_id=str(project_id) if project_id else None,
            retrieval_scope=scope,
            supporting=supporting[:limit],
            challenging=challenging[:limit],
            historical_failures=failures,
            alternative_explanations=alternatives,
            unknowns=unknowns,
            coverage=coverage,
            retrieval_notes=retrieval_notes,
            retrieved_at=datetime.now(timezone.utc).isoformat(),
        )

    async def _linked_claims(self, session: AsyncSession, workspace_id: uuid.UUID,
                             span_ids: list[uuid.UUID]) -> list[EvidenceItem]:
        if not span_ids:
            return []
        stmt = (
            select(models.Evidence, models.ClaimEvidenceLink)
            .join(models.ClaimEvidenceLink,
                  models.ClaimEvidenceLink.evidence_id == models.Evidence.id)
            .where(models.Evidence.source_id.in_([str(s) for s in span_ids]))
        )
        rows = (await session.execute(stmt)).all()
        out: list[EvidenceItem] = []
        for evidence, link in rows:
            out.append(EvidenceItem(
                claim_id=str(link.claim_id),
                evidence_id=str(evidence.id),
                source={**evidence.locator, "type": evidence.source_kind},
                relation=link.relation,
                relevance_explanation=link.rationale or "图谱关联",
                origin_type=evidence.origin_type,
                review_status=link.review_status,
            ))
        return out

    async def _failure_matches(self, session: AsyncSession, project_id: uuid.UUID,
                               query: str) -> list[dict[str, Any]]:
        from knowledge.memory import find_prior_failures

        matches = await find_prior_failures(
            session, project_id=project_id, idea_text=query, conditions={}, limit=5
        )
        return matches

    async def _alternative_explanations(self, session: AsyncSession, workspace_id: uuid.UUID,
                                        query: str) -> list[str]:
        stmt = (
            select(models.Hypothesis.statement)
            .join(models.Project, models.Project.id == models.Hypothesis.project_id)
            .where(models.Project.workspace_id == workspace_id,
                   models.Hypothesis.status.in_(["proposed", "testing", "inconclusive"]))
            .limit(5)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [r for r in rows if r]


def make_bundle_builder(vector_index: VectorIndex) -> EvidenceBundleBuilder:
    return EvidenceBundleBuilder(HybridRetriever(vector_index))
