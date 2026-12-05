"""API integration tests: auth, projects, contracts, RBAC (real DB)."""
from __future__ import annotations


class TestAuth:
    async def test_register_login_me(self, client):
        resp = await client.post("/api/v1/auth/register", json={
            "email": "alice@example.com", "password": "password-123",
            "display_name": "Alice"})
        assert resp.status_code == 201
        token = resp.json()["access_token"]

        resp = await client.get("/api/v1/auth/me",
                                headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        assert resp.json()["email"] == "alice@example.com"
        assert resp.json()["role"] == "owner"

        resp = await client.post("/api/v1/auth/login", json={
            "email": "alice@example.com", "password": "password-123"})
        assert resp.status_code == 200

        resp = await client.post("/api/v1/auth/login", json={
            "email": "alice@example.com", "password": "wrong-password"})
        assert resp.status_code == 403

    async def test_unauthenticated_rejected(self, client):
        resp = await client.get("/api/v1/projects")
        assert resp.status_code == 403

    async def test_api_key_auth(self, client, auth_headers):
        resp = await client.post("/api/v1/auth/api-keys", json={"name": "mcp"},
                                 headers=auth_headers)
        assert resp.status_code == 201
        api_key = resp.json()["api_key"]
        resp = await client.get("/api/v1/auth/me", headers={"X-API-Key": api_key})
        assert resp.status_code == 200


class TestProjects:
    async def test_create_and_overview(self, client, auth_headers, project):
        resp = await client.get(f"/api/v1/projects/{project['id']}",
                                headers=auth_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["project"]["title"] == "跨尺度生成结构研究"
        assert len(body["branches"]) == 1  # main branch auto-created

    async def test_tenant_isolation(self, client, auth_headers, project):
        # a second user in another workspace must not see the first's project
        resp = await client.post("/api/v1/auth/register", json={
            "email": "bob@example.com", "password": "password-123"})
        other_token = resp.json()["access_token"]
        resp = await client.get(
            f"/api/v1/projects/{project['id']}",
            headers={"Authorization": f"Bearer {other_token}"})
        assert resp.status_code == 404  # indistinguishable from nonexistent

    async def test_pagination(self, client, auth_headers):
        for i in range(3):
            await client.post("/api/v1/projects",
                              json={"title": f"项目 {i}"}, headers=auth_headers)
        resp = await client.get("/api/v1/projects?limit=2", headers=auth_headers)
        body = resp.json()
        assert len(body["items"]) == 2
        assert body["next_cursor"]
        resp = await client.get(
            f"/api/v1/projects?limit=2&cursor={body['next_cursor']}",
            headers=auth_headers)
        assert len(resp.json()["items"]) >= 1


class TestContracts:
    async def test_versioned_lifecycle(self, client, auth_headers, project):
        pid = project["id"]
        # v1 draft -> approve
        resp = await client.post(f"/api/v1/projects/{pid}/contracts", json={
            "title": "跨尺度失配研究", "problem_statement": "现象描述",
            "objectives": ["找到失配环节"],
            "constraints": {"compute_budget_gpu_hours": 40},
            "primary_success_criteria": ["可重复的机制区分证据"],
            "stop_or_pivot_conditions": ["关键现象未能复现"],
        }, headers=auth_headers)
        assert resp.status_code == 201
        v1 = resp.json()
        assert v1["version"] == 1 and v1["approval_status"] == "draft"

        resp = await client.post(f"/api/v1/contracts/{v1['id']}/submit-review",
                                 headers=auth_headers)
        assert resp.status_code == 200
        resp = await client.post(f"/api/v1/contracts/{v1['id']}/approve",
                                 headers=auth_headers)
        assert resp.json()["approval_status"] == "approved"

        # v2 draft must not overwrite v1
        resp = await client.post(f"/api/v1/projects/{pid}/contracts", json={
            "title": "跨尺度失配研究 v2", "problem_statement": "修订后的问题",
        }, headers=auth_headers)
        v2 = resp.json()
        assert v2["version"] == 2
        await client.post(f"/api/v1/contracts/{v2['id']}/approve",
                          headers=auth_headers)

        resp = await client.get(f"/api/v1/projects/{pid}/contracts",
                                headers=auth_headers)
        contracts = resp.json()
        assert len(contracts) == 2
        statuses = {c["version"]: c["approval_status"] for c in contracts}
        assert statuses[1] == "superseded"  # old version preserved, superseded
        assert statuses[2] == "approved"

        # diff endpoint
        resp = await client.get(
            f"/api/v1/contracts/{v1['id']}/diff/{v2['id']}", headers=auth_headers)
        diff = resp.json()
        assert "problem_statement" in diff["changed"]


class TestQuestionsObservations:
    async def test_create_question_and_observation(self, client, auth_headers, project):
        pid = project["id"]
        resp = await client.post(f"/api/v1/projects/{pid}/questions", json={
            "text": "为什么生成模型无法保持跨尺度统计依赖？"}, headers=auth_headers)
        assert resp.status_code == 201
        resp = await client.post(f"/api/v1/projects/{pid}/observations", json={
            "description": "真实与生成数据的跨尺度统计量存在差异",
            "conditions": {"dataset": "ds-1"},
            "measurement": {"statistic": "cross_scale_gap", "value": 0.31},
        }, headers=auth_headers)
        assert resp.status_code == 201
