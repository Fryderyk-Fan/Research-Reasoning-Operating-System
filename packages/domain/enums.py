"""Domain enums. Values are stable API contract strings (spec §5.2, §7.1, §8)."""
from __future__ import annotations

import enum


class StrEnum(str, enum.Enum):
    def __str__(self) -> str:  # pragma: no cover
        return self.value


# ---------------------------------------------------------------- identity
class WorkspaceRole(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    EDITOR = "editor"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


# ---------------------------------------------------------------- research
class ResearchType(StrEnum):
    PHENOMENON_EXPLANATION = "phenomenon_explanation"
    THEORETICAL_INVESTIGATION = "theoretical_investigation"
    METHOD_DEVELOPMENT = "method_development"
    EMPIRICAL_DISCOVERY = "empirical_discovery"
    REPRODUCTION = "reproduction"
    EVIDENCE_SYNTHESIS = "evidence_synthesis"


class ProjectStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    SUSPENDED = "suspended"


class BranchStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    REJECTED_WITH_SCOPE = "rejected_with_scope"
    MERGED = "merged"
    ARCHIVED = "archived"


class ContractStatus(StrEnum):
    DRAFT = "draft"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class QuestionStatus(StrEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    ANSWERED_IN_SCOPE = "answered_in_scope"
    REFRAMED = "reframed"
    ABANDONED = "abandoned"


class HypothesisStatus(StrEnum):
    PROPOSED = "proposed"
    UNDER_REVIEW = "under_review"
    TESTING = "testing"
    SUPPORTED_IN_SCOPE = "supported_in_scope"
    CHALLENGED = "challenged"
    INCONCLUSIVE = "inconclusive"
    INVALIDATED_IN_SCOPE = "invalidated_in_scope"
    SUSPENDED = "suspended"


# ------------------------------------------------------------- epistemics
class OriginType(StrEnum):
    PAPER_EXPLICIT = "paper_explicit"
    PAPER_INFERRED = "paper_inferred"
    MODEL_INFERRED = "model_inferred"
    USER_STATEMENT = "user_statement"
    EXPERIMENT_OBSERVATION = "experiment_observation"
    THEORETICAL_DERIVATION = "theoretical_derivation"
    EXTERNAL_SOURCE = "external_source"


class EpistemicStatus(StrEnum):
    PROPOSED = "proposed"
    REPORTED = "reported"
    UNVERIFIED = "unverified"
    EMPIRICALLY_SUPPORTED = "empirically_supported"
    THEORETICALLY_DERIVED = "theoretically_derived"
    CHALLENGED = "challenged"
    INCONCLUSIVE = "inconclusive"
    INVALIDATED_IN_SCOPE = "invalidated_in_scope"


class EvidenceRelation(StrEnum):
    SUPPORTS = "supports"
    CHALLENGES = "challenges"
    QUALIFIES = "qualifies"
    MENTIONS = "mentions"
    REQUIRES = "requires"
    UNKNOWN = "unknown"


class ReviewStatus(StrEnum):
    MACHINE_EXTRACTED = "machine_extracted"
    PENDING_REVIEW = "pending_review"
    HUMAN_VERIFIED = "human_verified"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class ClaimType(StrEnum):
    CONTRIBUTION = "contribution"
    LIMITATION = "limitation"
    ASSUMPTION = "assumption"
    MECHANISM = "mechanism"
    EMPIRICAL = "empirical"
    THEORETICAL = "theoretical"
    INTERPRETATION = "interpretation"


# --------------------------------------------------------------- evidence
class EvidenceType(StrEnum):
    PAPER_SPAN = "paper_span"
    PAPER_METADATA = "paper_metadata"
    EXPERIMENT_RUN = "experiment_run"
    METRIC_SERIES = "metric_series"
    DERIVATION = "derivation"
    NUMERIC_CHECK = "numeric_check"
    EXTERNAL_WEB = "external_web"
    USER_NOTE = "user_note"
    CODE_REFERENCE = "code_reference"


class ParseQuality(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    FAILED = "failed"


class IngestionStage(StrEnum):
    SOURCE_DISCOVERY = "source_discovery"
    METADATA_RESOLVE = "metadata_resolve"
    DEDUP = "dedup"
    PARSE = "parse"
    STRUCTURE = "structure"
    EXTRACT = "extract"
    ALIGN = "align"
    INDEX = "index"


class StageStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    REQUIRES_REVIEW = "requires_review"


# ---------------------------------------------------------------- agents
class AgentRole(StrEnum):
    ORCHESTRATOR = "orchestrator"
    LITERATURE_EVIDENCE = "literature_evidence"
    THEORY_MECHANISM = "theory_mechanism"
    SCIENTIFIC_CRITIC = "scientific_critic"
    HYPOTHESIS_METHOD = "hypothesis_method"
    EXPERIMENT_DESIGNER = "experiment_designer"
    RESEARCH_ENGINEER = "research_engineer"
    RESULTS_INTEGRITY = "results_integrity"


class WorkflowType(StrEnum):
    PROBLEM_INVESTIGATION = "problem_investigation"
    IDEA_AUDIT = "idea_audit"
    THEORY_INVESTIGATION = "theory_investigation"
    EXPERIMENT_DESIGN = "experiment_design"
    EXPERIMENT_EXECUTION = "experiment_execution"
    RESULT_INTERPRETATION = "result_interpretation"
    LITERATURE_SYNTHESIS = "literature_synthesis"
    REPRODUCTION = "reproduction"
    DECISION_REVIEW = "decision_review"
    INGESTION = "ingestion"


class ResearchState(StrEnum):
    OBSERVATION = "observation"
    PROBLEM_FORMULATION = "problem_formulation"
    THEORY_INVESTIGATION = "theory_investigation"
    HYPOTHESIS_FORMATION = "hypothesis_formation"
    CRITICAL_REVIEW = "critical_review"
    EXPERIMENT_DESIGN = "experiment_design"
    PROTOCOL_VALIDATION = "protocol_validation"
    IMPLEMENTATION = "implementation"
    EXECUTION = "execution"
    RESULT_INTEGRITY_CHECK = "result_integrity_check"
    INTERPRETATION = "interpretation"
    BELIEF_UPDATE = "belief_update"
    RESEARCH_SYNTHESIS = "research_synthesis"


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_FOR_HUMAN = "waiting_for_human"
    WAITING_FOR_EXTERNAL_JOB = "waiting_for_external_job"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


# --------------------------------------------------------------- approval
class RiskLevel(StrEnum):
    R0 = "R0"  # read-only literature search, drafts
    R1 = "R1"  # unverified knowledge drafts, protocol drafts, read-only code analysis
    R2 = "R2"  # code branches, local sandbox experiments, possibly-billed external APIs
    R3 = "R3"  # remote GPU jobs, protocol modification, overriding reviewed conclusions
    R4 = "R4"  # destructive ops, extra secrets, production systems (default deny)


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    MODIFY = "modify"


# ------------------------------------------------------------- experiments
class ExperimentMode(StrEnum):
    CONFIRMATORY = "confirmatory"
    EXPLORATORY = "exploratory"
    REPRODUCTION = "reproduction"


class ProtocolStatus(StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class IntegrityVerdict(StrEnum):
    PASSED = "passed"
    PASSED_WITH_WARNINGS = "passed_with_warnings"
    REQUIRES_REVIEW = "requires_review"
    BLOCKED = "blocked"


class InterpretationStatus(StrEnum):
    DRAFT = "draft"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class ExecutionBackendKind(StrEnum):
    LOCAL = "local"
    DOCKER = "docker"
    SSH = "ssh"
    SLURM = "slurm"


# ------------------------------------------------------------------ agents
class PremiseStatus(StrEnum):
    SUPPORTS_PROCEEDING = "supports_proceeding"
    NEEDS_EVIDENCE = "needs_evidence"
    REJECT_IN_SCOPE = "reject_in_scope"
    CANNOT_DETERMINE = "cannot_determine"


class MetricSplit(StrEnum):
    TRAIN = "train"
    VAL = "val"
    TEST = "test"
    OTHER = "other"
