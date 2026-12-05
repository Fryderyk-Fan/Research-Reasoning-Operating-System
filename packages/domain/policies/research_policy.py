"""Executable research policy: risk levels, approval requirements, gates (spec §8, §9.3).

These rules are enforced in the service layer — never by prompts or frontend buttons.
"""
from __future__ import annotations

from dataclasses import dataclass

from domain.enums import RiskLevel, WorkflowType

# Action types and their minimum risk level (spec §8.3).
ACTION_RISK: dict[str, RiskLevel] = {
    "literature_search": RiskLevel.R0,
    "db_read": RiskLevel.R0,
    "draft_generate": RiskLevel.R0,
    "knowledge_draft_create": RiskLevel.R1,
    "protocol_draft": RiskLevel.R1,
    "code_read_analysis": RiskLevel.R1,
    "external_api_call": RiskLevel.R1,
    "code_branch_write": RiskLevel.R2,
    "local_sandbox_run": RiskLevel.R2,
    "billed_external_api": RiskLevel.R2,
    "remote_gpu_job": RiskLevel.R3,
    "protocol_modify": RiskLevel.R3,
    "conclusion_override": RiskLevel.R3,
    "data_export_external": RiskLevel.R3,
    "data_delete": RiskLevel.R4,
    "db_destructive": RiskLevel.R4,
    "secret_access_extra": RiskLevel.R4,
}

# Risk levels requiring an explicit human approval before execution.
APPROVAL_REQUIRED: dict[RiskLevel, bool] = {
    RiskLevel.R0: False,
    RiskLevel.R1: False,  # auto by default; project settings may tighten
    RiskLevel.R2: True,   # researcher approval or explicit quota authorization
    RiskLevel.R3: True,   # explicit approval with recorded reason
    RiskLevel.R4: True,   # default deny + secondary confirmation
}

# Workflow types whose side-effecting nodes require an approved protocol.
PROTOCOL_GATED_WORKFLOWS: set[str] = {
    WorkflowType.EXPERIMENT_EXECUTION.value,
}

DEFAULT_ROLE: str = "viewer"

# Roles allowed to approve requests (spec §16.5 RBAC).
APPROVER_ROLES: set[str] = {"owner", "admin", "reviewer"}
WRITE_ROLES: set[str] = {"owner", "admin", "editor"}
READ_ROLES: set[str] = {"owner", "admin", "editor", "reviewer", "viewer"}


def risk_of(action_type: str) -> RiskLevel:
    return ACTION_RISK.get(action_type, RiskLevel.R2)  # unknown actions default to R2 caution


def requires_approval(action_type: str, *, project_auto_approve_r1: bool = True) -> bool:
    level = risk_of(action_type)
    if level == RiskLevel.R1 and project_auto_approve_r1:
        return False
    return APPROVAL_REQUIRED[level]


@dataclass(frozen=True)
class BudgetLimit:
    gpu_hours: float = 0.0
    max_parallel_jobs: int = 2
    max_cost_usd: float = 0.0


def check_budget(requested_gpu_hours: float, limits: BudgetLimit) -> str | None:
    """Return an error message if the request exceeds limits, else None."""
    if requested_gpu_hours > limits.gpu_hours:
        return (
            f"requested {requested_gpu_hours} GPU hours exceeds authorized budget "
            f"of {limits.gpu_hours}"
        )
    return None
