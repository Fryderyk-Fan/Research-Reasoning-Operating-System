"""Deterministic responders for LocalStubProvider (offline dev & tests).

Honesty contract (see model_gateway.LocalStubProvider):
- every output field is derived from the request context by explicit rules;
- evidence references are copied only from IDs present in the context;
- outputs are labelled via provider/model on the invocation record;
- they implement the *contract shape* of each role so the full system —
  context masking, schema validation, gates, workflows — runs for real offline.
  Scientific depth requires configuring a real model provider.
"""
from __future__ import annotations

import contextlib
import json
import re
from typing import Any

from domain.schemas.agent_io import (
    AgentResult,
    HypothesisProposal,
    InterpretationRecord,
    PaperExtraction,
    PremiseAudit,
    ProtocolBody,
    TheoryInvestigationResult,
)

_WORD = re.compile(r"[A-Za-z一-鿿][A-Za-z0-9_一-鿿-]*")


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _WORD.findall(text or "") if len(t) > 1}


def _overlap(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, min(len(ta), len(tb)))


def _context_from_messages(messages: list) -> dict[str, Any]:
    try:
        payload = json.loads(messages[-1].content)
        return payload.get("context", {}) if isinstance(payload, dict) else {}
    except (json.JSONDecodeError, IndexError, AttributeError):
        return {}


def _bundle(ctx: dict[str, Any]) -> dict[str, Any]:
    return ctx.get("evidence_bundle") or {}


def _bundle_items(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    b = _bundle(ctx)
    return list(b.get("supporting", [])) + list(b.get("challenging", []))


# ---------------------------------------------------------------- premise
def respond_premise_audit(system: str, messages: list, output_model: type) -> dict[str, Any]:
    ctx = _context_from_messages(messages)
    phase = ctx.get("phase") or ("post_design" if ctx.get("proposed_method") else "pre_design")
    problem = ctx.get("observed_problem") or ctx.get("problem") or ctx.get("question", "")
    observations = ctx.get("observations") or []
    hypotheses = ctx.get("hypotheses") or []
    bundle = _bundle(ctx)
    supporting = bundle.get("supporting", [])
    challenging = bundle.get("challenging", [])
    alternatives = bundle.get("alternative_explanations", []) or ctx.get("alternative_explanations", [])
    prior_failures = ctx.get("prior_failures") or []
    unknowns = list(bundle.get("unknowns", []))
    coverage = bundle.get("coverage", {})

    checks: list[dict[str, Any]] = []

    def add(check: str, finding: str, severity: str = "medium", refs: list[str] | None = None,
            scope: str = "", uncertainty: str = "medium", follow_up: str = "") -> None:
        checks.append({
            "check": check, "finding": finding, "severity": severity,
            "evidence_refs": refs or [], "scope": scope,
            "uncertainty": uncertainty, "follow_up_action": follow_up,
        })

    # 1 observation validity
    if not observations:
        add("observation_validity",
            "没有已记录的观测；现象是否可重复、测量是否可靠尚未确认",
            "high", follow_up="先记录带测量条件与数据的 Observation")
    else:
        no_measure = [o for o in observations if not (o.get("measurement") or o.get("conditions"))]
        if no_measure:
            add("observation_validity",
                f"{len(no_measure)} 条观测缺少测量条件或数据引用，重复性未确认",
                "medium", refs=[o.get("id", "") for o in no_measure if o.get("id")],
                follow_up="补充测量条件/数据版本后再评估")
        else:
            add("observation_validity", "观测带有测量条件与条件描述，可进入机制分析", "low",
                refs=[o.get("id", "") for o in observations if o.get("id")], uncertainty="low")

    # 2 problem importance
    if len(problem.strip()) < 12:
        add("problem_importance", "问题陈述过短，理论缺口/经验异常/工程需求不明", "medium",
            follow_up="澄清问题动机与预期科学价值")
    else:
        add("problem_importance", "问题陈述可识别；重要性论证应写入 Research Contract", "low")

    # 3 assumption coverage
    assumptions = ctx.get("assumptions") or []
    for h in hypotheses:
        assumptions = assumptions + [
            {"text": a, "support_status": "unverified", "hypothesis_id": h.get("id")}
            for a in (h.get("assumptions") or [])
        ]
    # universal/necessary assertions stated as fact without evidence are the
    # classic flawed-premise pattern (AC-02)
    universal_pat = re.compile(
        r"必然|所有|任何|永远|一定|毫无疑问|显然|always|never|all models|every|must be",
        re.I)
    if universal_pat.search(problem) and not supporting:
        add("assumption_coverage",
            "问题陈述包含全称/必然性断言（如「必然」「所有」）且当前无支持证据："
            "该前提本身可能不成立，需要先检验",
            "high", follow_up="把全称断言改写为可检验的条件化命题")
        assumptions = assumptions + [{"text": problem[:80], "support_status": "unverified"}]
    untested = [a for a in assumptions if a.get("support_status", "unverified") not in
                ("empirically_supported", "human_verified", "theoretically_derived")]
    if untested:
        add("assumption_coverage",
            f"{len(untested)} 条前提未被验证（含把待证命题当作事实陈述的风险）",
            "high" if len(untested) >= 2 else "medium",
            refs=[a.get("id", "") for a in untested if a.get("id")],
            follow_up="对每条前提标注 origin_type 并设计验证")
    else:
        add("assumption_coverage", "已识别前提均有支持状态记录", "low")

    # 4 mechanism alignment (blind-aware)
    proposed = ctx.get("proposed_method")
    if phase == "pre_design" or not proposed:
        add("causal_mechanism_alignment",
            "预审阶段不评估具体拟议方法的机制对齐（上下文中不含拟议方法）", "low",
            uncertainty="low")
    else:
        mech_text = " ".join(filter(None, [
            proposed.get("mechanism", "") if isinstance(proposed, dict) else str(proposed),
            proposed.get("description", "") if isinstance(proposed, dict) else "",
        ]))
        score = _overlap(mech_text, problem)
        if score < 0.08:
            add("causal_mechanism_alignment",
                "拟议方法的机制描述与问题现象的词面/机制重叠很低，缺少针对问题的机制链条",
                "high", follow_up="说明方法通过何种机制作用于观测现象")
        else:
            add("causal_mechanism_alignment",
                "拟议方法与问题存在可识别的机制关联，但仍需证据确认其为主因",
                "medium", uncertainty="medium")

    # 5 alternatives
    if not alternatives:
        add("alternatives", "未列出竞争解释；单一解释容易过度锚定", "high",
            follow_up="至少给出一个更简单或正交的竞争解释")
    else:
        add("alternatives", f"存在 {len(alternatives)} 个竞争解释：" +
            "；".join(str(a)[:60] for a in alternatives[:3]), "low", uncertainty="low")

    # 6 counterexamples
    if challenging:
        add("counterexamples",
            f"检索到 {len(challenging)} 条挑战/限定证据，需在结论范围内处理",
            "medium", refs=[c.get("evidence_id", "") for c in challenging if c.get("evidence_id")])
    else:
        add("counterexamples",
            "未检索到反例；这可能是检索覆盖不足而非没有反例",
            "medium", uncertainty="high",
            follow_up="执行 counter-evidence retrieval 后再判断")

    # 7 falsifiability
    falsifiable = any(h.get("falsification_criteria") for h in hypotheses) or bool(
        ctx.get("falsifiability_criteria"))
    if not falsifiable:
        add("falsifiability", "当前命题缺少可证伪标准：什么结果会挑战假设尚不明确",
            "high", follow_up="为每个假设写出 challenges_hypothesis_if 条件")
    else:
        add("falsifiability", "已存在可证伪标准", "low", uncertainty="low")

    # 8 confounders
    protocol = ctx.get("protocol") or {}
    controlled = (protocol.get("variables") or {}).get("controlled", [])
    if protocol and not controlled:
        add("experimental_confounders", "协议未声明控制变量，混杂因素未受控", "high")
    elif not protocol:
        add("experimental_confounders", "尚无实验协议；混杂因素识别留待设计阶段", "medium")
    else:
        add("experimental_confounders", f"协议声明 {len(controlled)} 个控制变量", "low")

    # 9 resource reasonableness
    if ctx.get("resource_hints", {}).get("requires_training") and not ctx.get("diagnostic_first"):
        add("resource_reasonableness",
            "直接训练成本高；应先做更低成本诊断（数据统计/可恢复性/小规模探针）",
            "medium", follow_up="设计最小诊断实验")
    else:
        add("resource_reasonableness", "资源需求与问题阶段匹配或未知", "low", uncertainty="medium")

    # 10 evidence gap
    if not supporting:
        add("evidence_gap", "没有支持性证据；当前判断只能是推断", "high",
            follow_up="补充文献/理论/实验证据后再定论")
    else:
        add("evidence_gap", f"存在 {len(supporting)} 条支持证据", "low",
            refs=[s.get("evidence_id", "") for s in supporting if s.get("evidence_id")])
    if coverage and coverage.get("abstract_only"):
        add("evidence_gap",
            f"{coverage.get('abstract_only')} 篇来源仅有摘要/元数据，正文断言受限",
            "medium", uncertainty="high")
    if unknowns:
        add("evidence_gap", "未决事项：" + "；".join(str(u)[:60] for u in unknowns[:3]), "medium")

    # 11 historical conflict
    if prior_failures:
        same_conditions = [f for f in prior_failures if f.get("condition_match", False)]
        add("historical_conflict",
            f"检索到 {len(prior_failures)} 条历史失败案例"
            + (f"，其中 {len(same_conditions)} 条条件相近" if same_conditions else "（条件不完全相同）"),
            "high" if same_conditions else "medium",
            refs=[f.get("failure_case_id", "") for f in prior_failures if f.get("failure_case_id")],
            follow_up="若再次尝试，需说明新增证据/改变的条件/不同机制")
    else:
        add("historical_conflict", "未检索到与本人历史实验冲突的记录", "low", uncertainty="medium")

    # 12 recommended action + status
    high = [c for c in checks if c["severity"] == "high"]
    if not observations and not supporting:
        status, action = "cannot_determine", "先记录观测并补充证据"
    elif any(c["check"] == "falsifiability" and c["severity"] == "high" for c in checks):
        status, action = "needs_evidence", "先补充可证伪标准与诊断证据"
    elif any(c["check"] == "historical_conflict" and c["severity"] == "high" for c in checks):
        status, action = "needs_evidence", "先核对历史失败条件，再决定是否重试"
    elif len(high) >= 2:
        status, action = "needs_evidence", "先补充证据/竞争解释/机制分析，再决定是否实施"
    elif challenging and not supporting:
        status, action = "reject_in_scope", "现有证据更支持竞争解释；在当前范围内不建议按原样推进"
    else:
        status, action = "supports_proceeding", "可以推进，但保留上述限定条件与复查点"

    return {
        "proposal_id": ctx.get("proposal_id", "proposal_local"),
        "phase": "post_design" if (phase == "post_design" and proposed) else "pre_design",
        "premise_status": status,
        "reasoning_assessment": {
            "problem_validity": "uncertain" if not observations else "plausible",
            "assumption_validity": "partially_supported" if untested else "supported",
            "mechanism_alignment": ("weak" if any(c["check"] == "causal_mechanism_alignment"
                                                  and c["severity"] == "high" for c in checks)
                                    else "moderate"),
            "falsifiability": "testable" if falsifiable else "not_yet_testable",
            "existing_evidence": "sufficient" if supporting and not high else "insufficient",
        },
        "checks": checks,
        "supports": [s.get("evidence_id", "") for s in supporting if s.get("evidence_id")],
        "challenges": [c.get("evidence_id", "") for c in challenging if c.get("evidence_id")],
        "inferred_risks": [c["finding"] for c in high][:5],
        "alternative_hypotheses": [str(a)[:120] for a in alternatives[:5]],
        "recommendation": action,
        "what_would_change_the_assessment": [
            "获得能区分竞争解释的实验结果",
            "补充支持/挑战核心前提的可定位证据",
        ],
        "hypothetical_risk_flags": [c["finding"] for c in checks
                                    if c["severity"] == "medium" and not c["evidence_refs"]][:5],
        "output_schema_version": "1.0",
    }


# ------------------------------------------------------------ hypotheses
def respond_hypothesis_proposal(system: str, messages: list, output_model: type) -> dict[str, Any]:
    ctx = _context_from_messages(messages)
    bundle = _bundle(ctx)
    alternatives = bundle.get("alternative_explanations", []) or ctx.get("alternative_explanations", [])
    problem = ctx.get("observed_problem") or ctx.get("question", "")
    supporting = bundle.get("supporting", [])
    refs = [s.get("evidence_id", "") for s in supporting if s.get("evidence_id")][:3]

    candidates: list[dict[str, Any]] = []
    for alt in alternatives[:4]:
        text = str(alt)
        candidates.append({
            "statement": text if text.endswith("。") else f"{text}（作为对「{problem[:40]}」的竞争解释）",
            "mechanism_ref": None,
            "scope": {"problem": problem[:120]},
            "assumptions": ["相关测量在目标条件下可重复"],
            "predictions": [f"若该解释成立，则在控制其他因素时应观察到与「{text[:40]}」一致的差异模式"],
            "falsification_criteria": ["在预设检测能力下，区分性指标未表现出预测方向的变化"],
            "discriminating_experiments": ["设计仅改变该机制对应变量的受控对照"],
            "simpler_alternatives": [],
            "evidence_refs": refs,
        })
    if not candidates:
        candidates.append({
            "statement": f"围绕「{problem[:60]}」的直接机制假设（待具体化）",
            "scope": {"problem": problem[:120]},
            "assumptions": ["现象可重复"],
            "predictions": ["需要进一步理论分析给出可检验预测"],
            "falsification_criteria": ["待定：需要先定义区分性指标"],
            "discriminating_experiments": [],
            "simpler_alternatives": ["测量/预处理伪影"],
            "evidence_refs": refs,
        })
    return {
        "question_id": ctx.get("question_id"),
        "candidates": candidates,
        "rationale": "候选解释来自证据包中的竞争解释与机制检索；未以性能最大化作为默认目标。",
        "sota_driven": False,
        "output_schema_version": "1.0",
    }


# -------------------------------------------------------------- protocol
def respond_protocol(system: str, messages: list, output_model: type) -> dict[str, Any]:
    ctx = _context_from_messages(messages)
    hypotheses = ctx.get("hypotheses") or []
    hyp_ids = [h.get("id") for h in hypotheses if h.get("id")] or ctx.get("hypothesis_ids", [])
    budget = ctx.get("constraints", {}).get("compute_budget_gpu_hours", 0)
    repo = ctx.get("repository_id")
    command = ctx.get("command_template") or []
    return {
        "research_purpose": ctx.get("research_purpose")
        or f"区分 {len(hyp_ids) or '候选'} 个竞争假设的可检验预测",
        "experiment_mode": ctx.get("experiment_mode", "exploratory"),
        "hypotheses": hyp_ids,
        "predictions": [
            {
                "condition": h.get("statement", "候选假设")[:80] if isinstance(h, dict) else str(h)[:80],
                "expected_observation": (h.get("predictions") or ["待定义"])[0]
                if isinstance(h, dict) else "待定义",
                "challenges_hypothesis_if": (h.get("falsification_criteria") or ["未观察到预测变化"])[0]
                if isinstance(h, dict) else "未观察到预测变化",
            }
            for h in (hypotheses[:3] if hypotheses else [])
        ] or [{
            "condition": "候选机制被单独改变",
            "expected_observation": "预注册区分性指标发生预测方向变化",
            "challenges_hypothesis_if": "在预设检测能力下无预测方向变化",
        }],
        "variables": {
            "independent": ctx.get("independent_variables", ["待指定：被单独改变的机制变量"]),
            "dependent": ctx.get("dependent_variables", ["discriminating_metric"]),
            "controlled": ctx.get("controlled_variables",
                                  ["数据划分", "训练预算", "预处理", "主要骨干"]),
            "potential_confounders": ctx.get("confounders",
                                             ["参数量变化", "优化不稳定", "随机种子"]),
        },
        "datasets": ctx.get("datasets", []),
        "baselines": ctx.get("baselines", []),
        "metrics": {
            "primary": [{
                "id": ctx.get("primary_metric_id", "discriminating_metric"),
                "definition": ctx.get("primary_metric_definition",
                                      "区分竞争假设的预注册统计量（需给出计算脚本）"),
                "formula": ctx.get("primary_metric_formula", ""),
                "direction": "minimize",
                "evaluation_split": "test",
                "implementation_ref": ctx.get("metric_implementation_ref", "metrics.py"),
            }],
            "secondary": [{
                "id": "global_quality",
                "definition": "整体质量参考指标（不作为机制判定依据）",
                "direction": "maximize",
                "evaluation_split": "val",
                "implementation_ref": "metrics.py",
            }],
        },
        "reproducibility": {"seeds": ctx.get("seeds", [11, 23, 37]),
                            "environment_lock": True, "deterministic_if_possible": True},
        "resource_limits": {"gpu_hours": budget, "max_parallel_jobs": 2},
        "analysis_plan": {
            "aggregation": "报告全部 seed 与汇总统计",
            "decision_rule": "预先明确统计与机制判断标准；无显著变化不等于证伪",
            "handling_failures": "报告失败运行、排除原因，禁止选择性删除",
        },
        "prohibited_changes": [
            "未经版本升级更改主指标",
            "未经授权使用测试集调参",
            "覆盖原始日志或隐藏失败结果",
        ],
        "command_template": command,
        "repository_id": repo,
        "output_schema_version": "1.0",
    }


# --------------------------------------------------------- interpretation
def respond_interpretation(system: str, messages: list, output_model: type) -> dict[str, Any]:
    ctx = _context_from_messages(messages)
    runs = ctx.get("runs") or []
    integrity = ctx.get("integrity_report") or {}
    hypothesis_ids = ctx.get("hypothesis_ids") or []
    observed, supported, unsupported = [], [], []
    for run in runs:
        rid = run.get("run_id") or run.get("id")
        metrics = run.get("metrics") or {}
        if rid:
            observed.append(f"run {rid}: state={run.get('state')}, metrics={json.dumps(metrics)[:200]}")
    primary = ctx.get("primary_metric_id", "discriminating_metric")
    deltas = ctx.get("primary_metric_summary") or {}
    if runs and integrity.get("verdict") in ("passed", "passed_with_warnings"):
        if deltas:
            supported.append({
                "text": f"在协议 {ctx.get('protocol_ref', '')} 的范围内，主指标 {primary} "
                        f"观测为 {json.dumps(deltas, ensure_ascii=False)[:160]}",
                "evidence_refs": [r.get("run_id") or r.get("id") for r in runs
                                  if r.get("run_id") or r.get("id")],
            })
        else:
            supported.append({
                "text": f"在指定设定下未观测到预测中的稳定改善（主指标 {primary}）",
                "evidence_refs": [r.get("run_id") or r.get("id") for r in runs
                                  if r.get("run_id") or r.get("id")],
            })
    unsupported = [
        "不能据此断言同类方法在所有任务/数据上无效",
        "单次实验结果不能直接推出原假设被普遍证伪",
        "性能变化本身不构成机制解释成立的证据",
    ]
    proposal = [{
        "hypothesis_id": hid,
        "status": "inconclusive" if not deltas else "challenged",
        "scope": {"protocol_ref": ctx.get("protocol_ref", ""), "runs": [r.get("run_id") or r.get("id") for r in runs]},
        "rationale": "基于当前协议范围内的观测；保留条件化结论",
    } for hid in hypothesis_ids]
    return {
        "run_group_id": ctx.get("run_group_id", "group_local"),
        "hypothesis_ids": hypothesis_ids,
        "protocol_ref": ctx.get("protocol_ref", ""),
        "observed_results": observed,
        "supported_conclusions": supported,
        "unsupported_conclusions": unsupported,
        "possible_alternative_explanations": ctx.get("alternative_explanations",
                                                     ["优化问题", "指标不敏感", "实现偏差"]),
        "integrity_report_id": integrity.get("id"),
        "recommended_next_steps": ctx.get("next_steps", ["对未排除解释设计定位实验"]),
        "epistemic_update_proposal": proposal,
        "review_status": "pending_review",
        "output_schema_version": "1.0",
    }


# ------------------------------------------------------------------ theory
def respond_theory(system: str, messages: list, output_model: type) -> dict[str, Any]:
    ctx = _context_from_messages(messages)
    statement = ctx.get("statement") or ctx.get("hypothesis", "")
    tool_results = ctx.get("tool_results") or []
    checks = []
    for tr in tool_results:
        checks.append({
            "check_type": tr.get("check_type", "numeric_counterexample"),
            "statement": tr.get("statement", ""),
            "tool": tr.get("tool", "sympy"),
            "inputs": tr.get("inputs", {}),
            "result": tr.get("result", ""),
            "status": tr.get("status", "inconclusive"),
            "is_formal_proof": bool(tr.get("is_formal_proof", False)),
            "script_ref": tr.get("script_ref"),
            "seed": tr.get("seed"),
        })
    return {
        "hypothesis_id": ctx.get("hypothesis_id"),
        "formalized_statement": ctx.get("formalized") or f"待形式化：{statement[:160]}",
        "variables": ctx.get("variables", []),
        "necessary_conditions": ctx.get("necessary_conditions", []),
        "sufficient_conditions": ctx.get("sufficient_conditions", []),
        "checks": checks,
        "counterexamples": ctx.get("counterexamples", []),
        "boundary_conditions": ctx.get("boundary_conditions", []),
        "conclusion": ctx.get("conclusion",
                              "工具检查已记录；数值结果仅在对应范围内有效，不构成一般证明"),
        "epistemic_status_suggestion": ctx.get("epistemic_status_suggestion", "unverified"),
        "output_schema_version": "1.0",
    }


# ------------------------------------------------------------- extraction
_CONTRIB = re.compile(r"\b(we (propose|introduce|present|show|demonstrate|contribute))\b|我们(提出|引入|证明|展示)", re.I)
_LIMIT = re.compile(r"\b(limitation|future work|does not|fails? to|cannot)\b|局限|不足|未来工作", re.I)
_ASSUME = re.compile(r"\b(assume|assumption|we require|provided that)\b|假设|假定", re.I)
_METHOD = re.compile(r"\b(algorithm|method|architecture|model|module|procedure)\b|算法|方法|结构|模块", re.I)


def respond_extraction(system: str, messages: list, output_model: type) -> dict[str, Any]:
    """Deterministic span-grounded extraction: every item cites real span ids."""
    ctx = _context_from_messages(messages)
    spans = ctx.get("spans") or []
    paper_id = ctx.get("paper_id", "")

    def items_for(pattern: re.Pattern, limit: int) -> list[dict[str, Any]]:
        out = []
        for span in spans:
            text = (span.get("text") or "").strip()
            if not text:
                continue
            for sentence in re.split(r"(?<=[.!?。！？])\s+", text):
                if pattern.search(sentence) and len(sentence) > 20:
                    out.append({
                        "text": sentence.strip()[:500],
                        "origin_type": "paper_explicit",
                        "span_ids": [span.get("id", "")],
                    })
                    break
            if len(out) >= limit:
                break
        return out

    contributions = items_for(_CONTRIB, 5)
    assumptions = []
    for item in items_for(_ASSUME, 5):
        item["explicitness"] = "explicit"
        assumptions.append(item)
    limitations = items_for(_LIMIT, 5)
    methods = [
        {"name": m["text"][:80], "inputs": [], "operations": [m["text"][:200]],
         "outputs": [], "span_ids": m["span_ids"]}
        for m in items_for(_METHOD, 3)
    ]
    problem = None
    for span in spans:
        if span.get("section", "").lower() in ("abstract", "introduction", "1", "1 introduction"):
            text = (span.get("text") or "").strip()
            if len(text) > 40:
                problem = {"text": text[:400], "origin_type": "paper_explicit",
                           "span_ids": [span.get("id", "")]}
                break
    return {
        "paper_id": paper_id,
        "research_problem": problem,
        "contributions": contributions,
        "assumptions": assumptions,
        "mechanisms": [],
        "methods": methods,
        "experimental_evidence": [],
        "limitations": limitations,
        "open_questions": [],
        "extraction_status": "pending_review",
        "extractor": "local_stub_rule_extractor",
        "output_schema_version": "1.0",
    }


# ---------------------------------------------------------------- generic
def respond_generic(system: str, messages: list, output_model: type) -> dict[str, Any]:
    ctx = _context_from_messages(messages)
    goal = ""
    with contextlib.suppress(Exception):
        goal = json.loads(messages[-1].content).get("task_goal", "")
    findings = []
    bundle = _bundle(ctx)
    for item in (bundle.get("supporting", []) + bundle.get("challenging", []))[:5]:
        findings.append({
            "statement": item.get("statement", "")[:200] or "相关证据",
            "finding_type": "evidence",
            "severity": "medium",
            "evidence_refs": [item.get("evidence_id", "")] if item.get("evidence_id") else [],
            "scope": "",
            "uncertainty": "medium",
            "follow_up_action": "",
        })
    return {
        "task_id": ctx.get("task_id", "task_local"),
        "role": ctx.get("role", "orchestrator"),
        "status": "completed",
        "summary": f"[local-stub] 已按规则处理任务：{goal[:120]}",
        "findings": findings,
        "counterarguments": [],
        "unknowns": bundle.get("unknowns", []),
        "recommendation": "review_outputs",
        "proposed_next_actions": [],
        "human_review_recommended": True,
        "output_schema_version": "1.0",
    }


RESPONDERS = {
    PremiseAudit: respond_premise_audit,
    HypothesisProposal: respond_hypothesis_proposal,
    ProtocolBody: respond_protocol,
    InterpretationRecord: respond_interpretation,
    TheoryInvestigationResult: respond_theory,
    PaperExtraction: respond_extraction,
    AgentResult: respond_generic,
}


def make_responder():
    def responder(system: str, messages: list, output_model: type) -> dict[str, Any]:
        fn = RESPONDERS.get(output_model)
        if fn is None:
            from model_gateway.gateway import _default_stub_response

            return _default_stub_response(output_model, messages)
        return fn(system, messages, output_model)

    return responder
