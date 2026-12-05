"""Experiment loop integration tests (AC-03/04/05, FR-015..021).

Real protocol approval gates, real subprocess execution of the fixture repo,
real metric ingestion, real integrity checks — through the service facade.
"""
from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path

import pytest
from domain.errors import ResourceConflictError, ValidationFailedError

REPO = Path(__file__).resolve().parents[1] / "fixtures_repo"


def metric_impl_hash() -> str:
    return hashlib.sha256((REPO / "metrics.py").read_bytes()).hexdigest()


def protocol_body(*, mode: str = "confirmatory") -> dict:
    return {
        "research_purpose": "检验跨尺度交互是否解释统计失配",
        "experiment_mode": mode,
        "hypotheses": [],
        "predictions": [{
            "condition": "控制容量后单独增加跨尺度交互",
            "expected_observation": "cross_scale_gap 稳定降低",
            "challenges_hypothesis_if": "在预设检测能力下无预测方向变化",
        }],
        "variables": {
            "independent": ["是否启用跨尺度交互"],
            "dependent": ["cross_scale_gap"],
            "controlled": ["数据生成", "预算", "预处理"],
            "potential_confounders": ["随机种子"],
        },
        "datasets": [{"dataset_id": "synthetic-v1",
                      "splits": {"test": "test-v1"}}],
        "baselines": [{"baseline_id": "no_interaction", "code_commit": "fixture"}],
        "metrics": {
            "primary": [{
                "id": "cross_scale_gap",
                "definition": "相邻尺度二阶矩差异（metrics.py）",
                "direction": "minimize",
                "evaluation_split": "test",
                "implementation_ref": "metrics.py",
                "implementation_hash": metric_impl_hash(),
            }],
            "secondary": [{
                "id": "global_quality", "definition": "整体平滑度参考",
                "direction": "maximize", "evaluation_split": "val",
                "implementation_ref": "metrics.py",
            }],
        },
        "reproducibility": {"seeds": [11, 23, 37], "environment_lock": True},
        "resource_limits": {"gpu_hours": 0, "max_parallel_jobs": 2},
        "analysis_plan": {"aggregation": "报告全部 seed 与汇总统计",
                          "decision_rule": "预先明确判定标准",
                          "handling_failures": "报告失败运行"},
        "prohibited_changes": ["未经版本升级更改主指标", "隐藏失败结果"],
        "command_template": [sys.executable, "experiment.py", "--seed", "{seed}"],
    }


async def wait_runs_terminal(svc, project_id, timeout=90):
    deadline = asyncio.get_event_loop().time() + timeout
    states: list[str] = []
    while asyncio.get_event_loop().time() < deadline:
        runs = await svc.list_runs(project_id)
        states = []
        for r in runs:
            rr = await svc.refresh_run(r["id"])
            states.append(rr["state"])
        if states and all(s in ("succeeded", "failed", "cancelled", "timed_out")
                          for s in states):
            return states
        await asyncio.sleep(0.5)
    raise TimeoutError(f"运行未在时限内结束: {states}")


class TestProtocolGate:
    async def test_unapproved_protocol_cannot_run(self, svc, project):
        """§19.4 invariant: no approval -> blocked, no run rows."""
        protocol = await svc.create_protocol(project["id"], protocol_body())
        ref = await svc.start_execution(
            project["id"], protocol["id"], protocol["version"],
            working_directory=str(REPO))
        assert ref["state"] in ("failed", "blocked")
        assert "批准" in str(ref["error"]) or "PROTOCOL" in str(ref["error"]).upper()
        assert await svc.list_runs(project["id"]) == []

    async def test_full_execution_loop(self, svc, project):
        """AC-04: real isolated execution with real metrics/logs/artifacts."""
        protocol = await svc.create_protocol(project["id"], protocol_body())
        submitted = await svc.submit_protocol_approval(protocol["id"])
        assert submitted["protocol_status"] == "pending_approval"
        approved = await svc.approve_protocol(protocol["id"])
        assert approved["status"] == "approved"

        ref = await svc.start_execution(
            project["id"], protocol["id"], protocol["version"],
            working_directory=str(REPO),
            command=[sys.executable, "experiment.py", "--seed", "{seed}"],
            seeds=[11, 23, 37],
            sanity_check_command=[sys.executable, "test_sanity.py"],
            run_config={"splits": {"test": "test-v1"}, "code_commit": "fixture",
                        "is_baseline": True},
            run_timeout=120)
        assert ref["state"] in ("waiting_for_external_job", "running"), ref
        runs = await svc.list_runs(project["id"])
        assert len(runs) == 3

        states = await wait_runs_terminal(svc, project["id"])
        assert all(s == "succeeded" for s in states), states

        snapshot = await svc.resume_workflow(ref["workflow_id"])
        assert snapshot["state"] == "waiting_for_human", snapshot

        # AC-04: complete run records
        for r in runs:
            detail = await svc.get_run(r["id"])
            assert detail["state"] == "succeeded" and detail["exit_code"] == 0
            metrics = await svc.run_metrics(r["id"])
            primary = next(m for m in metrics
                           if m["metric_name"] == "cross_scale_gap")
            assert primary["points"][0]["is_primary"] is True
            assert 0.0 <= primary["points"][0]["value"] <= 1.0
            artifacts = await svc.run_artifacts(r["id"])
            assert any(a["metadata"].get("original_name") == "metrics.json"
                       for a in artifacts)
            assert all(a["content_hash"] for a in artifacts)
            logs = await svc.run_logs(r["id"])
            assert any("[experiment]" in line for line in logs["lines"])

        reports = await svc.list_integrity_reports(project["id"])
        assert reports and reports[0]["verdict"] in ("passed", "passed_with_warnings")

        interps = await svc.list_interpretations(project["id"])
        assert interps and interps[0]["review_status"] == "pending_review"
        assert interps[0]["unsupported_conclusions"], "必须列出不能支持的结论"

        wf = await svc.get_workflow(ref["workflow_id"])
        result = await svc.decide_approval(wf["waiting_approval_id"], "approve",
                                           note="解释合理")
        assert result["workflow"]["state"] == "completed"
        interps = await svc.list_interpretations(project["id"])
        assert interps[0]["review_status"] == "human_verified"

    async def test_idempotent_run_submission(self, svc, project):
        protocol = await svc.create_protocol(project["id"],
                                             protocol_body(mode="exploratory"))
        await svc.approve_protocol(protocol["id"])
        ref1 = await svc.start_execution(
            project["id"], protocol["id"], protocol["version"],
            working_directory=str(REPO),
            command=[sys.executable, "experiment.py", "--seed", "{seed}"],
            seeds=[11], run_timeout=60, idempotency_key="exec-idem-001")
        ref2 = await svc.start_execution(
            project["id"], protocol["id"], protocol["version"],
            working_directory=str(REPO),
            command=[sys.executable, "experiment.py", "--seed", "{seed}"],
            seeds=[11], run_timeout=60, idempotency_key="exec-idem-001")
        assert ref1["workflow_id"] == ref2["workflow_id"]
        assert len(await svc.list_runs(project["id"])) == 1  # §19.4

    async def test_confirmatory_requires_primary_metric(self, svc, project):
        body = protocol_body()
        body["metrics"] = {"primary": []}
        with pytest.raises(ValidationFailedError):
            await svc.create_protocol(project["id"], body)

    async def test_approved_protocol_version_frozen(self, svc, project):
        p1 = await svc.create_protocol(project["id"], protocol_body(),
                                       protocol_key="exp_frozen")
        await svc.approve_protocol(p1["id"])
        p2 = await svc.create_protocol(project["id"], protocol_body(),
                                       protocol_key="exp_frozen")
        assert p2["version"] == 2 and p2["status"] == "draft"
        v1 = await svc.get_protocol(p1["id"])
        assert v1["status"] == "approved" and v1["version"] == 1
        with pytest.raises(ResourceConflictError):
            await svc.approve_protocol(p1["id"])


class TestIntegrityDriftDetection:
    async def test_tampered_metric_impl_blocked(self, svc, project, tmp_path):
        """AC-05: modifying the metric implementation after approval is caught."""
        import shutil

        tampered = tmp_path / "repo"
        shutil.copytree(REPO, tampered)
        metrics_file = tampered / "metrics.py"
        metrics_file.write_text(
            metrics_file.read_text(encoding="utf-8") + "\n# stealth edit\n",
            encoding="utf-8")

        protocol = await svc.create_protocol(project["id"], protocol_body())
        await svc.approve_protocol(protocol["id"])
        await svc.start_execution(
            project["id"], protocol["id"], protocol["version"],
            working_directory=str(tampered),
            command=[sys.executable, "experiment.py", "--seed", "{seed}"],
            seeds=[11], run_config={"splits": {"test": "test-v1"}}, run_timeout=60)
        runs = await svc.list_runs(project["id"])
        await wait_runs_terminal(svc, project["id"])
        report = await svc.integrity_check(runs[0]["id"])
        assert report["verdict"] == "blocked", report
        drift = next(c for c in report["checks"]
                     if c["check"] == "metric_definition_drift")
        assert drift["status"] == "fail" and "漂移" in drift["detail"]

    async def test_test_set_config_drift_blocked(self, svc, project):
        """AC-05: test-split config drift vs protocol is blocked."""
        protocol = await svc.create_protocol(project["id"], protocol_body())
        await svc.approve_protocol(protocol["id"])
        await svc.start_execution(
            project["id"], protocol["id"], protocol["version"],
            working_directory=str(REPO),
            command=[sys.executable, "experiment.py", "--seed", "{seed}"],
            seeds=[11],
            run_config={"splits": {"test": "test-v2-peeked"}}, run_timeout=60)
        runs = await svc.list_runs(project["id"])
        await wait_runs_terminal(svc, project["id"])
        report = await svc.integrity_check(runs[0]["id"])
        assert report["verdict"] == "blocked"
        leak = next(c for c in report["checks"] if c["check"] == "test_set_isolation")
        assert leak["status"] == "fail"
