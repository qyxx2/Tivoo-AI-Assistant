"""Immutable authoritative definitions and revision-aware admission guards."""

from __future__ import annotations

import asyncio

from .models import RegistrySnapshotV1, WorkflowDefinitionV1


class WorkflowRegistry:
    """Expose read-only snapshots; CommandService owns publication after commit.

    The lock belongs to the registry so even multiple command facades serialize
    against the same authoritative snapshot. HA global ownership is wired in B3.
    """

    def __init__(self, snapshot: RegistrySnapshotV1 | None = None) -> None:
        self._snapshot = (
            snapshot if snapshot is not None else RegistrySnapshotV1.empty()
        )
        self._mutation_lock = asyncio.Lock()

    @property
    def snapshot(self) -> RegistrySnapshotV1:
        return self._snapshot

    def get(self, workflow_id: str) -> WorkflowDefinitionV1 | None:
        return self._snapshot.workflows.get(workflow_id)

    def is_runnable(
        self, workflow_id: str, revision: int, *, manual: bool = False
    ) -> bool:
        """Guard stale/deleted/disabled definitions; Runner adds binding/busy checks."""
        workflow = self.get(workflow_id)
        return bool(
            workflow is not None
            and workflow.revision == revision
            and workflow.enabled
            and (
                workflow.lifecycle == "active"
                or (manual and workflow.lifecycle == "completed")
            )
        )
