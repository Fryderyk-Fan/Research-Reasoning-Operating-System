"""Workflow integration tests: idea audit with blind critic, approvals, resume.

Covers AC-02 (independent critique), the §19.4 blind-context invariant, and
workflow lifecycle (cancel / resume / SSE event log).
"""
from __future__ import annotations


async def _start_idea_audit(client, headers, project_id, *, method: str | None,
                            problem: str = "生成模型难以复现跨尺度统计结构"):
    payload = {
        "project_id": project_id,
        "observed_problem": problem,
        "observation_measurement": {"statistic": "cross_scale_gap", "value": 0.31},
        "observation_conditions": {"dataset": "ds-1"},
    }
    if method:
        payload["proposed_method"] = method
    resp = await client.post("/api/v1/research/idea-audits", json=payload,
                             headers=headers)
    assert resp.status_code == 202, resp.text
    return resp.json()


class TestIdeaAuditWorkflow:
    async def test_full_audit_reaches_human_checkpoint(self, client, auth_headers,
                                                       project):
        ref = await _start_idea_audit(client, auth_headers, project["id"],
                                      method="添加跨尺度注意力模块")
        assert ref["state"] == "waiting_for_human"

        resp = await client.get(ref["status_url"], headers=auth_headers)
        snapshot = resp.json()
        assert snapshot["state"] == "waiting_for_human"
        assert snapshot["waiting_approval_id"]

        # events show the full pipeline ran (§5.4)
        resp = await client.get(
            f"/api/v1/workflows/{ref['workflow_id']}/events", headers=auth_headers)
        events = resp.json()
        types = [e["type"] for e in events]
        assert "workflow_created" in types
        completed_nodes = [e["payload"]["node"] for e in events
                           if e["type"] == "node_completed"]
        for node in ("parse_problem", "evidence_gather", "pre_design_critic",
                     "theory_check", "post_design_critic", "design_options"):
            assert node in completed_nodes, f"节点 {node} 未完成"
        assert "approval_requested" in types

    async def test_blind_critic_never_saw_proposed_method(self, client, auth_headers,
                                                          project, db_session):
        """§19.4 invariant: pre-design context filtering is verifiable."""
        method_text = "跨尺度注意力模块XYZ独特标记"
        ref = await _start_idea_audit(client, auth_headers, project["id"],
                                      method=method_text)

        from sqlalchemy import select

        from domain import models

        invocations = (await db_session.execute(
            select(models.AgentInvocation)
            .where(models.AgentInvocation.workflow_id == ref["workflow_id"])
        )).scalars().all()
        pre = next(i for i in invocations
                   if i.agent_type == "scientific_critic" and i.phase == "pre_design")
        post = next(i for i in invocations
                    if i.agent_type == "scientific_critic" and i.phase == "post_design")

        # visibility policy recorded (§7.3)
        assert pre.context_visibility["policy"] == "blind_to_user_proposed_method"
        assert "proposed_method" in pre.context_visibility["removed_keys"]
        assert post.context_visibility["policy"] == "full"

        # the stored pre-design output must not contain the method text
        output = (await db_session.execute(
            select(models.AgentOutput)
            .where(models.AgentOutput.invocation_id == pre.id))).scalar_one()
        assert method_text not in str(output.payload)
        post_output = (await db_session.execute(
            select(models.AgentOutput)
            .where(models.AgentOutput.invocation_id == post.id))).scalar_one()
        # post-design critic saw the proposal and produced a post_design audit
        assert post_output.payload["phase"] == "post_design"

    async def test_flawed_premise_flagged_and_valid_passes(self, client, auth_headers,
                                                           project, db_session):
        """AC-02: a proposal asserting an unverified premise as fact gets
        needs_evidence; a well-formed investigation request is not blocked."""
        ref = await _start_idea_audit(
            client, auth_headers, project["id"],
            method="直接加深网络并堆叠更多注意力层",
            problem="下采样必然导致不可恢复的信息损失，所以所有多尺度模型都失败了")
        from sqlalchemy import select

        from domain import models

        invocations = (await db_session.execute(
            select(models.AgentInvocation)
            .where(models.AgentInvocation.workflow_id == ref["workflow_id"])
        )).scalars().all()
        pre = next(i for i in invocations if i.phase == "pre_design")
        output = (await db_session.execute(
            select(models.AgentOutput)
            .where(models.AgentOutput.invocation_id == pre.id))).scalar_one()
        audit = output.payload
        # premises stated as universal fact without evidence -> not rubber-stamped
        assert audit["premise_status"] in ("needs_evidence", "cannot_determine",
                                           "reject_in_scope")
        high_checks = [c for c in audit["checks"] if c["severity"] == "high"]
        assert high_checks, "应存在高严重度发现"
        assert audit["what_would_change_the_assessment"]

        # a neutral, observable problem with measurement is allowed to proceed
        # (with conditions) — the critic must not be a blanket rejector
        ref2 = await _start_idea_audit(
            client, auth_headers, project["id"],
            method=None,
            problem="在数据集 ds-1 与设定 A 下，观测到跨尺度统计量差异 0.31（已测量）")
        pre2 = None
        invocations2 = (await db_session.execute(
            select(models.AgentInvocation)
            .where(models.AgentInvocation.workflow_id == ref2["workflow_id"])
        )).scalars().all()
        pre2 = next(i for i in invocations2 if i.phase == "pre_design")
        output2 = (await db_session.execute(
            select(models.AgentOutput)
            .where(models.AgentOutput.invocation_id == pre2.id))).scalar_one()
        assert output2.payload["premise_status"] in ("supports_proceeding",
                                                     "needs_evidence")

    async def test_hypotheses_created_as_pending_drafts(self, client, auth_headers,
                                                        project, db_session):
        ref = await _start_idea_audit(client, auth_headers, project["id"],
                                      method="添加跨尺度注意力")
        from sqlalchemy import select

        from domain import models

        hyps = (await db_session.execute(
            select(models.Hypothesis)
            .where(models.Hypothesis.project_id == project["id"])
        )).scalars().all()
        assert len(hyps) >= 1
        # AI-generated hypotheses never enter verified state directly (§6.6)
        assert all(h.review_status == "pending_review" for h in hyps)
        assert all(h.origin_type == "model_inferred" for h in hyps)

    async def test_idempotent_start(self, client, auth_headers, project):
        payload = {
            "project_id": project["id"],
            "observed_problem": "重复提交测试观测",
        }
        headers = {**auth_headers, "Idempotency-Key": "idea-audit-dup-001"}
        ref1 = (await client.post("/api/v1/research/idea-audits", json=payload,
                                  headers=headers)).json()
        ref2 = (await client.post("/api/v1/research/idea-audits", json=payload,
                                  headers=headers)).json()
        assert ref1["workflow_id"] == ref2["workflow_id"]


class TestWorkflowLifecycle:
    async def test_cancel_then_resume_blocked(self, client, auth_headers, project):
        ref = await _start_idea_audit(client, auth_headers, project["id"],
                                      method=None)
        resp = await client.post(
            f"/api/v1/workflows/{ref['workflow_id']}/cancel", headers=auth_headers)
        assert resp.json()["state"] == "cancelled"
        resp = await client.post(
            f"/api/v1/workflows/{ref['workflow_id']}/resume", headers=auth_headers)
        assert resp.status_code == 409  # cancelled workflows cannot restart (§19.4)

    async def test_approve_resumes_workflow(self, client, auth_headers, project):
        ref = await _start_idea_audit(client, auth_headers, project["id"],
                                      method="添加模块")
        snapshot = (await client.get(ref["status_url"], headers=auth_headers)).json()
        approval_id = snapshot["waiting_approval_id"]
        resp = await client.post(f"/api/v1/approvals/{approval_id}/decide",
                                 json={"decision": "approve", "note": "审阅通过"},
                                 headers=auth_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["decision"] == "approved"
        assert body["workflow"]["state"] == "completed"

        # decision recorded on the timeline (§17-A step 10)
        resp = await client.get(f"/api/v1/projects/{project['id']}/timeline",
                                headers=auth_headers)
        types = {e["type"] for e in resp.json()}
        assert "approval_decided" in types or "workflow_resumed" in types

    async def test_reject_blocks_workflow(self, client, auth_headers, project):
        ref = await _start_idea_audit(client, auth_headers, project["id"],
                                      method="添加模块")
        snapshot = (await client.get(ref["status_url"], headers=auth_headers)).json()
        resp = await client.post(
            f"/api/v1/approvals/{snapshot['waiting_approval_id']}/decide",
            json={"decision": "reject", "note": "先补充证据"},
            headers=auth_headers)
        assert resp.json()["workflow"]["state"] == "blocked"

    async def test_events_sequence_and_sse(self, client, auth_headers, project):
        ref = await _start_idea_audit(client, auth_headers, project["id"],
                                      method=None)
        resp = await client.get(
            f"/api/v1/workflows/{ref['workflow_id']}/events?after_sequence=0",
            headers=auth_headers)
        events = resp.json()
        seqs = [e["sequence"] for e in events]
        assert seqs == sorted(seqs)
        assert len(set(seqs)) == len(seqs)  # unique sequences (§5.4)

        # SSE stream delivers events with sequence ids, then ends for terminal wf
        async with client.stream(
                "GET",
                f"/api/v1/workflows/{ref['workflow_id']}/stream?after_sequence=0",
                headers=auth_headers) as stream:
            received = []
            async for line in stream.aiter_lines():
                if line.startswith("id:"):
                    received.append(line)
                if "stream_end" in line:
                    break
            assert received, "SSE 应至少转发一条事件"
