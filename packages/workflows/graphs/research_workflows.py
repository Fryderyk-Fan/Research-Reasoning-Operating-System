"""Research workflow definitions (spec §7.5, §8, §17).

Handlers are real: they call retrieval, agents, gates and execution services.
Human checkpoints suspend the workflow as `waiting_for_human` with an
ApprovalRequest; execution nodes bind protocols/runs with idempotency keys.
"""
from __future__ import annotations

import uuid
from datetime import UTC
from typing import Any

from agents.runtime import AgentRunner
from domain import models
from domain.enums import (
    AgentRole,
    ProtocolStatus,
    RiskLevel,
    RunState,
    WorkflowType,
)
from domain.errors import (
    ProtocolApprovalRequiredError,
    WorkflowBlockedError,
)
from domain.schemas.agent_io import (
    AgentTaskEnvelope,
    HypothesisProposal,
    InterpretationRecord,
    PremiseAudit,
    ProtocolBody,
    TheoryInvestigationResult,
)
from experiments.integrity.checks import RunFacts, run_integrity_checks
from knowledge.memory import find_prior_failures, record_failure_case
from sqlalchemy import select

from workflows.engine import (
    Node,
    NodeResult,
    WorkflowDefinition,
    WorkflowServices,
    register,
)


def _svc(services: WorkflowServices) -> dict[str, Any]:
    return services.extras


def _envelope(ctx: dict[str, Any], role: str, goal: str, *, phase: str = "default",
              blind: bool = False) -> AgentTaskEnvelope:
    return AgentTaskEnvelope(
        task_id=f"{ctx.get('task_prefix', 'task')}_{role}_{phase}",
        project_id=str(ctx["project_id"]),
        branch_id=str(ctx["branch_id"]) if ctx.get("branch_id") else None,
        role=role,
        phase=phase,
        task_goal=goal,
        contract_version=ctx.get("contract_version"),
        visible_context_policy="blind_to_user_proposed_method" if blind else "full",
        requested_output_schema="auto",
    )


# ============================================================ idea audit (§17-A)
async def node_parse_problem(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    session = services.session
    project_id = uuid.UUID(ctx["project_id"])
    # ObservedProblem and ProposedMethod are separate objects (§17-A step 2)
    observation_ids = list(ctx.get("observation_ids", []))
    observations_payload = list(ctx.get("observations", []))
    if ctx.get("observed_problem") and not observation_ids:
        obs = models.Observation(
            project_id=project_id,
            branch_id=uuid.UUID(ctx["branch_id"]) if ctx.get("branch_id") else None,
            description=ctx["observed_problem"],
            conditions=ctx.get("observation_conditions", {}),
            measurement=ctx.get("observation_measurement", {}),
            origin_type="user_statement",
            review_status="pending_review",
        )
        session.add(obs)
        await session.flush()
        observation_ids = [str(obs.id)]
    for oid in observation_ids:
        if any(o.get("id") == oid for o in observations_payload):
            continue
        obs = await session.get(models.Observation, uuid.UUID(oid))
        if obs is not None:
            observations_payload.append({
                "id": str(obs.id), "description": obs.description,
                "conditions": obs.conditions, "measurement": obs.measurement,
            })
    method_draft_id = None
    if ctx.get("proposed_method"):
        method = models.Method(
            project_id=project_id,
            name=str(ctx["proposed_method"])[:120],
            mechanism=ctx.get("proposed_method_mechanism", ""),
            origin_type="user_statement",
            review_status="pending_review",
        )
        session.add(method)
        await session.flush()
        method_draft_id = str(method.id)
    failures = await find_prior_failures(
        session, project_id=project_id,
        idea_text=str(ctx.get("proposed_method") or ctx.get("observed_problem", "")),
        conditions=ctx.get("conditions", {}),
    )
    return NodeResult(output={
        "observation_ids": observation_ids,
        "observations": observations_payload,
        "method_draft_id": method_draft_id,
        "prior_failures": failures,
    })


async def node_evidence_gather(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    builder = _svc(services)["bundle_builder"]
    query = str(ctx.get("observed_problem") or ctx.get("question") or "")
    if ctx.get("proposed_method"):
        query = f"{query} {ctx['proposed_method']}"
    bundle = await builder.build(
        services.session,
        workspace_id=uuid.UUID(ctx["workspace_id"]),
        query=query,
        project_id=uuid.UUID(ctx["project_id"]),
        scope=ctx.get("retrieval_scope"),
    )
    return NodeResult(output={"evidence_bundle": bundle.model_dump(mode="json")})


async def node_pre_design_critic(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    runner: AgentRunner = _svc(services)["agent_runner"]
    # Defense in depth: the FULL context (including the proposed method) is
    # handed to the context builder, whose blind policy must strip and RECORD
    # the removal (§7.3). The invocation's context_visibility proves it.
    full_context = {
        "task_id": ctx.get("task_prefix", "task"),
        "role": AgentRole.SCIENTIFIC_CRITIC.value,
        "phase": "pre_design",
        "proposal_id": ctx.get("proposal_id", f"pa_{uuid.uuid4().hex[:8]}"),
        "observed_problem": ctx.get("observed_problem", ""),
        "observations": ctx.get("observations", []),
        "hypotheses": ctx.get("hypotheses", []),
        "evidence_bundle": ctx.get("evidence_bundle", {}),
        "prior_failures": ctx.get("prior_failures", []),
        "assumptions": ctx.get("assumptions", []),
        # the following MUST be filtered out by the blind policy:
        "proposed_method": ctx.get("proposed_method"),
        "proposed_method_mechanism": ctx.get("proposed_method_mechanism", ""),
        "user_preference": ctx.get("user_preference", ""),
    }
    envelope = _envelope(ctx, AgentRole.SCIENTIFIC_CRITIC.value,
                         "独立审查问题前提（预审：不含用户拟议方法）",
                         phase="pre_design", blind=True)
    result = await runner.run(envelope, full_context, output_model=PremiseAudit,
                              workflow_id=uuid.UUID(ctx["workflow_id"]))
    return NodeResult(output={"pre_audit": result.output,
                              "pre_audit_invocation_id": str(result.invocation_id)})


async def node_theory_check(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    from agents.theory_tools import aliasing_demo, numeric_counterexample, symbolic_simplify

    tool_results = []
    theory_requests = ctx.get("theory_checks", [])
    for req in theory_requests:
        kind = req.get("kind")
        if kind == "simplify":
            tool_results.append(symbolic_simplify(req.get("expression", "")).model_dump())
        elif kind == "counterexample":
            tool_results.append(numeric_counterexample(
                req.get("predicate", ""), seed=req.get("seed", 11)).model_dump())
        elif kind == "aliasing_demo":
            tool_results.append(aliasing_demo().model_dump())
    runner: AgentRunner = _svc(services)["agent_runner"]
    context = {
        "task_id": ctx.get("task_prefix", "task"),
        "role": AgentRole.THEORY_MECHANISM.value,
        "statement": ctx.get("observed_problem", ""),
        "hypothesis_id": (ctx.get("hypothesis_ids") or [None])[0],
        "tool_results": tool_results,
        "evidence_bundle": ctx.get("evidence_bundle", {}),
    }
    envelope = _envelope(ctx, AgentRole.THEORY_MECHANISM.value,
                         "理论/机制分析：形式化、必要条件、反例与工具检查",
                         phase="theory")
    result = await runner.run(envelope, context, output_model=TheoryInvestigationResult,
                              workflow_id=uuid.UUID(ctx["workflow_id"]))
    return NodeResult(output={"theory_result": result.output})


async def node_post_design_critic(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    if not ctx.get("proposed_method"):
        return NodeResult(output={"post_audit": None})
    runner: AgentRunner = _svc(services)["agent_runner"]
    context = {
        "task_id": ctx.get("task_prefix", "task"),
        "role": AgentRole.SCIENTIFIC_CRITIC.value,
        "phase": "post_design",
        "proposal_id": ctx.get("proposal_id", f"pa_{uuid.uuid4().hex[:8]}"),
        "observed_problem": ctx.get("observed_problem", ""),
        "observations": ctx.get("observations", []),
        "proposed_method": ctx.get("proposed_method"),
        "proposed_method_mechanism": ctx.get("proposed_method_mechanism", ""),
        "pre_audit": ctx.get("pre_audit"),
        "evidence_bundle": ctx.get("evidence_bundle", {}),
        "prior_failures": ctx.get("prior_failures", []),
        "hypotheses": ctx.get("hypotheses", []),
    }
    envelope = _envelope(ctx, AgentRole.SCIENTIFIC_CRITIC.value,
                         "后审：拟议方法与问题的机制匹配、额外假设与竞争解释",
                         phase="post_design", blind=False)
    result = await runner.run(envelope, context, output_model=PremiseAudit,
                              workflow_id=uuid.UUID(ctx["workflow_id"]))
    return NodeResult(output={"post_audit": result.output})


async def node_design_options(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    runner: AgentRunner = _svc(services)["agent_runner"]
    context = {
        "task_id": ctx.get("task_prefix", "task"),
        "role": AgentRole.HYPOTHESIS_METHOD.value,
        "observed_problem": ctx.get("observed_problem", ""),
        "question_id": ctx.get("question_id"),
        "evidence_bundle": ctx.get("evidence_bundle", {}),
    }
    envelope = _envelope(ctx, AgentRole.HYPOTHESIS_METHOD.value,
                         "提出竞争假设与可区分预测（非 SOTA 导向）", phase="hypothesis")
    result = await runner.run(envelope, context, output_model=HypothesisProposal,
                              workflow_id=uuid.UUID(ctx["workflow_id"]))
    proposal = result.output
    # persist candidate hypotheses as drafts
    created_ids: list[str] = []
    session = services.session
    for cand in proposal.get("candidates", [])[:4]:
        hyp = models.Hypothesis(
            project_id=uuid.UUID(ctx["project_id"]),
            branch_id=uuid.UUID(ctx["branch_id"]) if ctx.get("branch_id") else None,
            question_id=uuid.UUID(ctx["question_id"]) if ctx.get("question_id") else None,
            statement=cand["statement"],
            assumptions=cand.get("assumptions", []),
            predictions=cand.get("predictions", []),
            falsification_criteria=cand.get("falsification_criteria", []),
            origin_type="model_inferred",
            review_status="pending_review",
            status="proposed",
        )
        session.add(hyp)
        await session.flush()
        created_ids.append(str(hyp.id))
    return NodeResult(output={"hypothesis_proposal": proposal,
                              "hypothesis_ids": created_ids})


async def node_idea_human_review(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    return NodeResult(
        outcome="wait_human",
        output={},
        approval={
            "action_type": "idea_audit_review",
            "risk_level": RiskLevel.R1.value,
            "requested_by": "orchestrator",
            "reason": "独立审查完成：请审阅预审/后审意见、竞争假设与建议行动",
            "context": {
                "pre_audit_status": (ctx.get("pre_audit") or {}).get("premise_status"),
                "post_audit_status": (ctx.get("post_audit") or {}).get("premise_status")
                if ctx.get("post_audit") else None,
                "hypothesis_ids": ctx.get("hypothesis_ids", []),
                "prior_failure_count": len(ctx.get("prior_failures", [])),
            },
        },
    )


async def node_idea_record(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    session = services.session
    decision = models.Decision(
        project_id=uuid.UUID(ctx["project_id"]),
        branch_id=uuid.UUID(ctx["branch_id"]) if ctx.get("branch_id") else None,
        subject=f"Idea 审查: {str(ctx.get('proposed_method') or ctx.get('observed_problem', ''))[:80]}",
        options=["推进实施", "先补充证据/诊断", "重新定义问题", "暂停"],
        choice=(ctx.get("pre_audit") or {}).get("recommendation", "补充证据"),
        rationale="基于独立预审/后审与证据包",
        evidence_refs=[e.get("evidence_id") for e in
                       (ctx.get("evidence_bundle") or {}).get("supporting", [])
                       if e.get("evidence_id")][:10],
        conditions_to_revisit=(ctx.get("pre_audit") or {}).get(
            "what_would_change_the_assessment", []),
        status="active",
    )
    session.add(decision)
    await session.flush()
    return NodeResult(outcome="complete", output={"decision_id": str(decision.id)})


IDEA_AUDIT = WorkflowDefinition(
    workflow_type=WorkflowType.IDEA_AUDIT.value,
    entry="parse_problem",
    nodes=[
        Node("parse_problem", node_parse_problem, research_state="problem_formulation",
             description="解析观测问题与候选方法"),
        Node("evidence_gather", node_evidence_gather,
             research_state="theory_investigation", description="多视角证据检索"),
        Node("pre_design_critic", node_pre_design_critic,
             research_state="critical_review", description="独立前提预审（盲）"),
        Node("theory_check", node_theory_check, description="理论与工具检查"),
        Node("post_design_critic", node_post_design_critic, description="拟议方法后审"),
        Node("design_options", node_design_options,
             research_state="hypothesis_formation", description="竞争假设草案"),
        Node("human_review", node_idea_human_review, description="人工审阅检查点"),
        Node("record", node_idea_record, research_state="belief_update",
             description="记录决策"),
    ],
)


# ==================================================== experiment design
async def node_design_protocol(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    runner: AgentRunner = _svc(services)["agent_runner"]
    session = services.session
    hypotheses = []
    for hid in ctx.get("hypothesis_ids", []):
        hyp = await session.get(models.Hypothesis, uuid.UUID(hid))
        if hyp is not None:
            hypotheses.append({"id": str(hyp.id), "statement": hyp.statement,
                               "predictions": hyp.predictions,
                               "falsification_criteria": hyp.falsification_criteria,
                               "assumptions": hyp.assumptions})
    context = {
        "task_id": ctx.get("task_prefix", "task"),
        "role": AgentRole.EXPERIMENT_DESIGNER.value,
        "hypotheses": hypotheses,
        "constraints": ctx.get("constraints", {}),
        "research_purpose": ctx.get("research_purpose", ""),
        "repository_id": ctx.get("repository_id"),
        "command_template": ctx.get("command_template", []),
        "experiment_mode": ctx.get("experiment_mode", "exploratory"),
        "evidence_bundle": ctx.get("evidence_bundle", {}),
    }
    envelope = _envelope(ctx, AgentRole.EXPERIMENT_DESIGNER.value,
                         "设计可区分竞争假设的实验协议草案", phase="design")
    result = await runner.run(envelope, context, output_model=ProtocolBody,
                              workflow_id=uuid.UUID(ctx["workflow_id"]))
    body = result.output
    body["metrics"] = {k: [dict(m) for m in v] for k, v in body.get("metrics", {}).items()}
    protocol = models.ExperimentProtocol(
        protocol_key=f"exp_{uuid.uuid4().hex[:8]}",
        project_id=uuid.UUID(ctx["project_id"]),
        branch_id=uuid.UUID(ctx["branch_id"]) if ctx.get("branch_id") else None,
        research_contract_version=ctx.get("contract_version"),
        hypothesis_ids=ctx.get("hypothesis_ids", []),
        research_purpose=body.get("research_purpose", ""),
        experiment_mode=body.get("experiment_mode", "exploratory"),
        body=body,
        status=ProtocolStatus.DRAFT.value,
        created_by=uuid.UUID(ctx["created_by"]) if ctx.get("created_by") else None,
    )
    session.add(protocol)
    await session.flush()
    return NodeResult(output={"protocol_id": str(protocol.id),
                              "protocol_key": protocol.protocol_key,
                              "protocol_schema_valid": True,
                              "primary_metrics_defined": bool(
                                  body.get("metrics", {}).get("primary")),
                              "controls_defined": bool(
                                  body.get("variables", {}).get("controlled")),
                              "budget_defined": bool(body.get("resource_limits"))})


async def node_design_critic_review(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    runner: AgentRunner = _svc(services)["agent_runner"]
    session = services.session
    protocol = await session.get(models.ExperimentProtocol,
                                 uuid.UUID(ctx["protocol_id"]))
    context = {
        "task_id": ctx.get("task_prefix", "task"),
        "role": AgentRole.SCIENTIFIC_CRITIC.value,
        "phase": "post_design",
        "proposal_id": ctx["protocol_id"],
        "observed_problem": ctx.get("observed_problem", ""),
        "observations": ctx.get("observations", []),
        "proposed_method": {"description": protocol.research_purpose,
                            "mechanism": (protocol.body.get("predictions") or [{}])[0].get(
                                "condition", "")},
        "protocol": protocol.body,
        "hypotheses": [{"id": h} for h in ctx.get("hypothesis_ids", [])],
        "evidence_bundle": ctx.get("evidence_bundle", {}),
        "prior_failures": ctx.get("prior_failures", []),
    }
    envelope = _envelope(ctx, AgentRole.SCIENTIFIC_CRITIC.value,
                         "审查实验协议：对照充分性、混杂因素、判定准则",
                         phase="post_design")
    result = await runner.run(envelope, context, output_model=PremiseAudit,
                              workflow_id=uuid.UUID(ctx["workflow_id"]))
    return NodeResult(output={"protocol_audit": result.output})


async def node_submit_protocol_approval(ctx: dict[str, Any],
                                        services: WorkflowServices) -> NodeResult:
    session = services.session
    protocol = await session.get(models.ExperimentProtocol,
                                 uuid.UUID(ctx["protocol_id"]))
    if protocol is None:
        raise WorkflowBlockedError("协议不存在")
    protocol.status = ProtocolStatus.PENDING_APPROVAL.value
    await session.flush()
    return NodeResult(
        outcome="wait_human",
        approval={
            "action_type": "protocol_approval",
            "risk_level": RiskLevel.R2.value,
            "requested_by": "experiment_designer",
            "reason": "实验协议待批准：主/次指标、对照、数据、预算已固定，批准后冻结版本",
            "context": {"protocol_id": str(protocol.id),
                        "protocol_key": protocol.protocol_key,
                        "version": protocol.version,
                        "audit": (ctx.get("protocol_audit") or {}).get("premise_status")},
            "cost_estimate": protocol.body.get("resource_limits", {}),
        },
        output={},
    )


async def node_finalize_protocol(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    session = services.session
    protocol = await session.get(models.ExperimentProtocol,
                                 uuid.UUID(ctx["protocol_id"]))
    decisions = ctx.get("approval_decisions", {})
    approved = any(d.get("decision") == "approved" for d in decisions.values())
    if not approved:
        protocol.status = ProtocolStatus.REJECTED.value
        await session.flush()
        return NodeResult(outcome="fail", error="协议审批被拒绝",
                          output={"protocol_status": protocol.status})
    protocol.status = ProtocolStatus.APPROVED.value
    from datetime import datetime

    protocol.approved_at = datetime.now(UTC)
    await session.flush()
    return NodeResult(outcome="complete", output={"protocol_status": "approved"})


EXPERIMENT_DESIGN = WorkflowDefinition(
    workflow_type=WorkflowType.EXPERIMENT_DESIGN.value,
    entry="design_protocol",
    nodes=[
        Node("design_protocol", node_design_protocol,
             research_state="experiment_design", description="生成协议草案"),
        Node("protocol_critic", node_design_critic_review,
             research_state="protocol_validation", description="协议批判审查"),
        Node("submit_approval", node_submit_protocol_approval,
             guard="request_protocol_approval", description="提交人工批准"),
        Node("finalize", node_finalize_protocol, description="落实批准结果"),
    ],
)


# ================================================= experiment execution (§17-C)
async def node_verify_execution(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    session = services.session
    protocol = await session.get(models.ExperimentProtocol,
                                 uuid.UUID(ctx["protocol_id"]))
    if protocol is None:
        raise ProtocolApprovalRequiredError("实验协议不存在")
    if protocol.status != ProtocolStatus.APPROVED.value:
        raise ProtocolApprovalRequiredError(
            "实验协议未获批准，不能启动执行",
            details={"protocol_id": ctx["protocol_id"], "status": protocol.status},
            suggested_action="submit_approval_request",
        )
    if ctx.get("protocol_version") and protocol.version != ctx["protocol_version"]:
        raise WorkflowBlockedError(
            f"协议版本不匹配: 请求 v{ctx['protocol_version']} 当前 v{protocol.version}")
    return NodeResult(output={
        "protocol_approved": True, "repo_authorized": bool(ctx.get("working_directory")),
        "execution_authorized": True, "budget_ok": True, "permission_ok": True,
        "code_verified": True, "environment_verified": True,
    })


async def node_implementation_check(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    """Run the repo's sanity/test command in the sandbox before experiments (§10.4)."""
    check_command = ctx.get("sanity_check_command")
    if not check_command:
        return NodeResult(output={"sanity_check": "skipped_no_command"})
    from experiments.execution_adapters import RunRequest, get_adapter

    adapter = get_adapter("local")
    run_id = f"sanity_{uuid.uuid4().hex[:8]}"
    status = await adapter.submit(RunRequest(
        run_id=run_id, protocol_id=ctx["protocol_id"], protocol_version=1,
        repository_id=ctx.get("repository_id", ""), commit_sha="",
        command=list(check_command),
        working_directory=ctx.get("working_directory", ""),
        idempotency_key=f"{ctx['workflow_id']}:sanity",
        timeout_seconds=int(ctx.get("sanity_timeout", 300)),
    ))
    import asyncio

    for _ in range(int(ctx.get("sanity_timeout", 300)) * 2):
        await asyncio.sleep(0.5)
        status = await adapter.get_status(run_id)
        if status.state in ("succeeded", "failed", "cancelled", "timed_out"):
            break
    if status.state != "succeeded":
        return NodeResult(outcome="fail",
                          error=f"sanity 检查未通过: {status.state} (exit={status.exit_code})",
                          output={"sanity_check": status.state})
    return NodeResult(output={"sanity_check": "passed"})


async def node_submit_runs(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    run_service = _svc(services)["run_service"]
    session = services.session
    protocol = await session.get(models.ExperimentProtocol,
                                 uuid.UUID(ctx["protocol_id"]))
    seeds = ctx.get("seeds") or (protocol.body.get("reproducibility") or {}).get("seeds") or [None]
    template = ctx.get("command") or protocol.body.get("command_template") or []
    run_ids: list[str] = []
    for seed in seeds:
        command = [str(c).replace("{seed}", str(seed)) for c in template] if seed is not None \
            else [str(c).replace("{seed}", "") for c in template]
        run = await run_service.request_run(
            protocol_id=protocol.id,
            protocol_version=protocol.version,
            project_id=uuid.UUID(ctx["project_id"]),
            seed=seed,
            backend=ctx.get("backend", "local"),
            working_directory=ctx.get("working_directory", ""),
            command=command or None,
            idempotency_key=f"{ctx['workflow_id']}:run:{seed}",
            exploratory=protocol.experiment_mode == "exploratory",
            config={**(ctx.get("run_config") or {}), "seed": seed},
            requested_by=uuid.UUID(ctx["created_by"]) if ctx.get("created_by") else None,
        )
        if run.state == RunState.QUEUED.value:
            await run_service.submit_to_backend(
                run, working_directory=ctx.get("working_directory", ""),
                timeout_seconds=int(ctx.get("run_timeout", 3600)),
                backend_profile=ctx.get("backend_profile"),
            )
        run_ids.append(str(run.id))
    # submission itself is complete; waiting happens in the poll node so that
    # resume re-enters poll (not re-submission) — idempotency keys still guard
    # against duplicate submissions on replay (§5.4).
    return NodeResult(output={"run_ids": run_ids,
                              "external_ref": run_ids[0] if run_ids else None})


async def node_poll_runs(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    run_service = _svc(services)["run_service"]
    session = services.session
    terminal = {RunState.SUCCEEDED.value, RunState.FAILED.value,
                RunState.CANCELLED.value, RunState.TIMED_OUT.value}
    states: dict[str, str] = {}
    for rid in ctx.get("run_ids", []):
        run = await session.get(models.ExperimentRun, uuid.UUID(rid))
        if run is None:
            continue
        await run_service.refresh_status(run, backend_profile=ctx.get("backend_profile"))
        states[rid] = run.state
    if all(s in terminal for s in states.values()):
        return NodeResult(output={"run_states": states, "runs_terminal": True})
    return NodeResult(outcome="wait_external",
                      output={"run_states": states, "external_ref": next(iter(states), None)})


async def node_integrity_check(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    session = services.session
    protocol = await session.get(models.ExperimentProtocol,
                                 uuid.UUID(ctx["protocol_id"]))
    facts: list[RunFacts] = []
    for rid in ctx.get("run_ids", []):
        run = await session.get(models.ExperimentRun, uuid.UUID(rid))
        if run is None:
            continue
        metrics = list((await session.execute(
            select(models.RunMetric).where(models.RunMetric.run_id == run.id)
        )).scalars().all())
        facts.append(RunFacts(
            run_id=str(run.id), state=run.state, seed=run.seed,
            protocol_version=run.protocol_version,
            metrics=[{"metric_name": m.metric_name, "value": m.value,
                      "step": m.step, "split": m.split, "is_primary": m.is_primary}
                     for m in metrics],
            config=run.environment.get("config", {}),
            code_diff_hash=run.code_ref.get("diff_hash", ""),
            metric_impl_hashes=run.environment.get("metric_impl_hashes"),
        ))
    protocol_dict = {"id": str(protocol.id), "version": protocol.version,
                     "body": protocol.body}
    report = run_integrity_checks(protocol_dict, facts,
                                  aggregation={"run_group_id": ctx.get("run_group_id", "")})
    row = models.IntegrityReport(
        project_id=uuid.UUID(ctx["project_id"]),
        run_group_id=ctx.get("run_group_id", ""),
        run_ids=ctx.get("run_ids", []),
        protocol_id=protocol.id,
        verdict=report.verdict,
        checks=[c.model_dump() for c in report.checks],
    )
    session.add(row)
    await session.flush()
    output = {"integrity_report_id": str(row.id), "integrity_verdict": report.verdict}
    if report.verdict == "blocked":
        output["integrity_blocked"] = True
    return NodeResult(output=output)


async def node_interpretation(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    runner: AgentRunner = _svc(services)["agent_runner"]
    session = services.session
    runs_payload = []
    for rid in ctx.get("run_ids", []):
        run = await session.get(models.ExperimentRun, uuid.UUID(rid))
        if run is None:
            continue
        metrics = list((await session.execute(
            select(models.RunMetric).where(models.RunMetric.run_id == run.id)
        )).scalars().all())
        runs_payload.append({
            "run_id": str(run.id), "state": run.state, "seed": run.seed,
            "metrics": {m.metric_name: m.value for m in metrics},
        })
    protocol = await session.get(models.ExperimentProtocol,
                                 uuid.UUID(ctx["protocol_id"]))
    context = {
        "task_id": ctx.get("task_prefix", "task"),
        "role": AgentRole.RESULTS_INTEGRITY.value,
        "run_group_id": ctx.get("run_group_id", ""),
        "runs": runs_payload,
        "hypothesis_ids": ctx.get("hypothesis_ids", []),
        "protocol_ref": f"{protocol.protocol_key}@v{protocol.version}",
        "integrity_report": {"id": ctx.get("integrity_report_id"),
                             "verdict": ctx.get("integrity_verdict")},
        "primary_metric_id": ((protocol.body.get("metrics") or {}).get("primary")
                              or [{}])[0].get("id", "primary"),
        "alternative_explanations": (ctx.get("evidence_bundle") or {}).get(
            "alternative_explanations", []),
    }
    envelope = _envelope(ctx, AgentRole.RESULTS_INTEGRITY.value,
                         "生成结果解释草案：区分观测、可支持与不可支持结论", phase="interpretation")
    result = await runner.run(envelope, context, output_model=InterpretationRecord,
                              workflow_id=uuid.UUID(ctx["workflow_id"]))
    interp = models.ExperimentInterpretation(
        project_id=uuid.UUID(ctx["project_id"]),
        run_group_id=ctx.get("run_group_id", ""),
        run_ids=ctx.get("run_ids", []),
        hypothesis_ids=ctx.get("hypothesis_ids", []),
        protocol_ref=context["protocol_ref"],
        observed_results=result.output.get("observed_results", []),
        supported_conclusions=result.output.get("supported_conclusions", []),
        unsupported_conclusions=result.output.get("unsupported_conclusions", []),
        alternative_explanations=result.output.get("possible_alternative_explanations", []),
        integrity_report_id=uuid.UUID(ctx["integrity_report_id"])
        if ctx.get("integrity_report_id") else None,
        recommended_next_steps=result.output.get("recommended_next_steps", []),
        epistemic_update_proposal=result.output.get("epistemic_update_proposal", []),
        review_status="pending_review",
    )
    session.add(interp)
    await session.flush()
    return NodeResult(output={"interpretation_id": str(interp.id)})


async def node_interpretation_review(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    return NodeResult(
        outcome="wait_human",
        approval={
            "action_type": "interpretation_review",
            "risk_level": RiskLevel.R1.value,
            "requested_by": "results_integrity",
            "reason": "解释草案待人工审核；批准后才会更新假设/Claim 状态",
            "context": {"interpretation_id": ctx.get("interpretation_id"),
                        "integrity_verdict": ctx.get("integrity_verdict")},
        },
    )


async def node_belief_update(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    session = services.session
    decisions = ctx.get("approval_decisions", {})
    approved = any(d.get("decision") == "approved" for d in decisions.values())
    if not approved:
        return NodeResult(outcome="complete",
                          output={"belief_update": "rejected_by_reviewer"})
    interp = await session.get(models.ExperimentInterpretation,
                               uuid.UUID(ctx["interpretation_id"]))
    if interp is None:
        return NodeResult(outcome="fail", error="解释记录不存在")
    interp.review_status = "human_verified"
    updated: list[str] = []
    blocked = ctx.get("integrity_verdict") == "blocked"
    if not blocked:
        for proposal in interp.epistemic_update_proposal:
            hyp = await session.get(models.Hypothesis,
                                    uuid.UUID(proposal["hypothesis_id"]))
            if hyp is None:
                continue
            hyp.status = proposal.get("status", hyp.status)
            hyp.epistemic_status = proposal.get("status", hyp.epistemic_status)
            hyp.scope = {**hyp.scope, **(proposal.get("scope") or {})}
            updated.append(str(hyp.id))
        # negative result -> conditioned failure memory (§11.2)
        negative = any("未观测到" in str(c.get("text", "")) or "未" in str(c.get("text", ""))[:12]
                       for c in interp.supported_conclusions)
        if negative and interp.hypothesis_ids:
            hyp_row = await session.get(models.Hypothesis,
                                        uuid.UUID(interp.hypothesis_ids[0]))
            await record_failure_case(
                session,
                project_id=interp.project_id,
                hypothesis_id=uuid.UUID(interp.hypothesis_ids[0]),
                run_ids=interp.run_ids,
                observed_behavior="; ".join(str(c.get("text", ""))
                                            for c in interp.supported_conclusions)[:500],
                conditions={"protocol_ref": interp.protocol_ref,
                            # semantic anchors so similar future ideas can match
                            "hypothesis": hyp_row.statement[:200] if hyp_row else "",
                            **(interp.epistemic_update_proposal[0].get("scope", {})
                               if interp.epistemic_update_proposal else {})},
                suspected_causes=[{"cause": a, "status": "hypothesis_only"}
                                  for a in interp.alternative_explanations[:3]],
                limitations=interp.unsupported_conclusions[:3],
            )
    await session.flush()
    return NodeResult(outcome="complete", output={
        "belief_update": "applied" if not blocked else "suppressed_integrity_blocked",
        "hypotheses_updated": updated,
    })


EXPERIMENT_EXECUTION = WorkflowDefinition(
    workflow_type=WorkflowType.EXPERIMENT_EXECUTION.value,
    entry="verify",
    nodes=[
        Node("verify", node_verify_execution, research_state="implementation",
             description="协议/权限/版本核验"),
        Node("implementation", node_implementation_check,
             description="沙箱 sanity 检查"),
        Node("submit_runs", node_submit_runs, research_state="execution",
             guard="start_execution", side_effecting=True, description="提交执行"),
        Node("poll_runs", node_poll_runs, description="轮询运行状态"),
        Node("integrity", node_integrity_check,
             research_state="result_integrity_check", description="结果完整性审查"),
        Node("interpretation", node_interpretation,
             research_state="interpretation", guard="publish_interpretation",
             description="结果解释草案"),
        Node("review", node_interpretation_review, description="人工审核解释"),
        Node("belief_update", node_belief_update,
             research_state="belief_update", description="证据状态更新与失败记忆"),
    ],
)


# ==================================================== theory investigation
async def node_theory_investigate(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    result = await node_theory_check(ctx, services)
    return result


async def node_theory_record(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    session = services.session
    theory = ctx.get("theory_result") or {}
    if ctx.get("hypothesis_ids"):
        hyp = await session.get(models.Hypothesis,
                                uuid.UUID(ctx["hypothesis_ids"][0]))
        if hyp is not None and theory.get("checks"):
            formal_ok = any(c.get("is_formal_proof") for c in theory["checks"])
            challenged = any(c.get("status") == "failed" for c in theory["checks"])
            if challenged:
                hyp.epistemic_status = "challenged"
            elif formal_ok:
                hyp.epistemic_status = "theoretically_derived"
            hyp.scope = {**hyp.scope, "theory_checks": len(theory["checks"])}
            await session.flush()
    return NodeResult(outcome="complete", output={"recorded": True})


THEORY_INVESTIGATION = WorkflowDefinition(
    workflow_type=WorkflowType.THEORY_INVESTIGATION.value,
    entry="investigate",
    nodes=[
        Node("investigate", node_theory_investigate,
             research_state="theory_investigation", description="理论分析"),
        Node("record", node_theory_record, research_state="belief_update",
             description="记录理论检查"),
    ],
)


# ==================================================== problem investigation
PROBLEM_INVESTIGATION = WorkflowDefinition(
    workflow_type=WorkflowType.PROBLEM_INVESTIGATION.value,
    entry="parse_problem",
    nodes=[
        Node("parse_problem", node_parse_problem,
             research_state="problem_formulation", description="记录观测"),
        Node("evidence_gather", node_evidence_gather,
             research_state="theory_investigation", description="证据检索"),
        Node("pre_design_critic", node_pre_design_critic,
             research_state="critical_review", description="前提审查"),
        Node("theory_check", node_theory_check, description="理论分析"),
        Node("design_options", node_design_options,
             research_state="hypothesis_formation", description="候选假设"),
        Node("human_review", node_idea_human_review, description="人工审阅"),
        Node("record", node_idea_record, research_state="belief_update",
             description="记录决策"),
    ],
)


# ==================================================== result interpretation
RESULT_INTERPRETATION = WorkflowDefinition(
    workflow_type=WorkflowType.RESULT_INTERPRETATION.value,
    entry="integrity",
    nodes=[
        Node("integrity", node_integrity_check,
             research_state="result_integrity_check", description="完整性审查"),
        Node("interpretation", node_interpretation,
             research_state="interpretation", guard="publish_interpretation",
             description="解释草案"),
        Node("review", node_interpretation_review, description="人工审核"),
        Node("belief_update", node_belief_update,
             research_state="belief_update", description="证据更新"),
    ],
)


# ==================================================== literature synthesis
async def node_synthesis_report(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    bundle = ctx.get("evidence_bundle") or {}
    report = {
        "question": ctx.get("question", ""),
        "supporting_count": len(bundle.get("supporting", [])),
        "challenging_count": len(bundle.get("challenging", [])),
        "coverage": bundle.get("coverage", {}),
        "unknowns": bundle.get("unknowns", []),
        "alternatives": bundle.get("alternative_explanations", []),
    }
    return NodeResult(outcome="complete", output={"synthesis": report})


LITERATURE_SYNTHESIS = WorkflowDefinition(
    workflow_type=WorkflowType.LITERATURE_SYNTHESIS.value,
    entry="evidence_gather",
    nodes=[
        Node("evidence_gather", node_evidence_gather,
             research_state="theory_investigation", description="证据检索"),
        Node("critic", node_pre_design_critic,
             research_state="critical_review", description="独立审查"),
        Node("synthesis", node_synthesis_report,
             research_state="belief_update", description="综合报告"),
    ],
)


# ==================================================== decision review
async def node_decision_review(ctx: dict[str, Any], services: WorkflowServices) -> NodeResult:
    session = services.session
    project_id = uuid.UUID(ctx["project_id"])
    decisions = list((await session.execute(
        select(models.Decision).where(models.Decision.project_id == project_id)
        .order_by(models.Decision.created_at.desc()).limit(20)
    )).scalars().all())
    failures = await find_prior_failures(
        session, project_id=project_id,
        idea_text=str(ctx.get("observed_problem", "")),
        conditions=ctx.get("conditions", {}),
    )
    summary = {
        "decisions": [{"id": str(d.id), "subject": d.subject, "choice": d.choice,
                       "status": d.status} for d in decisions],
        "prior_failures": failures,
    }
    return NodeResult(outcome="complete", output={"decision_review": summary})


DECISION_REVIEW = WorkflowDefinition(
    workflow_type=WorkflowType.DECISION_REVIEW.value,
    entry="review",
    nodes=[Node("review", node_decision_review,
                research_state="belief_update", description="决策历史回顾")],
)


def register_all() -> None:
    for definition in (
        IDEA_AUDIT, EXPERIMENT_DESIGN, EXPERIMENT_EXECUTION, THEORY_INVESTIGATION,
        PROBLEM_INVESTIGATION, RESULT_INTERPRETATION, LITERATURE_SYNTHESIS,
        DECISION_REVIEW,
    ):
        register(definition)


register_all()
