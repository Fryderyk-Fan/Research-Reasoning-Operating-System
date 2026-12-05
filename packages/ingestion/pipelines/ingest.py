"""Staged, resumable literature ingestion pipeline (spec §6.2).

Stages: source_discovery -> metadata_resolve -> dedup -> parse -> structure ->
extract -> align -> index. Each stage is idempotent and recorded on the
IngestionJob (stage_history, error, retry_count). Full-text failure does not
block metadata availability; the paper is flagged full_text_available=False so
agents cannot make body-text assertions (§6.2).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agents.runtime import AgentRunner
from domain import models
from domain.enums import IngestionStage, StageStatus
from domain.errors import SourceUnavailableError
from domain.schemas.agent_io import AgentTaskEnvelope, PaperExtraction
from ingestion.parsers.pdf import ParsedDocument, get_parser
from ingestion.sources.external import ResolvedMetadata
from retrieval.indexers import VectorIndex
from storage.object_store import ObjectStore, sha256_hex

STAGE_ORDER = [s.value for s in IngestionStage]


class IngestionPipeline:
    def __init__(
        self,
        session: AsyncSession,
        *,
        object_store: ObjectStore,
        vector_index: VectorIndex,
        agent_runner: AgentRunner | None = None,
    ) -> None:
        self.session = session
        self.object_store = object_store
        self.vector_index = vector_index
        self.agent_runner = agent_runner

    # ---------------------------------------------------------------- util
    async def _mark(self, job: models.IngestionJob, stage: IngestionStage,
                    status: StageStatus, detail: dict[str, Any] | None = None) -> None:
        job.pipeline_stage = stage.value
        job.stage_status = status.value
        history = list(job.stage_history)
        history.append({
            "stage": stage.value, "status": status.value,
            "at": datetime.now(timezone.utc).isoformat(), **(detail or {}),
        })
        job.stage_history = history
        idx = STAGE_ORDER.index(stage.value)
        job.progress = (idx + (1 if status == StageStatus.COMPLETED else 0)) / len(STAGE_ORDER)
        await self.session.flush()

    async def _fail(self, job: models.IngestionJob, stage: IngestionStage,
                    error: str) -> models.IngestionJob:
        job.error = {"stage": stage.value, "error": error[:1000]}
        job.retry_count += 1
        await self._mark(job, stage, StageStatus.FAILED, {"error": error[:300]})
        return job

    # ------------------------------------------------------------- stages
    async def start_pdf_import(
        self,
        *,
        workspace_id: uuid.UUID,
        file_bytes: bytes,
        filename: str,
        metadata: ResolvedMetadata | None = None,
    ) -> models.IngestionJob:
        job = models.IngestionJob(
            workspace_id=workspace_id,
            source={"type": "pdf_upload", "filename": filename},
            pipeline_stage=IngestionStage.SOURCE_DISCOVERY.value,
            stage_status=StageStatus.PROCESSING.value,
        )
        self.session.add(job)
        await self.session.flush()
        try:
            return await self._run_stages(job, file_bytes=file_bytes,
                                          filename=filename, metadata=metadata)
        except SourceUnavailableError:
            raise
        except Exception as exc:
            return await self._fail(job, IngestionStage(job.pipeline_stage), str(exc))

    async def resume(self, job_id: uuid.UUID) -> models.IngestionJob:
        job = await self.session.get(models.IngestionJob, job_id)
        if job is None:
            raise SourceUnavailableError(f"导入任务不存在: {job_id}")
        if job.stage_status in (StageStatus.COMPLETED.value,):
            return job
        data: bytes | None = None
        if job.document_id:
            doc = await self.session.get(models.Document, job.document_id)
            if doc is not None:
                data = await self.object_store.get_bytes(doc.storage_uri)
        return await self._run_stages(
            job, file_bytes=data, filename=job.source.get("filename", ""),
            metadata=None, resume=True,
        )

    async def _run_stages(
        self,
        job: models.IngestionJob,
        *,
        file_bytes: bytes | None,
        filename: str,
        metadata: ResolvedMetadata | None,
        resume: bool = False,
    ) -> models.IngestionJob:
        completed = {h["stage"] for h in job.stage_history
                     if h.get("status") == StageStatus.COMPLETED.value}

        # ---- dedup (hash + identifiers)
        if IngestionStage.DEDUP.value not in completed:
            await self._mark(job, IngestionStage.DEDUP, StageStatus.PROCESSING)
            if file_bytes is not None:
                digest = sha256_hex(file_bytes)
                stmt = select(models.Document).where(
                    models.Document.workspace_id == job.workspace_id,
                    models.Document.sha256 == digest,
                )
                existing = (await self.session.execute(stmt)).scalar_one_or_none()
                if existing is not None:
                    job.document_id = existing.id
                    await self._mark(job, IngestionStage.DEDUP, StageStatus.COMPLETED,
                                     {"duplicate_of": str(existing.id)})
                    # identical file: reuse downstream artefacts, finish early
                    job.stage_status = StageStatus.COMPLETED.value
                    job.progress = 1.0
                    return job
                uri = await self.object_store.put_bytes(file_bytes, suffix=".pdf")
                doc = models.Document(
                    workspace_id=job.workspace_id, storage_uri=uri, sha256=digest,
                    mime="application/pdf", size_bytes=len(file_bytes),
                    parse_status="pending",
                )
                self.session.add(doc)
                await self.session.flush()
                job.document_id = doc.id
            await self._mark(job, IngestionStage.DEDUP, StageStatus.COMPLETED)

        # ---- metadata resolve
        if IngestionStage.METADATA_RESOLVE.value not in completed:
            await self._mark(job, IngestionStage.METADATA_RESOLVE, StageStatus.PROCESSING)
            paper: models.Paper | None = None
            if metadata is not None:
                paper = await self._upsert_paper(job.workspace_id, metadata)
            elif job.document_id:
                # no external metadata: create a local paper record from filename
                stmt = select(models.Paper).where(
                    models.Paper.workspace_id == job.workspace_id,
                    models.Paper.document_id == job.document_id,
                )
                paper = (await self.session.execute(stmt)).scalar_one_or_none()
                if paper is None:
                    paper = models.Paper(
                        workspace_id=job.workspace_id,
                        title=filename.removesuffix(".pdf") or "untitled",
                        metadata_source="local_filename",
                        document_id=job.document_id,
                    )
                    self.session.add(paper)
                    await self.session.flush()
            if paper is not None:
                job.paper_id = paper.id
            status = StageStatus.COMPLETED if metadata else StageStatus.PARTIAL
            await self._mark(job, IngestionStage.METADATA_RESOLVE, status,
                             {} if metadata else {"note": "仅文件名元数据；可后续解析 DOI/arXiv"})

        # ---- parse
        if IngestionStage.PARSE.value not in completed:
            await self._mark(job, IngestionStage.PARSE, StageStatus.PROCESSING)
            if file_bytes is None:
                await self._mark(job, IngestionStage.PARSE, StageStatus.PARTIAL,
                                 {"note": "无全文文件；仅元数据可检索"})
            else:
                parser = get_parser()
                parsed = parser.parse(file_bytes)
                if parsed.parse_quality == "failed":
                    return await self._fail(job, IngestionStage.PARSE,
                                            "; ".join(parsed.warnings) or "解析失败")
                await self._store_spans(job, parsed)
                if job.paper_id:
                    paper = await self.session.get(models.Paper, job.paper_id)
                    if paper is not None:
                        paper.full_text_available = True
                        paper.document_id = job.document_id
                await self._mark(job, IngestionStage.PARSE,
                                 StageStatus.COMPLETED if parsed.parse_quality != "low"
                                 else StageStatus.REQUIRES_REVIEW,
                                 {"parse_quality": parsed.parse_quality,
                                  "spans": len(parsed.spans),
                                  "warnings": parsed.warnings[:5]})

        # ---- structure (sections are already on spans; record summary)
        if IngestionStage.STRUCTURE.value not in completed:
            await self._mark(job, IngestionStage.STRUCTURE, StageStatus.COMPLETED)

        # ---- extract (LLM card via agent runner)
        if IngestionStage.EXTRACT.value not in completed:
            await self._mark(job, IngestionStage.EXTRACT, StageStatus.PROCESSING)
            if self.agent_runner is None or job.paper_id is None:
                await self._mark(job, IngestionStage.EXTRACT, StageStatus.PARTIAL,
                                 {"note": "无抽取器或未关联论文；跳过"})
            else:
                try:
                    await self._extract_knowledge(job)
                    await self._mark(job, IngestionStage.EXTRACT, StageStatus.COMPLETED)
                except Exception as exc:
                    await self._mark(job, IngestionStage.EXTRACT, StageStatus.FAILED,
                                     {"error": str(exc)[:300]})

        # ---- align (span verification is inside _extract_knowledge; record)
        if IngestionStage.ALIGN.value not in completed:
            await self._mark(job, IngestionStage.ALIGN, StageStatus.COMPLETED)

        # ---- index
        if IngestionStage.INDEX.value not in completed:
            await self._mark(job, IngestionStage.INDEX, StageStatus.PROCESSING)
            await self._index_spans(job)
            await self._mark(job, IngestionStage.INDEX, StageStatus.COMPLETED)

        job.stage_status = StageStatus.COMPLETED.value
        job.progress = 1.0
        await self.session.flush()
        return job

    # ------------------------------------------------------------ helpers
    async def _upsert_paper(self, workspace_id: uuid.UUID,
                            metadata: ResolvedMetadata) -> models.Paper:
        stmt = select(models.Paper).where(models.Paper.workspace_id == workspace_id)
        if metadata.doi:
            stmt = stmt.where(models.Paper.doi == metadata.doi)
        elif metadata.arxiv_id:
            stmt = stmt.where(models.Paper.arxiv_id == metadata.arxiv_id)
        else:
            stmt = stmt.where(models.Paper.title == metadata.title)
        existing = (await self.session.execute(stmt)).scalar_one_or_none()
        if existing is not None:
            for field_name, value in [("abstract", metadata.abstract),
                                      ("venue", str(metadata.venue or "")),
                                      ("year", metadata.year)]:
                if value and not getattr(existing, field_name):
                    setattr(existing, field_name, value)
            return existing
        paper = models.Paper(
            workspace_id=workspace_id, doi=metadata.doi, arxiv_id=metadata.arxiv_id,
            title=metadata.title or "untitled", authors=metadata.authors,
            year=metadata.year, venue=str(metadata.venue or "") or None,
            abstract=metadata.abstract, metadata_source=metadata.source,
        )
        self.session.add(paper)
        await self.session.flush()
        return paper

    async def _store_spans(self, job: models.IngestionJob, parsed: ParsedDocument) -> None:
        assert job.document_id is not None
        doc = await self.session.get(models.Document, job.document_id)
        if doc is None:
            return
        doc.page_count = parsed.page_count
        doc.parse_quality = parsed.parse_quality
        doc.parser_name = parsed.parser_name
        doc.parse_status = "parsed"
        for span in parsed.spans:
            self.session.add(models.DocumentSpan(
                document_id=doc.id, page=span.page, section=span.section,
                span_kind=span.span_kind, start_offset=span.start_offset,
                end_offset=span.end_offset, text=span.text,
                parse_quality=span.parse_quality,
            ))
        await self.session.flush()

    async def _extract_knowledge(self, job: models.IngestionJob) -> None:
        assert job.paper_id is not None
        paper = await self.session.get(models.Paper, job.paper_id)
        if paper is None:
            return
        spans = list((await self.session.execute(
            select(models.DocumentSpan)
            .where(models.DocumentSpan.document_id == job.document_id)
            .order_by(models.DocumentSpan.page, models.DocumentSpan.start_offset)
        )).scalars().all())
        if not spans:
            return
        span_payload = [{"id": str(s.id), "page": s.page, "section": s.section,
                         "kind": s.span_kind, "text": s.text} for s in spans]
        envelope = AgentTaskEnvelope(
            task_id=f"extract_{job.id}", project_id=str(job.workspace_id),
            role="literature_evidence", phase="extraction",
            task_goal="从论文片段中抽取问题/贡献/前提/机制/方法/证据/局限",
            requested_output_schema="PaperExtractionV1",
        )
        result = await self.agent_runner.run(
            envelope,
            {"paper_id": str(paper.id), "spans": span_payload,
             "task_id": envelope.task_id, "role": "literature_evidence"},
            output_model=PaperExtraction,
        )
        card: PaperExtraction = PaperExtraction.model_validate(result.output)
        # ---- span alignment verification (§6.3): citations must match text
        card_dict = card.model_dump(mode="json")
        verified, dropped = _verify_span_citations(card_dict, {str(s.id): s for s in spans})
        paper.extraction = verified
        paper.extraction_status = "pending_review"
        if dropped:
            paper.extraction["alignment_dropped"] = dropped
        # ---- materialize entities (claims/methods/assumptions) with provenance
        await self._materialize_entities(job, paper, card, spans)

    async def _materialize_entities(self, job: models.IngestionJob, paper: models.Paper,
                                    card: PaperExtraction,
                                    spans: list[models.DocumentSpan]) -> None:
        span_by_id = {str(s.id): s for s in spans}

        async def make_evidence(span_id: str, summary: str) -> models.Evidence | None:
            span = span_by_id.get(span_id)
            if span is None:
                return None
            ev = models.Evidence(
                source_kind="paper_span", source_id=span_id,
                locator={"document_id": str(span.document_id), "page": span.page,
                         "section": span.section, "span_id": span_id,
                         "start_offset": span.start_offset, "end_offset": span.end_offset},
                content_hash=sha256_hex(span.text.encode()),
                evidence_type="paper_span", summary=summary[:300],
                origin_type="paper_explicit", review_status="machine_extracted",
            )
            self.session.add(ev)
            await self.session.flush()
            return ev

        async def make_claim(text: str, claim_type: str, span_ids: list[str]) -> None:
            claim = models.Claim(
                project_id=None, statement=text, claim_type=claim_type,
                origin_type="paper_explicit", epistemic_status="reported",
                review_status="machine_extracted",
                source_refs=[{"paper_id": str(paper.id), "span_ids": span_ids}],
            )
            self.session.add(claim)
            await self.session.flush()
            for sid in span_ids:
                ev = await make_evidence(sid, text[:200])
                if ev is not None:
                    self.session.add(models.ClaimEvidenceLink(
                        claim_id=claim.id, evidence_id=ev.id, relation="mentions",
                        rationale="抽取陈述与原文片段对齐",
                        review_status="machine_extracted",
                    ))

        for c in card.contributions:
            await make_claim(c.text, "contribution", c.span_ids)
        for a in card.assumptions:
            self.session.add(models.Assumption(
                text=a.text, explicitness=getattr(a, "explicitness", "explicit"),
                support_status="unverified", paper_id=paper.id,
                origin_type="paper_explicit",
                source_refs=[{"paper_id": str(paper.id), "span_ids": a.span_ids}],
            ))
        for lim in card.limitations:
            await make_claim(lim.text, "limitation", lim.span_ids)
        for m in card.methods:
            self.session.add(models.Method(
                paper_id=paper.id, name=m.name, mechanism="; ".join(m.operations)[:500],
                inputs=m.inputs, operations=m.operations, outputs=m.outputs,
                origin_type="paper_explicit",
                source_refs=[{"paper_id": str(paper.id), "span_ids": m.span_ids}],
            ))
        await self.session.flush()

    async def _index_spans(self, job: models.IngestionJob) -> None:
        if job.document_id is None:
            return
        spans = list((await self.session.execute(
            select(models.DocumentSpan)
            .where(models.DocumentSpan.document_id == job.document_id)
        )).scalars().all())
        for span in spans:
            if span.span_kind == "reference":
                continue
            await self.vector_index.upsert(
                self.session, owner_kind="span", owner_id=span.id,
                workspace_id=job.workspace_id, text=span.text[:2000],
            )
        await self.session.flush()


def _verify_span_citations(card: dict[str, Any],
                           span_by_id: dict[str, models.DocumentSpan]
                           ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Keep only items whose cited spans exist and contain the claimed text."""
    dropped: list[dict[str, Any]] = []

    def check_items(items: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
        kept = []
        for item in items:
            span_ids = [s for s in item.get("span_ids", []) if s in span_by_id]
            text = item.get("text", "")
            ok = False
            for sid in span_ids:
                span_text = span_by_id[sid].text
                probe = text[:80].strip()
                if probe and probe[:40] in span_text:
                    ok = True
                    break
            if ok or (not item.get("span_ids") and not text):
                item["span_ids"] = span_ids
                kept.append(item)
            else:
                dropped.append({"field": field, "text": text[:120],
                                "reason": "span_citation_not_verifiable"})
        return kept

    for field in ("contributions", "assumptions", "limitations"):
        if card.get(field):
            card[field] = check_items(card[field], field)
    for field in ("methods", "mechanisms"):
        kept = []
        for item in card.get(field, []):
            span_ids = [s for s in item.get("span_ids", []) if s in span_by_id]
            if span_ids or not item.get("span_ids"):
                item["span_ids"] = span_ids
                kept.append(item)
            else:
                dropped.append({"field": field, "name": item.get("name", "")[:80],
                                "reason": "span_citation_not_verifiable"})
        card[field] = kept
    if card.get("research_problem"):
        rp = card["research_problem"]
        rp["span_ids"] = [s for s in rp.get("span_ids", []) if s in span_by_id]
        if not rp["span_ids"] and rp.get("text"):
            dropped.append({"field": "research_problem", "text": rp["text"][:120],
                            "reason": "span_citation_not_verifiable"})
            card["research_problem"] = None
    return card, dropped
