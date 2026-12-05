"""Approvals, timeline, jobs, settings, health routes (FR-026, §13.2)."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.deps import AuthDep, ServicesDep, SessionDep, get_project_scoped, write_audit
from domain import models
from domain.enums import ApprovalStatus
from domain.errors import NotFoundError, ResourceConflictError
from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

approvals_router = APIRouter()
timeline_router = APIRouter()
jobs_router = APIRouter()
settings_router = APIRouter()
health_router = APIRouter()

router = approvals_router  # main.py mounts this module as the approvals router


# ------------------------------------------------------------- approvals
@approvals_router.get("/approvals")
async def list_approvals(auth: AuthDep, session: SessionDep,
                         status: str | None = "pending",
                         project_id: uuid.UUID | None = None,
                         limit: int = Query(default=50, le=200)):
    auth.require_read()
    stmt = select(models.ApprovalRequest).where(
        models.ApprovalRequest.workspace_id == auth.workspace.id)
    if status:
        stmt = stmt.where(models.ApprovalRequest.decision == status)
    if project_id:
        stmt = stmt.where(models.ApprovalRequest.project_id == project_id)
    stmt = stmt.order_by(models.ApprovalRequest.created_at.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    now = datetime.now(UTC)
    out = []
    for a in rows:
        expired = a.expires_at is not None and a.expires_at < now
        out.append({
            "id": str(a.id), "action_type": a.action_type, "risk_level": a.risk_level,
            "decision": "expired" if expired and a.decision == "pending" else a.decision,
            "reason": a.reason, "context": a.context,
            "cost_estimate": a.cost_estimate, "requested_by": a.requested_by,
            "created_at": a.created_at.isoformat(),
            "expires_at": a.expires_at.isoformat() if a.expires_at else None,
            "workflow_id": str(a.workflow_id) if a.workflow_id else None,
        })
    return out


class ApprovalDecisionBody(BaseModel):
    decision: str  # approve | reject
    note: str = ""


@approvals_router.post("/approvals/{approval_id}/decide")
async def decide_approval(approval_id: uuid.UUID, body: ApprovalDecisionBody,
                          services: ServicesDep):
    """Server-side approval decision with expiry enforcement; deciding a
    workflow-bound approval automatically resumes (or blocks) the workflow."""
    auth = services.auth
    auth.require_approver()
    session = services.session
    approval = await session.get(models.ApprovalRequest, approval_id)
    if approval is None or approval.workspace_id != auth.workspace.id:
        raise NotFoundError("审批请求不存在")
    if approval.decision != ApprovalStatus.PENDING.value:
        raise ResourceConflictError(f"审批已处理: {approval.decision}")
    if approval.expires_at is not None and approval.expires_at < datetime.now(UTC):
        approval.decision = ApprovalStatus.EXPIRED.value
        await session.flush()
        raise ResourceConflictError("审批已过期，不能继续授权新执行（§8.3）")
    if approval.risk_level == "R4":
        raise ResourceConflictError(
            "R4 操作默认拒绝；需要独立管理权限与二次确认",
            details={"action_type": approval.action_type},
        )
    approval.decision = (ApprovalStatus.APPROVED.value if body.decision == "approve"
                         else ApprovalStatus.REJECTED.value)
    approval.decided_by = auth.user.id
    approval.decided_at = datetime.now(UTC)
    approval.decision_note = body.note
    await session.flush()
    await write_audit(session, auth, "approval_decided", "approval", str(approval.id),
                      new_refs={"decision": approval.decision, "note": body.note})

    # side effects by action type
    if approval.action_type == "protocol_approval" and body.decision == "approve":
        protocol_id = approval.context.get("protocol_id")
        if protocol_id:
            protocol = await session.get(models.ExperimentProtocol,
                                         uuid.UUID(protocol_id))
            if protocol is not None:
                protocol.status = "approved"
                protocol.approved_by = auth.user.id
                protocol.approved_at = datetime.now(UTC)
    if approval.action_type == "contract_approval" and body.decision == "approve":
        contract_id = approval.context.get("contract_id")
        if contract_id:
            contract = await session.get(models.ResearchContract,
                                         uuid.UUID(contract_id))
            if contract is not None and contract.approval_status in (
                    "pending_review", "draft"):
                contract.approval_status = "approved"
                contract.approved_by = auth.user.id
                contract.approved_at = datetime.now(UTC)

    workflow_snapshot = None
    if approval.workflow_id:
        from app.deps import workflow_services
        from workflows.engine import resume_instance

        wf = await resume_instance(session, approval.workflow_id,
                                   workflow_services(services, {}),
                                   actor_id=str(auth.user.id))
        workflow_snapshot = {"workflow_id": str(wf.id), "state": wf.status}
    return {"id": str(approval.id), "decision": approval.decision,
            "workflow": workflow_snapshot}


# -------------------------------------------------------------- timeline
@timeline_router.get("/projects/{project_id}/timeline")
async def project_timeline(project_id: uuid.UUID, auth: AuthDep, session: SessionDep,
                           branch_id: uuid.UUID | None = None,
                           event_types: str | None = None,
                           limit: int = Query(default=100, le=500)):
    """Unified research timeline: workflow events + audited domain actions
    (decisions, branch changes, claim reviews) for the project (§12.2 page 6)."""
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    stmt = (
        select(models.WorkflowEvent, models.WorkflowInstance)
        .join(models.WorkflowInstance,
              models.WorkflowInstance.id == models.WorkflowEvent.workflow_id)
        .where(models.WorkflowInstance.project_id == project_id)
    )
    if branch_id:
        stmt = stmt.where(models.WorkflowInstance.branch_id == branch_id)
    if event_types:
        stmt = stmt.where(models.WorkflowEvent.event_type.in_(event_types.split(",")))
    stmt = stmt.order_by(models.WorkflowEvent.created_at.desc()).limit(limit)
    rows = (await session.execute(stmt)).all()
    events = [{
        "event_id": str(e.id), "workflow_id": str(e.workflow_id),
        "workflow_type": wf.workflow_type, "sequence": e.sequence_no,
        "type": e.event_type, "actor": e.actor_id, "payload": e.payload,
        "timestamp": e.created_at.isoformat(),
    } for e, wf in rows]
    # domain-level audited actions (decisions, branch ops, reviews)
    audit_stmt = (
        select(models.AuditLog)
        .where(models.AuditLog.workspace_id == auth.workspace.id)
        .order_by(models.AuditLog.created_at.desc()).limit(limit)
    )
    audit_rows = (await session.execute(audit_stmt)).scalars().all()
    project_id_str = str(project_id)
    for a in audit_rows:
        refs = {**a.old_refs, **a.new_refs}
        if a.action.startswith("mcp_tool:"):
            continue
        # keep entries that reference this project or its resources
        if project_id_str not in str(refs) and project_id_str not in a.resource_id:
            if a.action not in ("project_created",) or a.resource_id != project_id_str:
                continue
        events.append({
            "event_id": str(a.id), "workflow_id": None, "workflow_type": "domain",
            "sequence": 0, "type": a.action, "actor": a.actor_id,
            "payload": {"resource_kind": a.resource_kind, "resource_id": a.resource_id,
                        **({"refs": refs} if refs else {})},
            "timestamp": a.created_at.isoformat(),
        })
    events.sort(key=lambda e: e["timestamp"], reverse=True)
    return events[:limit]


# ------------------------------------------------------------------- jobs
@jobs_router.get("/jobs/{job_id}")
async def get_job(job_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    job = await session.get(models.IngestionJob, job_id)
    if job is None or job.workspace_id != auth.workspace.id:
        raise NotFoundError("任务不存在")
    return {"job_id": str(job.id), "source": job.source,
            "stage": job.pipeline_stage, "status": job.stage_status,
            "progress": job.progress, "error": job.error,
            "retry_count": job.retry_count, "stage_history": job.stage_history,
            "document_id": str(job.document_id) if job.document_id else None,
            "paper_id": str(job.paper_id) if job.paper_id else None}


@jobs_router.get("/jobs")
async def list_jobs(auth: AuthDep, session: SessionDep,
                    limit: int = Query(default=50, le=200)):
    auth.require_read()
    rows = (await session.execute(
        select(models.IngestionJob)
        .where(models.IngestionJob.workspace_id == auth.workspace.id)
        .order_by(models.IngestionJob.created_at.desc()).limit(limit))).scalars().all()
    return [{"job_id": str(j.id), "source": j.source, "stage": j.pipeline_stage,
             "status": j.stage_status, "progress": j.progress,
             "created_at": j.created_at.isoformat()} for j in rows]


@jobs_router.post("/jobs/{job_id}/retry")
async def retry_job(job_id: uuid.UUID, services: ServicesDep):
    auth = services.auth
    auth.require_write()
    session = services.session
    job = await session.get(models.IngestionJob, job_id)
    if job is None or job.workspace_id != auth.workspace.id:
        raise NotFoundError("任务不存在")
    from ingestion.pipelines.ingest import IngestionPipeline

    pipeline = IngestionPipeline(
        session, object_store=services.store,
        vector_index=services.vector_index, agent_runner=services.agent_runner,
    )
    job = await pipeline.resume(job_id)
    return {"job_id": str(job.id), "status": job.stage_status, "stage": job.pipeline_stage}


# --------------------------------------------------------------- settings
@settings_router.get("/settings/model-profiles")
async def model_profiles(auth: AuthDep, session: SessionDep):
    auth.require_read()
    rows = (await session.execute(
        select(models.ModelProfile).where(
            (models.ModelProfile.workspace_id == auth.workspace.id)
            | (models.ModelProfile.workspace_id.is_(None))))).scalars().all()
    import os

    defaults = [{
        "id": "env-default", "name": "env-default",
        "provider": os.environ.get("DEFAULT_MODEL_PROVIDER", "local_stub"),
        "model_name": os.environ.get("DEFAULT_MODEL_NAME", "researchos-local-stub"),
        "capabilities": {"json_schema": True,
                         "data_policy": "local_only"
                         if os.environ.get("DEFAULT_MODEL_PROVIDER", "local_stub")
                         == "local_stub" else "external_api"},
        "is_default": True,
    }]
    return defaults + [{
        "id": str(p.id), "name": p.name, "provider": p.provider,
        "model_name": p.model_name, "capabilities": p.capabilities,
        "is_default": p.is_default,
    } for p in rows]


@settings_router.get("/settings/execution-profiles")
async def execution_profiles(auth: AuthDep, session: SessionDep):
    auth.require_read()
    rows = (await session.execute(
        select(models.ExecutionProfile).where(
            (models.ExecutionProfile.workspace_id == auth.workspace.id)
            | (models.ExecutionProfile.workspace_id.is_(None))))).scalars().all()
    import os

    builtin = [
        {"id": "local-default", "name": "local", "backend": "local",
         "enabled": os.environ.get("ENABLE_LOCAL_EXECUTION", "true") == "true",
         "config": {"isolation": "sandbox_copy+env_scrub"}},
        {"id": "docker-default", "name": "docker", "backend": "docker",
         "enabled": os.environ.get("ENABLE_DOCKER_EXECUTION", "false") == "true",
         "config": {"network": "none", "read_only": True}},
        {"id": "ssh-default", "name": "ssh", "backend": "ssh",
         "enabled": os.environ.get("ENABLE_SSH_EXECUTION", "false") == "true",
         "config": {}},
        {"id": "slurm-default", "name": "slurm", "backend": "slurm",
         "enabled": os.environ.get("ENABLE_SLURM_EXECUTION", "false") == "true",
         "config": {}},
    ]
    return builtin + [{"id": str(p.id), "name": p.name, "backend": p.backend,
                       "enabled": p.enabled,
                       "config": {k: v for k, v in p.config.items()
                                  if "key" not in k.lower()}}
                      for p in rows]


@settings_router.get("/settings/audit-logs")
async def audit_logs(auth: AuthDep, session: SessionDep,
                     limit: int = Query(default=100, le=500)):
    auth.require_approver()
    rows = (await session.execute(
        select(models.AuditLog)
        .where(models.AuditLog.workspace_id == auth.workspace.id)
        .order_by(models.AuditLog.created_at.desc()).limit(limit))).scalars().all()
    return [{"id": str(a.id), "actor": a.actor_id, "action": a.action,
             "resource_kind": a.resource_kind, "resource_id": a.resource_id,
             "old_refs": a.old_refs, "new_refs": a.new_refs,
             "timestamp": a.created_at.isoformat()} for a in rows]


# ----------------------------------------------------------------- health
@health_router.get("/api/v1/health/live")
async def health_live():
    return {"status": "alive"}


@health_router.get("/api/v1/health/ready")
async def health_ready():
    from domain.db import get_engine
    from sqlalchemy import text

    checks: dict[str, str] = {}
    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {str(exc)[:100]}"
    import os

    checks["vector_index"] = os.environ.get("VECTOR_INDEX_BACKEND", "pg_numpy")
    checks["model_provider"] = os.environ.get("DEFAULT_MODEL_PROVIDER", "local_stub")
    ready = checks["database"] == "ok"
    return {"status": "ready" if ready else "not_ready", "checks": checks}
