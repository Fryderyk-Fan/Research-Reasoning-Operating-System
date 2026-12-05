"""Host-driven two-phase blind audit protocol tests (ADR-09, §7.3).

The flagship plugin feature: the host agent reasons, the server enforces
blindness, schema and evidence provenance.
"""
from __future__ import annotations

import pytest
from appsvc.host_audit import HostAuditSessions
from domain.errors import ValidationFailedError, WorkflowBlockedError


def _valid_audit(status: str = "needs_evidence", refs: list[str] | None = None,
                 phase: str = "pre_design") -> dict:
    return {
        "proposal_id": "pa_test", "phase": phase, "premise_status": status,
        "reasoning_assessment": {"problem_validity": "plausible"},
        "checks": [{"check": "falsifiability",
                    "finding": "缺少可证伪标准", "severity": "high",
                    "evidence_refs": refs or []}],
        "supports": [], "challenges": [],
        "inferred_risks": ["机制未隔离"],
        "alternative_hypotheses": ["目标约束不足"],
        "recommendation": "先设计区分性实验",
        "what_would_change_the_assessment": ["获得区分性证据"],
        "hypothetical_risk_flags": [],
        "output_schema_version": "1.0",
    }


class TestTwoPhaseBlindProtocol:
    async def test_begin_withholds_proposal(self, svc, project):
        sessions = HostAuditSessions(svc.session, svc.auth)
        secret = "跨尺度注意力模块SECRET标记"
        result = await sessions.begin(
            project["id"], "生成模型难以复现跨尺度统计结构",
            proposed_method=secret,
            measurement={"statistic": "gap", "value": 0.31})
        assert result["proposal_withheld"] is True
        # the proposal must NOT appear anywhere in the phase-1 payload
        assert secret not in str(result["blind_context"])
        assert secret not in str(result.get("instructions", ""))
        assert result["blind_context"]["observed_problem"]
        assert result["blind_context"]["evidence_bundle"]
        assert len(result["checklist"]) == 12
        assert result["audit_schema"]["title"] == "PremiseAudit"
        assert result["context_visibility"]["policy"] == \
            "blind_to_user_proposed_method"

    async def test_submit_pre_reveals_only_after_recording(self, svc, project,
                                                           db_session):
        sessions = HostAuditSessions(svc.session, svc.auth)
        secret = "秘密方法XYZ"
        begin = await sessions.begin(project["id"], "观测到跨尺度失配现象",
                                     proposed_method=secret)
        result = await sessions.submit_pre(begin["session_id"], _valid_audit())
        assert result["phase"] == "post_design"
        assert result["revealed_proposal"] == secret  # revealed only NOW
        # pre-audit persisted with blind visibility BEFORE the reveal
        from domain import models
        from sqlalchemy import select

        inv = (await db_session.execute(
            select(models.AgentInvocation)
            .where(models.AgentInvocation.workflow_id == begin["session_id"],
                   models.AgentInvocation.phase == "pre_design"))
        ).scalar_one()
        assert inv.context_visibility["proposal_withheld"] is True
        out = (await db_session.execute(
            select(models.AgentOutput)
            .where(models.AgentOutput.invocation_id == inv.id))).scalar_one()
        assert secret not in str(out.payload)

    async def test_fabricated_evidence_refs_stripped_and_recorded(self, svc, project,
                                                                  db_session):
        sessions = HostAuditSessions(svc.session, svc.auth)
        begin = await sessions.begin(project["id"], "观测问题描述",
                                     proposed_method="某方法")
        audit = _valid_audit(refs=["evi_FABRICATED_123", "run_fake_456"])
        result = await sessions.submit_pre(begin["session_id"], audit)
        assert len(result["evidence_ref_violations"]) == 2
        # stored output has the fabricated refs removed
        from domain import models
        from sqlalchemy import select

        out = (await db_session.execute(
            select(models.AgentOutput)
            .join(models.AgentInvocation,
                  models.AgentOutput.invocation_id == models.AgentInvocation.id)
            .where(models.AgentInvocation.workflow_id == begin["session_id"]))
        ).scalar_one()
        assert "evi_FABRICATED_123" not in str(out.payload)

    async def test_real_evidence_refs_accepted(self, svc, project, sample_pdf_bytes):
        sessions = HostAuditSessions(svc.session, svc.auth)
        await svc.import_pdf(sample_pdf_bytes, "attention.pdf")
        begin = await sessions.begin(project["id"],
                                     "attention 机制的局限与适用条件",
                                     proposed_method="替换为线性注意力")
        real_id = begin["blind_context"]["evidence_bundle"]["supporting"][0][
            "evidence_id"]
        result = await sessions.submit_pre(
            begin["session_id"], _valid_audit(refs=[real_id]))
        assert result["evidence_ref_violations"] == []
        assert real_id in str(result["pre_audit"])

    async def test_invalid_schema_rejected_with_details(self, svc, project):
        sessions = HostAuditSessions(svc.session, svc.auth)
        begin = await sessions.begin(project["id"], "问题", proposed_method="m")
        with pytest.raises(ValidationFailedError) as exc_info:
            await sessions.submit_pre(begin["session_id"],
                                      {"premise_status": "not_a_status"})
        assert exc_info.value.details.get("errors")

    async def test_phase_order_enforced(self, svc, project):
        sessions = HostAuditSessions(svc.session, svc.auth)
        begin = await sessions.begin(project["id"], "问题", proposed_method="m")
        with pytest.raises(WorkflowBlockedError):
            # cannot submit post before pre
            await sessions.submit_post(begin["session_id"],
                                       _valid_audit(phase="post_design"))

    async def test_full_flow_records_decision_and_hypotheses(self, svc, project):
        sessions = HostAuditSessions(svc.session, svc.auth)
        begin = await sessions.begin(project["id"], "观测到失配",
                                     proposed_method="加注意力")
        pre = await sessions.submit_pre(begin["session_id"], _valid_audit())
        final = await sessions.submit_post(
            begin["session_id"],
            _valid_audit(phase="post_design"),
            hypotheses=[{
                "statement": "尺度间交互不足导致失配",
                "assumptions": ["测量可重复"],
                "predictions": ["容量匹配下增加交互应降低 gap"],
                "falsification_criteria": ["无预测方向变化"],
            }])
        assert final["phase"] == "completed"
        assert final["decision_id"]
        assert len(final["hypothesis_ids"]) == 1
        overview = await svc.project_overview(project["id"])
        hyp = next(h for h in overview["hypotheses"]
                   if h["id"] == final["hypothesis_ids"][0])
        assert hyp["status"] == "proposed"  # draft, never auto-verified
        # session completed; timeline has the audit events
        events = await svc.timeline(project["id"])
        assert any(e["type"] == "premise_audited" for e in events)

    async def test_no_proposal_finishes_after_pre(self, svc, project):
        sessions = HostAuditSessions(svc.session, svc.auth)
        begin = await sessions.begin(project["id"], "只有现象没有问题方案")
        assert begin["proposal_withheld"] is False
        final = await sessions.submit_pre(begin["session_id"], _valid_audit())
        assert final["phase"] == "completed"
        assert final["decision_id"]
