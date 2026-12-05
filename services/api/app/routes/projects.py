"""Project routes (FR-001)."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.deps import AuthDep, SessionDep, get_project_scoped, write_audit
from domain import models
from domain.enums import ProjectStatus

router = APIRouter()


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = ""
    research_types: list[str] = []


class ProjectOut(BaseModel):
    id: str
    title: str
    description: str
    status: str
    research_types: list[str]
    created_at: str


def _out(p: models.Project) -> ProjectOut:
    return ProjectOut(id=str(p.id), title=p.title, description=p.description,
                      status=p.status, research_types=p.research_types,
                      created_at=p.created_at.isoformat())


@router.post("/projects", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectCreate, auth: AuthDep, session: SessionDep):
    auth.require_write()
    project = models.Project(
        workspace_id=auth.workspace.id, title=body.title,
        description=body.description, research_types=body.research_types,
        created_by=auth.user.id,
    )
    session.add(project)
    await session.flush()
    branch = models.ResearchBranch(project_id=project.id, name="main")
    session.add(branch)
    await session.flush()
    await write_audit(session, auth, "project_created", "project", str(project.id))
    return _out(project)


@router.get("/projects")
async def list_projects(
    auth: AuthDep, session: SessionDep,
    status: str | None = None, q: str | None = None,
    limit: int = Query(default=50, le=200), cursor: uuid.UUID | None = None,
):
    auth.require_read()
    stmt = select(models.Project).where(models.Project.workspace_id == auth.workspace.id)
    if status:
        stmt = stmt.where(models.Project.status == status)
    if q:
        stmt = stmt.where(models.Project.title.ilike(f"%{q}%"))
    if cursor:
        stmt = stmt.where(models.Project.id > cursor)
    stmt = stmt.order_by(models.Project.id).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    page = rows[:limit]
    next_cursor = str(page[-1].id) if len(rows) > limit else None
    return {"items": [_out(p).model_dump() for p in page],
            "next_cursor": next_cursor}


@router.get("/projects/{project_id}")
async def project_overview(project_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    project = await get_project_scoped(session, auth, project_id)
    contracts = (await session.execute(
        select(models.ResearchContract)
        .where(models.ResearchContract.project_id == project_id)
        .order_by(models.ResearchContract.version.desc()))).scalars().all()
    branches = (await session.execute(
        select(models.ResearchBranch)
        .where(models.ResearchBranch.project_id == project_id))).scalars().all()
    questions = (await session.execute(
        select(models.ResearchQuestion)
        .where(models.ResearchQuestion.project_id == project_id)
        .where(models.ResearchQuestion.status.in_(["open", "investigating"])))).scalars().all()
    hypotheses = (await session.execute(
        select(models.Hypothesis)
        .where(models.Hypothesis.project_id == project_id))).scalars().all()
    pending_approvals = (await session.execute(
        select(models.ApprovalRequest)
        .where(models.ApprovalRequest.project_id == project_id,
               models.ApprovalRequest.decision == "pending"))).scalars().all()
    running = (await session.execute(
        select(models.ExperimentRun)
        .where(models.ExperimentRun.project_id == project_id,
               models.ExperimentRun.state.in_(["queued", "running"])))).scalars().all()
    current_contract = next((c for c in contracts if c.approval_status == "approved"), None)
    return {
        "project": _out(project).model_dump(),
        "contract": {
            "id": str(current_contract.id), "version": current_contract.version,
            "title": current_contract.title, "status": current_contract.approval_status,
            "body": current_contract.body,
        } if current_contract else None,
        "contract_versions": [{"id": str(c.id), "version": c.version,
                               "status": c.approval_status} for c in contracts],
        "branches": [{"id": str(b.id), "name": b.name, "status": b.status,
                      "parent_id": str(b.parent_id) if b.parent_id else None}
                     for b in branches],
        "open_questions": [{"id": str(q.id), "text": q.text, "status": q.status}
                           for q in questions],
        "hypotheses": [{"id": str(h.id), "statement": h.statement,
                        "status": h.status, "epistemic_status": h.epistemic_status}
                       for h in hypotheses],
        "pending_approvals": [{"id": str(a.id), "action_type": a.action_type,
                               "risk_level": a.risk_level} for a in pending_approvals],
        "active_runs": [{"id": str(r.id), "state": r.state, "backend": r.backend}
                        for r in running],
    }


@router.post("/projects/{project_id}/archive")
async def archive_project(project_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_write()
    project = await get_project_scoped(session, auth, project_id)
    old = project.status
    project.status = ProjectStatus.ARCHIVED.value
    await write_audit(session, auth, "project_archived", "project", str(project.id),
                      old_refs={"status": old}, new_refs={"status": project.status})
    return {"id": str(project.id), "status": project.status}


class QuestionCreate(BaseModel):
    text: str = Field(min_length=4)
    research_type: str = "phenomenon_explanation"
    branch_id: uuid.UUID | None = None


@router.post("/projects/{project_id}/questions", status_code=201)
async def create_question(project_id: uuid.UUID, body: QuestionCreate,
                          auth: AuthDep, session: SessionDep):
    auth.require_write()
    await get_project_scoped(session, auth, project_id)
    question = models.ResearchQuestion(
        project_id=project_id, branch_id=body.branch_id, text=body.text,
        research_type=body.research_type, created_by=auth.user.id,
    )
    session.add(question)
    await session.flush()
    return {"id": str(question.id), "text": question.text, "status": question.status}


class ObservationCreate(BaseModel):
    description: str = Field(min_length=4)
    conditions: dict = {}
    measurement: dict = {}
    branch_id: uuid.UUID | None = None


@router.post("/projects/{project_id}/observations", status_code=201)
async def create_observation(project_id: uuid.UUID, body: ObservationCreate,
                             auth: AuthDep, session: SessionDep):
    auth.require_write()
    await get_project_scoped(session, auth, project_id)
    obs = models.Observation(
        project_id=project_id, branch_id=body.branch_id,
        description=body.description, conditions=body.conditions,
        measurement=body.measurement, origin_type="user_statement",
        review_status="pending_review", created_by=auth.user.id,
    )
    session.add(obs)
    await session.flush()
    return {"id": str(obs.id), "description": obs.description}
