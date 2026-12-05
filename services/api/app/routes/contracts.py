"""Research Contract routes (FR-002): draft -> review -> approve, versioned."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.deps import AuthDep, SessionDep, get_project_scoped, write_audit
from domain import models
from domain.enums import ContractStatus
from domain.errors import NotFoundError, ResourceConflictError
from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import func, select

router = APIRouter()


class ContractBody(BaseModel):
    title: str = Field(min_length=2)
    problem_statement: str = ""
    research_type: str = "phenomenon_explanation"
    research_question_id: uuid.UUID | None = None
    objectives: list[str] = []
    observations: list[str] = []
    hypotheses: list[str] = []
    constraints: dict = {}
    primary_success_criteria: list[str] = []
    secondary_success_criteria: list[str] = []
    stop_or_pivot_conditions: list[str] = []


class ContractOut(BaseModel):
    id: str
    project_id: str
    version: int
    title: str
    approval_status: str
    body: dict


def _out(c: models.ResearchContract) -> ContractOut:
    return ContractOut(id=str(c.id), project_id=str(c.project_id), version=c.version,
                       title=c.title, approval_status=c.approval_status,
                       body={**c.body, "problem_statement": c.problem_statement,
                             "research_type": c.research_type})


@router.post("/projects/{project_id}/contracts", response_model=ContractOut,
             status_code=201)
async def create_contract(project_id: uuid.UUID, body: ContractBody,
                          auth: AuthDep, session: SessionDep):
    """Create a NEW draft version; approved versions are never overwritten (§4.2)."""
    auth.require_write()
    await get_project_scoped(session, auth, project_id)
    max_version = (await session.execute(
        select(func.coalesce(func.max(models.ResearchContract.version), 0))
        .where(models.ResearchContract.project_id == project_id))).scalar_one()
    contract = models.ResearchContract(
        project_id=project_id, version=int(max_version) + 1,
        research_question_id=body.research_question_id,
        title=body.title, problem_statement=body.problem_statement,
        research_type=body.research_type,
        body={
            "objectives": body.objectives,
            "observations": body.observations,
            "hypotheses": body.hypotheses,
            "constraints": body.constraints,
            "primary_success_criteria": body.primary_success_criteria,
            "secondary_success_criteria": body.secondary_success_criteria,
            "stop_or_pivot_conditions": body.stop_or_pivot_conditions,
        },
        approval_status=ContractStatus.DRAFT.value,
        created_by=auth.user.id,
    )
    session.add(contract)
    await session.flush()
    await write_audit(session, auth, "contract_drafted", "contract", str(contract.id),
                      new_refs={"version": contract.version,
                                "project_id": str(project_id)})
    return _out(contract)


@router.get("/projects/{project_id}/contracts")
async def list_contracts(project_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    rows = (await session.execute(
        select(models.ResearchContract)
        .where(models.ResearchContract.project_id == project_id)
        .order_by(models.ResearchContract.version.desc()))).scalars().all()
    return [_out(c).model_dump() for c in rows]


@router.get("/contracts/{contract_id}")
async def get_contract(contract_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    contract = await session.get(models.ResearchContract, contract_id)
    if contract is None:
        raise NotFoundError("Contract 不存在")
    await get_project_scoped(session, auth, contract.project_id)
    return _out(contract)


@router.post("/contracts/{contract_id}/submit-review")
async def submit_contract_review(contract_id: uuid.UUID, auth: AuthDep,
                                 session: SessionDep):
    auth.require_write()
    contract = await session.get(models.ResearchContract, contract_id)
    if contract is None:
        raise NotFoundError("Contract 不存在")
    await get_project_scoped(session, auth, contract.project_id)
    if contract.approval_status not in (ContractStatus.DRAFT.value,):
        raise ResourceConflictError(
            f"当前状态 {contract.approval_status} 不能提交审批")
    contract.approval_status = ContractStatus.PENDING_REVIEW.value
    approval = models.ApprovalRequest(
        workspace_id=auth.workspace.id, project_id=contract.project_id,
        action_type="contract_approval", risk_level="R1",
        requested_by=str(auth.user.id),
        reason=f"Research Contract v{contract.version} 待确认",
        context={"contract_id": str(contract.id), "version": contract.version,
                 "title": contract.title},
    )
    session.add(approval)
    await session.flush()
    await write_audit(session, auth, "contract_submitted", "contract", str(contract.id))
    return {"id": str(approval.id), "decision": approval.decision,
            "contract_id": str(contract.id)}


@router.post("/contracts/{contract_id}/approve")
async def approve_contract(contract_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    """Human confirmation makes the version effective; prior approved versions
    are superseded, never edited (§4.2)."""
    auth.require_approver()
    contract = await session.get(models.ResearchContract, contract_id)
    if contract is None:
        raise NotFoundError("Contract 不存在")
    await get_project_scoped(session, auth, contract.project_id)
    if contract.approval_status not in (ContractStatus.PENDING_REVIEW.value,
                                        ContractStatus.DRAFT.value):
        raise ResourceConflictError(f"状态 {contract.approval_status} 不能批准")
    prior = (await session.execute(
        select(models.ResearchContract)
        .where(models.ResearchContract.project_id == contract.project_id,
               models.ResearchContract.approval_status == ContractStatus.APPROVED.value,
               models.ResearchContract.id != contract.id))).scalars().all()
    for old in prior:
        old.approval_status = ContractStatus.SUPERSEDED.value
        contract.supersedes_id = contract.supersedes_id or old.id
    contract.approval_status = ContractStatus.APPROVED.value
    contract.approved_by = auth.user.id
    contract.approved_at = datetime.now(UTC)
    await session.flush()
    await write_audit(session, auth, "contract_approved", "contract", str(contract.id),
                      new_refs={"version": contract.version,
                                "project_id": str(contract.project_id),
                                "superseded": [str(o.id) for o in prior]})
    return _out(contract)


@router.get("/contracts/{contract_id}/diff/{other_id}")
async def diff_contracts(contract_id: uuid.UUID, other_id: uuid.UUID,
                         auth: AuthDep, session: SessionDep):
    auth.require_read()
    a = await session.get(models.ResearchContract, contract_id)
    b = await session.get(models.ResearchContract, other_id)
    if a is None or b is None:
        raise NotFoundError("Contract 不存在")
    await get_project_scoped(session, auth, a.project_id)
    changed = {}
    keys = set(a.body) | set(b.body)
    for key in sorted(keys):
        if a.body.get(key) != b.body.get(key):
            changed[key] = {"from": a.body.get(key), "to": b.body.get(key)}
    if a.problem_statement != b.problem_statement:
        changed["problem_statement"] = {"from": a.problem_statement,
                                        "to": b.problem_statement}
    return {"from_version": a.version, "to_version": b.version, "changed": changed}
