"""Research state machine guards (spec §8.1, §8.2).

Guards are pure functions over a context dict so they can be unit tested and
executed by the workflow engine before every transition.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from domain.enums import ResearchState

GuardFn = Callable[[dict[str, Any]], tuple[bool, str]]


def _has(ctx: dict[str, Any], *keys: str) -> bool:
    return all(bool(ctx.get(k)) for k in keys)


GUARDS: dict[str, GuardFn] = {
    # advance_to_critical_review: question + at least one observation or hypothesis
    "advance_to_critical_review": lambda ctx: (
        (True, "")
        if _has(ctx, "question_id") and (ctx.get("observation_ids") or ctx.get("hypothesis_ids"))
        else (False, "需要可识别的研究问题与至少一个观测或假设")
    ),
    # advance_to_experiment_design: testable proposition + competing explanation or
    # explicit falsifiability criteria
    "advance_to_experiment_design": lambda ctx: (
        (True, "")
        if ctx.get("testable_proposition")
        and (ctx.get("competing_explanations") or ctx.get("falsifiability_criteria"))
        else (False, "存在可检验命题，且需要至少一个竞争解释或明确可证伪标准")
    ),
    # request_protocol_approval: protocol complete per schema
    "request_protocol_approval": lambda ctx: (
        (True, "")
        if _has(ctx, "protocol_id") and ctx.get("protocol_schema_valid")
        and ctx.get("primary_metrics_defined") and ctx.get("controls_defined")
        and ctx.get("budget_defined")
        else (False, "协议需符合 schema，且主/次指标、数据、对照、预算已明确")
    ),
    # start_implementation: protocol approved + repo & execution authorization
    "start_implementation": lambda ctx: (
        (True, "")
        if ctx.get("protocol_approved") and ctx.get("repo_authorized")
        and ctx.get("execution_authorized")
        else (False, "等待协议批准与仓库/执行授权")
    ),
    # start_execution: code/environment verified, budget & permission ok
    "start_execution": lambda ctx: (
        (True, "")
        if ctx.get("code_verified") and ctx.get("environment_verified")
        and ctx.get("budget_ok") and ctx.get("permission_ok")
        else (False, "代码/环境核验、预算或权限未通过")
    ),
    # publish_interpretation: runs archived (terminal) + integrity review done
    "publish_interpretation": lambda ctx: (
        (True, "")
        if ctx.get("runs_terminal") and ctx.get("integrity_report_id")
        else (False, "原始运行未存档或指标审查未完成，解释只能保留为草稿")
    ),
    # update_hypothesis_status: evidence + scope + review record
    "update_hypothesis_status": lambda ctx: (
        (True, "")
        if ctx.get("evidence_refs") and ctx.get("scope") and ctx.get("review_record_id")
        else (False, "需要证据、限定范围与审查记录；假设保持 unverified")
    ),
    # finalize_synthesis: main claims traceable or explicitly uncertain
    "finalize_synthesis": lambda ctx: (
        (True, "")
        if ctx.get("claims_traceable") or ctx.get("uncertainty_marked")
        else (False, "主要 Claim 需有可追溯依据或明确不确定标记")
    ),
}

# Allowed transitions (spec §8.1). Loops are explicit.
TRANSITIONS: dict[ResearchState, set[ResearchState]] = {
    ResearchState.OBSERVATION: {ResearchState.PROBLEM_FORMULATION},
    ResearchState.PROBLEM_FORMULATION: {
        ResearchState.THEORY_INVESTIGATION,
        ResearchState.HYPOTHESIS_FORMATION,
        ResearchState.CRITICAL_REVIEW,
    },
    ResearchState.THEORY_INVESTIGATION: {
        ResearchState.HYPOTHESIS_FORMATION,
        ResearchState.CRITICAL_REVIEW,
        ResearchState.PROBLEM_FORMULATION,
        # §8.1: theory analyses may enter BELIEF_UPDATE directly after checks
        ResearchState.BELIEF_UPDATE,
    },
    ResearchState.HYPOTHESIS_FORMATION: {
        ResearchState.CRITICAL_REVIEW,
        ResearchState.THEORY_INVESTIGATION,
        # decisions (pause/redirect/gather-evidence) can conclude an audit
        # without experiments (§8.1 loops; §9.3 stop-or-pivot)
        ResearchState.BELIEF_UPDATE,
    },
    ResearchState.CRITICAL_REVIEW: {
        ResearchState.EXPERIMENT_DESIGN,
        ResearchState.THEORY_INVESTIGATION,   # loop back
        ResearchState.PROBLEM_FORMULATION,    # loop back
        ResearchState.HYPOTHESIS_FORMATION,   # critique feeds new hypotheses (§17-A)
        ResearchState.BELIEF_UPDATE,          # theory-only path
    },
    ResearchState.EXPERIMENT_DESIGN: {
        ResearchState.PROTOCOL_VALIDATION,
        ResearchState.CRITICAL_REVIEW,
    },
    ResearchState.PROTOCOL_VALIDATION: {
        ResearchState.IMPLEMENTATION,
        ResearchState.EXPERIMENT_DESIGN,
    },
    ResearchState.IMPLEMENTATION: {ResearchState.EXECUTION},
    ResearchState.EXECUTION: {ResearchState.RESULT_INTEGRITY_CHECK},
    ResearchState.RESULT_INTEGRITY_CHECK: {ResearchState.INTERPRETATION},
    ResearchState.INTERPRETATION: {
        ResearchState.BELIEF_UPDATE,
        ResearchState.HYPOTHESIS_FORMATION,   # loop
        ResearchState.EXPERIMENT_DESIGN,      # loop
    },
    ResearchState.BELIEF_UPDATE: {ResearchState.RESEARCH_SYNTHESIS},
    ResearchState.RESEARCH_SYNTHESIS: set(),
}


@dataclass(frozen=True)
class GuardResult:
    allowed: bool
    reason: str = ""


def check_guard(guard_name: str, ctx: dict[str, Any]) -> GuardResult:
    fn = GUARDS.get(guard_name)
    if fn is None:
        return GuardResult(False, f"未知守卫: {guard_name}")
    ok, reason = fn(ctx)
    return GuardResult(ok, reason)


def can_transition(src: ResearchState, dst: ResearchState) -> bool:
    return dst in TRANSITIONS.get(src, set())
