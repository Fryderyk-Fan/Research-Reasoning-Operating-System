"""MCP server contract tests: tools enforce the same gates as the Web API (AC-09)."""
from __future__ import annotations

import pytest


class TestMcpAuth:
    async def test_invalid_key_rejected(self, db_session, monkeypatch):
        import server as mcp_server

        monkeypatch.setattr(mcp_server, "get_session_factory",
                            lambda: _factory_of(db_session))
        with pytest.raises(Exception) as exc_info:
            await mcp_server._auth_context("ros_invalid_key")
        assert "API Key" in str(exc_info.value)


class TestMcpGates:
    async def test_execution_request_requires_approved_protocol(
            self, db_session, client, auth_headers, project, monkeypatch):
        """AC-09: MCP cannot bypass protocol approval."""
        import server as mcp_server

        monkeypatch.setattr(mcp_server, "get_session_factory",
                            lambda: _factory_of(db_session))
        # create a DRAFT protocol via API
        resp = await client.post("/api/v1/protocols", json={
            "project_id": project["id"],
            "body": {"research_purpose": "t", "experiment_mode": "exploratory",
                     "metrics": {"primary": [{"id": "m", "definition": "d"}]}},
        }, headers=auth_headers)
        protocol_id = resp.json()["id"]

        resp = await client.post("/api/v1/auth/api-keys", json={"name": "k"},
                                 headers=auth_headers)
        api_key = resp.json()["api_key"]

        result = await mcp_server.request_experiment_execution(
            protocol_id=protocol_id, version=1, backend_id="local", api_key=api_key)
        assert result["status"] == "protocol_approval_required"
        assert result["code"] == "PROTOCOL_APPROVAL_REQUIRED"

    async def test_cross_workspace_access_denied(
            self, db_session, client, auth_headers, project, monkeypatch):
        import server as mcp_server

        monkeypatch.setattr(mcp_server, "get_session_factory",
                            lambda: _factory_of(db_session))
        # second user/workspace with its own key
        resp = await client.post("/api/v1/auth/register", json={
            "email": "other@example.com", "password": "password-123"})
        other_headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
        resp = await client.post("/api/v1/auth/api-keys", json={"name": "k2"},
                                 headers=other_headers)
        other_key = resp.json()["api_key"]

        with pytest.raises(Exception) as exc_info:
            await mcp_server.get_research_contract(
                project_id=project["id"], api_key=other_key)
        assert "无权" in str(exc_info.value) or "不存在" in str(exc_info.value)

    async def test_evidence_search_via_mcp(
            self, db_session, client, auth_headers, project, monkeypatch):
        import server as mcp_server

        monkeypatch.setattr(mcp_server, "get_session_factory",
                            lambda: _factory_of(db_session))
        resp = await client.post("/api/v1/auth/api-keys", json={"name": "k3"},
                                 headers=auth_headers)
        api_key = resp.json()["api_key"]
        result = await mcp_server.search_research_evidence(
            query="不存在的量子引力主题", project_id=project["id"], api_key=api_key)
        # honest empty result with coverage notes (not fabricated hits)
        assert result["supporting"] == []
        assert result["coverage"]["failed_sources"]


def _factory_of(session):
    """Wrap the test session in an async context manager factory."""

    class _Ctx:
        def __init__(self, s):
            self.s = s

        async def __aenter__(self):
            return self.s

        async def __aexit__(self, *args):
            return False

    class _Factory:
        def __init__(self, s):
            self.s = s

        def __call__(self):
            return _Ctx(self.s)

    return _Factory(session)
