"""Domain error codes and exception types (spec §13.4)."""
from __future__ import annotations

from typing import Any


class ErrorCode:
    NOT_AUTHORIZED = "NOT_AUTHORIZED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    DOCUMENT_PARSE_LOW_QUALITY = "DOCUMENT_PARSE_LOW_QUALITY"
    EVIDENCE_INSUFFICIENT = "EVIDENCE_INSUFFICIENT"
    AGENT_SCHEMA_INVALID = "AGENT_SCHEMA_INVALID"
    MODEL_PROVIDER_ERROR = "MODEL_PROVIDER_ERROR"
    WORKFLOW_BLOCKED = "WORKFLOW_BLOCKED"
    PROTOCOL_APPROVAL_REQUIRED = "PROTOCOL_APPROVAL_REQUIRED"
    PROTOCOL_VERSION_MISMATCH = "PROTOCOL_VERSION_MISMATCH"
    DATA_VERSION_MISMATCH = "DATA_VERSION_MISMATCH"
    EXECUTION_BUDGET_EXCEEDED = "EXECUTION_BUDGET_EXCEEDED"
    RUN_ALREADY_EXISTS = "RUN_ALREADY_EXISTS"
    JOB_CANCELLED = "JOB_CANCELLED"
    INTEGRITY_CHECK_FAILED = "INTEGRITY_CHECK_FAILED"
    RESOURCE_CONFLICT = "RESOURCE_CONFLICT"
    RATE_LIMITED = "RATE_LIMITED"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"


class ResearchOSError(Exception):
    """Base application error carrying an API error contract."""

    code: str = ErrorCode.VALIDATION_ERROR
    http_status: int = 400
    recoverable: bool = True

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        suggested_action: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}
        self.suggested_action = suggested_action

    def to_payload(self, request_id: str | None = None) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
                "recoverable": self.recoverable,
                "suggested_action": self.suggested_action,
            },
            "request_id": request_id,
        }


class NotAuthorizedError(ResearchOSError):
    code = ErrorCode.NOT_AUTHORIZED
    http_status = 403


class NotFoundError(ResearchOSError):
    code = ErrorCode.NOT_FOUND
    http_status = 404


class ValidationFailedError(ResearchOSError):
    code = ErrorCode.VALIDATION_ERROR
    http_status = 422


class SourceUnavailableError(ResearchOSError):
    code = ErrorCode.SOURCE_UNAVAILABLE
    http_status = 502


class ProtocolApprovalRequiredError(ResearchOSError):
    code = ErrorCode.PROTOCOL_APPROVAL_REQUIRED
    http_status = 409


class ProtocolVersionMismatchError(ResearchOSError):
    code = ErrorCode.PROTOCOL_VERSION_MISMATCH
    http_status = 409


class ResourceConflictError(ResearchOSError):
    code = ErrorCode.RESOURCE_CONFLICT
    http_status = 409


class BudgetExceededError(ResearchOSError):
    code = ErrorCode.EXECUTION_BUDGET_EXCEEDED
    http_status = 409


class WorkflowBlockedError(ResearchOSError):
    code = ErrorCode.WORKFLOW_BLOCKED
    http_status = 409


class ModelProviderError(ResearchOSError):
    code = ErrorCode.MODEL_PROVIDER_ERROR
    http_status = 502


class AgentSchemaInvalidError(ResearchOSError):
    code = ErrorCode.AGENT_SCHEMA_INVALID
    http_status = 502


class EvidenceInsufficientError(ResearchOSError):
    code = ErrorCode.EVIDENCE_INSUFFICIENT
    http_status = 422


class IntegrityCheckFailedError(ResearchOSError):
    code = ErrorCode.INTEGRITY_CHECK_FAILED
    http_status = 409
