"""Host-driven two-phase blind audit protocol (ADR-09, §7.3).

In plugin mode the HOST agent is the reasoner. Blindness is enforced by the
protocol, not by trusting the host:

1. `begin`   — assembles the blind package (problem, observations, evidence
               bundle, prior failures). The user's proposed method is stored
               SERVER-SIDE ONLY and is never returned in phase 1.
2. `submit_pre` — validates the host-written PremiseAudit (schema + every
               evidence ref must come from the blind package), persists it with
               `context_visibility.proposal_withheld=True`, and only THEN
               reveals the proposal for the post-design phase.
3. `submit_post` — validates the post-design audit, optionally records the
               host's candidate hypotheses (as pending_review drafts), writes
               the decision record and completes the session.

Session state lives in a workflow_instances row (status
waiting_for_external_job = waiting for the host), so the audit shows up in the
timeline and survives restarts like any other workflow.
"""
from __future__ import annotations

import uuid

from agents.context_builder import build_context
from agents.runtime import _strip_invalid_refs, _walk_refs, collect_allowed_evidence_ids
from domain import models
from domain.enums import TaskStatus
from domain.errors import NotFoundError, ValidationFailedError, WorkflowBlockedError
from domain.events import EventType
from domain.repositories.events import append_event
from domain.schemas.agent_io import PREMISE_CHECKS, PremiseAudit
from knowledge.memory import find_prior_failures
from pydantic import ValidationError
from retrieval.embeddings import get_embedding_provider
from retrieval.evidence_bundle.builder import make_bundle_builder
from retrieval.indexers import get_vector_index
from sqlalchemy.ext.asyncio import AsyncSession

from appsvc.auth import AuthContext

SESSION_TYPE = "host_idea_audit"
PHASE_PRE = "awaiting_pre_audit"
PHASE_POST = "awaiting_post_audit"

_AUDIT_INSTRUCTIONS = (
    "你是独立科研批判者。只依据 blind_context 中的观测、证据包与历史失败进行前提审查，"
    "输出符合 audit_schema 的 JSON。规则：1) 每个中高危发现必须给出 evidence_refs"
    "（只能引用上下文中真实存在的 ID）或标记为 hypothetical_risk；"
    "2) 证据不足时选择 needs_evidence / cannot_determine，不要编造确定性；"
    "3) 若证据充分，明确 supports_proceeding——不要为批判而反对；"
    "4) 覆盖全部 12 项检查（可合并低危项）。"
)


class HostAuditSessions:
    def __init__(self, session: AsyncSession, auth: AuthContext) -> None:
        self.session = session
        self.auth = auth

    async def begin(self, project_id, observed_problem: str,
                    proposed_method: str | None = None,
                    measurement: dict | None = None,
                    conditions: dict | None = None,
                    branch_id=None) -> dict:
        self.auth.require_write()
        project = await self.session.get(models.Project, uuid.UUID(str(project_id)))
        if project is None or project.workspace_id != self.auth.workspace.id:
            raise NotFoundError("项目不存在或无权访问")

        obs_payload: list[dict] = []
        if observed_problem:
            obs = models.Observation(
                project_id=project.id,
                branch_id=uuid.UUID(str(branch_id)) if branch_id else None,
                description=observed_problem, conditions=conditions or {},
                measurement=measurement or {}, origin_type="user_statement",
                review_status="pending_review", created_by=self.auth.user.id)
            self.session.add(obs)
            await self.session.flush()
            obs_payload = [{"id": str(obs.id), "description": obs.description,
                            "conditions": obs.conditions,
                            "measurement": obs.measurement}]

        builder = make_bundle_builder(get_vector_index(get_embedding_provider()))
        bundle = await builder.build(
            self.session, workspace_id=self.auth.workspace.id,
            query=observed_problem, project_id=project.id,
            scope={"local": True, "external": False, "experiments": True})
        failures = await find_prior_failures(
            self.session, project_id=project.id,
            idea_text=str(proposed_method or observed_problem),
            conditions=conditions or {})

        blind_context = {
            "observed_problem": observed_problem,
            "observations": obs_payload,
            "evidence_bundle": bundle.model_dump(mode="json"),
            "prior_failures": failures,
        }
        # defensive: run the blind filter over what we hand out, and record it
        built = build_context(blind_context, policy="blind_to_user_proposed_method")

        instance = models.WorkflowInstance(
            project_id=project.id,
            branch_id=uuid.UUID(str(branch_id)) if branch_id else None,
            workflow_type=SESSION_TYPE,
            research_state="critical_review",
            status=TaskStatus.WAITING_FOR_EXTERNAL_JOB.value,
            current_node=PHASE_PRE,
            context={  # proposal held server-side; NEVER in the phase-1 payload
                "workspace_id": str(self.auth.workspace.id),
                "observed_problem": observed_problem,
                "proposed_method": proposed_method,
                "blind_context": built.payload,
                "context_visibility": built.visibility,
                "prior_failures": failures,
            },
            checkpoint={"phase": PHASE_PRE},
            created_by=self.auth.user.id)
        self.session.add(instance)
        await self.session.flush()
        await append_event(self.session, instance.id, EventType.WORKFLOW_CREATED,
                           {"workflow_type": SESSION_TYPE, "phase": PHASE_PRE,
                            "proposal_withheld": bool(proposed_method)},
                           actor_id=str(self.auth.user.id))
        return {
            "session_id": str(instance.id),
            "phase": "pre_design",
            "proposal_withheld": bool(proposed_method),
            "blind_context": built.payload,
            "audit_schema": PremiseAudit.model_json_schema(),
            "checklist": list(PREMISE_CHECKS),
            "instructions": _AUDIT_INSTRUCTIONS,
            "context_visibility": built.visibility,
        }

    async def _load(self, session_id, expected_phase: str) -> models.WorkflowInstance:
        instance = await self.session.get(models.WorkflowInstance,
                                          uuid.UUID(str(session_id)))
        if instance is None or instance.workflow_type != SESSION_TYPE:
            raise NotFoundError("审查会话不存在")
        project = await self.session.get(models.Project, instance.project_id)
        if project is None or project.workspace_id != self.auth.workspace.id:
            raise NotFoundError("审查会话不存在或无权访问")
        if instance.status == TaskStatus.CANCELLED.value:
            raise WorkflowBlockedError("会话已取消")
        if instance.current_node != expected_phase:
            raise WorkflowBlockedError(
                f"会话当前阶段为 {instance.current_node}，不能提交 {expected_phase}")
        return instance

    def _validate_audit(self, raw: dict, blind_context: dict,
                        phase: str, proposal_id: str) -> tuple[dict, list[str]]:
        try:
            audit = PremiseAudit.model_validate({**raw, "phase": phase,
                                                 "proposal_id": proposal_id})
        except ValidationError as exc:
            raise ValidationFailedError(
                "审查输出未通过 PremiseAudit schema 校验",
                details={"errors": exc.errors()[:5]},
                suggested_action="fix_schema_and_resubmit") from exc
        data = audit.model_dump(mode="json")
        allowed = collect_allowed_evidence_ids(blind_context)
        violations: list[str] = []
        invalid = [(p, r) for p, r in _walk_refs(data) if r not in allowed]
        if invalid:
            data = _strip_invalid_refs(data, allowed, violations)
            data = PremiseAudit.model_validate(data).model_dump(mode="json")
        return data, violations

    async def _persist(self, instance, data: dict, phase: str,
                       violations: list[str], visibility: dict) -> None:
        invocation = models.AgentInvocation(
            workflow_id=instance.id, task_id=f"host_{instance.id}",
            agent_type="scientific_critic", phase=phase,
            input_refs=[], model_provider="host_agent",
            model_name="host", prompt_version="host-1.0",
            context_visibility=visibility, status="completed")
        self.session.add(invocation)
        await self.session.flush()
        self.session.add(models.AgentOutput(
            invocation_id=invocation.id, schema_name="PremiseAudit",
            payload=data,
            validation={"schema_valid": True,
                        "evidence_ref_violations": violations,
                        "context_visibility": visibility}))
        await self.session.flush()
        await append_event(self.session, instance.id, EventType.PREMISE_AUDITED,
                           {"phase": phase,
                            "premise_status": data.get("premise_status"),
                            "evidence_ref_violations": len(violations),
                            "context_visibility": visibility},
                           actor_id=str(self.auth.user.id))

    async def submit_pre(self, session_id, audit: dict) -> dict:
        self.auth.require_write()
        instance = await self._load(session_id, PHASE_PRE)
        ctx = instance.context
        data, violations = self._validate_audit(
            audit, ctx["blind_context"], "pre_design",
            f"pa_{str(instance.id)[:8]}")
        visibility = {**ctx.get("context_visibility", {}),
                      "policy": "host_blind_protocol", "proposal_withheld": True}
        await self._persist(instance, data, "pre_design", violations, visibility)

        proposal = ctx.get("proposed_method")
        if proposal:
            # only NOW is the proposal revealed — the pre-audit is already fixed
            instance.current_node = PHASE_POST
            instance.context = {**ctx, "pre_audit": data}  # fresh dict (JSONB)
            instance.checkpoint = {"phase": PHASE_POST}
            await self.session.flush()
            return {
                "session_id": str(instance.id),
                "phase": "post_design",
                "pre_audit_recorded": True,
                "premise_status": data["premise_status"],
                "evidence_ref_violations": violations,
                "revealed_proposal": proposal,
                "pre_audit": data,
                "instructions": (
                    "现在进行后审：拟议方法与问题的机制匹配、额外假设、更简单的"
                    "竞争解释、何种条件下该方法无效。输出同 schema 的 post_design 审查。"),
            }
        return await self._finalize(instance, {**ctx, "pre_audit": data}, data)

    async def submit_post(self, session_id, audit: dict,
                          hypotheses: list[dict] | None = None) -> dict:
        self.auth.require_write()
        instance = await self._load(session_id, PHASE_POST)
        ctx = instance.context
        data, violations = self._validate_audit(
            audit, ctx["blind_context"], "post_design",
            f"pa_{str(instance.id)[:8]}")
        visibility = {"policy": "host_post_design", "proposal_withheld": False}
        await self._persist(instance, data, "post_design", violations, visibility)
        return await self._finalize(instance, {**ctx, "post_audit": data}, data,
                                    hypotheses=hypotheses)

    async def _finalize(self, instance, ctx: dict, last_audit: dict,
                        hypotheses: list[dict] | None = None) -> dict:
        created: list[str] = []
        for cand in (hypotheses or [])[:6]:
            if not cand.get("statement"):
                continue
            hyp = models.Hypothesis(
                project_id=instance.project_id, branch_id=instance.branch_id,
                statement=cand["statement"],
                assumptions=cand.get("assumptions", []),
                predictions=cand.get("predictions", []),
                falsification_criteria=cand.get("falsification_criteria", []),
                origin_type="model_inferred", review_status="pending_review",
                status="proposed")
            self.session.add(hyp)
            await self.session.flush()
            created.append(str(hyp.id))
        decision = models.Decision(
            project_id=instance.project_id, branch_id=instance.branch_id,
            subject=f"Idea 审查: {str(ctx.get('observed_problem', ''))[:80]}",
            options=["推进实施", "先补充证据/诊断", "重新定义问题", "暂停"],
            choice=last_audit.get("recommendation", "补充证据"),
            rationale="宿主 Agent 双阶段盲审（预审对拟议方法盲视）",
            evidence_refs=[e.get("evidence_id") for e in
                           ctx.get("blind_context", {}).get("evidence_bundle", {})
                           .get("supporting", []) if e.get("evidence_id")][:10],
            conditions_to_revisit=last_audit.get(
                "what_would_change_the_assessment", []),
            status="active")
        self.session.add(decision)
        await self.session.flush()
        instance.status = TaskStatus.COMPLETED.value
        instance.current_node = None
        instance.research_state = "belief_update"
        instance.context = {**ctx, "decision_id": str(decision.id),
                            "hypothesis_ids": created}
        instance.checkpoint = {"phase": "completed"}
        await self.session.flush()
        await append_event(self.session, instance.id,
                           EventType.WORKFLOW_STATE_CHANGED,
                           {"status": "completed",
                            "decision_id": str(decision.id)},
                           actor_id=str(self.auth.user.id))
        return {
            "session_id": str(instance.id),
            "phase": "completed",
            "premise_status": last_audit.get("premise_status"),
            "decision_id": str(decision.id),
            "hypothesis_ids": created,
            "evidence_ref_violations": [],
            "next_steps": [
                "如需实验：propose_experiment_protocol -> approve_protocol -> "
                "request_experiment_execution（受协议门禁约束）",
                "审查结论与决策已写入时间线，可被未来检索",
            ],
        }


def host_audit_sessions(session: AsyncSession, auth: AuthContext) -> HostAuditSessions:
    return HostAuditSessions(session, auth)
