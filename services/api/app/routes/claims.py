"""Claim routes (FR-005, FR-024): creation, review, versioning."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.deps import AuthDep, SessionDep, get_project_scoped, write_audit
from domain import models
from domain.enums import EpistemicStatus, ReviewStatus
from domain.errors import NotFoundError, ValidationFailedError

router = APIRouter()


class ClaimCreate(BaseModel):
    project_id: uuid.UUID | None = None
    statement: str = Field(min_length=4)
    claim_type: str = "empirical"
    origin_type: str = "user_statement"
    scope: dict = {}
    evidence_links: list[dict] = []  # [{evidence_id, relation, rationale}]


@router.post("/claims", status_code=201)
async def create_claim(body: ClaimCreate, auth: AuthDep, session: SessionDep):
    auth.require_write()
    if body.project_id:
        await get_project_scoped(session, auth, body.project_id)
    claim = models.Claim(
        project_id=body.project_id, statement=body.statement,
        claim_type=body.claim_type, origin_type=body.origin_type,
        epistemic_status=EpistemicStatus.UNVERIFIED.value,
        review_status=ReviewStatus.PENDING_REVIEW.value,
        scope=body.scope, created_by=auth.user.id,
    )
    session.add(claim)
    await session.flush()
    for link in body.evidence_links:
        ev = await session.get(models.Evidence, uuid.UUID(link["evidence_id"]))
        if ev is None:
            raise ValidationFailedError(f"证据不存在: {link['evidence_id']}")
        session.add(models.ClaimEvidenceLink(
            claim_id=claim.id, evidence_id=ev.id,
            relation=link.get("relation", "mentions"),
            rationale=link.get("rationale", ""),
            review_status=ReviewStatus.PENDING_REVIEW.value,
        ))
    await session.flush()
    await write_audit(session, auth, "claim_created", "claim", str(claim.id))
    return {"id": str(claim.id), "epistemic_status": claim.epistemic_status,
            "review_status": claim.review_status}


class ClaimReview(BaseModel):
    action: str  # verify | reject | update_status
    epistemic_status: str | None = None
    rationale: str = ""


@router.post("/claims/{claim_id}/review")
async def review_claim(claim_id: uuid.UUID, body: ClaimReview,
                       auth: AuthDep, session: SessionDep):
    """Human review gate: machine-extracted claims cannot self-promote (§6.6).
    Verified claims require at least one locatable evidence link (§19.4)."""
    auth.require_approver()
    claim = await session.get(models.Claim, claim_id)
    if claim is None:
        raise NotFoundError("Claim 不存在")
    if claim.project_id:
        await get_project_scoped(session, auth, claim.project_id)
    old = {"review_status": claim.review_status,
           "epistemic_status": claim.epistemic_status}
    if body.action == "verify":
        links = (await session.execute(
            select(models.ClaimEvidenceLink)
            .where(models.ClaimEvidenceLink.claim_id == claim_id))).scalars().all()
        if not links and claim.origin_type not in ("user_statement",):
            raise ValidationFailedError(
                "缺少可定位证据的 Claim 不能标记为已验证（§19.4 不变量）",
                details={"claim_id": str(claim_id)},
                suggested_action="attach_evidence_links",
            )
        claim.review_status = ReviewStatus.HUMAN_VERIFIED.value
    elif body.action == "reject":
        claim.review_status = ReviewStatus.REJECTED.value
    elif body.action == "update_status":
        if body.epistemic_status not in {e.value for e in EpistemicStatus}:
            raise ValidationFailedError(f"非法认识状态: {body.epistemic_status}")
        # scope must accompany status changes (§19.4: no scope-less invalidation)
        if body.epistemic_status in ("invalidated_in_scope", "empirically_supported") \
                and not (claim.scope or body.rationale):
            raise ValidationFailedError(
                "状态更新需要限定范围或理由；不允许无范围的普适判定")
        claim.epistemic_status = body.epistemic_status
        claim.version += 1
    else:
        raise ValidationFailedError(f"未知审核动作: {body.action}")
    await write_audit(session, auth, "claim_reviewed", "claim", str(claim.id),
                      old_refs=old,
                      new_refs={"review_status": claim.review_status,
                                "epistemic_status": claim.epistemic_status,
                                "rationale": body.rationale})
    return {"id": str(claim.id), "review_status": claim.review_status,
            "epistemic_status": claim.epistemic_status, "version": claim.version}


@router.get("/claims")
async def list_claims(auth: AuthDep, session: SessionDep,
                      project_id: uuid.UUID | None = None,
                      epistemic_status: str | None = None,
                      review_status: str | None = None,
                      limit: int = Query(default=50, le=200)):
    auth.require_read()
    if project_id:
        await get_project_scoped(session, auth, project_id)
        stmt = select(models.Claim).where(models.Claim.project_id == project_id)
    else:
        stmt = select(models.Claim).where(
            models.Claim.project_id.in_(
                select(models.Project.id).where(
                    models.Project.workspace_id == auth.workspace.id)))
    if epistemic_status:
        stmt = stmt.where(models.Claim.epistemic_status == epistemic_status)
    if review_status:
        stmt = stmt.where(models.Claim.review_status == review_status)
    stmt = stmt.order_by(models.Claim.created_at.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    return [{"id": str(c.id), "statement": c.statement, "claim_type": c.claim_type,
             "origin_type": c.origin_type, "epistemic_status": c.epistemic_status,
             "review_status": c.review_status, "scope": c.scope,
             "source_refs": c.source_refs, "version": c.version} for c in rows]


@router.get("/claims/{claim_id}/evidence")
async def claim_evidence(claim_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    claim = await session.get(models.Claim, claim_id)
    if claim is None:
        raise NotFoundError("Claim 不存在")
    if claim.project_id:
        await get_project_scoped(session, auth, claim.project_id)
    rows = (await session.execute(
        select(models.ClaimEvidenceLink, models.Evidence)
        .join(models.Evidence, models.Evidence.id == models.ClaimEvidenceLink.evidence_id)
        .where(models.ClaimEvidenceLink.claim_id == claim_id))).all()
    return [{"relation": link.relation, "rationale": link.rationale,
             "review_status": link.review_status,
             "evidence": {"id": str(ev.id), "locator": ev.locator,
                          "summary": ev.summary, "origin_type": ev.origin_type}}
            for link, ev in rows]
