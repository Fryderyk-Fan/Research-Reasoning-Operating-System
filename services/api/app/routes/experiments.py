"""Experiment routes (FR-015..021): protocols, runs, metrics, integrity,
interpretations. All approval gates are enforced here and in services — never
only in the UI (§0.7)."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from app.deps import AuthDep, ServicesDep, SessionDep, get_project_scoped, write_audit
from domain import models
from domain.enums import ProtocolStatus, RunState
from domain.errors import (
    NotFoundError,
    ResourceConflictError,
    ValidationFailedError,
)
from domain.schemas.agent_io import ProtocolBody
from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

router = APIRouter()


# ------------------------------------------------------------- protocols
class ProtocolCreate(BaseModel):
    project_id: uuid.UUID
    branch_id: uuid.UUID | None = None
    protocol_key: str | None = None
    research_contract_version: int | None = None
    hypothesis_ids: list[uuid.UUID] = []
    body: ProtocolBody


def _protocol_out(p: models.ExperimentProtocol) -> dict:
    return {"id": str(p.id), "protocol_key": p.protocol_key, "version": p.version,
            "project_id": str(p.project_id), "status": p.status,
            "experiment_mode": p.experiment_mode,
            "research_purpose": p.research_purpose,
            "hypothesis_ids": p.hypothesis_ids, "body": p.body,
            "approved_by": str(p.approved_by) if p.approved_by else None,
            "approved_at": p.approved_at.isoformat() if p.approved_at else None}


@router.post("/protocols", status_code=201)
async def create_protocol(body: ProtocolCreate, auth: AuthDep, session: SessionDep):
    auth.require_write()
    await get_project_scoped(session, auth, body.project_id)
    if body.body.experiment_mode == "confirmatory" and not body.body.primary_metric_ids():
        raise ValidationFailedError(
            "验证性实验必须预注册主指标",
            suggested_action="add_primary_metrics",
        )
    key = body.protocol_key or f"exp_{uuid.uuid4().hex[:8]}"
    max_version = 0
    existing = (await session.execute(
        select(models.ExperimentProtocol)
        .where(models.ExperimentProtocol.protocol_key == key)
        .order_by(models.ExperimentProtocol.version.desc()))).scalars().first()
    if existing:
        max_version = existing.version
    protocol = models.ExperimentProtocol(
        protocol_key=key, project_id=body.project_id, branch_id=body.branch_id,
        version=max_version + 1,
        research_contract_version=body.research_contract_version,
        hypothesis_ids=[str(h) for h in body.hypothesis_ids],
        research_purpose=body.body.research_purpose,
        experiment_mode=body.body.experiment_mode,
        body=body.body.model_dump(mode="json"),
        status=ProtocolStatus.DRAFT.value,
        supersedes_id=existing.id if existing else None,
        created_by=auth.user.id,
    )
    session.add(protocol)
    await session.flush()
    await write_audit(session, auth, "protocol_drafted", "protocol", str(protocol.id),
                      new_refs={"version": protocol.version, "key": key})
    return _protocol_out(protocol)


@router.get("/protocols")
async def list_protocols(project_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    rows = (await session.execute(
        select(models.ExperimentProtocol)
        .where(models.ExperimentProtocol.project_id == project_id)
        .order_by(models.ExperimentProtocol.created_at.desc()))).scalars().all()
    return [_protocol_out(p) for p in rows]


@router.get("/protocols/{protocol_id}")
async def get_protocol(protocol_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    protocol = await session.get(models.ExperimentProtocol, protocol_id)
    if protocol is None:
        raise NotFoundError("协议不存在")
    await get_project_scoped(session, auth, protocol.project_id)
    return _protocol_out(protocol)


@router.post("/protocols/{protocol_id}/submit-approval")
async def submit_protocol_approval(protocol_id: uuid.UUID, auth: AuthDep,
                                   session: SessionDep):
    auth.require_write()
    protocol = await session.get(models.ExperimentProtocol, protocol_id)
    if protocol is None:
        raise NotFoundError("协议不存在")
    await get_project_scoped(session, auth, protocol.project_id)
    if protocol.status != ProtocolStatus.DRAFT.value:
        raise ResourceConflictError(f"状态 {protocol.status} 不能提交审批")
    body = protocol.body
    if not body.get("metrics", {}).get("primary"):
        raise ValidationFailedError("协议缺少主指标，不能提交审批",
                                    details={"protocol_id": str(protocol_id)})
    protocol.status = ProtocolStatus.PENDING_APPROVAL.value
    approval = models.ApprovalRequest(
        workspace_id=auth.workspace.id, project_id=protocol.project_id,
        action_type="protocol_approval", risk_level="R2",
        requested_by=str(auth.user.id),
        reason=f"实验协议 {protocol.protocol_key} v{protocol.version} 待批准",
        context={"protocol_id": str(protocol.id), "version": protocol.version,
                 "primary_metrics": [m.get("id") for m in
                                     body.get("metrics", {}).get("primary", [])]},
        cost_estimate=body.get("resource_limits", {}),
    )
    session.add(approval)
    await session.flush()
    await write_audit(session, auth, "protocol_submitted", "protocol",
                      str(protocol.id))
    return {"approval_id": str(approval.id), "protocol_status": protocol.status}


@router.post("/protocols/{protocol_id}/approve")
async def approve_protocol(protocol_id: uuid.UUID, auth: AuthDep,
                           session: SessionDep):
    """Approval freezes the version: later edits must create a new version (§10.1)."""
    auth.require_approver()
    protocol = await session.get(models.ExperimentProtocol, protocol_id)
    if protocol is None:
        raise NotFoundError("协议不存在")
    await get_project_scoped(session, auth, protocol.project_id)
    if protocol.status not in (ProtocolStatus.PENDING_APPROVAL.value,
                               ProtocolStatus.DRAFT.value):
        raise ResourceConflictError(f"状态 {protocol.status} 不能批准")
    protocol.status = ProtocolStatus.APPROVED.value
    protocol.approved_by = auth.user.id
    protocol.approved_at = datetime.now(UTC)
    await session.flush()
    await write_audit(session, auth, "protocol_approved", "protocol",
                      str(protocol.id), new_refs={"version": protocol.version})
    return _protocol_out(protocol)


@router.post("/protocols/{protocol_id}/change-request")
async def protocol_change_request(protocol_id: uuid.UUID, auth: AuthDep,
                                  session: SessionDep, reason: str = "",
                                  changes: dict | None = None):
    """Coding agents must stop and file this instead of silently drifting (§10.4)."""
    auth.require_write()
    protocol = await session.get(models.ExperimentProtocol, protocol_id)
    if protocol is None:
        raise NotFoundError("协议不存在")
    await get_project_scoped(session, auth, protocol.project_id)
    approval = models.ApprovalRequest(
        workspace_id=auth.workspace.id, project_id=protocol.project_id,
        action_type="protocol_modify", risk_level="R3",
        requested_by=str(auth.user.id),
        reason=reason or "协议变更请求",
        context={"protocol_id": str(protocol.id), "proposed_changes": changes or {}},
    )
    session.add(approval)
    await session.flush()
    await write_audit(session, auth, "protocol_change_requested", "protocol",
                      str(protocol.id), new_refs={"changes": changes or {}})
    return {"approval_id": str(approval.id), "status": "pending"}


# ------------------------------------------------------------------ runs
@router.get("/runs")
async def list_runs(project_id: uuid.UUID, auth: AuthDep, session: SessionDep,
                    protocol_id: uuid.UUID | None = None,
                    limit: int = Query(default=50, le=200)):
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    stmt = select(models.ExperimentRun).where(
        models.ExperimentRun.project_id == project_id)
    if protocol_id:
        stmt = stmt.where(models.ExperimentRun.protocol_id == protocol_id)
    stmt = stmt.order_by(models.ExperimentRun.created_at.desc()).limit(limit)
    rows = (await session.execute(stmt)).scalars().all()
    return [{"id": str(r.id), "protocol_id": str(r.protocol_id),
             "protocol_version": r.protocol_version, "state": r.state,
             "backend": r.backend, "seed": r.seed, "exit_code": r.exit_code,
             "started_at": r.started_at.isoformat() if r.started_at else None,
             "finished_at": r.finished_at.isoformat() if r.finished_at else None}
            for r in rows]


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    run = await session.get(models.ExperimentRun, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    await get_project_scoped(session, auth, run.project_id)
    return {"id": str(run.id), "protocol_id": str(run.protocol_id),
            "protocol_version": run.protocol_version, "state": run.state,
            "backend": run.backend, "command": run.command, "seed": run.seed,
            "code_ref": run.code_ref, "data_ref": run.data_ref,
            "environment": {k: v for k, v in run.environment.items() if k != "config"},
            "external_job_id": run.external_job_id, "exit_code": run.exit_code,
            "log_uri": run.log_uri, "resource_usage": run.resource_usage,
            "idempotency_key": run.idempotency_key}


@router.get("/runs/{run_id}/metrics")
async def run_metrics(run_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    run = await session.get(models.ExperimentRun, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    await get_project_scoped(session, auth, run.project_id)
    rows = (await session.execute(
        select(models.RunMetric).where(models.RunMetric.run_id == run_id)
        .order_by(models.RunMetric.metric_name, models.RunMetric.step))).scalars().all()
    series: dict[str, list] = {}
    for m in rows:
        series.setdefault(m.metric_name, []).append(
            {"value": m.value, "step": m.step, "split": m.split,
             "is_primary": m.is_primary})
    return [{"metric_name": name, "points": points} for name, points in series.items()]


@router.get("/runs/{run_id}/artifacts")
async def run_artifacts(run_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    run = await session.get(models.ExperimentRun, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    await get_project_scoped(session, auth, run.project_id)
    rows = (await session.execute(
        select(models.RunArtifact).where(models.RunArtifact.run_id == run_id))).scalars().all()
    return [{"id": str(a.id), "type": a.artifact_type, "uri": a.uri,
             "content_hash": a.content_hash, "size_bytes": a.size_bytes,
             "metadata": a.metadata_}
            for a in rows]


@router.get("/runs/{run_id}/logs")
async def run_logs(run_id: uuid.UUID, auth: AuthDep, session: SessionDep,
                   stream: str = "stdout"):
    auth.require_read()
    run = await session.get(models.ExperimentRun, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    await get_project_scoped(session, auth, run.project_id)
    from pathlib import Path

    from experiments.execution_adapters import get_adapter

    adapter = get_adapter(run.backend)
    log_path = None
    if run.backend == "local":
        candidate = Path(adapter.root) / str(run.id) / f"{stream}.log"
        if candidate.exists():
            log_path = candidate
    if log_path is None:
        return {"lines": [], "note": "日志不可用（远程后端或尚未产生）"}
    content = log_path.read_text(encoding="utf-8", errors="replace")
    return {"lines": content.splitlines()[-500:]}


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: uuid.UUID, services: ServicesDep):
    auth = services.auth
    auth.require_write()
    run = await services.session.get(models.ExperimentRun, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    await get_project_scoped(services.session, auth, run.project_id)
    if run.state in (RunState.SUCCEEDED.value, RunState.FAILED.value,
                     RunState.CANCELLED.value, RunState.TIMED_OUT.value):
        return {"id": str(run.id), "state": run.state}
    run = await services.run_service.cancel(run)
    await write_audit(services.session, auth, "run_cancelled", "run", str(run.id))
    return {"id": str(run.id), "state": run.state}


@router.post("/runs/{run_id}/refresh")
async def refresh_run(run_id: uuid.UUID, services: ServicesDep):
    auth = services.auth
    auth.require_read()
    run = await services.session.get(models.ExperimentRun, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    await get_project_scoped(services.session, auth, run.project_id)
    run = await services.run_service.refresh_status(run)
    return {"id": str(run.id), "state": run.state, "exit_code": run.exit_code}


@router.post("/runs/{run_id}/integrity-check")
async def integrity_check(run_id: uuid.UUID, services: ServicesDep):
    """Standalone integrity check for a run group containing this run (§10.6)."""
    auth = services.auth
    auth.require_write()
    run = await services.session.get(models.ExperimentRun, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    await get_project_scoped(services.session, auth, run.project_id)
    from domain import models as m
    from experiments.integrity.checks import RunFacts, run_integrity_checks

    protocol = await services.session.get(models.ExperimentProtocol, run.protocol_id)
    siblings = (await services.session.execute(
        select(m.ExperimentRun).where(
            m.ExperimentRun.protocol_id == run.protocol_id,
            m.ExperimentRun.protocol_version == run.protocol_version,
        ))).scalars().all()
    facts = []
    for r in siblings:
        metrics = (await services.session.execute(
            select(m.RunMetric).where(m.RunMetric.run_id == r.id))).scalars().all()
        facts.append(RunFacts(
            run_id=str(r.id), state=r.state, seed=r.seed,
            protocol_version=r.protocol_version,
            metrics=[{"metric_name": x.metric_name, "value": x.value, "step": x.step,
                      "split": x.split, "is_primary": x.is_primary} for x in metrics],
            config=r.environment.get("config", {}),
            metric_impl_hashes=r.environment.get("metric_impl_hashes"),
        ))
    report = run_integrity_checks(
        {"id": str(protocol.id), "version": protocol.version, "body": protocol.body},
        facts)
    row = m.IntegrityReport(
        project_id=run.project_id, run_ids=[str(r.id) for r in siblings],
        protocol_id=protocol.id, verdict=report.verdict,
        checks=[c.model_dump() for c in report.checks],
    )
    services.session.add(row)
    await services.session.flush()
    await write_audit(services.session, auth, "integrity_checked", "integrity_report",
                      str(row.id), new_refs={"verdict": report.verdict})
    return {"id": str(row.id), "verdict": report.verdict,
            "checks": [c.model_dump() for c in report.checks]}


# --------------------------------------------------------- interpretations
@router.get("/interpretations")
async def list_interpretations(project_id: uuid.UUID, auth: AuthDep,
                               session: SessionDep):
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    rows = (await session.execute(
        select(models.ExperimentInterpretation)
        .where(models.ExperimentInterpretation.project_id == project_id)
        .order_by(models.ExperimentInterpretation.created_at.desc()))).scalars().all()
    return [{"id": str(i.id), "run_group_id": i.run_group_id, "run_ids": i.run_ids,
             "hypothesis_ids": i.hypothesis_ids,
             "protocol_ref": i.protocol_ref,
             "observed_results": i.observed_results,
             "supported_conclusions": i.supported_conclusions,
             "unsupported_conclusions": i.unsupported_conclusions,
             "epistemic_update_proposal": i.epistemic_update_proposal,
             "review_status": i.review_status} for i in rows]


class InterpretationReview(BaseModel):
    action: str  # approve | reject
    note: str = ""


@router.post("/interpretations/{interpretation_id}/review")
async def review_interpretation(interpretation_id: uuid.UUID,
                                body: InterpretationReview,
                                auth: AuthDep, session: SessionDep):
    auth.require_approver()
    interp = await session.get(models.ExperimentInterpretation, interpretation_id)
    if interp is None:
        raise NotFoundError("解释记录不存在")
    await get_project_scoped(session, auth, interp.project_id)
    old = interp.review_status
    interp.review_status = "human_verified" if body.action == "approve" else "rejected"
    await write_audit(session, auth, "interpretation_reviewed", "interpretation",
                      str(interp.id), old_refs={"review_status": old},
                      new_refs={"review_status": interp.review_status,
                                "note": body.note})
    return {"id": str(interp.id), "review_status": interp.review_status}


@router.get("/integrity-reports")
async def list_integrity_reports(project_id: uuid.UUID, auth: AuthDep,
                                 session: SessionDep):
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    rows = (await session.execute(
        select(models.IntegrityReport)
        .where(models.IntegrityReport.project_id == project_id)
        .order_by(models.IntegrityReport.created_at.desc()))).scalars().all()
    return [{"id": str(r.id), "run_ids": r.run_ids, "verdict": r.verdict,
             "checks": r.checks, "protocol_id": str(r.protocol_id)
             if r.protocol_id else None} for r in rows]


# ------------------------------------------------------------- failure memory
@router.get("/projects/{project_id}/failures")
async def list_failure_cases(project_id: uuid.UUID, auth: AuthDep,
                             session: SessionDep, q: str | None = None):
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    from knowledge.memory import find_prior_failures

    if q:
        return await find_prior_failures(session, project_id=project_id,
                                         idea_text=q, conditions={})
    rows = (await session.execute(
        select(models.FailureCase)
        .where(models.FailureCase.project_id == project_id))).scalars().all()
    return [{"failure_case_id": str(f.id), "observed_behavior": f.observed_behavior,
             "conditions": f.conditions, "status": f.status,
             "retry_if": f.retry_if, "review_status": f.review_status}
            for f in rows]


# ------------------------------------------------------------- decisions
@router.get("/projects/{project_id}/decisions")
async def list_decisions(project_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    await get_project_scoped(session, auth, project_id)
    rows = (await session.execute(
        select(models.Decision).where(models.Decision.project_id == project_id)
        .order_by(models.Decision.created_at.desc()))).scalars().all()
    return [{"id": str(d.id), "subject": d.subject, "choice": d.choice,
             "options": d.options, "rationale": d.rationale,
             "evidence_refs": d.evidence_refs, "status": d.status,
             "conditions_to_revisit": d.conditions_to_revisit,
             "created_at": d.created_at.isoformat()} for d in rows]


class DecisionCreate(BaseModel):
    subject: str
    options: list[str] = []
    choice: str
    rationale: str = ""
    evidence_refs: list[str] = []
    conditions_to_revisit: list[str] = []
    branch_id: uuid.UUID | None = None
    supersedes_id: uuid.UUID | None = None


@router.post("/projects/{project_id}/decisions", status_code=201)
async def create_decision(project_id: uuid.UUID, body: DecisionCreate,
                          auth: AuthDep, session: SessionDep):
    auth.require_write()
    await get_project_scoped(session, auth, project_id)
    if body.supersedes_id:
        prior = await session.get(models.Decision, body.supersedes_id)
        if prior is not None:
            prior.status = "superseded"
    decision = models.Decision(
        project_id=project_id, branch_id=body.branch_id, subject=body.subject,
        options=body.options, choice=body.choice, rationale=body.rationale,
        evidence_refs=body.evidence_refs,
        conditions_to_revisit=body.conditions_to_revisit,
        actor_id=auth.user.id, supersedes_id=body.supersedes_id,
    )
    session.add(decision)
    await session.flush()
    await write_audit(session, auth, "decision_recorded", "decision",
                      str(decision.id),
                      new_refs={"project_id": str(project_id),
                                "subject": body.subject, "choice": body.choice})
    return {"id": str(decision.id)}
