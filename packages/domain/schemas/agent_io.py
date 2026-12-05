"""Structured agent I/O contracts (spec §7.2, §9.1, §9.4, §6.3, §6.5, §10).

Every agent output is validated against these Pydantic schemas before use;
schema validation never implies scientific correctness (§7.2).
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from domain.enums import (
    EvidenceRelation,
    OriginType,
    PremiseStatus,
)

SCHEMA_VERSION = "1.0"


# ---------------------------------------------------------------- envelope
class ResourceBudget(BaseModel):
    max_model_calls: int = 8
    max_cost_usd: float = 2.0
    max_seconds: int = 600


class AgentTaskEnvelope(BaseModel):
    task_id: str
    workflow_id: str | None = None
    project_id: str
    branch_id: str | None = None
    role: str
    phase: str = "default"
    task_goal: str
    contract_version: int | None = None
    context_refs: list[str] = Field(default_factory=list)
    visible_context_policy: str = "full"  # full | blind_to_user_proposed_method
    allowed_tools: list[str] = Field(default_factory=list)
    resource_budget: ResourceBudget = Field(default_factory=ResourceBudget)
    requested_output_schema: str = "AgentResultV1"


class AgentFinding(BaseModel):
    statement: str
    finding_type: str = "observation"  # untested_assumption|risk|gap|counterexample|...
    severity: str = "medium"  # low|medium|high
    evidence_refs: list[str] = Field(default_factory=list)
    scope: str = ""
    uncertainty: str = "medium"  # low|medium|high
    follow_up_action: str = ""


class AgentResult(BaseModel):
    """Generic agent output envelope (spec §7.2)."""

    task_id: str
    role: str
    status: Literal["completed", "failed", "blocked", "partial"] = "completed"
    summary: str = ""
    findings: list[AgentFinding] = Field(default_factory=list)
    counterarguments: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    recommendation: str = ""
    proposed_next_actions: list[str] = Field(default_factory=list)
    human_review_recommended: bool = False
    output_schema_version: str = SCHEMA_VERSION


# ------------------------------------------------------------ premise audit
class PremiseCheckItem(BaseModel):
    check: str  # one of the 12 §9.1 checks
    finding: str
    severity: str = "medium"
    evidence_refs: list[str] = Field(default_factory=list)
    scope: str = ""
    uncertainty: str = "medium"
    follow_up_action: str = ""


PREMISE_CHECKS: tuple[str, ...] = (
    "observation_validity",
    "problem_importance",
    "assumption_coverage",
    "causal_mechanism_alignment",
    "alternatives",
    "counterexamples",
    "falsifiability",
    "experimental_confounders",
    "resource_reasonableness",
    "evidence_gap",
    "historical_conflict",
    "recommended_action",
)


class PremiseAudit(BaseModel):
    """Independent premise audit output (spec §9.1, §9.4)."""

    proposal_id: str
    phase: Literal["pre_design", "post_design"]
    premise_status: PremiseStatus
    reasoning_assessment: dict[str, str] = Field(default_factory=dict)
    checks: list[PremiseCheckItem] = Field(default_factory=list)
    supports: list[str] = Field(default_factory=list)
    challenges: list[str] = Field(default_factory=list)
    inferred_risks: list[str] = Field(default_factory=list)
    alternative_hypotheses: list[str] = Field(default_factory=list)
    recommendation: str = ""
    what_would_change_the_assessment: list[str] = Field(default_factory=list)
    hypothetical_risk_flags: list[str] = Field(default_factory=list)
    output_schema_version: str = SCHEMA_VERSION


# ------------------------------------------------------------ evidence
class EvidenceItem(BaseModel):
    claim_id: str | None = None
    evidence_id: str
    source: dict[str, Any] = Field(default_factory=dict)
    statement: str = ""
    relation: EvidenceRelation = EvidenceRelation.MENTIONS
    relevance_explanation: str = ""
    limitations: list[str] = Field(default_factory=list)
    origin_type: OriginType = OriginType.PAPER_EXPLICIT
    review_status: str = "machine_extracted"
    score: float = 0.0  # retrieval ranking score — NOT scientific confidence (§6.5)


class EvidenceBundle(BaseModel):
    """Standard evidence object exchanged between agents (spec §6.5)."""

    bundle_id: str
    query: str
    project_id: str | None = None
    retrieval_scope: dict[str, bool] = Field(default_factory=dict)
    supporting: list[EvidenceItem] = Field(default_factory=list)
    challenging: list[EvidenceItem] = Field(default_factory=list)
    historical_failures: list[dict[str, Any]] = Field(default_factory=list)
    alternative_explanations: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    coverage: dict[str, Any] = Field(default_factory=dict)
    retrieval_notes: list[str] = Field(default_factory=list)
    retrieved_at: str = ""
    output_schema_version: str = SCHEMA_VERSION


# -------------------------------------------------------- paper extraction
class ExtractedItem(BaseModel):
    text: str
    origin_type: OriginType = OriginType.PAPER_EXPLICIT
    span_ids: list[str] = Field(default_factory=list)


class ExtractedMechanism(BaseModel):
    name: str
    causal_or_math_explanation: str = ""
    preconditions: list[str] = Field(default_factory=list)
    span_ids: list[str] = Field(default_factory=list)


class ExtractedMethod(BaseModel):
    name: str
    inputs: list[str] = Field(default_factory=list)
    operations: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    span_ids: list[str] = Field(default_factory=list)


class ExtractedEvidence(BaseModel):
    claim_ref: str = ""
    dataset: str = ""
    measurement: str = ""
    baselines: list[str] = Field(default_factory=list)
    span_ids: list[str] = Field(default_factory=list)


class PaperExtraction(BaseModel):
    """Unified knowledge extraction card (spec §6.3). Unknowns stay empty."""

    paper_id: str
    research_problem: ExtractedItem | None = None
    contributions: list[ExtractedItem] = Field(default_factory=list)
    assumptions: list[ExtractedItem] = Field(default_factory=list)
    mechanisms: list[ExtractedMechanism] = Field(default_factory=list)
    methods: list[ExtractedMethod] = Field(default_factory=list)
    experimental_evidence: list[ExtractedEvidence] = Field(default_factory=list)
    limitations: list[ExtractedItem] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    extraction_status: str = "pending_review"
    extractor: str = ""
    output_schema_version: str = SCHEMA_VERSION


# --------------------------------------------------------------- theory
class TheoryCheck(BaseModel):
    check_type: Literal[
        "symbolic_simplification", "dimensional_analysis", "numeric_counterexample",
        "assumption_necessity", "limiting_case", "implementation_math_mismatch",
    ]
    statement: str
    tool: str = "sympy"  # sympy | numeric | manual
    inputs: dict[str, Any] = Field(default_factory=dict)
    result: str = ""
    status: Literal["passed", "failed", "inconclusive", "error"] = "inconclusive"
    is_formal_proof: bool = False  # numeric checks are NEVER formal proofs (§9.2)
    script_ref: str | None = None
    seed: int | None = None


class TheoryInvestigationResult(BaseModel):
    hypothesis_id: str | None = None
    formalized_statement: str = ""
    variables: list[dict[str, str]] = Field(default_factory=list)
    necessary_conditions: list[str] = Field(default_factory=list)
    sufficient_conditions: list[str] = Field(default_factory=list)
    checks: list[TheoryCheck] = Field(default_factory=list)
    counterexamples: list[str] = Field(default_factory=list)
    boundary_conditions: list[str] = Field(default_factory=list)
    conclusion: str = ""
    epistemic_status_suggestion: str = "unverified"
    output_schema_version: str = SCHEMA_VERSION


# ------------------------------------------------------------- hypothesis
class HypothesisCandidate(BaseModel):
    statement: str
    mechanism_ref: str | None = None
    scope: dict[str, Any] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)
    predictions: list[str] = Field(default_factory=list)
    falsification_criteria: list[str] = Field(default_factory=list)
    discriminating_experiments: list[str] = Field(default_factory=list)
    simpler_alternatives: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class HypothesisProposal(BaseModel):
    question_id: str | None = None
    candidates: list[HypothesisCandidate] = Field(default_factory=list)
    rationale: str = ""
    sota_driven: bool = False  # must stay False unless contract targets performance (§9.3)
    output_schema_version: str = SCHEMA_VERSION


# --------------------------------------------------------------- protocol
class ProtocolMetric(BaseModel):
    id: str
    definition: str
    formula: str = ""
    direction: Literal["minimize", "maximize", "target"] = "minimize"
    evaluation_split: str = "test"
    implementation_ref: str = ""  # path to metric computation script
    implementation_hash: str = ""  # sha256 of the impl at approval time (§10.6)


class ProtocolPrediction(BaseModel):
    condition: str
    expected_observation: str
    challenges_hypothesis_if: str = ""


class ProtocolBody(BaseModel):
    """Experiment protocol body (spec §10.1)."""

    research_purpose: str
    experiment_mode: Literal["confirmatory", "exploratory", "reproduction"] = "exploratory"
    hypotheses: list[str] = Field(default_factory=list)
    predictions: list[ProtocolPrediction] = Field(default_factory=list)
    variables: dict[str, list[str]] = Field(default_factory=dict)
    datasets: list[dict[str, Any]] = Field(default_factory=list)
    baselines: list[dict[str, Any]] = Field(default_factory=list)
    metrics: dict[str, list[ProtocolMetric]] = Field(default_factory=dict)
    reproducibility: dict[str, Any] = Field(default_factory=dict)
    resource_limits: dict[str, Any] = Field(default_factory=dict)
    analysis_plan: dict[str, Any] = Field(default_factory=dict)
    prohibited_changes: list[str] = Field(default_factory=list)
    command_template: list[str] = Field(default_factory=list)
    repository_id: str | None = None
    output_schema_version: str = SCHEMA_VERSION

    def primary_metric_ids(self) -> list[str]:
        return [m.id for m in self.metrics.get("primary", [])]


# ------------------------------------------------------------ interpretation
class SupportedConclusion(BaseModel):
    text: str
    evidence_refs: list[str] = Field(default_factory=list)


class EpistemicUpdate(BaseModel):
    hypothesis_id: str
    status: str
    scope: dict[str, Any] = Field(default_factory=dict)
    rationale: str = ""


class InterpretationRecord(BaseModel):
    run_group_id: str
    hypothesis_ids: list[str] = Field(default_factory=list)
    protocol_ref: str = ""
    observed_results: list[str] = Field(default_factory=list)
    supported_conclusions: list[SupportedConclusion] = Field(default_factory=list)
    unsupported_conclusions: list[str] = Field(default_factory=list)
    possible_alternative_explanations: list[str] = Field(default_factory=list)
    integrity_report_id: str | None = None
    recommended_next_steps: list[str] = Field(default_factory=list)
    epistemic_update_proposal: list[EpistemicUpdate] = Field(default_factory=list)
    review_status: str = "pending_review"
    output_schema_version: str = SCHEMA_VERSION


# ------------------------------------------------------------- integrity
class IntegrityCheckResult(BaseModel):
    check: str
    status: Literal["pass", "warn", "fail"]
    detail: str = ""
    evidence_refs: list[str] = Field(default_factory=list)


class IntegrityReportSchema(BaseModel):
    run_group_id: str = ""
    run_ids: list[str] = Field(default_factory=list)
    protocol_id: str | None = None
    verdict: Literal["passed", "passed_with_warnings", "requires_review", "blocked"]
    checks: list[IntegrityCheckResult] = Field(default_factory=list)
    output_schema_version: str = SCHEMA_VERSION
