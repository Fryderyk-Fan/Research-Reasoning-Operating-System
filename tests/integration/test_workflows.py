"""Workflow integration tests: idea audit with blind critic, approvals, resume.

Covers AC-02 (independent critique), the §19.4 blind-context invariant, and
workflow lifecycle (cancel / resume / event log) through the service facade.
"""
from __future__ import annotations

import pytest
from domain.errors import WorkflowBlockedError


async def _start_idea_audit(svc, project_id, *, method, problem="生成模型难以复现跨尺度统计结构"):
    return await svc.start_idea_audit(
        project_id, problem, proposed_method=method,
        observation_measurement={"statistic": "cross_scale_gap", "value": 0.31},
        observation_conditions={"dataset": "ds-1"})


class TestIdeaAuditWorkflow:
    async def test_full_audit_reaches_human_checkpoint(self, svc, project):
        ref = await _start_idea_audit(svc, project["id"], method="添加跨尺度注意力模块")
        assert ref["state"] == "waiting_for_human"

        snapshot = await svc.get_workflow(ref["workflow_id"])
        assert snapshot["state"] == "waiting_for_human"
        assert snapshot["waiting_approval_id"]

        events = await svc.workflow_events(ref["workflow_id"])
        types = [e["type"] for e in events]
        assert "workflow_created" in types
        completed_nodes = [e["payload"]["node"] for e in events
                           if e["type"] == "node_completed"]
        for node in ("parse_problem", "evidence_gather", "pre_design_critic",
                     "theory_check", "post_design_critic", "design_options"):
            assert node in completed_nodes, f"节点 {node} 未完成"
        assert "approval_requested" in types

    async def test_blind_critic_never_saw_proposed_method(self, svc, project, db_session):
        """§19.4 invariant: pre-design context filtering is verifiable."""
        method_text = "跨尺度注意力模块XYZ独特标记"
        ref = await _start_idea_audit(svc, project["id"], method=method_text)

        from domain import models
        from sqlalchemy import select

        invocations = (await db_session.execute(
            select(models.AgentInvocation)
            .where(models.AgentInvocation.workflow_id == ref["workflow_id"])
        )).scalars().all()
        pre = next(i for i in invocations
                   if i.agent_type == "scientific_critic" and i.phase == "pre_design")
        post = next(i for i in invocations
                    if i.agent_type == "scientific_critic" and i.phase == "post_design")

        assert pre.context_visibility["policy"] == "blind_to_user_proposed_method"
        assert "proposed_method" in pre.context_visibility["removed_keys"]
        assert post.context_visibility["policy"] == "full"

        output = (await db_session.execute(
            select(models.AgentOutput)
            .where(models.AgentOutput.invocation_id == pre.id))).scalar_one()
        assert method_text not in str(output.payload)
        post_output = (await db_session.execute(
            select(models.AgentOutput)
            .where(models.AgentOutput.invocation_id == post.id))).scalar_one()
        assert post_output.payload["phase"] == "post_design"

    async def test_flawed_premise_flagged_and_valid_passes(self, svc, project, db_session):
        """AC-02: flawed premise -> not rubber-stamped; measurable problem -> allowed."""
        from domain import models
        from sqlalchemy import select

        ref = await _start_idea_audit(
            svc, project["id"], method="直接加深网络并堆叠更多注意力层",
            problem="下采样必然导致不可恢复的信息损失，所以所有多尺度模型都失败了")

        async def pre_payload(wf_id):
            invocations = (await db_session.execute(
                select(models.AgentInvocation)
                .where(models.AgentInvocation.workflow_id == wf_id))
            ).scalars().all()
            pre = next(i for i in invocations if i.phase == "pre_design")
            return (await db_session.execute(
                select(models.AgentOutput)
                .where(models.AgentOutput.invocation_id == pre.id))).scalar_one().payload

        audit = await pre_payload(ref["workflow_id"])
        assert audit["premise_status"] in ("needs_evidence", "cannot_determine",
                                           "reject_in_scope")
        assert any(c["severity"] == "high" for c in audit["checks"])
        assert audit["what_would_change_the_assessment"]

        ref2 = await _start_idea_audit(
            svc, project["id"], method=None,
            problem="在数据集 ds-1 与设定 A 下，观测到跨尺度统计量差异 0.31（已测量）")
        audit2 = await pre_payload(ref2["workflow_id"])
        assert audit2["premise_status"] in ("supports_proceeding", "needs_evidence")

    async def test_hypotheses_created_as_pending_drafts(self, svc, project, db_session):
        await _start_idea_audit(svc, project["id"], method="添加跨尺度注意力")
        from domain import models
        from sqlalchemy import select

        hyps = (await db_session.execute(
            select(models.Hypothesis)
            .where(models.Hypothesis.project_id == project["id"]))
        ).scalars().all()
        assert len(hyps) >= 1
        assert all(h.review_status == "pending_review" for h in hyps)
        assert all(h.origin_type == "model_inferred" for h in hyps)

    async def test_idempotent_start(self, svc, project):
        ref1 = await svc.start_idea_audit(project["id"], "重复提交测试观测",
                                          idempotency_key="idea-dup-001")
        ref2 = await svc.start_idea_audit(project["id"], "重复提交测试观测",
                                          idempotency_key="idea-dup-001")
        assert ref1["workflow_id"] == ref2["workflow_id"]


class TestWorkflowLifecycle:
    async def test_cancel_then_resume_blocked(self, svc, project):
        ref = await _start_idea_audit(svc, project["id"], method=None)
        cancelled = await svc.cancel_workflow(ref["workflow_id"])
        assert cancelled["state"] == "cancelled"
        with pytest.raises(WorkflowBlockedError):
            await svc.resume_workflow(ref["workflow_id"])  # §19.4

    async def test_approve_resumes_workflow(self, svc, project):
        ref = await _start_idea_audit(svc, project["id"], method="添加模块")
        snapshot = await svc.get_workflow(ref["workflow_id"])
        result = await svc.decide_approval(snapshot["waiting_approval_id"],
                                           "approve", note="审阅通过")
        assert result["decision"] == "approved"
        assert result["workflow"]["state"] == "completed"

        events = await svc.timeline(project["id"])
        types = {e["type"] for e in events}
        assert "approval_decided" in types or "workflow_resumed" in types

    async def test_reject_blocks_workflow(self, svc, project):
        ref = await _start_idea_audit(svc, project["id"], method="添加模块")
        snapshot = await svc.get_workflow(ref["workflow_id"])
        result = await svc.decide_approval(snapshot["waiting_approval_id"],
                                           "reject", note="先补充证据")
        assert result["workflow"]["state"] == "blocked"

    async def test_events_sequence_monotonic(self, svc, project):
        ref = await _start_idea_audit(svc, project["id"], method=None)
        events = await svc.workflow_events(ref["workflow_id"])
        seqs = [e["sequence"] for e in events]
        assert seqs == sorted(seqs)
        assert len(set(seqs)) == len(seqs)
        # incremental fetch returns only newer events
        newer = await svc.workflow_events(ref["workflow_id"],
                                          after_sequence=seqs[0])
        assert all(e["sequence"] > seqs[0] for e in newer)
