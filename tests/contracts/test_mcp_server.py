"""MCP server contract tests: tools enforce the same gates as everything else
(AC-09). Calls go through the real tool wrappers with a patched session factory."""
from __future__ import annotations

import json

import pytest


def _factory_of(session):
    class _Ctx:
        def __init__(self, s):
            self.s = s

        async def __aenter__(self):
            return self.s

        async def __aexit__(self, *args):
            return False

        # session-like passthrough for direct use
        def __getattr__(self, name):
            return getattr(self.s, name)

    class _Factory:
        def __init__(self, s):
            self.s = s

        def __call__(self):
            return _SessionCM(self.s)

    class _SessionCM:
        def __init__(self, s):
            self.s = s

        async def __aenter__(self):
            return self.s

        async def __aexit__(self, *args):
            return False

        def __call__(self):
            return self

        async def close(self):
            return None

        def __getattr__(self, name):
            return getattr(self.s, name)

    return _Factory(session)


@pytest.fixture()
def mcp_env(db_session, svc, project, monkeypatch):
    """Point the MCP server's session factory at the test session; local mode."""
    import mcpserver.server as server

    monkeypatch.setattr(server, "get_session_factory", lambda: _factory_of(db_session))
    monkeypatch.setenv("RESEARCHOS_LOCAL_MODE", "1")
    # svc fixture created the local identity? bootstrap_local creates its own
    # local user; project belongs to svc's workspace. For tool calls that take
    # project_id we must use a project owned by the LOCAL user -> create one.
    return server


class TestMcpGates:
    async def test_execution_request_requires_approved_protocol(self, mcp_env, db_session):
        """AC-09: MCP cannot bypass protocol approval."""
        from appsvc import bootstrap_local

        auth = await bootstrap_local(db_session)
        from appsvc import ResearchOS

        svc = ResearchOS(db_session, auth)
        project = await svc.create_project("mcp 测试项目")
        protocol = await svc.create_protocol(project["id"], {
            "research_purpose": "t", "experiment_mode": "exploratory",
            "metrics": {"primary": [{"id": "m", "definition": "d"}]},
        })
        result = await mcp_env.request_experiment_execution(
            protocol_id=protocol["id"], version=1,
            working_directory=".", user_confirmation="同意")
        assert result["status"] == "protocol_approval_required"
        assert result["code"] == "PROTOCOL_APPROVAL_REQUIRED"

    async def test_execution_requires_user_confirmation(self, mcp_env, db_session):
        from appsvc import ResearchOS, bootstrap_local

        svc = ResearchOS(db_session, await bootstrap_local(db_session))
        project = await svc.create_project("mcp 确认测试")
        protocol = await svc.create_protocol(project["id"], {
            "research_purpose": "t", "experiment_mode": "exploratory",
            "metrics": {"primary": [{"id": "m", "definition": "d"}]},
        })
        await svc.approve_protocol(protocol["id"])
        result = await mcp_env.request_experiment_execution(
            protocol_id=protocol["id"], version=1, working_directory=".",
            user_confirmation="")
        assert result["error"]["code"] == "CONFIRMATION_REQUIRED"

    async def test_remote_backend_only_returns_approval(self, mcp_env, db_session):
        from appsvc import ResearchOS, bootstrap_local

        svc = ResearchOS(db_session, await bootstrap_local(db_session))
        project = await svc.create_project("远程测试")
        protocol = await svc.create_protocol(project["id"], {
            "research_purpose": "t", "experiment_mode": "exploratory",
            "metrics": {"primary": [{"id": "m", "definition": "d"}]},
        })
        await svc.approve_protocol(protocol["id"])
        result = await mcp_env.request_experiment_execution(
            protocol_id=protocol["id"], version=1, working_directory=".",
            backend="slurm", user_confirmation="同意")
        assert result["status"] == "approval_requested"

    async def test_evidence_search_honest_empty(self, mcp_env, db_session):
        from appsvc import ResearchOS, bootstrap_local

        svc = ResearchOS(db_session, await bootstrap_local(db_session))
        project = await svc.create_project("检索测试")
        result = await mcp_env.search_research_evidence(
            query="不存在的量子引力主题", project_id=project["id"])
        assert result["supporting"] == []
        assert result["coverage"]["failed_sources"]

    async def test_approve_protocol_requires_confirmation(self, mcp_env, db_session):
        from appsvc import ResearchOS, bootstrap_local

        svc = ResearchOS(db_session, await bootstrap_local(db_session))
        project = await svc.create_project("批准确认测试")
        protocol = await svc.create_protocol(project["id"], {
            "research_purpose": "t", "experiment_mode": "exploratory",
            "metrics": {"primary": [{"id": "m", "definition": "d"}]},
        })
        result = await mcp_env.approve_protocol(protocol_id=protocol["id"],
                                                user_confirmation="")
        assert result["error"]["code"] == "CONFIRMATION_REQUIRED"
        ok = await mcp_env.approve_protocol(protocol_id=protocol["id"],
                                            user_confirmation="我同意批准该协议")
        assert ok["status"] == "approved"


class TestMcpBlindAudit:
    async def test_two_phase_over_mcp(self, mcp_env, db_session):
        from appsvc import ResearchOS, bootstrap_local

        svc = ResearchOS(db_session, await bootstrap_local(db_session))
        project = await svc.create_project("mcp 盲审")
        secret = "MCP秘密方案标记"
        begin = await mcp_env.begin_idea_audit(
            project_id=project["id"], observed_problem="观测到失配现象",
            proposed_method=secret)
        assert secret not in json.dumps(begin, ensure_ascii=False)
        audit = {
            "proposal_id": "pa", "phase": "pre_design",
            "premise_status": "needs_evidence", "reasoning_assessment": {},
            "checks": [{"check": "falsifiability", "finding": "缺可证伪标准",
                        "severity": "high"}],
            "supports": [], "challenges": [], "inferred_risks": [],
            "alternative_hypotheses": [], "recommendation": "补证据",
            "what_would_change_the_assessment": [], "hypothetical_risk_flags": [],
            "output_schema_version": "1.0",
        }
        pre = await mcp_env.submit_pre_audit(session_id=begin["session_id"],
                                             audit_json=json.dumps(audit))
        assert pre["phase"] == "post_design"
        assert pre["revealed_proposal"] == secret
        final = await mcp_env.submit_post_audit(
            session_id=begin["session_id"],
            audit_json=json.dumps({**audit, "phase": "post_design"}),
            hypotheses_json=json.dumps([{"statement": "候选假设A",
                                         "falsification_criteria": ["x"]}]))
        assert final["phase"] == "completed"
        assert len(final["hypothesis_ids"]) == 1
