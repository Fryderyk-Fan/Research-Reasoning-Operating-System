"""Result integrity gates (spec §10.6, FR-020).

Pure, deterministic checks over (protocol, runs, metrics, configs). Each check
returns pass/warn/fail with concrete evidence references. Verdict rules:
- any `fail` on protocol version / metric drift / test-set leakage -> blocked
- other fails -> requires_review
- only warnings -> passed_with_warnings
These gates never modify runs; they gate the *promotion of claims* (§10.6).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from domain.schemas.agent_io import IntegrityCheckResult, IntegrityReportSchema


@dataclass
class RunFacts:
    run_id: str
    state: str
    seed: int | None
    protocol_version: int
    metrics: list[dict[str, Any]]          # [{metric_name, value, step, split, is_primary}]
    config: dict[str, Any]                 # resolved run config
    code_diff_hash: str = ""
    metric_impl_hashes: dict[str, str] | None = None  # metric_id -> sha256 of impl file


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def check_protocol_version(protocol: dict[str, Any], runs: list[RunFacts]) -> IntegrityCheckResult:
    approved = protocol.get("version")
    mismatched = [r.run_id for r in runs if r.protocol_version != approved]
    if mismatched:
        return IntegrityCheckResult(
            check="protocol_version_match", status="fail",
            detail=f"运行 {mismatched} 的协议版本与批准版本 v{approved} 不一致",
            evidence_refs=mismatched,
        )
    return IntegrityCheckResult(check="protocol_version_match", status="pass",
                                detail=f"全部运行绑定批准版本 v{approved}")


def check_metric_definition_drift(protocol: dict[str, Any],
                                  runs: list[RunFacts]) -> IntegrityCheckResult:
    body = protocol.get("body", {})
    primary = (body.get("metrics") or {}).get("primary", [])
    problems: list[str] = []
    refs: list[str] = []
    for metric in primary:
        recorded_hash = metric.get("implementation_hash")
        impl_ref = metric.get("implementation_ref")
        if not recorded_hash:
            problems.append(f"主指标 {metric.get('id')} 未登记实现哈希，无法检测事后修改")
            continue
        for run in runs:
            actual = (run.metric_impl_hashes or {}).get(metric.get("id", ""))
            if actual is None and impl_ref:
                problems.append(f"运行 {run.run_id} 缺少指标实现文件 {impl_ref}")
                refs.append(run.run_id)
            elif actual and actual != recorded_hash:
                problems.append(
                    f"运行 {run.run_id} 的主指标 {metric.get('id')} 实现哈希漂移："
                    f"{actual[:12]} != {recorded_hash[:12]}")
                refs.append(run.run_id)
    if any("漂移" in p for p in problems):
        return IntegrityCheckResult(check="metric_definition_drift", status="fail",
                                    detail="；".join(problems), evidence_refs=refs)
    if problems:
        return IntegrityCheckResult(check="metric_definition_drift", status="warn",
                                    detail="；".join(problems))
    return IntegrityCheckResult(check="metric_definition_drift", status="pass",
                                detail="主指标实现哈希与协议一致")


def check_primary_metric_presence(protocol: dict[str, Any],
                                  runs: list[RunFacts]) -> IntegrityCheckResult:
    body = protocol.get("body", {})
    primary_ids = [m.get("id") for m in (body.get("metrics") or {}).get("primary", [])]
    missing: list[str] = []
    for run in runs:
        if run.state != "succeeded":
            continue
        logged = {m["metric_name"] for m in run.metrics}
        for pid in primary_ids:
            if pid not in logged:
                missing.append(f"{run.run_id}:{pid}")
    if missing:
        return IntegrityCheckResult(
            check="primary_metric_presence", status="fail",
            detail=f"成功运行缺少主指标记录: {missing}",
            evidence_refs=[m.split(":")[0] for m in missing],
        )
    return IntegrityCheckResult(check="primary_metric_presence", status="pass",
                                detail="全部成功运行均记录主指标")


def check_test_set_isolation(protocol: dict[str, Any],
                             runs: list[RunFacts]) -> IntegrityCheckResult:
    body = protocol.get("body", {})
    leaks: list[str] = []
    refs: list[str] = []
    for run in runs:
        cfg = run.config or {}
        # config-level flags that indicate tuning/selection on test
        for key in ("tune_on_test", "select_on_test", "early_stop_on_test", "test_as_val"):
            if cfg.get(key):
                leaks.append(f"{run.run_id}: 配置 {key}=true")
                refs.append(run.run_id)
        # training-step metrics logged on test split suggest test-in-loop
        train_steps = [m for m in run.metrics if m.get("split") == "train" and m.get("step")]
        test_stepped = [m for m in run.metrics
                        if m.get("split") == "test" and m.get("step") is not None
                        and m.get("step") > 0]
        if train_steps and test_stepped and cfg.get("model_selection", "") == "test":
            leaks.append(f"{run.run_id}: 模型选择使用 test split")
            refs.append(run.run_id)
    datasets = body.get("datasets") or []
    for ds in datasets:
        expected = (ds.get("splits") or {}).get("test")
        for run in runs:
            actual = (run.config.get("splits") or {}).get("test")
            if expected and actual and actual != expected:
                leaks.append(f"{run.run_id}: 测试集版本 {actual} != 协议 {expected}")
                refs.append(run.run_id)
    if leaks:
        return IntegrityCheckResult(check="test_set_isolation", status="fail",
                                    detail="；".join(leaks), evidence_refs=refs)
    return IntegrityCheckResult(check="test_set_isolation", status="pass",
                                detail="未发现测试集用于训练/选择的证据")


def check_seed_coverage(protocol: dict[str, Any], runs: list[RunFacts]) -> IntegrityCheckResult:
    expected = set((protocol.get("body", {}).get("reproducibility") or {}).get("seeds", []))
    if not expected:
        return IntegrityCheckResult(check="seed_coverage", status="warn",
                                    detail="协议未预注册种子列表")
    reported = {r.seed for r in runs if r.state == "succeeded" and r.seed is not None}
    missing = expected - reported
    if missing:
        return IntegrityCheckResult(
            check="seed_coverage", status="fail",
            detail=f"协议预注册种子 {sorted(expected)} 中 {sorted(missing)} 缺少成功运行记录",
            evidence_refs=[r.run_id for r in runs],
        )
    return IntegrityCheckResult(check="seed_coverage", status="pass",
                                detail=f"全部 {len(expected)} 个预注册种子均有成功运行")


def check_failed_run_reporting(protocol: dict[str, Any],
                               runs: list[RunFacts]) -> IntegrityCheckResult:
    failed = [r for r in runs if r.state in ("failed", "timed_out", "cancelled")]
    excluded_without_reason = [
        r for r in failed
        if not (r.config.get("exclusion_reason") or "").strip()
    ]
    if excluded_without_reason:
        return IntegrityCheckResult(
            check="failed_run_reporting", status="warn",
            detail=f"{len(excluded_without_reason)} 个失败/取消运行未记录排除原因，"
                   "解释时必须一并报告",
            evidence_refs=[r.run_id for r in excluded_without_reason],
        )
    return IntegrityCheckResult(check="failed_run_reporting", status="pass",
                                detail=f"失败运行 {len(failed)} 个均有记录")


def check_baseline_fairness(protocol: dict[str, Any], runs: list[RunFacts]) -> IntegrityCheckResult:
    baselines = protocol.get("body", {}).get("baselines") or []
    if not baselines:
        return IntegrityCheckResult(check="baseline_fairness", status="warn",
                                    detail="协议未声明基线；比较性结论受限")
    problems: list[str] = []
    for baseline in baselines:
        expected_commit = baseline.get("code_commit")
        for run in runs:
            if run.config.get("is_baseline") and expected_commit:
                if run.config.get("code_commit") != expected_commit:
                    problems.append(
                        f"基线运行 {run.run_id} 代码版本 {run.config.get('code_commit', '')[:12]} "
                        f"!= 协议 {expected_commit[:12]}")
    if problems:
        return IntegrityCheckResult(check="baseline_fairness", status="fail",
                                    detail="；".join(problems))
    return IntegrityCheckResult(check="baseline_fairness", status="pass",
                                detail="基线条件与协议一致或未涉及")


def check_post_hoc_selection(protocol: dict[str, Any],
                             aggregation: dict[str, Any] | None) -> IntegrityCheckResult:
    aggregation = aggregation or {}
    rule = str((protocol.get("body", {}).get("analysis_plan") or {}).get("aggregation", ""))
    used = str(aggregation.get("method", ""))
    if "best" in used.lower() and "全部" in rule:
        return IntegrityCheckResult(
            check="post_hoc_selection", status="fail",
            detail=f"协议要求报告全部 seed，但聚合使用了 '{used}'（事后最优选择）",
        )
    if aggregation.get("exploratory_as_confirmatory"):
        return IntegrityCheckResult(
            check="post_hoc_selection", status="fail",
            detail="探索性结果被当作预注册验证结果报告",
        )
    return IntegrityCheckResult(check="post_hoc_selection", status="pass",
                                detail="未发现事后选择证据")


BLOCKING_CHECKS = {"protocol_version_match", "metric_definition_drift", "test_set_isolation"}


def run_integrity_checks(
    protocol: dict[str, Any],
    runs: list[RunFacts],
    *,
    aggregation: dict[str, Any] | None = None,
) -> IntegrityReportSchema:
    checks = [
        check_protocol_version(protocol, runs),
        check_metric_definition_drift(protocol, runs),
        check_primary_metric_presence(protocol, runs),
        check_test_set_isolation(protocol, runs),
        check_seed_coverage(protocol, runs),
        check_failed_run_reporting(protocol, runs),
        check_baseline_fairness(protocol, runs),
        check_post_hoc_selection(protocol, aggregation),
    ]
    fails = [c for c in checks if c.status == "fail"]
    warns = [c for c in checks if c.status == "warn"]
    if any(c.check in BLOCKING_CHECKS for c in fails):
        verdict = "blocked"
    elif fails:
        verdict = "requires_review"
    elif warns:
        verdict = "passed_with_warnings"
    else:
        verdict = "passed"
    return IntegrityReportSchema(
        run_group_id=aggregation.get("run_group_id", "") if aggregation else "",
        run_ids=[r.run_id for r in runs],
        protocol_id=str(protocol.get("id", "")),
        verdict=verdict,
        checks=checks,
    )
