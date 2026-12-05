"""End-to-end acceptance scenarios (spec §19.5) through the service facade.

AC-01/02/04/05/09 are covered in integration/contract suites; this file covers
the remaining full-loop scenarios with the real stack.
"""
from __future__ import annotations

import sys

from tests.integration.test_experiments import (
    REPO,
    protocol_body,
    wait_runs_terminal,
)


async def _approve_and_run(svc, project_id, hypothesis_ids, seeds=(11, 23, 37)):
    body = protocol_body()
    body["hypotheses"] = hypothesis_ids
    protocol = await svc.create_protocol(project_id, body,
                                         hypothesis_ids=hypothesis_ids)
    await svc.approve_protocol(protocol["id"])
    ref = await svc.start_execution(
        project_id, protocol["id"], protocol["version"],
        working_directory=str(REPO),
        command=[sys.executable, "experiment.py", "--seed", "{seed}"],
        seeds=list(seeds), hypothesis_ids=hypothesis_ids,
        run_config={"splits": {"test": "test-v1"}, "code_commit": "fixture",
                    "is_baseline": True},
        run_timeout=120)
    await wait_runs_terminal(svc, project_id)
    snapshot = await svc.resume_workflow(ref["workflow_id"])
    assert snapshot["state"] == "waiting_for_human", snapshot
    wf = await svc.get_workflow(ref["workflow_id"])
    result = await svc.decide_approval(wf["waiting_approval_id"], "approve",
                                       note="e2e")
    assert result["workflow"]["state"] == "completed"
    return protocol


class TestAC03ContractToProtocol:
    async def test_contract_hypothesis_protocol_chain(self, svc, project):
        pid = project["id"]
        contract = await svc.create_contract(
            pid, title="跨尺度失配", problem_statement="观测到跨尺度统计差异",
            objectives=["区分竞争机制"], constraints={"compute_budget_gpu_hours": 0},
            primary_success_criteria=["可区分的机制证据"],
            stop_or_pivot_conditions=["现象不可复现"])
        await svc.approve_contract(contract["id"])

        await svc.start_idea_audit(
            pid, "生成模型难以复现跨尺度统计结构（已测量差异 0.31）",
            observation_measurement={"statistic": "gap", "value": 0.31})
        overview = await svc.project_overview(pid)
        hypotheses = overview["hypotheses"]
        assert len(hypotheses) >= 1, "审查工作流应产生候选假设"

        ref = await svc.start_experiment_design(
            pid, hypothesis_ids=[h["id"] for h in hypotheses[:2]],
            research_purpose="区分候选机制", experiment_mode="exploratory",
            constraints={"compute_budget_gpu_hours": 0},
            contract_version=contract["version"])
        snapshot = await svc.get_workflow(ref["workflow_id"])
        assert snapshot["state"] == "waiting_for_human"  # 协议审批人工门禁

        protocols = await svc.list_protocols(pid)
        assert protocols and protocols[0]["status"] in ("pending_approval", "draft")
        blocked = await svc.start_execution(
            pid, protocols[0]["id"], protocols[0]["version"],
            working_directory=str(REPO),
            command=[sys.executable, "experiment.py", "--seed", "11"])
        assert blocked["state"] in ("failed", "blocked")


class TestAC06NegativeResultMemory:
    async def test_failure_recalled_by_later_idea(self, svc, project):
        pid = project["id"]
        await svc.start_idea_audit(
            pid, "生成模型难以复现跨尺度统计结构",
            observation_measurement={"v": 0.31})
        overview = await svc.project_overview(pid)
        hyp_id = overview["hypotheses"][0]["id"]
        await _approve_and_run(svc, pid, [hyp_id])

        failures = await svc.list_failures(pid)
        assert failures, "负结果应写入失败记忆"
        assert failures[0]["conditions"], "失败案例必须条件化"
        assert failures[0]["retry_if"], "必须记录重试条件"

        # weeks later: a similar idea finds the prior failure
        ref = await svc.start_idea_audit(
            pid, "跨尺度统计结构失配，想再次尝试交互模块",
            proposed_method="增加跨尺度交互模块",
            observation_measurement={"v": 0.30})
        detail = await svc.workflow_audit(ref["workflow_id"])
        pre = next(a for a in detail["audits"] if a["phase"] == "pre_design")
        hist = next(c for c in pre["audit"]["checks"]
                    if c["check"] == "historical_conflict")
        assert "失败案例" in hist["finding"], hist
        assert hist["evidence_refs"], "历史冲突发现必须引用失败案例 ID"
        # retry with changed conditions is NOT mechanically forbidden
        assert pre["audit"]["premise_status"] != "reject_in_scope" or \
            pre["audit"]["what_would_change_the_assessment"]


class TestAC07BranchesAndHistory:
    async def test_two_branches_with_decisions_and_merge(self, svc, project):
        pid = project["id"]
        overview = await svc.project_overview(pid)
        main_branch = overview["branches"][0]["id"]
        branch_b = (await svc.create_branch(pid, "信息保留诊断",
                                            parent_id=main_branch))["id"]
        await svc.create_decision(
            pid, subject="是否继续优化交互模块", choice="先调查信息保留",
            rationale="当前实验未能证明交互是主要瓶颈", branch_id=branch_b,
            conditions_to_revisit=["获得交互不足的独立证据"])
        suspended = await svc.set_branch_status(
            branch_b, "suspended", reason="等待诊断证据",
            reopen_conditions=["信息保留诊断完成"])
        assert suspended["status"] == "suspended"
        merge = await svc.propose_merge(
            main_branch, branch_b, rationale="诊断完成，合并结论",
            conflict_resolution=[{"description": "两分支对 HYP-1 状态不一致"}])
        assert merge["status"] == "pending_review"
        events = await svc.timeline(pid)
        assert events
        assert any(e["type"] == "branch_forked" for e in events)
        assert any(e["type"] == "decision_recorded" for e in events)


class TestAC08RecoveryNoDuplicateJobs:
    async def test_resume_does_not_duplicate_runs(self, svc, project):
        pid = project["id"]
        body = protocol_body(mode="exploratory")
        protocol = await svc.create_protocol(pid, body)
        await svc.approve_protocol(protocol["id"])
        ref = await svc.start_execution(
            pid, protocol["id"], protocol["version"],
            working_directory=str(REPO),
            command=[sys.executable, "experiment.py", "--seed", "{seed}"],
            seeds=[11], run_timeout=90)
        runs_before = await svc.list_runs(pid)
        assert len(runs_before) == 1
        # crash-recovery replays: idempotency keys must prevent duplicate jobs
        for _ in range(3):
            try:
                await svc.resume_workflow(ref["workflow_id"])
            except Exception:
                pass
        runs_after = await svc.list_runs(pid)
        assert len(runs_after) == len(runs_before), \
            "恢复不得重复提交执行作业（§19.4 幂等不变量）"


class TestAC10TraceableReport:
    async def test_report_data_all_traceable(self, svc, project):
        pid = project["id"]
        # model-inferred claim without evidence cannot be verified (§19.4)
        c1 = await svc.create_claim(pid, statement="模型推断的无证据主张",
                                    claim_type="empirical",
                                    origin_type="model_inferred")
        import pytest
        from domain.errors import ValidationFailedError

        with pytest.raises(ValidationFailedError):
            await svc.review_claim(c1["id"], "verify")
        # user-statement claim can be verified (researcher's own testimony)
        c2 = await svc.create_claim(pid, statement="用户观测陈述",
                                    claim_type="empirical",
                                    origin_type="user_statement")
        verified = await svc.review_claim(c2["id"], "verify")
        assert verified["review_status"] == "human_verified"
        # scope-less invalidation refused; scoped update allowed
        with pytest.raises(ValidationFailedError):
            await svc.review_claim(c2["id"], "update_status",
                                   epistemic_status="invalidated_in_scope")
        updated = await svc.review_claim(
            c2["id"], "update_status", epistemic_status="invalidated_in_scope",
            rationale="在 ds-1/A 设定下被 run_x 挑战")
        assert updated["epistemic_status"] == "invalidated_in_scope"

    async def test_export_sources_traceable(self, svc, project):
        pid = project["id"]
        c = await svc.create_claim(pid, statement="带来源的主张",
                                   origin_type="user_statement")
        claims = await svc.list_claims(pid)
        assert any(x["id"] == c["id"] for x in claims)
        # every claim row carries origin_type + review_status for the export
        assert all("origin_type" in x and "review_status" in x for x in claims)


class TestHostAuditEndToEnd:
    """Plugin-mode full loop: host-driven blind audit -> gated experiment."""

    async def test_host_audit_to_execution(self, svc, project):
        from appsvc.host_audit import HostAuditSessions

        pid = project["id"]
        sessions = HostAuditSessions(svc.session, svc.auth)
        begin = await sessions.begin(pid, "观测到跨尺度统计失配（已测量 0.31）",
                                     proposed_method="添加跨尺度注意力",
                                     measurement={"v": 0.31})
        audit = {
            "proposal_id": "pa", "phase": "pre_design",
            "premise_status": "needs_evidence",
            "reasoning_assessment": {},
            "checks": [{"check": "falsifiability", "finding": "需补充可证伪标准",
                        "severity": "high"}],
            "supports": [], "challenges": [], "inferred_risks": [],
            "alternative_hypotheses": ["目标约束不足"],
            "recommendation": "先设计区分性实验",
            "what_would_change_the_assessment": ["区分性证据"],
            "hypothetical_risk_flags": [],
            "output_schema_version": "1.0",
        }
        pre = await sessions.submit_pre(begin["session_id"], audit)
        assert pre["phase"] == "post_design"
        final = await sessions.submit_post(
            begin["session_id"], {**audit, "phase": "post_design"},
            hypotheses=[{"statement": "交互不足导致失配",
                         "falsification_criteria": ["容量匹配下无变化"]}])
        hyp_id = final["hypothesis_ids"][0]
        # gated experiment on the host-produced hypothesis
        await _approve_and_run(svc, pid, [hyp_id])
        failures = await svc.list_failures(pid)
        assert failures, "宿主驱动的完整闭环同样写入失败记忆"
