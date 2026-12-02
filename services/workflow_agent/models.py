from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


class WorkflowAgentError(RuntimeError):
    def __init__(self, message: str, *, code: str = "workflow_error") -> None:
        super().__init__(message)
        self.code = code


class WorkflowConflict(WorkflowAgentError):
    def __init__(self, message: str = "workflow changed since it was read") -> None:
        super().__init__(message, code="conflict")


class WorkflowNotFound(WorkflowAgentError):
    def __init__(self, message: str = "workflow not found") -> None:
        super().__init__(message, code="not_found")


class WorkflowOwnershipError(WorkflowAgentError):
    def __init__(self, message: str = "workflow is not owned by Tivoo") -> None:
        super().__init__(message, code="not_owned")


@dataclass(frozen=True, slots=True)
class AutomationSummary:
    entity_id: str
    alias: str
    enabled: bool | None = None
    config_hash: str | None = None


@dataclass(frozen=True, slots=True)
class AutomationDetail:
    entity_id: str
    config: Mapping[str, Any]
    config_hash: str | None
    enabled: bool | None
    validation: Any = None
    references: Any = None
    entity: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class TraceSummary:
    run_id: str
    state: str | None = None
    timestamp: str | None = None
    raw: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ManageResult:
    status: str
    entity_id: str
    message: str = ""


@dataclass(frozen=True, slots=True)
class CommitResult:
    status: str
    detail: AutomationDetail | None = None
    entity_id: str | None = None
    error_code: str | None = None
    message: str = ""
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class WorkflowProposalV2:
    proposal_id: str
    request_id: str
    operation: str
    target_entity_id: str | None = None
    source_config_hash: str | None = None
    automation_config: Mapping[str, Any] | None = None
    summary: str = ""
    ambiguities: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    requires_confirmation: bool = True
    created_at: str | None = None
