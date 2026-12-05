"""Document / paper routes (FR-003, FR-004): import, spans, external resolve."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, File, Form, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy import select

from app.deps import AuthDep, ServicesDep, SessionDep, get_project_scoped, write_audit
from domain import models
from domain.errors import NotFoundError, ValidationFailedError
from ingestion.pipelines.ingest import IngestionPipeline
from ingestion.sources.external import ArxivResolver, DoiResolver, OpenAlexClient, ZoteroClient

router = APIRouter()

MAX_UPLOAD_BYTES = 100 * 1024 * 1024


@router.post("/documents/import", status_code=202)
async def import_document(
    services: ServicesDep,
    file: UploadFile = File(...),
    metadata_json: str | None = Form(default=None),
):
    auth = services.auth
    auth.require_write()
    data = await file.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValidationFailedError("文件超过 100MB 限制")
    if not (file.filename or "").lower().endswith(".pdf") and \
            file.content_type != "application/pdf":
        raise ValidationFailedError("当前仅支持 PDF 导入", details={"mime": file.content_type})
    if not data.startswith(b"%PDF"):
        raise ValidationFailedError("文件内容不是有效 PDF（magic bytes 校验失败）")
    metadata = None
    if metadata_json:
        import json

        from ingestion.sources.external import ResolvedMetadata

        raw = json.loads(metadata_json)
        metadata = ResolvedMetadata(
            title=raw.get("title", ""), authors=raw.get("authors", []),
            year=raw.get("year"), venue=raw.get("venue"), doi=raw.get("doi"),
            arxiv_id=raw.get("arxiv_id"), abstract=raw.get("abstract", ""),
            source=raw.get("source", "user_supplied"),
        )
    pipeline = IngestionPipeline(
        services.session, object_store=services.store,
        vector_index=services.vector_index, agent_runner=services.agent_runner,
    )
    job = await pipeline.start_pdf_import(
        workspace_id=auth.workspace.id, file_bytes=data,
        filename=file.filename or "upload.pdf", metadata=metadata,
    )
    await write_audit(services.session, auth, "document_imported", "ingestion_job",
                      str(job.id), new_refs={"filename": file.filename})
    return {"job_id": str(job.id), "status": job.stage_status,
            "stage": job.pipeline_stage, "document_id": str(job.document_id)
            if job.document_id else None,
            "paper_id": str(job.paper_id) if job.paper_id else None}


class ResolveRequest(BaseModel):
    doi: str | None = None
    arxiv_id: str | None = None
    import_pdf: bool = False


@router.post("/sources/resolve")
async def resolve_identifier(body: ResolveRequest, services: ServicesDep):
    """Resolve DOI/arXiv metadata via real external adapters (R1)."""
    auth = services.auth
    auth.require_write()
    if body.doi:
        meta = await DoiResolver().resolve(body.doi)
    elif body.arxiv_id:
        meta = await ArxivResolver().resolve(body.arxiv_id)
    else:
        raise ValidationFailedError("需要提供 doi 或 arxiv_id")
    pipeline = IngestionPipeline(
        services.session, object_store=services.store,
        vector_index=services.vector_index, agent_runner=services.agent_runner,
    )
    paper = await pipeline._upsert_paper(auth.workspace.id, meta)
    await services.session.flush()
    return {"paper_id": str(paper.id), "title": paper.title, "doi": paper.doi,
            "arxiv_id": paper.arxiv_id, "full_text_available": paper.full_text_available,
            "note": "元数据已入库；全文需另行导入 PDF（不保证开放获取）"}


@router.post("/sources/zotero/sync", status_code=202)
async def zotero_sync(services: ServicesDep, since_version: int = 0):
    """Incremental Zotero sync (requires ZOTERO_* env). Only metadata + explicitly
    shared attachments are imported; items are deduped by DOI/key (§6.1)."""
    auth = services.auth
    auth.require_write()
    client = ZoteroClient()
    items = await client.list_items(since_version=since_version)
    pipeline = IngestionPipeline(
        services.session, object_store=services.store,
        vector_index=services.vector_index, agent_runner=services.agent_runner,
    )
    imported, skipped = 0, 0
    for item in items:
        meta = ZoteroClient.to_metadata(item)
        if not meta.title:
            skipped += 1
            continue
        await pipeline._upsert_paper(auth.workspace.id, meta)
        imported += 1
    job = models.IngestionJob(
        workspace_id=auth.workspace.id,
        source={"type": "zotero", "since_version": since_version},
        pipeline_stage="metadata_resolve", stage_status="completed",
        progress=1.0,
        stage_history=[{"stage": "metadata_resolve", "status": "completed",
                        "imported": imported, "skipped": skipped}],
    )
    services.session.add(job)
    await services.session.flush()
    return {"job_id": str(job.id), "imported": imported, "skipped": skipped,
            "note": "仅元数据同步；附件导入需逐项授权"}


@router.get("/documents/{document_id}/spans")
async def document_spans(document_id: uuid.UUID, auth: AuthDep, session: SessionDep,
                         page: int | None = None, q: str | None = None,
                         limit: int = Query(default=200, le=1000)):
    auth.require_read()
    doc = await session.get(models.Document, document_id)
    if doc is None or doc.workspace_id != auth.workspace.id:
        raise NotFoundError("文档不存在或无权访问")
    stmt = select(models.DocumentSpan).where(models.DocumentSpan.document_id == document_id)
    if page is not None:
        stmt = stmt.where(models.DocumentSpan.page == page)
    if q:
        stmt = stmt.where(models.DocumentSpan.text.ilike(f"%{q}%"))
    stmt = stmt.order_by(models.DocumentSpan.page, models.DocumentSpan.start_offset).limit(limit)
    spans = (await session.execute(stmt)).scalars().all()
    return [{"id": str(s.id), "page": s.page, "section": s.section,
             "span_kind": s.span_kind, "start_offset": s.start_offset,
             "end_offset": s.end_offset, "text": s.text,
             "parse_quality": s.parse_quality} for s in spans]


@router.get("/papers")
async def list_papers(auth: AuthDep, session: SessionDep, q: str | None = None,
                      limit: int = Query(default=50, le=200)):
    auth.require_read()
    stmt = select(models.Paper).where(models.Paper.workspace_id == auth.workspace.id)
    if q:
        stmt = stmt.where(models.Paper.title.ilike(f"%{q}%"))
    stmt = stmt.order_by(models.Paper.created_at.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    return [{"id": str(p.id), "title": p.title, "authors": p.authors, "year": p.year,
             "venue": p.venue, "doi": p.doi, "arxiv_id": p.arxiv_id,
             "full_text_available": p.full_text_available,
             "extraction_status": p.extraction_status} for p in rows]


@router.get("/papers/{paper_id}")
async def paper_detail(paper_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    paper = await session.get(models.Paper, paper_id)
    if paper is None or paper.workspace_id != auth.workspace.id:
        raise NotFoundError("论文不存在或无权访问")
    methods = (await session.execute(
        select(models.Method).where(models.Method.paper_id == paper_id))).scalars().all()
    assumptions = (await session.execute(
        select(models.Assumption).where(models.Assumption.paper_id == paper_id))).scalars().all()
    return {
        "id": str(paper.id), "title": paper.title, "authors": paper.authors,
        "year": paper.year, "venue": paper.venue, "doi": paper.doi,
        "arxiv_id": paper.arxiv_id, "abstract": paper.abstract,
        "full_text_available": paper.full_text_available,
        "extraction": paper.extraction, "extraction_status": paper.extraction_status,
        "document_id": str(paper.document_id) if paper.document_id else None,
        "methods": [{"id": str(m.id), "name": m.name, "mechanism": m.mechanism,
                     "source_refs": m.source_refs} for m in methods],
        "assumptions": [{"id": str(a.id), "text": a.text,
                         "explicitness": a.explicitness,
                         "support_status": a.support_status} for a in assumptions],
    }


@router.get("/external/search")
async def external_search(q: str, services: ServicesDep, limit: int = 10):
    """External scholarly search (OpenAlex). Results are TEMPORARY until imported."""
    services.auth.require_read()
    client = OpenAlexClient()
    results = await client.search_works(q, limit=limit)
    return {"results": [{"title": r.title, "authors": r.authors, "year": r.year,
                         "doi": r.doi, "abstract": r.abstract[:500],
                         "source": "openalex",
                         "status": "external_unverified"} for r in results],
            "note": "外部结果未入库；需导入并核验后才能作为证据引用"}
