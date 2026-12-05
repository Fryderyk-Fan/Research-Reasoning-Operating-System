"""Service-layer integration tests: identity, projects, contracts, RBAC."""
from __future__ import annotations

import pytest
from domain.errors import NotAuthorizedError, NotFoundError


class TestLocalIdentity:
    async def test_bootstrap_local_idempotent(self, db_session):
        from appsvc import bootstrap_local

        a1 = await bootstrap_local(db_session)
        a2 = await bootstrap_local(db_session)
        assert a1.user.id == a2.user.id
        assert a1.workspace.id == a2.workspace.id
        assert a1.role == "owner"

    async def test_api_key_hash_only(self, db_session, svc):
        from appsvc import issue_api_key
        from security.crypto import hash_api_key

        plaintext, row = await issue_api_key(db_session, svc.auth.user)
        assert plaintext.startswith("ros_")
        assert plaintext != row.key_hash
        assert hash_api_key(plaintext) == row.key_hash


class TestProjects:
    async def test_create_and_overview(self, svc, project):
        overview = await svc.project_overview(project["id"])
        assert overview["project"]["title"] == "跨尺度生成结构研究"
        assert len(overview["branches"]) == 1  # main branch auto-created

    async def test_tenant_isolation(self, svc, project, outsider_svc):
        with pytest.raises(NotFoundError):
            await outsider_svc.project_overview(project["id"])
        # invisible in listings too
        titles = [p["title"] for p in await outsider_svc.list_projects()]
        assert "跨尺度生成结构研究" not in titles

    async def test_list_and_filter(self, svc):
        for i in range(3):
            await svc.create_project(f"项目 {i}")
        assert len(await svc.list_projects()) == 3
        assert len(await svc.list_projects(q="项目 1")) == 1


class TestContracts:
    async def test_versioned_lifecycle(self, svc, project):
        pid = project["id"]
        v1 = await svc.create_contract(
            pid, title="跨尺度失配研究", problem_statement="现象描述",
            objectives=["找到失配环节"],
            constraints={"compute_budget_gpu_hours": 40},
            primary_success_criteria=["可重复的机制区分证据"],
            stop_or_pivot_conditions=["关键现象未能复现"])
        assert v1["version"] == 1 and v1["approval_status"] == "draft"
        await svc.submit_contract_review(v1["id"])
        approved = await svc.approve_contract(v1["id"])
        assert approved["approval_status"] == "approved"

        v2 = await svc.create_contract(pid, title="v2", problem_statement="修订后的问题")
        assert v2["version"] == 2
        await svc.approve_contract(v2["id"])

        contracts = await svc.list_contracts(pid)
        statuses = {c["version"]: c["approval_status"] for c in contracts}
        assert statuses[1] == "superseded"  # old preserved, superseded
        assert statuses[2] == "approved"

        diff = await svc.diff_contracts(v1["id"], v2["id"])
        assert "problem_statement" in diff["changed"]


class TestQuestionsObservations:
    async def test_create(self, svc, project):
        q = await svc.create_question(project["id"], "为什么生成模型无法保持跨尺度统计依赖？")
        assert q["status"] == "open"
        obs = await svc.create_observation(
            project["id"], "真实与生成数据的跨尺度统计量存在差异",
            conditions={"dataset": "ds-1"},
            measurement={"statistic": "cross_scale_gap", "value": 0.31})
        assert obs["id"]


class TestRBAC:
    async def test_viewer_cannot_write(self, svc, project, viewer_svc):
        # read allowed
        overview = await viewer_svc.project_overview(project["id"])
        assert overview["project"]["id"] == project["id"]
        # write denied at the service layer (§0.9)
        with pytest.raises(NotAuthorizedError):
            await viewer_svc.create_project("越权项目")
        with pytest.raises(NotAuthorizedError):
            await viewer_svc.create_contract(project["id"], title="x")

    async def test_viewer_cannot_approve(self, svc, project, viewer_svc):
        c = await svc.create_contract(project["id"], title="审批测试")
        with pytest.raises(NotAuthorizedError):
            await viewer_svc.approve_contract(c["id"])
