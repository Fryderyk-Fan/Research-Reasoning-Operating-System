"""`researchos demo` — full research loop through the service facade.

Real components end to end: PDF ingestion, blind audit workflow, protocol
gate, REAL sandbox execution (3 seeds), integrity checks, interpretation,
failure memory and recall. The LLM is the deterministic local stub (labelled
on every invocation); configure a real provider for scientific depth.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "tests" / "fixtures_repo"
PDF = ROOT / "evals" / "fixtures" / "attention_is_all_you_need.pdf"

STEP = 0


def step(title: str) -> None:
    global STEP
    STEP += 1
    print(f"\n{'=' * 66}\n[{STEP:02d}] {title}\n{'=' * 66}")


async def run_demo() -> int:
    from appsvc import ResearchOS, bootstrap_local
    from domain.db import get_engine, get_session_factory

    try:
        from sqlalchemy import text

        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        print(f"数据库不可用: {exc}\n先运行 bash scripts/dev_db.sh start && researchos migrate")
        return 1

    factory = get_session_factory()
    async with factory() as session:
        svc = ResearchOS(session, await bootstrap_local(session))

        step("创建研究项目与 Research Contract")
        project = await svc.create_project(
            f"跨尺度生成结构失配研究（演示 {uuid.uuid4().hex[:4]}）",
            "演示完整科研闭环", ["phenomenon_explanation"])
        pid = project["id"]
        contract = await svc.create_contract(
            pid, title="跨尺度失配研究",
            problem_statement="在给定模型与数据条件下，某些跨尺度统计依赖无法可靠复现",
            objectives=["找到失配发生环节", "检验竞争性机制假设"],
            constraints={"compute_budget_gpu_hours": 0},
            primary_success_criteria=["可重复的机制区分证据"],
            stop_or_pivot_conditions=["关键现象未能复现"])
        await svc.approve_contract(contract["id"])
        print(f"项目 {pid[:8]} · Contract v{contract['version']} 已批准")

        if PDF.exists():
            step("导入真实论文 PDF（解析→span→抽取→索引）")
            job = await svc.import_pdf(
                PDF.read_bytes(), "attention.pdf",
                {"title": "Attention Is All You Need",
                 "authors": ["Vaswani et al."], "year": 2017,
                 "arxiv_id": "1706.03762"})
            print(f"导入: {job['status']}")
            bundle = await svc.search_evidence(
                "multi-head attention 机制与局限", project_id=pid)
            print(f"证据: {len(bundle['supporting'])} 支持 / "
                  f"{len(bundle['challenging'])} 挑战 · 覆盖={bundle['coverage']}")
            if bundle["supporting"]:
                top = bundle["supporting"][0]
                print(f"  首要证据 p.{top['source'].get('page')}: "
                      f"{top['statement'][:70]}…")

        step("Idea 审查（自主工作流：盲预审→证据→理论→后审→候选假设）")
        ref = await svc.start_idea_audit(
            pid, "生成模型难以复现跨尺度统计结构（演示观测，差异 0.31）",
            proposed_method="添加跨尺度注意力模块",
            observation_measurement={"statistic": "cross_scale_gap", "value": 0.31},
            observation_conditions={"dataset": "demo-ds"},
            theory_checks=[{"kind": "aliasing_demo"}])
        print(f"工作流 {ref['workflow_id'][:8]} 状态: {ref['state']}")
        detail = await svc.workflow_audit(ref["workflow_id"])
        for a in detail["audits"]:
            print(f"  [{a['phase']}] premise_status={a['audit']['premise_status']}"
                  f" · 模型={a['model']}")
            print(f"    可见性: {a['context_visibility'].get('policy')}")
            for c in a["audit"]["checks"]:
                if c["severity"] == "high":
                    print(f"    [高] {c['check']}: {c['finding'][:60]}")
        wf = await svc.get_workflow(ref["workflow_id"])
        await svc.decide_approval(wf["waiting_approval_id"], "approve",
                                  note="认可审查结论", user_confirmation="演示批准")
        print("人工检查点已批准")
        overview = await svc.project_overview(pid)
        hypotheses = overview["hypotheses"]
        print(f"候选假设: {len(hypotheses)} 个（pending_review 草稿）")

        step("实验协议：未批准不可执行 → 批准冻结版本")
        impl_hash = hashlib.sha256((REPO / "metrics.py").read_bytes()).hexdigest()
        hyp_ids = [h["id"] for h in hypotheses[:2]]
        protocol = await svc.create_protocol(pid, {
            "research_purpose": "检验跨尺度交互是否解释统计失配",
            "experiment_mode": "confirmatory",
            "hypotheses": hyp_ids,
            "predictions": [{"condition": "控制容量后单独增加跨尺度交互",
                             "expected_observation": "cross_scale_gap 稳定降低",
                             "challenges_hypothesis_if": "预设检测能力下无预测方向变化"}],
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
        }, hypothesis_ids=hyp_ids)
        blocked = await svc.start_execution(
            pid, protocol["id"], protocol["version"],
            working_directory=str(REPO),
            command=[sys.executable, "experiment.py", "--seed", "{seed}"],
            seeds=[11])
        print(f"未批准执行尝试 → {blocked['state']}: "
              f"{(blocked.get('error') or {}).get('error', '')[:50]}")
        await svc.approve_protocol(protocol["id"])
        print(f"协议 {protocol['protocol_key']} v{protocol['version']} 已批准")

        step("真实沙箱执行（3 seeds）→ 指标/日志/产物入库")
        ref = await svc.start_execution(
            pid, protocol["id"], protocol["version"],
            working_directory=str(REPO),
            command=[sys.executable, "experiment.py", "--seed", "{seed}"],
            seeds=[11, 23, 37],
            sanity_check_command=[sys.executable, "test_sanity.py"],
            run_config={"splits": {"test": "test-v1"}, "code_commit": "fixture",
                        "is_baseline": True},
            hypothesis_ids=hyp_ids, run_timeout=120)
        for _ in range(240):
            runs = await svc.list_runs(pid)
            states = []
            for r in runs:
                rr = await svc.refresh_run(r["id"])
                states.append(rr["state"])
            if states and all(s in ("succeeded", "failed", "cancelled", "timed_out")
                              for s in states):
                break
            await asyncio.sleep(0.5)
        print(f"运行状态: {states}")
        for r in runs:
            metrics = await svc.run_metrics(r["id"])
            primary = next((m for m in metrics
                            if m["metric_name"] == "cross_scale_gap"), None)
            if primary:
                print(f"  run {r['id'][:8]} seed={r['seed']}: "
                      f"cross_scale_gap={primary['points'][0]['value']:.4f}")
        wf = await svc.resume_workflow(ref["workflow_id"])
        print(f"工作流推进至: {wf['state']}（等待解释审核）")

        step("完整性审查 + 结果解释（区分可支持/不可支持结论）")
        reports = await svc.list_integrity_reports(pid)
        print(f"完整性判定: {reports[0]['verdict']}")
        for c in reports[0]["checks"]:
            mark = {"pass": "✓", "warn": "!", "fail": "✗"}[c["status"]]
            print(f"  {mark} {c['check']}: {c['detail'][:56]}")
        interps = await svc.list_interpretations(pid)
        for s in interps[0]["supported_conclusions"]:
            print(f"  支持: {s['text'][:70]} (证据 {len(s['evidence_refs'])} runs)")
        for s in interps[0]["unsupported_conclusions"][:2]:
            print(f"  不可支持: {s[:64]}")
        wf = await svc.get_workflow(ref["workflow_id"])
        await svc.decide_approval(wf["waiting_approval_id"], "approve",
                                  note="解释与证据一致", user_confirmation="演示批准")
        print("解释已批准 → 假设状态更新 + 失败记忆写入")

        step("负结果记忆：新 Idea 自动召回历史失败")
        failures = await svc.list_failures(pid)
        print(f"失败案例: {len(failures)} 条 · 条件: "
              f"{json.dumps(failures[0]['conditions'], ensure_ascii=False)[:90]}")
        ref = await svc.start_idea_audit(
            pid, "跨尺度统计结构失配，考虑重试交互模块",
            proposed_method="增加跨尺度交互模块",
            observation_measurement={"statistic": "cross_scale_gap", "value": 0.30})
        detail = await svc.workflow_audit(ref["workflow_id"])
        pre = next(a for a in detail["audits"] if a["phase"] == "pre_design")
        hist = next(c for c in pre["audit"]["checks"]
                    if c["check"] == "historical_conflict")
        print(f"历史冲突检查: [{hist['severity']}] {hist['finding']}")

        step("时间线与可追溯导出")
        events = await svc.timeline(pid, limit=200)
        claims = await svc.list_claims(pid)
        decisions = await svc.list_decisions(pid)
        print(f"时间线事件: {len(events)} · Claims: {len(claims)} · "
              f"决策: {len(decisions)}")
        await session.commit()

    print("\n演示完成：论文→盲审→门禁→真实执行→完整性→解释→失败记忆，全部真实执行。")
    print("模型认知由 local_stub 提供；配置真实模型后同一闭环直接复用。")
    return 0
