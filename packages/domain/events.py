"""Research workflow domain events (spec §5.4). Events are append-only facts."""
from __future__ import annotations

from domain.enums import StrEnum


class EventType(StrEnum):
    # workflow lifecycle
    WORKFLOW_CREATED = "workflow_created"
    WORKFLOW_STATE_CHANGED = "workflow_state_changed"
    WORKFLOW_CANCELLED = "workflow_cancelled"
    WORKFLOW_RESUMED = "workflow_resumed"
    NODE_STARTED = "node_started"
    NODE_COMPLETED = "node_completed"
    NODE_FAILED = "node_failed"
    CHECKPOINT_SAVED = "checkpoint_saved"
    # science
    QUESTION_CREATED = "question_created"
    OBSERVATION_RECORDED = "observation_recorded"
    CONTRACT_DRAFTED = "contract_drafted"
    CONTRACT_APPROVED = "contract_approved"
    CONTRACT_SUPERSEDED = "contract_superseded"
    PREMISE_AUDITED = "premise_audited"
    HYPOTHESIS_PROPOSED = "hypothesis_proposed"
    HYPOTHESIS_CHALLENGED = "hypothesis_challenged"
    HYPOTHESIS_STATUS_UPDATED = "hypothesis_status_updated"
    CLAIM_CREATED = "claim_created"
    CLAIM_REVIEWED = "claim_reviewed"
    CLAIM_STATUS_UPDATED = "claim_status_updated"
    EVIDENCE_LINKED = "evidence_linked"
    EVIDENCE_REVIEWED = "evidence_reviewed"
    THEORY_CHECK_RECORDED = "theory_check_recorded"
    # experiments
    PROTOCOL_DRAFTED = "protocol_drafted"
    PROTOCOL_SUBMITTED = "protocol_submitted"
    PROTOCOL_APPROVED = "protocol_approved"
    PROTOCOL_REJECTED = "protocol_rejected"
    PROTOCOL_CHANGE_REQUESTED = "protocol_change_requested"
    PROTOCOL_DEVIATION_DETECTED = "protocol_deviation_detected"
    RUN_REQUESTED = "run_requested"
    RUN_STARTED = "run_started"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    RUN_CANCELLED = "run_cancelled"
    INTEGRITY_CHECK_COMPLETED = "integrity_check_completed"
    INTERPRETATION_DRAFTED = "interpretation_drafted"
    INTERPRETATION_REVIEWED = "interpretation_reviewed"
    FAILURE_CASE_RECORDED = "failure_case_recorded"
    # branches / decisions
    BRANCH_FORKED = "branch_forked"
    BRANCH_SUSPENDED = "branch_suspended"
    BRANCH_MERGED = "branch_merged"
    DECISION_RECORDED = "decision_recorded"
    DECISION_REVERSED = "decision_reversed"
    # approvals / security
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_DECIDED = "approval_decided"
    APPROVAL_EXPIRED = "approval_expired"
    OVERRIDE_RECORDED = "override_recorded"
    # ingestion
    INGESTION_STARTED = "ingestion_started"
    INGESTION_STAGE_COMPLETED = "ingestion_stage_completed"
    INGESTION_FAILED = "ingestion_failed"
    DOCUMENT_INDEXED = "document_indexed"
    # agents
    AGENT_INVOCATION_STARTED = "agent_invocation_started"
    AGENT_INVOCATION_COMPLETED = "agent_invocation_completed"
    AGENT_INVOCATION_FAILED = "agent_invocation_failed"
    CONTEXT_VISIBILITY_RECORDED = "context_visibility_recorded"
