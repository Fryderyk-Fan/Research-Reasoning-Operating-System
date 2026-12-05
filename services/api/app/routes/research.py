"""Research workflow kickoff routes (FR-009/010/011/014): 202 + workflow refs."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Header
from pydantic import BaseModel, Field

from app.deps import AuthDep, ServicesDep, SessionDep, get_project_scoped, workflow_services, write_audit
from domain.enums import RiskLevel, WorkflowType
from domain.errors import ValidationFailedError
from domain.policies.research_policy import risk_of
from workflows.engine import create_instance, run_instance

router = APIRouter()


class IdeaAuditRequest(BaseModel):
    project_id: uuid.UUID
    branch_id: uuid.UUID | None = None
    observed_problem: str = Field(min_length=4)
    proposed_method: str | None = None
    proposed_method_mechanism: str = ""
    observation_measurement: dict = {}
    observation_conditions: dict = {}
    question_id: uuid.UUID | None = None
    requested_mode: str = "full_review"
    independent_pre_review: bool = True
    theory_checks: list[dict] = []
    retrieval_scope: dict[str, bool] = {"local": True, "external": False,
                                        "experiments": True}


class WorkflowRef(BaseModel):
    workflow_id: str
    state: str
    events_url: str
    status_url: str


async def _start(session, services, auth, *, workflow_type: str, project_id,
                 branch_id, context: dict, idempotency_key: str | None) -> WorkflowRef:
    instance = await create_instance(
        session, workflow_type=workflow_type, project_id=project_id,
        branch_id=branch_id, context=context, created_by=auth.user.id,
        idempotency_key=idempotency_key,
    )
    context["workflow_id"] = str(instance.id)
    context["workspace_id"] = str(auth.workspace.id)
    # assign a FRESH dict: re-assigning the identical (mutated) object would
    # not be detected as a JSONB change by the ORM
    instance.context = {**context}
    await session.flush()
    await run_instance(session, instance.id, workflow_services(services, context))
    await session.refresh(instance)
    return WorkflowRef(
        workflow_id=str(instance.id), state=instance.status,
        events_url=f"/api/v1/workflows/{instance.id}/stream",
        status_url=f"/api/v1/workflows/{instance.id}",
    )


@router.post("/research/idea-audits", status_code=202, response_model=WorkflowRef)
async def start_idea_audit(
    body: IdeaAuditRequest, services: ServicesDep,
    idempotency_key: str | None = Header(default=None),
):
    auth = services.auth
    auth.require_write()
    await get_project_scoped(services.session, auth, body.project_id)
    context = {
        "task_prefix": f"idea_{uuid.uuid4().hex[:6]}",
        "proposal_id": f"pa_{uuid.uuid4().hex[:8]}",
        "project_id": str(body.project_id),
        "branch_id": str(body.branch_id) if body.branch_id else None,
        "observed_problem": body.observed_problem,
        "proposed_method": body.proposed_method,
        "proposed_method_mechanism": body.proposed_method_mechanism,
        "observation_measurement": body.observation_measurement,
        "observation_conditions": body.observation_conditions,
        "question_id": str(body.question_id) if body.question_id else None,
        "theory_checks": body.theory_checks,
        "retrieval_scope": body.retrieval_scope,
        "created_by": str(auth.user.id),
    }
    ref = await _start(services.session, services, auth,
                       workflow_type=WorkflowType.IDEA_AUDIT.value,
                       project_id=body.project_id, branch_id=body.branch_id,
                       context=context, idempotency_key=idempotency_key)
    await write_audit(services.session, auth, "idea_audit_started", "workflow",
                      ref.workflow_id)
    return ref


class TheoryInvestigationRequest(BaseModel):
    project_id: uuid.UUID
    branch_id: uuid.UUID | None = None
    statement: str = Field(min_length=4)
    hypothesis_id: uuid.UUID | None = None
    theory_checks: list[dict] = []


@router.post("/research/theory-investigations", status_code=202,
             response_model=WorkflowRef)
async def start_theory_investigation(body: TheoryInvestigationRequest,
                                     services: ServicesDep,
                                     idempotency_key: str | None = Header(default=None)):
    auth = services.auth
    auth.require_write()
    await get_project_scoped(services.session, auth, body.project_id)
    context = {
        "task_prefix": f"theory_{uuid.uuid4().hex[:6]}",
        "project_id": str(body.project_id),
        "branch_id": str(body.branch_id) if body.branch_id else None,
        "observed_problem": body.statement,
        "hypothesis_ids": [str(body.hypothesis_id)] if body.hypothesis_id else [],
        "theory_checks": body.theory_checks or [{"kind": "aliasing_demo"}],
        "created_by": str(auth.user.id),
    }
    return await _start(services.session, services, auth,
                        workflow_type=WorkflowType.THEORY_INVESTIGATION.value,
                        project_id=body.project_id, branch_id=body.branch_id,
                        context=context, idempotency_key=idempotency_key)


class HypothesisProposalRequest(BaseModel):
    project_id: uuid.UUID
    branch_id: uuid.UUID | None = None
    question: str = Field(min_length=4)
    question_id: uuid.UUID | None = None


@router.post("/research/hypothesis-proposals", status_code=202,
             response_model=WorkflowRef)
async def start_hypothesis_proposal(body: HypothesisProposalRequest,
                                    services: ServicesDep,
                                    idempotency_key: str | None = Header(default=None)):
    auth = services.auth
    auth.require_write()
    await get_project_scoped(services.session, auth, body.project_id)
    context = {
        "task_prefix": f"hypo_{uuid.uuid4().hex[:6]}",
        "project_id": str(body.project_id),
        "branch_id": str(body.branch_id) if body.branch_id else None,
        "observed_problem": body.question,
        "question_id": str(body.question_id) if body.question_id else None,
        "created_by": str(auth.user.id),
    }
    return await _start(services.session, services, auth,
                        workflow_type=WorkflowType.PROBLEM_INVESTIGATION.value,
                        project_id=body.project_id, branch_id=body.branch_id,
                        context=context, idempotency_key=idempotency_key)


class ExperimentDesignRequest(BaseModel):
    project_id: uuid.UUID
    branch_id: uuid.UUID | None = None
    hypothesis_ids: list[uuid.UUID] = []
    research_purpose: str = ""
    experiment_mode: str = "exploratory"
    constraints: dict = {}
    repository_id: str | None = None
    command_template: list[str] = []
    contract_version: int | None = None


@router.post("/research/experiment-designs", status_code=202,
             response_model=WorkflowRef)
async def start_experiment_design(body: ExperimentDesignRequest,
                                  services: ServicesDep,
                                  idempotency_key: str | None = Header(default=None)):
    auth = services.auth
    auth.require_write()
    await get_project_scoped(services.session, auth, body.project_id)
    context = {
        "task_prefix": f"design_{uuid.uuid4().hex[:6]}",
        "project_id": str(body.project_id),
        "branch_id": str(body.branch_id) if body.branch_id else None,
        "hypothesis_ids": [str(h) for h in body.hypothesis_ids],
        "research_purpose": body.research_purpose,
        "experiment_mode": body.experiment_mode,
        "constraints": body.constraints,
        "repository_id": body.repository_id,
        "command_template": body.command_template,
        "contract_version": body.contract_version,
        "created_by": str(auth.user.id),
    }
    return await _start(services.session, services, auth,
                        workflow_type=WorkflowType.EXPERIMENT_DESIGN.value,
                        project_id=body.project_id, branch_id=body.branch_id,
                        context=context, idempotency_key=idempotency_key)


class ExecutionRequest(BaseModel):
    project_id: uuid.UUID
    protocol_id: uuid.UUID
    protocol_version: int
    branch_id: uuid.UUID | None = None
    working_directory: str = ""
    command: list[str] | None = None
    backend: str = "local"
    seeds: list[int] | None = None
    sanity_check_command: list[str] | None = None
    run_config: dict = {}
    hypothesis_ids: list[uuid.UUID] = []
    run_timeout: int = 3600


@router.post("/research/executions", status_code=202, response_model=WorkflowRef)
async def start_execution(body: ExecutionRequest, services: ServicesDep,
                          idempotency_key: str | None = Header(default=None)):
    """Start a protocol-gated execution workflow. The approval gate is enforced
    server-side inside the workflow (PROTOCOL_APPROVAL_REQUIRED, §19.4)."""
    auth = services.auth
    auth.require_write()
    await get_project_scoped(services.session, auth, body.project_id)
    # risk check: remote backends are R3
    level = risk_of("remote_gpu_job" if body.backend in ("ssh", "slurm")
                    else "local_sandbox_run")
    if level == RiskLevel.R3:
        if not await _has_remote_execution_approval(services, body.project_id,
                                                    str(body.protocol_id)):
            from domain.errors import NotAuthorizedError

            raise NotAuthorizedError(
                "远程 GPU 作业需要显式审批（R3）；请先创建审批请求",
                suggested_action="create_approval_request",
            )
    context = {
        "task_prefix": f"exec_{uuid.uuid4().hex[:6]}",
        "project_id": str(body.project_id),
        "branch_id": str(body.branch_id) if body.branch_id else None,
        "protocol_id": str(body.protocol_id),
        "protocol_version": body.protocol_version,
        "working_directory": body.working_directory,
        "command": body.command,
        "backend": body.backend,
        "seeds": body.seeds,
        "sanity_check_command": body.sanity_check_command,
        "run_config": body.run_config,
        "hypothesis_ids": [str(h) for h in body.hypothesis_ids],
        "run_group_id": f"group_{uuid.uuid4().hex[:8]}",
        "run_timeout": body.run_timeout,
        "created_by": str(auth.user.id),
    }
    return await _start(services.session, services, auth,
                        workflow_type=WorkflowType.EXPERIMENT_EXECUTION.value,
                        project_id=body.project_id, branch_id=body.branch_id,
                        context=context, idempotency_key=idempotency_key)


async def _has_remote_execution_approval(services, project_id, protocol_id: str) -> bool:
    from sqlalchemy import select

    from domain import models as m

    stmt = select(m.ApprovalRequest).where(
        m.ApprovalRequest.project_id == project_id,
        m.ApprovalRequest.action_type == "remote_gpu_job",
        m.ApprovalRequest.decision == "approved",
    )
    rows = (await services.session.execute(stmt)).scalars().all()
    return any(r.context.get("protocol_id") == protocol_id for r in rows)


class InterpretationRequest(BaseModel):
    project_id: uuid.UUID
    protocol_id: uuid.UUID
    run_ids: list[uuid.UUID]
    hypothesis_ids: list[uuid.UUID] = []
    branch_id: uuid.UUID | None = None


@router.post("/research/interpretations", status_code=202, response_model=WorkflowRef)
async def start_interpretation(body: InterpretationRequest, services: ServicesDep,
                               idempotency_key: str | None = Header(default=None)):
    auth = services.auth
    auth.require_write()
    await get_project_scoped(services.session, auth, body.project_id)
    context = {
        "task_prefix": f"interp_{uuid.uuid4().hex[:6]}",
        "project_id": str(body.project_id),
        "branch_id": str(body.branch_id) if body.branch_id else None,
        "protocol_id": str(body.protocol_id),
        "run_ids": [str(r) for r in body.run_ids],
        "hypothesis_ids": [str(h) for h in body.hypothesis_ids],
        "run_group_id": f"group_{uuid.uuid4().hex[:8]}",
        "created_by": str(auth.user.id),
    }
    return await _start(services.session, services, auth,
                        workflow_type=WorkflowType.RESULT_INTERPRETATION.value,
                        project_id=body.project_id, branch_id=body.branch_id,
                        context=context, idempotency_key=idempotency_key)


class DecisionReviewRequest(BaseModel):
    project_id: uuid.UUID
    question: str = ""
    branch_id: uuid.UUID | None = None


@router.post("/research/decision-reviews", status_code=202, response_model=WorkflowRef)
async def start_decision_review(body: DecisionReviewRequest, services: ServicesDep,
                                idempotency_key: str | None = Header(default=None)):
    auth = services.auth
    auth.require_write()
    await get_project_scoped(services.session, auth, body.project_id)
    context = {
        "task_prefix": f"decrev_{uuid.uuid4().hex[:6]}",
        "project_id": str(body.project_id),
        "branch_id": str(body.branch_id) if body.branch_id else None,
        "observed_problem": body.question,
        "created_by": str(auth.user.id),
    }
    return await _start(services.session, services, auth,
                        workflow_type=WorkflowType.DECISION_REVIEW.value,
                        project_id=body.project_id, branch_id=body.branch_id,
                        context=context, idempotency_key=idempotency_key)
