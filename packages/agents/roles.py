"""Eight scientific agent roles with configs (spec §7.1) and versioned prompts."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from domain.enums import AgentRole
from domain.schemas.agent_io import (
    AgentResult,
    HypothesisProposal,
    IntegrityReportSchema,
    InterpretationRecord,
    PaperExtraction,
    PremiseAudit,
    ProtocolBody,
    TheoryInvestigationResult,
)

PROMPT_DIR = Path(__file__).parent / "prompts"


@dataclass(frozen=True)
class AgentConfig:
    role: AgentRole
    description: str
    output_model: type
    allowed_tools: tuple[str, ...]
    prompt_file: str
    default_phase: str = "default"
    max_model_calls: int = 8
    forbidden: tuple[str, ...] = ()
    prompt_version: str = "1.0"

    def load_prompt(self) -> str:
        return (PROMPT_DIR / self.prompt_file).read_text(encoding="utf-8")


ROLE_CONFIGS: dict[AgentRole, AgentConfig] = {
    AgentRole.ORCHESTRATOR: AgentConfig(
        role=AgentRole.ORCHESTRATOR,
        description="科研主控：路由、状态变更建议、审批请求",
        output_model=AgentResult,
        allowed_tools=("search_evidence", "get_contract", "get_timeline"),
        prompt_file="orchestrator.v1.md",
        forbidden=("unapproved_goal_change", "unapproved_high_risk_execution"),
    ),
    AgentRole.LITERATURE_EVIDENCE: AgentConfig(
        role=AgentRole.LITERATURE_EVIDENCE,
        description="文献与证据：Evidence Bundle、方法/限制对比、知识缺口",
        output_model=AgentResult,
        allowed_tools=("search_evidence", "get_paper_method_card", "find_prior_failures"),
        prompt_file="literature_evidence.v1.md",
        forbidden=("fabricate_citations", "abstract_as_fulltext_claim"),
    ),
    AgentRole.THEORY_MECHANISM: AgentConfig(
        role=AgentRole.THEORY_MECHANISM,
        description="理论与机制：前提、推导、反例、理论检查",
        output_model=TheoryInvestigationResult,
        allowed_tools=("check_math", "numeric_counterexample", "search_evidence"),
        prompt_file="theory_mechanism.v1.md",
        forbidden=("numeric_check_as_proof",),
    ),
    AgentRole.SCIENTIFIC_CRITIC: AgentConfig(
        role=AgentRole.SCIENTIFIC_CRITIC,
        description="独立批判：Premise Audit、风险、反例、改判条件",
        output_model=PremiseAudit,
        allowed_tools=("search_evidence", "get_observation", "check_math", "find_prior_failures"),
        prompt_file="scientific_critic.v1.md",
        forbidden=("unfounded_opposition", "reading_proposed_method_in_pre_design"),
    ),
    AgentRole.HYPOTHESIS_METHOD: AgentConfig(
        role=AgentRole.HYPOTHESIS_METHOD,
        description="假设与方法：候选解释、预测、可证伪性、方法设计",
        output_model=HypothesisProposal,
        allowed_tools=("search_evidence", "get_hypothesis_context"),
        prompt_file="hypothesis_method.v1.md",
        forbidden=("complexity_as_novelty", "sota_by_default"),
    ),
    AgentRole.EXPERIMENT_DESIGNER: AgentConfig(
        role=AgentRole.EXPERIMENT_DESIGNER,
        description="实验设计：协议、对照、变量、判定准则",
        output_model=ProtocolBody,
        allowed_tools=("search_evidence", "get_experiment_history"),
        prompt_file="experiment_designer.v1.md",
        forbidden=("cherry_pick_metrics", "silent_validation_set_change"),
    ),
    AgentRole.RESEARCH_ENGINEER: AgentConfig(
        role=AgentRole.RESEARCH_ENGINEER,
        description="代码与实验执行：patch、测试、执行、日志产物",
        output_model=AgentResult,
        allowed_tools=("read_repo", "propose_patch", "run_sandbox_checks"),
        prompt_file="research_engineer.v1.md",
        forbidden=("change_protocol_silently", "hide_failed_runs"),
    ),
    AgentRole.RESULTS_INTEGRITY: AgentConfig(
        role=AgentRole.RESULTS_INTEGRITY,
        description="结果与完整性：合规检查、解释、Claim 更新建议",
        output_model=InterpretationRecord,
        allowed_tools=("get_run_results", "get_protocol", "search_evidence"),
        prompt_file="results_integrity.v1.md",
        forbidden=("negative_as_general_falsification",),
    ),
}


def config_for(role: str | AgentRole) -> AgentConfig:
    return ROLE_CONFIGS[AgentRole(role)]


# Schema used for paper knowledge extraction (used by ingestion pipeline).
EXTRACTION_MODEL = PaperExtraction
INTEGRITY_MODEL = IntegrityReportSchema
