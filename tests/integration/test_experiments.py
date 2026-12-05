"""Experiment loop integration tests (AC-03/04/05, FR-015..021).

Real protocol approval gates, real subprocess execution of the fixture repo,
real metric ingestion, real integrity checks, real interpretation + belief
update. Nothing is mocked except the LLM provider (deterministic local stub).
"""
from __future__ import annotations

import asyncio
import hashlib
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1] / "fixtures_repo"


def _metric_impl_hash() -> str:
    return hashlib.sha256((REPO / "metrics.py").read_bytes()).hexdigest()


def _protocol_payload(project_id: str, *, mode: str = "confirmatory") -> dict:
    return {
        "project_id": project_id,
        "hypothesis_ids": [],
        "body": {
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
            "baselines": [{"baseline_id": "no_interaction",
                           "code_commit": "fixture"}],
            "metrics": {
                "primary": [{
                    "id": "cross_scale_gap",
                    "definition": "相邻尺度二阶矩差异（metrics.py）",
                    "direction": "minimize",
                    "evaluation_split": "test",
                    "implementation_ref": "metrics.py",
                    "implementation_hash": _metric_impl_hash(),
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
        },
    }


async def _wait_runs_terminal(client, headers, run_ids, timeout=90):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        states = []
        for rid in run_ids:
            resp = await client.post(f"/api/v1/runs/{rid}/refresh", headers=headers)
            states.append(resp.json()["state"])
        if all(s in ("succeeded", "failed", "cancelled", "timed_out") for s in states):
            return states
        await asyncio.sleep(0.5)
    raise TimeoutError(f"运行未在时限内结束: {states}")


class TestProtocolGate:
    async def test_unapproved_protocol_cannot_run(self, client, auth_headers, project):
        """§19.4 invariant: no approval -> PROTOCOL_APPROVAL_REQUIRED, no run."""
        resp = await client.post("/api/v1/protocols",
                                 json=_protocol_payload(project["id"]),
                                 headers=auth_headers)
        protocol = resp.json()
        resp = await client.post("/api/v1/research/executions", json={
            "project_id": project["id"],
            "protocol_id": protocol["id"],
            "protocol_version": protocol["version"],
            "working_directory": str(REPO),
        }, headers=auth_headers)
        # workflow starts (202) but must block at the verify node
        ref = resp.json()
        snapshot = (await client.get(ref["status_url"], headers=auth_headers)).json()
        assert snapshot["state"] in ("failed", "blocked")
        assert "PROTOCOL" in str(snapshot["error"]).upper() or \
            "批准" in str(snapshot["error"])

        # and no run rows exist
        resp = await client.get(
            f"/api/v1/runs?project_id={project['id']}", headers=auth_headers)
        assert resp.json() == []

    async def test_full_execution_loop(self, client, auth_headers, project, db_session):
        """AC-04: real isolated execution with real metrics/logs/artifacts."""
        resp = await client.post("/api/v1/protocols",
                                 json=_protocol_payload(project["id"]),
                                 headers=auth_headers)
        protocol = resp.json()

        # approve (human gate)
        resp = await client.post(
            f"/api/v1/protocols/{protocol['id']}/submit-approval",
            headers=auth_headers)
        assert resp.status_code == 200
        resp = await client.post(f"/api/v1/protocols/{protocol['id']}/approve",
                                 headers=auth_headers)
        assert resp.json()["status"] == "approved"

        # start execution workflow (3 seeds)
        resp = await client.post("/api/v1/research/executions", json={
            "project_id": project["id"],
            "protocol_id": protocol["id"],
            "protocol_version": protocol["version"],
            "working_directory": str(REPO),
            "command": [sys.executable, "experiment.py", "--seed", "{seed}"],
            "seeds": [11, 23, 37],
            "sanity_check_command": [sys.executable, "test_sanity.py"],
            "run_config": {"splits": {"test": "test-v1"},
                           "code_commit": "fixture", "is_baseline": True},
            "run_timeout": 120,
        }, headers=auth_headers)
        assert resp.status_code == 202, resp.text
        ref = resp.json()

        # workflow should be waiting on external jobs; collect run ids
        snapshot = (await client.get(ref["status_url"], headers=auth_headers)).json()
        assert snapshot["state"] in ("waiting_for_external_job", "running"), snapshot
        runs = (await client.get(
            f"/api/v1/runs?project_id={project['id']}",
            headers=auth_headers)).json()
        assert len(runs) == 3
        run_ids = [r["id"] for r in runs]

        # wait for real subprocesses to finish, then resume the workflow
        states = await _wait_runs_terminal(client, auth_headers, run_ids)
        assert all(s == "succeeded" for s in states), states

        resp = await client.post(f"/api/v1/workflows/{ref['workflow_id']}/resume",
                                 headers=auth_headers)
        snapshot = resp.json()
        # workflow proceeds through integrity + interpretation to human review
        assert snapshot["state"] == "waiting_for_human", snapshot

        # AC-04: complete run records (metrics, logs, artifacts, hashes)
        for rid in run_ids:
            detail = (await client.get(f"/api/v1/runs/{rid}",
                                       headers=auth_headers)).json()
            assert detail["state"] == "succeeded"
            assert detail["exit_code"] == 0
            metrics = (await client.get(f"/api/v1/runs/{rid}/metrics",
                                        headers=auth_headers)).json()
            names = {m["metric_name"] for m in metrics}
            assert "cross_scale_gap" in names, "主指标必须真实入库"
            primary = next(m for m in metrics if m["metric_name"] == "cross_scale_gap")
            assert primary["points"][0]["is_primary"] is True
            assert 0.0 <= primary["points"][0]["value"] <= 1.0
            artifacts = (await client.get(f"/api/v1/runs/{rid}/artifacts",
                                          headers=auth_headers)).json()
            assert any(a["metadata"].get("original_name") == "metrics.json" for a in artifacts)
            assert all(a["content_hash"] for a in artifacts)
            logs = (await client.get(f"/api/v1/runs/{rid}/logs",
                                     headers=auth_headers)).json()
            assert any("[experiment]" in line for line in logs["lines"])

        # integrity report exists and is clean for this well-behaved group
        reports = (await client.get(
            f"/api/v1/integrity-reports?project_id={project['id']}",
            headers=auth_headers)).json()
        assert reports
        import json as _json
        assert reports[0]["verdict"] in ("passed", "passed_with_warnings"), _json.dumps(reports[0]["checks"], ensure_ascii=False)

        # interpretation draft awaits human; approving applies belief update
        interps = (await client.get(
            f"/api/v1/interpretations?project_id={project['id']}",
            headers=auth_headers)).json()
        assert interps and interps[0]["review_status"] == "pending_review"
        assert interps[0]["unsupported_conclusions"], "必须列出不能支持的结论"

        snapshot = (await client.get(ref["status_url"], headers=auth_headers)).json()
        resp = await client.post(
            f"/api/v1/approvals/{snapshot['waiting_approval_id']}/decide",
            json={"decision": "approve", "note": "解释合理"}, headers=auth_headers)
        assert resp.json()["workflow"]["state"] == "completed"

        interps = (await client.get(
            f"/api/v1/interpretations?project_id={project['id']}",
            headers=auth_headers)).json()
        assert interps[0]["review_status"] == "human_verified"

    async def test_idempotent_run_submission(self, client, auth_headers, project):
        resp = await client.post("/api/v1/protocols",
                                 json=_protocol_payload(project["id"],
                                                        mode="exploratory"),
                                 headers=auth_headers)
        protocol = resp.json()
        resp = await client.post(f"/api/v1/protocols/{protocol['id']}/approve",
                                 headers=auth_headers)
        assert resp.status_code == 200
        # duplicate submissions with the same idempotency key return one run
        payload = {
            "project_id": project["id"],
            "protocol_id": protocol["id"],
            "protocol_version": protocol["version"],
            "working_directory": str(REPO),
            "command": [sys.executable, "experiment.py", "--seed", "{seed}"],
            "seeds": [11],
            "run_timeout": 60,
        }
        headers = {**auth_headers, "Idempotency-Key": "exec-idem-001"}
        ref1 = (await client.post("/api/v1/research/executions", json=payload,
                                  headers=headers)).json()
        ref2 = (await client.post("/api/v1/research/executions", json=payload,
                                  headers=headers)).json()
        assert ref1["workflow_id"] == ref2["workflow_id"]
        runs = (await client.get(
            f"/api/v1/runs?project_id={project['id']}",
            headers=auth_headers)).json()
        assert len(runs) == 1, "相同幂等键不得产生重复远程任务（§19.4）"


class TestIntegrityDriftDetection:
    async def test_tampered_metric_impl_blocked(self, client, auth_headers, project,
                                                tmp_path):
        """AC-05: modifying the metric implementation after approval is caught."""
        import shutil

        tampered = tmp_path / "repo"
        shutil.copytree(REPO, tampered)
        # tamper: secretly change the metric implementation
        metrics_file = tampered / "metrics.py"
        metrics_file.write_text(
            metrics_file.read_text(encoding="utf-8") +
            "\n# stealth edit: soften the metric\n", encoding="utf-8")

        resp = await client.post("/api/v1/protocols",
                                 json=_protocol_payload(project["id"]),
                                 headers=auth_headers)
        protocol = resp.json()
        await client.post(f"/api/v1/protocols/{protocol['id']}/approve",
                          headers=auth_headers)
        resp = await client.post("/api/v1/research/executions", json={
            "project_id": project["id"],
            "protocol_id": protocol["id"],
            "protocol_version": protocol["version"],
            "working_directory": str(tampered),
            "command": [sys.executable, "experiment.py", "--seed", "{seed}"],
            "seeds": [11],
            "run_config": {"splits": {"test": "test-v1"}},
            "run_timeout": 60,
        }, headers=auth_headers)
        ref = resp.json()
        runs = (await client.get(f"/api/v1/runs?project_id={project['id']}",
                                 headers=auth_headers)).json()
        await _wait_runs_terminal(client, auth_headers, [runs[0]["id"]])

        resp = await client.post(
            f"/api/v1/runs/{runs[0]['id']}/integrity-check", headers=auth_headers)
        report = resp.json()
        assert report["verdict"] == "blocked", report
        drift = next(c for c in report["checks"]
                     if c["check"] == "metric_definition_drift")
        assert drift["status"] == "fail"
        assert "漂移" in drift["detail"]

    async def test_test_set_config_drift_blocked(self, client, auth_headers, project):
        """AC-05: test-split config drift vs protocol is blocked."""
        resp = await client.post("/api/v1/protocols",
                                 json=_protocol_payload(project["id"]),
                                 headers=auth_headers)
        protocol = resp.json()
        await client.post(f"/api/v1/protocols/{protocol['id']}/approve",
                          headers=auth_headers)
        resp = await client.post("/api/v1/research/executions", json={
            "project_id": project["id"],
            "protocol_id": protocol["id"],
            "protocol_version": protocol["version"],
            "working_directory": str(REPO),
            "command": [sys.executable, "experiment.py", "--seed", "{seed}"],
            "seeds": [11],
            # drift: use a different test split than the protocol pinned
            "run_config": {"splits": {"test": "test-v2-peeked"}},
            "run_timeout": 60,
        }, headers=auth_headers)
        runs = (await client.get(f"/api/v1/runs?project_id={project['id']}",
                                 headers=auth_headers)).json()
        await _wait_runs_terminal(client, auth_headers, [runs[0]["id"]])
        resp = await client.post(
            f"/api/v1/runs/{runs[0]['id']}/integrity-check", headers=auth_headers)
        report = resp.json()
        assert report["verdict"] == "blocked"
        leak = next(c for c in report["checks"] if c["check"] == "test_set_isolation")
        assert leak["status"] == "fail"
