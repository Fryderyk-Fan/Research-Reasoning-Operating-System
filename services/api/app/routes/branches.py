"""Branch routes (§4.3): fork / suspend / merge-proposal with full history."""
from __future__ import annotations

import uuid

from app.deps import AuthDep, SessionDep, get_project_scoped, write_audit
from domain import models
from domain.enums import BranchStatus
from domain.errors import NotFoundError, ResourceConflictError
from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

router = APIRouter()


class BranchCreate(BaseModel):
    name: str = Field(min_length=1)
    parent_id: uuid.UUID | None = None
    root_question_id: uuid.UUID | None = None
    base_contract_version: int | None = None


@router.get("/projects/{project_id}/branches")
async def list_branches(project_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    rows = (await session.execute(
        select(models.ResearchBranch)
        .where(models.ResearchBranch.project_id == project_id)
        .order_by(models.ResearchBranch.created_at))).scalars().all()
    return [{"id": str(b.id), "name": b.name, "status": b.status,
             "parent_id": str(b.parent_id) if b.parent_id else None,
             "status_reason": b.status_reason,
             "reopen_conditions": b.reopen_conditions,
             "base_contract_version": b.base_contract_version} for b in rows]


@router.post("/projects/{project_id}/branches", status_code=201)
async def create_branch(project_id: uuid.UUID, body: BranchCreate,
                        auth: AuthDep, session: SessionDep):
    auth.require_write()
    await get_project_scoped(session, auth, project_id)
    if body.parent_id:
        parent = await session.get(models.ResearchBranch, body.parent_id)
        if parent is None or parent.project_id != project_id:
            raise NotFoundError("父分支不存在")
    branch = models.ResearchBranch(
        project_id=project_id, parent_id=body.parent_id,
        root_question_id=body.root_question_id,
        base_contract_version=body.base_contract_version, name=body.name,
    )
    session.add(branch)
    await session.flush()
    await write_audit(session, auth, "branch_forked", "branch", str(branch.id),
                      new_refs={"project_id": str(project_id),
                                "parent_id": str(body.parent_id) if body.parent_id else None})
    return {"id": str(branch.id), "name": branch.name, "status": branch.status}


class BranchStatusUpdate(BaseModel):
    status: str  # suspended | rejected_with_scope | archived
    reason: str = ""
    reopen_conditions: list[str] = []


@router.post("/branches/{branch_id}/status")
async def update_branch_status(branch_id: uuid.UUID, body: BranchStatusUpdate,
                               auth: AuthDep, session: SessionDep):
    """Abandoning a branch keeps failure reasons and reopen conditions (§4.3)."""
    auth.require_write()
    branch = await session.get(models.ResearchBranch, branch_id)
    if branch is None:
        raise NotFoundError("分支不存在")
    await get_project_scoped(session, auth, branch.project_id)
    if body.status not in (BranchStatus.SUSPENDED.value,
                           BranchStatus.REJECTED_WITH_SCOPE.value,
                           BranchStatus.ARCHIVED.value, BranchStatus.ACTIVE.value):
        raise ResourceConflictError(f"非法分支状态: {body.status}")
    old = branch.status
    branch.status = body.status
    branch.status_reason = body.reason
    branch.reopen_conditions = body.reopen_conditions
    await write_audit(session, auth, "branch_status_changed", "branch", str(branch.id),
                      old_refs={"status": old},
                      new_refs={"status": body.status, "reason": body.reason,
                                "project_id": str(branch.project_id)})
    return {"id": str(branch.id), "status": branch.status}


class MergeProposal(BaseModel):
    source_branch_id: uuid.UUID
    target_branch_id: uuid.UUID
    rationale: str = ""
    conflict_resolution: list[dict] = []


@router.post("/branches/{branch_id}/merge-proposal")
async def propose_merge(branch_id: uuid.UUID, body: MergeProposal,
                        auth: AuthDep, session: SessionDep):
    """Merging never overwrites state: it records a merge decision with the
    conflict list and rationale for human review (§4.3)."""
    auth.require_write()
    branch = await session.get(models.ResearchBranch, branch_id)
    if branch is None or branch.id != body.target_branch_id:
        raise NotFoundError("目标分支不存在")
    await get_project_scoped(session, auth, branch.project_id)
    source = await session.get(models.ResearchBranch, body.source_branch_id)
    if source is None or source.project_id != branch.project_id:
        raise NotFoundError("源分支不存在")
    decision = models.Decision(
        project_id=branch.project_id, branch_id=branch.id,
        subject=f"合并分支 {source.name} -> {branch.name}",
        options=["合并", "保持独立", "放弃源分支"],
        choice="待人工审查",
        rationale=body.rationale,
        rejected_option_notes=[],
        conditions_to_revisit=[],
        actor_id=auth.user.id,
        status="pending_review",
        unresolved_risks=[c.get("description", "") for c in body.conflict_resolution],
    )
    session.add(decision)
    await session.flush()
    approval = models.ApprovalRequest(
        workspace_id=auth.workspace.id, project_id=branch.project_id,
        action_type="branch_merge", risk_level="R2",
        requested_by=str(auth.user.id),
        reason=f"分支合并审查: {source.name} -> {branch.name}",
        context={"decision_id": str(decision.id),
                 "source_branch_id": str(source.id),
                 "target_branch_id": str(branch.id),
                 "conflicts": body.conflict_resolution},
    )
    session.add(approval)
    await session.flush()
    return {"decision_id": str(decision.id), "approval_id": str(approval.id),
            "status": "pending_review"}
