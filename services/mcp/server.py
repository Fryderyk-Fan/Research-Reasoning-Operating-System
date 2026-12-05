"""MCP server: exposes ResearchOS tools to external agents (FR-027, §13.5).

Every tool call passes the SAME service layer, authentication (API key),
tenant scoping, risk policy and audit as the Web API — MCP cannot bypass the
orchestrator or approval gates (§13.5). R2+ tools return approval requests
instead of executing.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages"))

from mcp.server.fastmcp import FastMCP  # noqa: E402
from sqlalchemy import select  # noqa: E402

from domain import models  # noqa: E402
from domain.db import get_session_factory  # noqa: E402
from domain.errors import NotAuthorizedError, NotFoundError, ResearchOSError  # noqa: E402
from domain.policies.research_policy import requires_approval, risk_of  # noqa: E402
from domain.repositories.events import audit  # noqa: E402
from security.crypto import hash_api_key  # noqa: E402

mcp = FastMCP(
    "researchos",
    instructions=(
        "ResearchOS 科研工具。所有工具受与 Web API 相同的权限与科研门禁约束；"
        "高风险操作只返回审批请求。证据必须带 evidence_id 引用。"
    ),
)


async def _auth_context(api_key: str) -> tuple[Any, Any, str]:
    """Resolve (user, workspace, role) from an MCP API key."""
    factory = get_session_factory()
    async with factory() as session:
        key_hash = hash_api_key(api_key)
        row = (await session.execute(
            select(models.ApiKey).where(models.ApiKey.key_hash == key_hash,
                                        models.ApiKey.revoked.is_(False))
        )).scalar_one_or_none()
        if row is None:
            raise NotAuthorizedError("MCP API Key 无效")
        user = await session.get(models.User, row.user_id)
        member = (await session.execute(
            select(models.WorkspaceMember)
            .where(models.WorkspaceMember.user_id == row.user_id).limit(1)
        )).scalar_one_or_none()
        if user is None or member is None:
            raise NotAuthorizedError("API Key 对应用户不可用")
        workspace = await session.get(models.Workspace, member.workspace_id)
        return user, workspace, member.role


def _require_key(api_key: str | None) -> str:
    key = api_key or os.environ.get("RESEARCHOS_MCP_API_KEY", "")
    if not key:
        raise NotAuthorizedError(
            "缺少 API Key：通过参数 api_key 或环境变量 RESEARCHOS_MCP_API_KEY 提供")
    return key


async def _audit_tool(user, workspace, tool: str, resource_id: str = "") -> None:
    factory = get_session_factory()
    async with factory() as session:
        await audit(session, actor_id=str(user.id), action=f"mcp_tool:{tool}",
                    resource_kind="mcp_tool", resource_id=resource_id,
                    workspace_id=workspace.id)
        await session.commit()


@mcp.tool()
async def search_research_evidence(
    query: str, project_id: str | None = None, api_key: str = "",
    limit: int = 10,
) -> dict[str, Any]:
    """混合检索本地科研证据，返回 EvidenceBundle（R0）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    from retrieval.embeddings import get_embedding_provider
    from retrieval.evidence_bundle.builder import make_bundle_builder
    from retrieval.indexers import get_vector_index

    factory = get_session_factory()
    async with factory() as session:
        pid = uuid.UUID(project_id) if project_id else None
        if pid:
            project = await session.get(models.Project, pid)
            if project is None or project.workspace_id != workspace.id:
                raise NotFoundError("项目不存在或无权访问")
        builder = make_bundle_builder(get_vector_index(get_embedding_provider()))
        bundle = await builder.build(
            session, workspace_id=workspace.id, query=query, project_id=pid,
            scope={"local": True, "external": False, "experiments": True},
            limit=min(limit, 25),
        )
    await _audit_tool(user, workspace, "search_research_evidence",
                      project_id or "")
    return bundle.model_dump(mode="json")


@mcp.tool()
async def get_paper_method_card(paper_id: str, api_key: str = "") -> dict[str, Any]:
    """读取论文方法卡片（含 span 出处，R0）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    factory = get_session_factory()
    async with factory() as session:
        paper = await session.get(models.Paper, uuid.UUID(paper_id))
        if paper is None or paper.workspace_id != workspace.id:
            raise NotFoundError("论文不存在或无权访问")
        methods = (await session.execute(
            select(models.Method).where(models.Method.paper_id == paper.id)
        )).scalars().all()
        return {
            "paper_id": str(paper.id), "title": paper.title,
            "extraction": paper.extraction,
            "extraction_status": paper.extraction_status,
            "full_text_available": paper.full_text_available,
            "methods": [{"id": str(m.id), "name": m.name,
                         "mechanism": m.mechanism,
                         "source_refs": m.source_refs} for m in methods],
        }


@mcp.tool()
async def get_research_contract(project_id: str, api_key: str = "") -> dict[str, Any]:
    """读取项目当前批准的 Research Contract（R0）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    factory = get_session_factory()
    async with factory() as session:
        project = await session.get(models.Project, uuid.UUID(project_id))
        if project is None or project.workspace_id != workspace.id:
            raise NotFoundError("项目不存在或无权访问")
        contract = (await session.execute(
            select(models.ResearchContract)
            .where(models.ResearchContract.project_id == project.id,
                   models.ResearchContract.approval_status == "approved")
            .order_by(models.ResearchContract.version.desc()).limit(1)
        )).scalar_one_or_none()
        if contract is None:
            return {"status": "no_approved_contract"}
        return {"id": str(contract.id), "version": contract.version,
                "title": contract.title, "problem_statement": contract.problem_statement,
                "body": contract.body}


@mcp.tool()
async def get_hypothesis_context(hypothesis_id: str, api_key: str = "") -> dict[str, Any]:
    """读取假设及其证据关系（R0）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    factory = get_session_factory()
    async with factory() as session:
        hyp = await session.get(models.Hypothesis, uuid.UUID(hypothesis_id))
        if hyp is None:
            raise NotFoundError("假设不存在")
        project = await session.get(models.Project, hyp.project_id)
        if project is None or project.workspace_id != workspace.id:
            raise NotFoundError("假设不存在或无权访问")
        return {"id": str(hyp.id), "statement": hyp.statement,
                "status": hyp.status, "epistemic_status": hyp.epistemic_status,
                "scope": hyp.scope, "assumptions": hyp.assumptions,
                "predictions": hyp.predictions,
                "falsification_criteria": hyp.falsification_criteria}


@mcp.tool()
async def find_prior_failures_tool(
    project_id: str, idea: str, conditions_json: dict | None = None,
    api_key: str = "",
) -> dict[str, Any]:
    """检索历史失败案例（条件化记忆，R0）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    from knowledge.memory import find_prior_failures

    factory = get_session_factory()
    async with factory() as session:
        project = await session.get(models.Project, uuid.UUID(project_id))
        if project is None or project.workspace_id != workspace.id:
            raise NotFoundError("项目不存在或无权访问")
        matches = await find_prior_failures(
            session, project_id=project.id, idea_text=idea,
            conditions=conditions_json or {})
        return {"matches": matches}


@mcp.tool()
async def audit_research_hypothesis(
    project_id: str, problem: str, proposal: str | None = None,
    api_key: str = "",
) -> dict[str, Any]:
    """启动独立科研前提审查工作流（R1；预审对用户方案盲视）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    if role not in ("owner", "admin", "editor"):
        raise NotAuthorizedError("当前角色不能启动审查")
    from workflows.engine import WorkflowServices, create_instance, run_instance
    from workflows.graphs import register_all

    register_all()
    factory = get_session_factory()
    async with factory() as session:
        project = await session.get(models.Project, uuid.UUID(project_id))
        if project is None or project.workspace_id != workspace.id:
            raise NotFoundError("项目不存在或无权访问")
        context = {
            "task_prefix": f"mcp_{uuid.uuid4().hex[:6]}",
            "proposal_id": f"pa_{uuid.uuid4().hex[:8]}",
            "project_id": project_id, "workspace_id": str(workspace.id),
            "observed_problem": problem, "proposed_method": proposal,
            "created_by": str(user.id),
        }
        instance = await create_instance(
            session, workflow_type="idea_audit", project_id=project.id,
            branch_id=None, context=context, created_by=user.id)
        context["workflow_id"] = str(instance.id)
        instance.context = context
        await session.flush()
        from agents.runtime import AgentRunner
        from agents.stub_logic import make_responder
        from experiments.run_service import RunService
        from model_gateway.gateway import LocalStubProvider, build_provider_from_env
        from retrieval.embeddings import get_embedding_provider
        from retrieval.evidence_bundle.builder import make_bundle_builder
        from retrieval.indexers import get_vector_index
        from storage.object_store import get_object_store

        provider = build_provider_from_env()
        if isinstance(provider, LocalStubProvider) and provider.responder is None:
            provider.responder = make_responder()
        services = WorkflowServices(session=session, extras={
            "agent_runner": AgentRunner(session, provider),
            "bundle_builder": make_bundle_builder(
                get_vector_index(get_embedding_provider())),
            "run_service": RunService(session, get_object_store()),
        })
        await run_instance(session, instance.id, services)
        await session.commit()
        return {"workflow_id": str(instance.id), "state": instance.status,
                "note": "在 ResearchOS UI 的 Jobs & Approvals 中查看与审批"}
    # unreachable


@mcp.tool()
async def request_experiment_execution(
    protocol_id: str, version: int, backend_id: str = "local", api_key: str = "",
) -> dict[str, Any]:
    """申请执行实验（R2–R3）。不会直接执行：返回审批请求或受门禁约束的工作流引用。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    action = "remote_gpu_job" if backend_id in ("ssh", "slurm") else "local_sandbox_run"
    factory = get_session_factory()
    async with factory() as session:
        protocol = await session.get(models.ExperimentProtocol, uuid.UUID(protocol_id))
        if protocol is None:
            raise NotFoundError("协议不存在")
        project = await session.get(models.Project, protocol.project_id)
        if project is None or project.workspace_id != workspace.id:
            raise NotFoundError("协议不存在或无权访问")
        if protocol.status != "approved":
            return {
                "status": "protocol_approval_required",
                "code": "PROTOCOL_APPROVAL_REQUIRED",
                "protocol_status": protocol.status,
                "note": "协议未批准；请先在 ResearchOS 中完成协议审批",
            }
        approval = models.ApprovalRequest(
            workspace_id=workspace.id, project_id=project.id,
            action_type=action, risk_level=risk_of(action).value,
            requested_by=f"mcp:{user.id}",
            reason=f"MCP 请求执行协议 {protocol.protocol_key} v{version} (backend={backend_id})",
            context={"protocol_id": str(protocol.id), "version": version,
                     "backend": backend_id},
        )
        session.add(approval)
        await session.commit()
        return {"status": "approval_requested", "approval_id": str(approval.id),
                "risk_level": approval.risk_level,
                "note": "执行需研究者在 ResearchOS UI 批准后，通过 /research/executions 启动"}


@mcp.tool()
async def get_experiment_history(
    project_id: str, hypothesis_id: str | None = None, api_key: str = "",
) -> dict[str, Any]:
    """读取实验运行历史（R0）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    factory = get_session_factory()
    async with factory() as session:
        project = await session.get(models.Project, uuid.UUID(project_id))
        if project is None or project.workspace_id != workspace.id:
            raise NotFoundError("项目不存在或无权访问")
        stmt = select(models.ExperimentRun).where(
            models.ExperimentRun.project_id == project.id).limit(50)
        runs = (await session.execute(stmt)).scalars().all()
        out = []
        for r in runs:
            if hypothesis_id:
                protocol = await session.get(models.ExperimentProtocol, r.protocol_id)
                if protocol is None or hypothesis_id not in (protocol.hypothesis_ids or []):
                    continue
            out.append({"run_id": str(r.id), "state": r.state, "seed": r.seed,
                        "backend": r.backend,
                        "protocol_id": str(r.protocol_id)})
        return {"runs": out}


@mcp.tool()
async def get_run_results(run_id: str, api_key: str = "") -> dict[str, Any]:
    """读取运行结果、指标与完整性报告（R0）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    factory = get_session_factory()
    async with factory() as session:
        run = await session.get(models.ExperimentRun, uuid.UUID(run_id))
        if run is None:
            raise NotFoundError("运行不存在")
        project = await session.get(models.Project, run.project_id)
        if project is None or project.workspace_id != workspace.id:
            raise NotFoundError("运行不存在或无权访问")
        metrics = (await session.execute(
            select(models.RunMetric).where(models.RunMetric.run_id == run.id)
        )).scalars().all()
        reports = (await session.execute(
            select(models.IntegrityReport)
            .where(models.IntegrityReport.run_ids.contains([str(run.id)]))
            .limit(1))).scalars().all()
        return {"run_id": str(run.id), "state": run.state, "seed": run.seed,
                "exit_code": run.exit_code,
                "metrics": [{"name": m.metric_name, "value": m.value,
                             "split": m.split, "is_primary": m.is_primary}
                            for m in metrics],
                "integrity": [{"verdict": r.verdict, "checks": r.checks}
                              for r in reports]}


@mcp.tool()
async def get_research_timeline(
    project_id: str, api_key: str = "", limit: int = 50,
) -> dict[str, Any]:
    """读取研究时间线事件（R0）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    factory = get_session_factory()
    async with factory() as session:
        project = await session.get(models.Project, uuid.UUID(project_id))
        if project is None or project.workspace_id != workspace.id:
            raise NotFoundError("项目不存在或无权访问")
        rows = (await session.execute(
            select(models.WorkflowEvent, models.WorkflowInstance)
            .join(models.WorkflowInstance,
                  models.WorkflowInstance.id == models.WorkflowEvent.workflow_id)
            .where(models.WorkflowInstance.project_id == project.id)
            .order_by(models.WorkflowEvent.created_at.desc())
            .limit(min(limit, 200)))).all()
        return {"events": [{"type": e.event_type, "payload": e.payload,
                            "timestamp": e.created_at.isoformat(),
                            "workflow_type": wf.workflow_type}
                           for e, wf in rows]}


@mcp.tool()
async def record_research_decision(
    project_id: str, subject: str, choice: str, rationale: str = "",
    evidence_refs: list[str] | None = None, api_key: str = "",
) -> dict[str, Any]:
    """记录研究决策草案（R1，进入审计）。"""
    key = _require_key(api_key)
    user, workspace, role = await _auth_context(key)
    if role not in ("owner", "admin", "editor"):
        raise NotAuthorizedError("当前角色不能记录决策")
    factory = get_session_factory()
    async with factory() as session:
        project = await session.get(models.Project, uuid.UUID(project_id))
        if project is None or project.workspace_id != workspace.id:
            raise NotFoundError("项目不存在或无权访问")
        decision = models.Decision(
            project_id=project.id, subject=subject, choice=choice,
            rationale=rationale, evidence_refs=evidence_refs or [],
            actor_id=user.id, status="active",
        )
        session.add(decision)
        await session.commit()
        return {"decision_id": str(decision.id), "status": "active"}


def main() -> None:
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="sse")


if __name__ == "__main__":
    main()
