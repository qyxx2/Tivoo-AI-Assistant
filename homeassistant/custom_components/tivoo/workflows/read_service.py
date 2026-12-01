"""Local, bounded read views over Registry and injected runtime facts."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol

from .command import WorkflowCommandError
from .models import WorkflowDefinitionV1
from .registry import WorkflowRegistry

_LOGGER = logging.getLogger(__name__)


class RuntimeEnrichment(Protocol):
    """Return current revision-tagged scheduler/Runner/Journal facts, never IR."""

    async def __call__(self, workflow: WorkflowDefinitionV1) -> Mapping[str, Any]: ...


class WorkflowReadService:
    def __init__(
        self,
        registry: WorkflowRegistry,
        *,
        runtime_enrichment: RuntimeEnrichment | None = None,
    ) -> None:
        self._registry = registry
        self._runtime_enrichment = runtime_enrichment

    async def _facts(self, workflow: WorkflowDefinitionV1) -> dict[str, Any]:
        facts: dict[str, Any] = {
            "runtime_status": "unavailable",
            "registration_status": "unknown",
            "next_run_at": None,
            "next_run_reason": "runtime_unavailable",
            "active_run_count": None,
            "recent_run_summary": None,
            "audit_health": "unknown",
        }
        if not workflow.enabled:
            facts["next_run_reason"] = "disabled"
        elif workflow.lifecycle == "completed":
            facts["next_run_reason"] = "completed"
        elif workflow.trigger.type == "manual":
            facts["next_run_reason"] = "manual"
        if self._runtime_enrichment is not None:
            try:
                supplied = await self._runtime_enrichment(workflow)
                if supplied.get("revision") == workflow.revision:
                    facts.update(
                        {key: supplied[key] for key in facts if key in supplied}
                    )
            except Exception:  # noqa: BLE001 - keep definition reads available
                _LOGGER.warning("Workflow runtime enrichment unavailable")
        # A timestamp alone is never proof of a successful registration.
        if not workflow.enabled:
            facts.update(next_run_at=None, next_run_reason="disabled")
        elif workflow.lifecycle == "completed":
            facts.update(next_run_at=None, next_run_reason="completed")
        elif workflow.trigger.type == "manual":
            facts.update(next_run_at=None, next_run_reason="manual")
        elif facts["registration_status"] != "registered":
            facts["next_run_at"] = None
        return facts

    async def async_list(
        self,
        *,
        enabled: bool | None = None,
        runtime_status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        _limit(limit, 50)
        if enabled is not None and type(enabled) is not bool:
            raise WorkflowCommandError("invalid_request", "enabled must be boolean")
        if runtime_status is not None and runtime_status not in {
            "ready",
            "degraded",
            "unavailable",
            "running",
        }:
            raise WorkflowCommandError("invalid_request", "Unsupported runtime status")
        rows = []
        snapshot = self._registry.snapshot
        for workflow in sorted(
            snapshot.workflows.values(),
            key=lambda value: (value.updated_at, value.workflow_id),
            reverse=True,
        ):
            if enabled is not None and workflow.enabled != enabled:
                continue
            row = await self._summary(workflow)
            if runtime_status is not None and row["runtime_status"] != runtime_status:
                continue
            rows.append(row)
            if len(rows) == limit:
                break
        return rows

    async def _summary(self, workflow: WorkflowDefinitionV1) -> dict[str, Any]:
        return {
            "workflow_id": workflow.workflow_id,
            "revision": workflow.revision,
            "name": workflow.name,
            "enabled": workflow.enabled,
            "lifecycle": workflow.lifecycle,
            "trigger_summary": workflow.trigger.as_dict(),
            "missing_requirement_count": len(workflow.missing_requirements),
            "updated_at": workflow.updated_at,
            **await self._facts(workflow),
        }

    async def async_search(
        self, query: str, *, limit: int = 10
    ) -> list[dict[str, Any]]:
        _limit(limit, 10)
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 300:
            raise WorkflowCommandError(
                "invalid_request", "query must have 1..300 characters"
            )
        needle = query.strip().casefold()
        rows = []
        for workflow in self._registry.snapshot.workflows.values():
            if needle not in f"{workflow.name}\n{workflow.description}".casefold():
                continue
            rows.append(await self._summary(workflow))
            if len(rows) == limit:
                break
        return rows

    async def async_get(self, workflow_id: str) -> dict[str, Any]:
        workflow = self._registry.get(workflow_id)
        if workflow is None:
            raise WorkflowCommandError("not_found", "Workflow no longer exists")
        return {"definition": workflow.as_dict(), **await self._facts(workflow)}


def _limit(value: int, maximum: int) -> None:
    if type(value) is not int or not 1 <= value <= maximum:
        raise WorkflowCommandError("invalid_request", f"limit must be 1..{maximum}")
