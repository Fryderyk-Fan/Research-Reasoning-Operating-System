"""Evidence routes (FR-006/007/008): hybrid search, bundles, graph, locators."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.deps import AuthDep, ServicesDep, SessionDep, get_project_scoped
from domain import models
from domain.errors import NotFoundError

router = APIRouter()


class EvidenceSearchRequest(BaseModel):
    query: str
    project_id: uuid.UUID | None = None
    scope: dict[str, bool] = {"local": True, "external": False, "experiments": True}
    limit: int = 12


@router.post("/evidence/search")
async def search_evidence(body: EvidenceSearchRequest, services: ServicesDep):
    services.auth.require_read()
    if body.project_id:
        await get_project_scoped(services.session, services.auth, body.project_id)
    bundle = await services.bundle_builder.build(
        services.session,
        workspace_id=services.auth.workspace.id,
        query=body.query,
        project_id=body.project_id,
        scope=body.scope,
        limit=body.limit,
    )
    return bundle.model_dump(mode="json")


@router.get("/evidence/{evidence_id}")
async def get_evidence(evidence_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    ev = await session.get(models.Evidence, evidence_id)
    if ev is not None:
        # verify tenancy through locator document when present
        doc_id = ev.locator.get("document_id")
        if doc_id:
            doc = await session.get(models.Document, uuid.UUID(doc_id))
            if doc is None or doc.workspace_id != auth.workspace.id:
                raise NotFoundError("证据不存在或无权访问")
        return {"id": str(ev.id), "source_kind": ev.source_kind,
                "source_id": ev.source_id, "locator": ev.locator,
                "evidence_type": ev.evidence_type, "summary": ev.summary,
                "origin_type": ev.origin_type, "review_status": ev.review_status,
                "conditions": ev.conditions, "limitations": ev.limitations}
    # span-level evidence addressable directly
    span = await session.get(models.DocumentSpan, evidence_id)
    if span is None:
        raise NotFoundError("证据不存在")
    doc = await session.get(models.Document, span.document_id)
    if doc is None or doc.workspace_id != auth.workspace.id:
        raise NotFoundError("证据不存在或无权访问")
    return {"id": str(span.id), "source_kind": "paper_span",
            "locator": {"document_id": str(span.document_id), "page": span.page,
                        "section": span.section, "start_offset": span.start_offset,
                        "end_offset": span.end_offset},
            "text": span.text, "parse_quality": span.parse_quality}


@router.get("/projects/{project_id}/graph")
async def hypothesis_graph(project_id: uuid.UUID, auth: AuthDep, session: SessionDep,
                           branch_id: uuid.UUID | None = None,
                           kinds: str | None = None,
                           limit: int = Query(default=300, le=1000)):
    """Typed nodes+edges for the Hypothesis & Evidence Graph (§12.2 page 3)."""
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    nodes: list[dict] = []
    edges: list[dict] = []

    def add_node(kind: str, nid, label: str, status: str, extra: dict | None = None):
        nodes.append({"id": f"{kind}:{nid}", "kind": kind, "label": label[:120],
                      "status": status, **(extra or {})})

    questions = (await session.execute(
        select(models.ResearchQuestion)
        .where(models.ResearchQuestion.project_id == project_id))).scalars().all()
    for q in questions:
        add_node("question", q.id, q.text, q.status)

    observations = (await session.execute(
        select(models.Observation)
        .where(models.Observation.project_id == project_id))).scalars().all()
    for o in observations:
        add_node("observation", o.id, o.description, o.review_status)

    hyp_stmt = select(models.Hypothesis).where(models.Hypothesis.project_id == project_id)
    if branch_id:
        hyp_stmt = hyp_stmt.where(models.Hypothesis.branch_id == branch_id)
    hypotheses = (await session.execute(hyp_stmt.limit(limit))).scalars().all()
    for h in hypotheses:
        add_node("hypothesis", h.id, h.statement, h.status,
                 {"epistemic_status": h.epistemic_status})
        if h.question_id:
            edges.append({"from": f"question:{h.question_id}",
                          "to": f"hypothesis:{h.id}", "relation": "asks"})

    claims = (await session.execute(
        select(models.Claim).where(models.Claim.project_id == project_id)
        .limit(limit))).scalars().all()
    for c in claims:
        add_node("claim", c.id, c.statement, c.epistemic_status,
                 {"review_status": c.review_status, "claim_type": c.claim_type})

    links = (await session.execute(
        select(models.ClaimEvidenceLink)
        .join(models.Claim, models.Claim.id == models.ClaimEvidenceLink.claim_id)
        .where(models.Claim.project_id == project_id).limit(limit))).scalars().all()
    for link in links:
        edges.append({"from": f"evidence:{link.evidence_id}",
                      "to": f"claim:{link.claim_id}", "relation": link.relation,
                      "review_status": link.review_status})
        ev = await session.get(models.Evidence, link.evidence_id)
        if ev is not None:
            add_node("evidence", ev.id, ev.summary or ev.source_kind, ev.review_status,
                     {"locator": ev.locator})

    protocols = (await session.execute(
        select(models.ExperimentProtocol)
        .where(models.ExperimentProtocol.project_id == project_id))).scalars().all()
    for p in protocols:
        add_node("protocol", p.id, f"{p.protocol_key} v{p.version}", p.status)
        for hid in p.hypothesis_ids:
            edges.append({"from": f"hypothesis:{hid}", "to": f"protocol:{p.id}",
                          "relation": "tested_by"})

    runs = (await session.execute(
        select(models.ExperimentRun)
        .where(models.ExperimentRun.project_id == project_id)
        .limit(limit))).scalars().all()
    for r in runs:
        add_node("run", r.id, f"run {str(r.id)[:8]} seed={r.seed}", r.state)
        edges.append({"from": f"protocol:{r.protocol_id}", "to": f"run:{r.id}",
                      "relation": "executed_as"})

    failures = (await session.execute(
        select(models.FailureCase)
        .where(models.FailureCase.project_id == project_id))).scalars().all()
    for f in failures:
        add_node("failure", f.id, f.observed_behavior, f.status)
        if f.hypothesis_id:
            edges.append({"from": f"hypothesis:{f.hypothesis_id}",
                          "to": f"failure:{f.id}", "relation": "failed_as"})

    decisions = (await session.execute(
        select(models.Decision)
        .where(models.Decision.project_id == project_id)
        .limit(limit))).scalars().all()
    for d in decisions:
        add_node("decision", d.id, f"{d.subject} -> {d.choice}", d.status)

    if kinds:
        keep = set(kinds.split(","))
        nodes = [n for n in nodes if n["kind"] in keep]
        node_ids = {n["id"] for n in nodes}
        edges = [e for e in edges if e["from"] in node_ids and e["to"] in node_ids]
    return {"nodes": nodes[:limit], "edges": edges[: limit * 2],
            "truncated": len(nodes) > limit}
