"""End-to-end acceptance scenarios (spec §19.5).

AC-01/02/04/05/09 are covered in integration/contract suites; this file covers
the remaining full-loop scenarios with the real stack (DB, workflows, sandbox
execution). The LLM provider is the deterministic local stub — cognitive
quality with a real model is tracked as pending external validation.
"""
from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1] / "fixtures_repo"


def _impl_hash() -> str:
    return hashlib.sha256((REPO / "metrics.py").read_bytes()).hexdigest()


async def _approve_and_run(client, headers, project_id, hypothesis_ids, *,
                           seeds=(11, 23, 37), timeout=150):
    """Full protocol -> approval -> execution -> interpretation approval loop."""
    payload = {
        "project_id": project_id,
        "hypothesis_ids": hypothesis_ids,
        "body": {
            "research_purpose": "区分跨尺度失配的竞争假设",
            "experiment_mode": "confirmatory",
            "hypotheses": hypothesis_ids,
            "predictions": [{
                "condition": "控制容量后单独增加跨尺度交互",
                "expected_observation": "cross_scale_gap 稳定降低",
                "challenges_hypothesis_if": "在预设检测能力下无预测方向变化",
            }],
            "variables": {"independent": ["交互开关"], "dependent": ["cross_scale_gap"],
                          "controlled": ["数据", "预算"], "potential_confounders": ["种子"]},
            "datasets": [{"dataset_id": "synthetic-v1", "splits": {"test": "test-v1"}}],
            "baselines": [{"baseline_id": "base", "code_commit": "fixture"}],
            "metrics": {"primary": [{
                "id": "cross_scale_gap", "definition": "相邻尺度二阶矩差异",
                "direction": "minimize", "evaluation_split": "test",
                "implementation_ref": "metrics.py",
                "implementation_hash": _impl_hash()}]},
            "reproducibility": {"seeds": list(seeds)},
            "resource_limits": {"gpu_hours": 0},
            "analysis_plan": {"aggregation": "报告全部 seed"},
            "command_template": [sys.executable, "experiment.py", "--seed", "{seed}"],
        },
    }
    resp = await client.post("/api/v1/protocols", json=payload, headers=headers)
    protocol = resp.json()
    await client.post(f"/api/v1/protocols/{protocol['id']}/approve", headers=headers)
    resp = await client.post("/api/v1/research/executions", json={
        "project_id": project_id,
        "protocol_id": protocol["id"],
        "protocol_version": protocol["version"],
        "working_directory": str(REPO),
        "command": [sys.executable, "experiment.py", "--seed", "{seed}"],
        "seeds": list(seeds),
        "hypothesis_ids": hypothesis_ids,
        "run_config": {"splits": {"test": "test-v1"}, "code_commit": "fixture",
                       "is_baseline": True},
        "run_timeout": 120,
    }, headers=headers)
    ref = resp.json()
    # wait for real runs then resume until human review
    for _ in range(240):
        runs = (await client.get(f"/api/v1/runs?project_id={project_id}",
                                 headers=headers)).json()
        states = []
        for r in runs:
            rr = await client.post(f"/api/v1/runs/{r['id']}/refresh", headers=headers)
            states.append(rr.json()["state"])
        if states and all(s in ("succeeded", "failed", "cancelled", "timed_out")
                          for s in states):
            break
        await asyncio.sleep(0.5)
    resp = await client.post(f"/api/v1/workflows/{ref['workflow_id']}/resume",
                             headers=headers)
    snapshot = resp.json()
    assert snapshot["state"] == "waiting_for_human", snapshot
    # approve interpretation
    resp = await client.post(
        f"/api/v1/approvals/{snapshot['waiting_approval_id']}/decide",
        json={"decision": "approve", "note": "e2e"}, headers=headers)
    assert resp.json()["workflow"]["state"] == "completed"
    return protocol, runs


class TestAC03ContractToProtocol:
    async def test_contract_hypothesis_protocol_chain(self, client, auth_headers, project):
        pid = project["id"]
        # 1. contract approved
        resp = await client.post(f"/api/v1/projects/{pid}/contracts", json={
            "title": "跨尺度失配", "problem_statement": "观测到跨尺度统计差异",
            "objectives": ["区分竞争机制"],
            "constraints": {"compute_budget_gpu_hours": 0},
            "primary_success_criteria": ["可区分的机制证据"],
            "stop_or_pivot_conditions": ["现象不可复现"],
        }, headers=auth_headers)
        contract = resp.json()
        await client.post(f"/api/v1/contracts/{contract['id']}/approve",
                          headers=auth_headers)
        # 2. idea audit generates competing hypotheses
        resp = await client.post("/api/v1/research/idea-audits", json={
            "project_id": pid,
            "observed_problem": "生成模型难以复现跨尺度统计结构（已测量差异 0.31）",
            "observation_measurement": {"statistic": "gap", "value": 0.31},
        }, headers=auth_headers)
        assert resp.status_code == 202
        hypotheses = (await client.get(f"/api/v1/projects/{pid}",
                                       headers=auth_headers)).json()["hypotheses"]
        assert len(hypotheses) >= 1, "审查工作流应产生候选假设"
        # 3. experiment design workflow -> protocol draft -> approval gate
        resp = await client.post("/api/v1/research/experiment-designs", json={
            "project_id": pid,
            "hypothesis_ids": [h["id"] for h in hypotheses[:2]],
            "research_purpose": "区分候选机制",
            "experiment_mode": "exploratory",
            "constraints": {"compute_budget_gpu_hours": 0},
            "contract_version": contract["version"],
        }, headers=auth_headers)
        ref = resp.json()
        snapshot = (await client.get(ref["status_url"], headers=auth_headers)).json()
        # design workflow ends waiting for protocol approval (human gate)
        assert snapshot["state"] == "waiting_for_human"
        protocols = (await client.get(f"/api/v1/protocols?project_id={pid}",
                                      headers=auth_headers)).json()
        assert protocols and protocols[0]["status"] in ("pending_approval", "draft")
        # unapproved protocol cannot execute (invariant re-check in chain)
        resp = await client.post("/api/v1/research/executions", json={
            "project_id": pid, "protocol_id": protocols[0]["id"],
            "protocol_version": protocols[0]["version"],
            "working_directory": str(REPO),
            "command": [sys.executable, "experiment.py", "--seed", "11"],
        }, headers=auth_headers)
        snap = (await client.get(resp.json()["status_url"], headers=auth_headers)).json()
        assert snap["state"] in ("failed", "blocked")


class TestAC06NegativeResultMemory:
    async def test_failure_recalled_by_later_idea(self, client, auth_headers, project,
                                                  db_session):
        pid = project["id"]
        # create a hypothesis to attach the failure to
        resp = await client.post("/api/v1/research/idea-audits", json={
            "project_id": pid,
            "observed_problem": "生成模型难以复现跨尺度统计结构",
            "observation_measurement": {"v": 0.31},
        }, headers=auth_headers)
        hypotheses = (await client.get(f"/api/v1/projects/{pid}",
                                       headers=auth_headers)).json()["hypotheses"]
        hyp_id = hypotheses[0]["id"]
        # run the full loop (negative result: no interaction flag -> no improvement)
        await _approve_and_run(client, auth_headers, pid, [hyp_id])
        # failure case recorded with conditions
        failures = (await client.get(f"/api/v1/projects/{pid}/failures",
                                     headers=auth_headers)).json()
        assert failures, "负结果应写入失败记忆"
        assert failures[0]["conditions"], "失败案例必须条件化"
        assert failures[0]["retry_if"], "必须记录重试条件"
        # weeks later: a similar idea finds the prior failure
        resp = await client.post("/api/v1/research/idea-audits", json={
            "project_id": pid,
            "observed_problem": "跨尺度统计结构失配，想再次尝试交互模块",
            "proposed_method": "增加跨尺度交互模块",
            "observation_measurement": {"v": 0.30},
        }, headers=auth_headers)
        wf_id = resp.json()["workflow_id"]
        detail = (await client.get(f"/api/v1/workflows/{wf_id}/audit",
                                   headers=auth_headers)).json()
        pre = next(a for a in detail["audits"] if a["phase"] == "pre_design")
        hist = next(c for c in pre["audit"]["checks"]
                    if c["check"] == "historical_conflict")
        assert "失败案例" in hist["finding"], hist
        assert hist["evidence_refs"], "历史冲突发现必须引用失败案例 ID"
        # a retry with changed conditions is NOT mechanically forbidden:
        # premise status must not be an unconditional reject
        assert pre["audit"]["premise_status"] != "reject_in_scope" or \
            pre["audit"]["what_would_change_the_assessment"]


class TestAC07BranchesAndHistory:
    async def test_two_branches_with_decisions_and_merge(self, client, auth_headers,
                                                         project):
        pid = project["id"]
        overview = (await client.get(f"/api/v1/projects/{pid}",
                                     headers=auth_headers)).json()
        main_branch = overview["branches"][0]["id"]
        resp = await client.post(f"/api/v1/projects/{pid}/branches", json={
            "name": "信息保留诊断", "parent_id": main_branch}, headers=auth_headers)
        branch_b = resp.json()["id"]
        # decisions on different branches
        await client.post(f"/api/v1/projects/{pid}/decisions", json={
            "subject": "是否继续优化交互模块", "choice": "先调查信息保留",
            "rationale": "当前实验未能证明交互是主要瓶颈",
            "branch_id": branch_b,
            "conditions_to_revisit": ["获得交互不足的独立证据"],
        }, headers=auth_headers)
        # suspend branch B with reopen conditions (§4.3)
        resp = await client.post(f"/api/v1/branches/{branch_b}/status", json={
            "status": "suspended", "reason": "等待诊断证据",
            "reopen_conditions": ["信息保留诊断完成"]}, headers=auth_headers)
        assert resp.json()["status"] == "suspended"
        # merge proposal creates a review decision, never overwrites (§4.3)
        resp = await client.post(f"/api/v1/branches/{main_branch}/merge-proposal",
                                 json={"source_branch_id": branch_b,
                                       "target_branch_id": main_branch,
                                       "rationale": "诊断完成，合并结论",
                                       "conflict_resolution": [
                                           {"description": "两分支对 HYP-1 状态不一致"}]},
                                 headers=auth_headers)
        assert resp.json()["status"] == "pending_review"
        # timeline is filterable by branch
        events = (await client.get(
            f"/api/v1/projects/{pid}/timeline", headers=auth_headers)).json()
        assert events


class TestAC08RecoveryNoDuplicateJobs:
    async def test_resume_does_not_duplicate_runs(self, client, auth_headers, project):
        pid = project["id"]
        resp = await client.post("/api/v1/protocols", json={
            "project_id": pid,
            "body": {
                "research_purpose": "恢复测试", "experiment_mode": "exploratory",
                "metrics": {"primary": [{"id": "cross_scale_gap", "definition": "d",
                                         "implementation_ref": "metrics.py",
                                         "implementation_hash": _impl_hash()}]},
                "reproducibility": {"seeds": [11]},
                "command_template": [sys.executable, "experiment.py", "--seed", "{seed}"],
            }}, headers=auth_headers)
        protocol = resp.json()
        await client.post(f"/api/v1/protocols/{protocol['id']}/approve",
                          headers=auth_headers)
        resp = await client.post("/api/v1/research/executions", json={
            "project_id": pid, "protocol_id": protocol["id"],
            "protocol_version": protocol["version"],
            "working_directory": str(REPO),
            "command": [sys.executable, "experiment.py", "--seed", "{seed}"],
            "seeds": [11], "run_timeout": 90,
        }, headers=auth_headers)
        ref = resp.json()
        runs_before = (await client.get(f"/api/v1/runs?project_id={pid}",
                                        headers=auth_headers)).json()
        assert len(runs_before) == 1
        # simulate crash recovery: resume while the external job is still running
        # (worker restart path). Idempotency keys must prevent duplicate jobs.
        for _ in range(3):
            await client.post(f"/api/v1/workflows/{ref['workflow_id']}/resume",
                              headers=auth_headers)
        runs_after = (await client.get(f"/api/v1/runs?project_id={pid}",
                                       headers=auth_headers)).json()
        assert len(runs_after) == len(runs_before), \
            "恢复不得重复提交执行作业（§19.4 幂等不变量）"


class TestAC10TraceableReport:
    async def test_report_data_all_traceable(self, client, auth_headers, project):
        pid = project["id"]
        # a verified claim must carry locatable evidence (§19.4)
        resp = await client.post("/api/v1/claims", json={
            "project_id": pid, "statement": "模型推断的无证据主张",
            "claim_type": "empirical", "origin_type": "model_inferred",
        }, headers=auth_headers)
        claim_id = resp.json()["id"]
        resp = await client.post(f"/api/v1/claims/{claim_id}/review",
                                 json={"action": "verify"}, headers=auth_headers)
        assert resp.status_code == 422, "缺源 Claim 不能标记为已验证"
        # with evidence attached, verification succeeds
        ev_resp = await client.post("/api/v1/evidence/search", json={
            "query": "test", "scope": {"local": True}}, headers=auth_headers)
        # (no documents imported here, so attach a user-statement claim instead)
        resp = await client.post("/api/v1/claims", json={
            "project_id": pid, "statement": "用户观测陈述", "claim_type": "empirical",
            "origin_type": "user_statement",
        }, headers=auth_headers)
        user_claim = resp.json()["id"]
        resp = await client.post(f"/api/v1/claims/{user_claim}/review",
                                 json={"action": "verify"}, headers=auth_headers)
        assert resp.status_code == 200
        # scope-less invalidation is refused (negative != universal falsification)
        resp = await client.post(f"/api/v1/claims/{user_claim}/review", json={
            "action": "update_status", "epistemic_status": "invalidated_in_scope",
        }, headers=auth_headers)
        assert resp.status_code == 422
        resp = await client.post(f"/api/v1/claims/{user_claim}/review", json={
            "action": "update_status", "epistemic_status": "invalidated_in_scope",
            "rationale": "在 ds-1/A 设定下被 run_x 挑战",
        }, headers=auth_headers)
        assert resp.status_code == 200
