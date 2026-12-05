"""ResearchOS MCP server — the plugin interface for host agents (FR-027, ADR-09).

Every tool call goes through the same application service (appsvc) with the
same role checks, tenant scoping, research gates and audit as everything else.
Hosts cannot bypass protocol approval, evidence validation or the blind-audit
protocol by calling tools directly.

Auth: stdio transport defaults to local single-user trust
(RESEARCHOS_LOCAL_MODE=1, the default); set RESEARCHOS_LOCAL_MODE=0 and pass
api_key per call for shared/SSE deployments.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from appsvc import ResearchOS, auth_from_api_key, bootstrap_local
from appsvc.host_audit import HostAuditSessions
from domain.db import get_session_factory
from domain.errors import ResearchOSError
from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "researchos",
    instructions=(
        "ResearchOS：科研工作台的证据、记忆与门禁层。"
        "推荐流程：save_research_contract 确立问题 -> begin_idea_audit 做双阶段盲审"
        "（预审必须在不含拟议方法的上下文中完成，最好派发给独立子代理）-> "
        "propose_experiment_protocol -> approve_protocol（转述给用户确认）-> "
        "request_experiment_execution -> get_run_results。"
        "所有科学结论必须引用工具返回的 evidence_id；证据不足时明确说不确定。"
    ),
)


def _local_mode() -> bool:
    return os.environ.get("RESEARCHOS_LOCAL_MODE", "1") != "0"


async def _svc(api_key: str = ""):
    """(session, ResearchOS) — caller closes the session."""
    factory = get_session_factory()
    session = factory()
    if _local_mode():
        auth = await bootstrap_local(session)
    else:
        if not api_key:
            await session.close()
            from domain.errors import NotAuthorizedError

            raise NotAuthorizedError("非本地模式需要 api_key 参数")
        auth = await auth_from_api_key(session, api_key)
    return session, ResearchOS(session, auth)


def _err(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, ResearchOSError):
        return exc.to_payload()
    return {"error": {"code": "INTERNAL_ERROR", "message": str(exc)[:300],
                      "recoverable": False, "details": {}}}


def tool(fn):
    """Wrap: session lifecycle + uniform error contract.

    The exposed MCP signature drops the injected (svc, session) params.
    """
    import functools
    import inspect

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        session, svc = await _svc(kwargs.pop("api_key", "") or "")
        try:
            result = await fn(svc, session, *args, **kwargs)
            await session.commit()
            return result
        except Exception as exc:
            await session.rollback()
            return _err(exc)
        finally:
            await session.close()

    sig = inspect.signature(fn)
    wrapper.__signature__ = sig.replace(parameters=[  # type: ignore[attr-defined]
        p for p in sig.parameters.values() if p.name not in ("svc", "session")
    ])
    return wrapper


# --------------------------------------------------------------- evidence
@mcp.tool()
@tool
async def search_research_evidence(svc, session, query: str,
                                   project_id: str = "", limit: int = 10) -> dict:
    """混合检索本地科研证据（论文 span/主张/历史失败），返回 EvidenceBundle。
    supporting/challenging 均带可定位出处；coverage 声明检索范围与缺口。"""
    return await svc.search_evidence(query, project_id=project_id or None,
                                     limit=min(limit, 25))


@mcp.tool()
@tool
async def get_paper_method_card(svc, session, paper_id: str) -> dict:
    """论文方法卡片：问题/贡献/前提/机制/局限，全部带 span 出处与审核状态。"""
    return await svc.paper_detail(paper_id)


@mcp.tool()
@tool
async def import_paper_pdf(svc, session, path: str, title: str = "",
                           doi: str = "", arxiv_id: str = "",
                           authors: str = "", year: int = 0) -> dict:
    """导入本地 PDF（绝对路径）并执行解析→span→知识抽取→索引全流程。"""
    p = Path(path)
    if not p.is_file():
        return {"error": {"code": "NOT_FOUND", "message": f"文件不存在: {path}",
                          "recoverable": True, "details": {}}}
    metadata = None
    if title or doi or arxiv_id:
        metadata = {"title": title or p.stem, "doi": doi or None,
                    "arxiv_id": arxiv_id or None,
                    "authors": [a.strip() for a in authors.split(",") if a.strip()],
                    "year": year or None}
    return await svc.import_pdf(p.read_bytes(), p.name, metadata)


@mcp.tool()
@tool
async def find_prior_failures(svc, session, project_id: str, idea: str,
                              conditions_json: str = "") -> dict:
    """检索历史失败案例（条件化记忆）。再次尝试前必须说明：新增证据、
    改变的条件或不同的机制——过去失败不自动禁止重试。"""
    conditions = json.loads(conditions_json) if conditions_json else {}
    matches = await svc.find_prior_failures(project_id, idea, conditions)
    return {"matches": matches}


# ------------------------------------------------------------- contracts
@mcp.tool()
@tool
async def get_research_contract(svc, session, project_id: str) -> dict:
    """当前批准的 Research Contract（问题/目标/约束/停止条件）。"""
    contracts = await svc.list_contracts(project_id)
    approved = next((c for c in contracts if c["approval_status"] == "approved"), None)
    return {"contract": approved, "all_versions": [
        {"id": c["id"], "version": c["version"],
         "status": c["approval_status"]} for c in contracts]}


@mcp.tool()
@tool
async def save_research_contract(svc, session, project_id: str, title: str,
                                 problem_statement: str = "",
                                 objectives: str = "", constraints_json: str = "",
                                 stop_conditions: str = "",
                                 approve: bool = False,
                                 user_confirmation: str = "") -> dict:
    """起草新版本 Contract；approve=true 时需转述用户确认原文
    （user_confirmation），批准即冻结版本。"""
    contract = await svc.create_contract(
        project_id, title=title, problem_statement=problem_statement,
        objectives=[o for o in objectives.split("\n") if o.strip()],
        constraints=json.loads(constraints_json) if constraints_json else {},
        stop_or_pivot_conditions=[s for s in stop_conditions.split("\n")
                                  if s.strip()])
    if approve:
        if not user_confirmation.strip():
            return {"contract": contract,
                    "error": {"code": "CONFIRMATION_REQUIRED",
                              "message": "批准需要 user_confirmation（用户原话）",
                              "recoverable": True, "details": {}}}
        contract = await svc.approve_contract(contract["id"])
    return {"contract": contract}


@mcp.tool()
@tool
async def list_projects(svc, session) -> dict:
    """列出研究项目。"""
    return {"projects": await svc.list_projects()}


@mcp.tool()
@tool
async def create_project(svc, session, title: str, description: str = "") -> dict:
    """创建研究项目（自动带 main 分支）。"""
    return await svc.create_project(title, description)


# ------------------------------------------------- two-phase blind audit
@mcp.tool()
@tool
async def begin_idea_audit(svc, session, project_id: str, observed_problem: str,
                           proposed_method: str = "",
                           measurement_json: str = "",
                           conditions_json: str = "") -> dict:
    """阶段 1：独立前提审查（盲）。返回 blind_context + 12 项检查清单 + 输出
    schema。拟议方法被服务端扣留，本阶段不可见——请在【不包含拟议方法的新
    上下文/子代理】中完成预审，然后调用 submit_pre_audit。"""
    sessions = HostAuditSessions(session, svc.auth)
    return await sessions.begin(
        project_id, observed_problem,
        proposed_method=proposed_method or None,
        measurement=json.loads(measurement_json) if measurement_json else None,
        conditions=json.loads(conditions_json) if conditions_json else None)


@mcp.tool()
@tool
async def submit_pre_audit(svc, session, session_id: str,
                           audit_json: str) -> dict:
    """阶段 2：提交预审结果（PremiseAudit JSON）。schema 与证据引用在服务端
    校验（无效引用被剥离并记录违规）。若有拟议方法，此调用后才揭示并进入后审。"""
    sessions = HostAuditSessions(session, svc.auth)
    return await sessions.submit_pre(session_id, json.loads(audit_json))


@mcp.tool()
@tool
async def submit_post_audit(svc, session, session_id: str, audit_json: str,
                            hypotheses_json: str = "") -> dict:
    """阶段 3：提交后审（机制匹配/额外假设/竞争解释）。hypotheses_json 为可选
    候选假设数组 [{statement, assumptions[], predictions[],
    falsification_criteria[]}]，将以 pending_review 草稿入库。"""
    sessions = HostAuditSessions(session, svc.auth)
    hyps = json.loads(hypotheses_json) if hypotheses_json else None
    return await sessions.submit_post(session_id, json.loads(audit_json), hyps)


# ------------------------------------------------------------- execution
@mcp.tool()
@tool
async def propose_experiment_protocol(svc, session, project_id: str,
                                      body_json: str,
                                      hypothesis_ids: str = "") -> dict:
    """起草实验协议（body 遵循 ProtocolBody schema：predictions/variables/
    datasets/metrics(primary 必须有)/reproducibility(seeds)/resource_limits/
    analysis_plan/prohibited_changes/command_template）。"""
    return await svc.create_protocol(
        project_id, json.loads(body_json),
        hypothesis_ids=[h for h in hypothesis_ids.split(",") if h] or None)


@mcp.tool()
@tool
async def approve_protocol(svc, session, protocol_id: str,
                           user_confirmation: str) -> dict:
    """批准协议（版本冻结）。必须转述用户确认原文；批准后可申请执行。"""
    if not user_confirmation.strip():
        return {"error": {"code": "CONFIRMATION_REQUIRED",
                          "message": "需要 user_confirmation（用户原话）",
                          "recoverable": True, "details": {}}}
    return await svc.approve_protocol(protocol_id)


@mcp.tool()
@tool
async def request_experiment_execution(svc, session, protocol_id: str,
                                       version: int, working_directory: str,
                                       command_json: str = "", seeds: str = "",
                                       backend: str = "local",
                                       run_config_json: str = "",
                                       user_confirmation: str = "") -> dict:
    """对已批准协议发起真实执行（本地沙箱）。未批准 -> PROTOCOL_APPROVAL_REQUIRED。
    远程后端(ssh/slurm)只返回审批请求（R3）。seeds 逗号分隔；命令中 {seed} 会被替换。"""
    if backend in ("ssh", "slurm"):
        return {"status": "approval_requested",
                "note": "远程执行需 R3 审批；请用户在 CLI 运行 "
                        "`researchos approve` 完成授权后重试"}
    if not user_confirmation.strip():
        return {"error": {"code": "CONFIRMATION_REQUIRED",
                          "message": "执行需要 user_confirmation（用户原话）",
                          "recoverable": True, "details": {}}}
    protocol = await svc.get_protocol(protocol_id)
    if protocol["status"] != "approved":
        return {"status": "protocol_approval_required",
                "code": "PROTOCOL_APPROVAL_REQUIRED",
                "protocol_status": protocol["status"],
                "note": "协议未批准；先 approve_protocol"}
    seed_list = [int(s) for s in seeds.split(",") if s.strip()] or None
    command = json.loads(command_json) if command_json else None
    ref = await svc.start_execution(
        protocol["project_id"], protocol_id, version,
        working_directory=working_directory, command=command,
        backend=backend, seeds=seed_list,
        run_config=json.loads(run_config_json) if run_config_json else {},
        hypothesis_ids=protocol["hypothesis_ids"])
    return {**ref, "note": "用 get_run_results 轮询运行；工作流在解释审核处等待人工"}


@mcp.tool()
@tool
async def get_run_results(svc, session, run_id: str) -> dict:
    """运行状态 + 全部指标（含 split/primary 标记）+ 完整性报告。"""
    run = await svc.refresh_run(run_id)
    metrics = await svc.run_metrics(run_id)
    artifacts = await svc.run_artifacts(run_id)
    return {"run": run, "metrics": metrics,
            "artifacts": [{"name": a["metadata"].get("original_name"),
                           "sha256": a["content_hash"][:16]} for a in artifacts]}


@mcp.tool()
@tool
async def get_experiment_history(svc, session, project_id: str) -> dict:
    """项目全部运行历史（run/seed/后端/状态）。"""
    return {"runs": await svc.list_runs(project_id)}


@mcp.tool()
@tool
async def run_integrity_check(svc, session, run_id: str) -> dict:
    """对 run 所在组执行 8 项完整性检查（协议版本/指标漂移/测试集泄漏/种子
    覆盖/事后选择等）；verdict=blocked 时结论不得升级。"""
    return await svc.integrity_check(run_id)


# --------------------------------------------------- approvals & timeline
@mcp.tool()
@tool
async def list_pending_approvals(svc, session, project_id: str = "") -> dict:
    """待审批列表（含风险等级/理由/成本估计）。请把内容转述给用户。"""
    return {"approvals": await svc.list_approvals(
        project_id=project_id or None)}


@mcp.tool()
@tool
async def decide_approval(svc, session, approval_id: str, decision: str,
                          user_confirmation: str, note: str = "") -> dict:
    """批准/拒绝审批。user_confirmation 必须为用户原话；R4 默认拒绝；
    过期审批不能授权。决定会自动恢复/阻断关联工作流。"""
    if not user_confirmation.strip():
        return {"error": {"code": "CONFIRMATION_REQUIRED",
                          "message": "需要 user_confirmation（用户原话）",
                          "recoverable": True, "details": {}}}
    return await svc.decide_approval(approval_id, decision, note=note,
                                     user_confirmation=user_confirmation)


@mcp.tool()
@tool
async def record_research_decision(svc, session, project_id: str, subject: str,
                                   choice: str, rationale: str = "",
                                   evidence_refs: str = "",
                                   revisit_conditions: str = "") -> dict:
    """记录研究决策（依据/被否选项/复议条件），进入时间线可被未来检索。"""
    return await svc.create_decision(
        project_id, subject=subject, choice=choice, rationale=rationale,
        evidence_refs=[e for e in evidence_refs.split(",") if e] or None,
        conditions_to_revisit=[c for c in revisit_conditions.split("\n")
                               if c.strip()] or None)


@mcp.tool()
@tool
async def get_research_timeline(svc, session, project_id: str,
                                limit: int = 50) -> dict:
    """研究时间线：工作流事件 + 决策/审批/分支等领域动作。"""
    return {"events": await svc.timeline(project_id, limit=min(limit, 200))}


@mcp.tool()
@tool
async def get_hypothesis_context(svc, session, hypothesis_id: str) -> dict:
    """假设详情：陈述/前提/预测/证伪标准/认识状态/范围。"""
    import uuid as _uuid

    from domain import models

    hyp = await session.get(models.Hypothesis, _uuid.UUID(hypothesis_id))
    if hyp is None:
        return {"error": {"code": "NOT_FOUND", "message": "假设不存在",
                          "recoverable": False, "details": {}}}
    await svc._project(hyp.project_id)
    return {"id": str(hyp.id), "statement": hyp.statement, "status": hyp.status,
            "epistemic_status": hyp.epistemic_status, "scope": hyp.scope,
            "assumptions": hyp.assumptions, "predictions": hyp.predictions,
            "falsification_criteria": hyp.falsification_criteria}


@mcp.tool()
@tool
async def resume_workflow(svc, session, workflow_id: str) -> dict:
    """恢复/推进工作流（幂等：不会重复提交执行作业）。"""
    return await svc.resume_workflow(workflow_id)


def main() -> None:
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    mcp.run(transport="stdio" if transport == "stdio" else "sse")


if __name__ == "__main__":
    main()
