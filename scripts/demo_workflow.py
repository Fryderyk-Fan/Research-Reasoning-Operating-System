"""End-to-end reproducible research workflow demo (deliverable §24-5).

Runs the FULL closed loop against the configured database with real components:
  PDF import -> evidence search -> idea audit (blind pre-critic) -> hypotheses
  -> protocol draft -> human approval -> REAL sandbox execution (3 seeds)
  -> integrity check -> interpretation -> approval -> belief update
  -> failure memory -> second idea recalls the failure -> report export.

Honesty notes:
- The LLM provider defaults to the deterministic local stub (no external
  credentials required); every agent output is labelled with its provider.
- The experiment is a REAL subprocess run of tests/fixtures_repo (a genuine,
  deterministic computation) — no hardcoded metrics anywhere in the platform.
- Synthetic data: only the fixture experiment's generated signal; all platform
  records are real database rows produced by the real pipeline.

Usage:  python scripts/demo_workflow.py [--keep]
Requires: DATABASE_URL pointing at a migrated database (scripts/migrate.py).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages"))
sys.path.insert(0, str(ROOT / "services" / "api"))

# Windows consoles default to GBK; paper text contains arbitrary Unicode.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO = ROOT / "tests" / "fixtures_repo"
PDF = ROOT / "evals" / "fixtures" / "attention_is_all_you_need.pdf"

STEP = 0


def step(title: str) -> None:
    global STEP
    STEP += 1
    print(f"\n{'=' * 70}\n[{STEP:02d}] {title}\n{'=' * 70}")


async def main() -> None:
    import httpx
    from app.main import create_app
    from domain.db import get_engine
    from workflows.graphs import register_all

    register_all()
    engine = get_engine()
    async with engine.connect() as conn:  # fail fast with a clear message
        from sqlalchemy import text

        try:
            await conn.execute(text("SELECT 1"))
        except Exception as exc:
            print(f"数据库不可用: {exc}\n请先启动 PostgreSQL 并运行 scripts/migrate.py upgrade")
            return

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://demo",
                                 timeout=120) as client:
        # ---------------------------------------------------------- 0. auth
        step("注册研究者账户（本地开发认证）")
        email = f"demo_{uuid.uuid4().hex[:6]}@researchos.local"
        r = await client.post("/api/v1/auth/register", json={
            "email": email, "password": "demo-password-123",
            "display_name": "Demo 研究者"})
        r.raise_for_status()
        headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
        print(f"用户: {email}")

        # ------------------------------------------------------- 1. project
        step("创建研究项目与 Research Contract")
        r = await client.post("/api/v1/projects", json={
            "title": "跨尺度生成结构失配研究（演示）",
            "description": "演示完整科研闭环", "research_types": ["phenomenon_explanation"]},
            headers=headers)
        r.raise_for_status()
        project = r.json()
        pid = project["id"]
        r = await client.post(f"/api/v1/projects/{pid}/contracts", json={
            "title": "跨尺度失配研究",
            "problem_statement": "在给定模型与数据条件下，某些跨尺度统计依赖无法可靠复现",
            "objectives": ["找到失配发生环节", "检验竞争性机制假设"],
            "constraints": {"compute_budget_gpu_hours": 0},
            "primary_success_criteria": ["可重复的机制区分证据"],
            "stop_or_pivot_conditions": ["关键现象未能复现"]}, headers=headers)
        r.raise_for_status()
        contract = r.json()
        await client.post(f"/api/v1/contracts/{contract['id']}/approve", headers=headers)
        print(f"项目 {pid[:8]} · Contract v{contract['version']} 已批准")

        # -------------------------------------------------- 2. PDF ingestion
        if PDF.exists():
            step("导入真实论文 PDF（解析→span→抽取→索引）")
            r = await client.post(
                "/api/v1/documents/import",
                files={"file": ("attention.pdf", PDF.read_bytes(), "application/pdf")},
                data={"metadata_json": json.dumps({
                    "title": "Attention Is All You Need",
                    "authors": ["Vaswani et al."], "year": 2017,
                    "arxiv_id": "1706.03762"})},
                headers=headers)
            r.raise_for_status()
            job = r.json()
            print(f"导入任务 {job['job_id'][:8]}: {job['status']}")
            r = await client.post("/api/v1/evidence/search", json={
                "query": "multi-head attention 机制与局限",
                "project_id": pid,
                "scope": {"local": True, "external": False, "experiments": True}},
                headers=headers)
            bundle = r.json()
            print(f"证据检索: {len(bundle['supporting'])} 条支持, "
                  f"{len(bundle['challenging'])} 条挑战; 覆盖={bundle['coverage']}")
            if bundle["supporting"]:
                top = bundle["supporting"][0]
                print(f"  首要证据: p.{top['source'].get('page')} "
                      f"{top['statement'][:80]}…")
        else:
            print("（跳过 PDF 导入：evals/fixtures 中无示例论文）")

        # ---------------------------------------------------- 3. idea audit
        step("Idea 审查：独立预审（盲）→ 证据 → 理论 → 后审 → 候选假设")
        r = await client.post("/api/v1/research/idea-audits", json={
            "project_id": pid,
            "observed_problem": "生成模型难以复现跨尺度统计结构（演示观测，差异 0.31）",
            "proposed_method": "添加跨尺度注意力模块",
            "observation_measurement": {"statistic": "cross_scale_gap", "value": 0.31},
            "observation_conditions": {"dataset": "demo-ds"},
            "theory_checks": [{"kind": "aliasing_demo"}],
        }, headers=headers)
        r.raise_for_status()
        ref = r.json()
        wf = ref["workflow_id"]
        snap = (await client.get(ref["status_url"], headers=headers)).json()
        print(f"工作流 {wf[:8]} 状态: {snap['state']}")
        detail = (await client.get(f"/api/v1/workflows/{wf}/audit",
                                   headers=headers)).json()
        for audit in detail["audits"]:
            a = audit["audit"]
            print(f"  [{audit['phase']}] premise_status={a['premise_status']} · "
                  f"模型={audit['model']}")
            print(f"    可见性策略: {audit['context_visibility'].get('policy')}")
            for c in a["checks"]:
                if c["severity"] == "high":
                    print(f"    [高] {c['check']}: {c['finding'][:70]}")
        hypotheses = (await client.get(f"/api/v1/projects/{pid}",
                                       headers=headers)).json()["hypotheses"]
        print(f"候选假设: {len(hypotheses)} 个（均为 pending_review 草稿）")
        # human approves the audit review checkpoint
        await client.post(
            f"/api/v1/approvals/{snap['waiting_approval_id']}/decide",
            json={"decision": "approve", "note": "认可审查结论，进入实验设计"},
            headers=headers)
        print("人工检查点已批准")

        # --------------------------------------------- 4. protocol + gate
        step("实验协议：未批准不可执行 → 批准后冻结版本")
        impl_hash = hashlib.sha256((REPO / "metrics.py").read_bytes()).hexdigest()
        hyp_ids = [h["id"] for h in hypotheses[:2]]
        r = await client.post("/api/v1/protocols", json={
            "project_id": pid, "hypothesis_ids": hyp_ids,
            "body": {
                "research_purpose": "检验跨尺度交互是否解释统计失配",
                "experiment_mode": "confirmatory",
                "hypotheses": hyp_ids,
                "predictions": [{
                    "condition": "控制容量后单独增加跨尺度交互",
                    "expected_observation": "cross_scale_gap 稳定降低",
                    "challenges_hypothesis_if": "在预设检测能力下无预测方向变化"}],
                "variables": {"independent": ["交互开关"],
                              "dependent": ["cross_scale_gap"],
                              "controlled": ["数据生成", "预算"],
                              "potential_confounders": ["随机种子"]},
                "datasets": [{"dataset_id": "synthetic-v1",
                              "splits": {"test": "test-v1"}}],
                "baselines": [{"baseline_id": "no_interaction",
                               "code_commit": "fixture"}],
                "metrics": {"primary": [{
                    "id": "cross_scale_gap",
                    "definition": "相邻尺度二阶矩差异（metrics.py，哈希锁定）",
                    "direction": "minimize", "evaluation_split": "test",
                    "implementation_ref": "metrics.py",
                    "implementation_hash": impl_hash}]},
                "reproducibility": {"seeds": [11, 23, 37]},
                "resource_limits": {"gpu_hours": 0},
                "analysis_plan": {"aggregation": "报告全部 seed 与汇总统计"},
                "prohibited_changes": ["未经版本升级更改主指标"],
                "command_template": [sys.executable, "experiment.py", "--seed", "{seed}"],
            }}, headers=headers)
        r.raise_for_status()
        protocol = r.json()
        # attempt to run WITHOUT approval -> must be refused
        r = await client.post("/api/v1/research/executions", json={
            "project_id": pid, "protocol_id": protocol["id"],
            "protocol_version": protocol["version"],
            "working_directory": str(REPO),
            "command": [sys.executable, "experiment.py", "--seed", "{seed}"],
            "seeds": [11]}, headers=headers)
        blocked = (await client.get(r.json()["status_url"], headers=headers)).json()
        print(f"未批准执行尝试 → {blocked['state']}: "
              f"{(blocked.get('error') or {}).get('error', '')[:60]}")
        await client.post(f"/api/v1/protocols/{protocol['id']}/approve", headers=headers)
        print(f"协议 {protocol['protocol_key']} v{protocol['version']} 已批准（版本冻结）")

        # ------------------------------------------ 5. real execution loop
        step("真实沙箱执行（3 seeds）→ 指标/日志/产物入库")
        r = await client.post("/api/v1/research/executions", json={
            "project_id": pid, "protocol_id": protocol["id"],
            "protocol_version": protocol["version"],
            "working_directory": str(REPO),
            "command": [sys.executable, "experiment.py", "--seed", "{seed}"],
            "seeds": [11, 23, 37],
            "sanity_check_command": [sys.executable, "test_sanity.py"],
            "hypothesis_ids": hyp_ids,
            "run_config": {"splits": {"test": "test-v1"}, "code_commit": "fixture",
                           "is_baseline": True},
            "run_timeout": 120}, headers=headers)
        ref = r.json()
        wf2 = ref["workflow_id"]
        for _ in range(240):
            runs = (await client.get(f"/api/v1/runs?project_id={pid}",
                                     headers=headers)).json()
            states = []
            for run in runs:
                rr = await client.post(f"/api/v1/runs/{run['id']}/refresh",
                                       headers=headers)
                states.append(rr.json()["state"])
            if states and all(s in ("succeeded", "failed", "cancelled", "timed_out")
                              for s in states):
                break
            await asyncio.sleep(0.5)
        print(f"运行状态: {states}")
        for run in runs:
            metrics = (await client.get(f"/api/v1/runs/{run['id']}/metrics",
                                        headers=headers)).json()
            primary = next((m for m in metrics
                            if m["metric_name"] == "cross_scale_gap"), None)
            if primary:
                print(f"  run {run['id'][:8]} seed={run['seed']}: "
                      f"cross_scale_gap={primary['points'][0]['value']:.4f}")
        r = await client.post(f"/api/v1/workflows/{wf2}/resume", headers=headers)
        snap = r.json()
        print(f"工作流推进至: {snap['state']}（等待解释审核）")

        # -------------------------------------- 6. integrity + interpretation
        step("完整性审查 + 结果解释（区分可支持/不可支持结论）")
        reports = (await client.get(f"/api/v1/integrity-reports?project_id={pid}",
                                    headers=headers)).json()
        print(f"完整性判定: {reports[0]['verdict']}")
        for c in reports[0]["checks"]:
            mark = {"pass": "✓", "warn": "!", "fail": "✗"}[c["status"]]
            print(f"  {mark} {c['check']}: {c['detail'][:60]}")
        interps = (await client.get(f"/api/v1/interpretations?project_id={pid}",
                                    headers=headers)).json()
        interp = interps[0]
        for s in interp["supported_conclusions"]:
            print(f"  支持: {s['text'][:80]} (证据: {len(s['evidence_refs'])} runs)")
        for s in interp["unsupported_conclusions"][:2]:
            print(f"  不可支持: {s[:70]}")
        await client.post(
            f"/api/v1/approvals/{snap['waiting_approval_id']}/decide",
            json={"decision": "approve", "note": "解释与证据一致"}, headers=headers)
        print("解释已人工批准 → 假设状态更新 + 失败记忆写入")

        # --------------------------------------------- 7. failure recall
        step("负结果记忆：新 Idea 自动召回历史失败")
        failures = (await client.get(f"/api/v1/projects/{pid}/failures",
                                     headers=headers)).json()
        print(f"失败案例: {len(failures)} 条 · 条件: "
              f"{json.dumps(failures[0]['conditions'], ensure_ascii=False)[:100]}")
        r = await client.post("/api/v1/research/idea-audits", json={
            "project_id": pid,
            "observed_problem": "跨尺度统计结构失配，考虑重试交互模块",
            "proposed_method": "增加跨尺度交互模块",
            "observation_measurement": {"statistic": "cross_scale_gap", "value": 0.30},
        }, headers=headers)
        wf3 = r.json()["workflow_id"]
        detail = (await client.get(f"/api/v1/workflows/{wf3}/audit",
                                   headers=headers)).json()
        pre = next(a for a in detail["audits"] if a["phase"] == "pre_design")
        hist = next(c for c in pre["audit"]["checks"]
                    if c["check"] == "historical_conflict")
        print(f"历史冲突检查: [{hist['severity']}] {hist['finding']}")

        # ------------------------------------------------- 8. timeline/report
        step("研究时间线与可追溯报告")
        events = (await client.get(f"/api/v1/projects/{pid}/timeline?limit=200",
                                   headers=headers)).json()
        print(f"时间线事件: {len(events)} 条")
        claims = (await client.get(f"/api/v1/claims?project_id={pid}",
                                   headers=headers)).json()
        decisions = (await client.get(f"/api/v1/projects/{pid}/decisions",
                                      headers=headers)).json()
        print(f"Claims: {len(claims)} · 决策: {len(decisions)}")
        print("\n演示完成：从论文导入到证据更新与失败记忆的完整闭环均已真实执行。")
        print("说明：模型认知由 local_stub 提供（确定性规则）；接入真实模型后")
        print("同一闭环直接复用，无需修改业务流程（见 docs/deployment.md）。")


if __name__ == "__main__":
    asyncio.run(main())
