"""The only durable mutation path for autonomous workflow definitions."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from .models import MutationMetaV1, RegistrySnapshotV1, WorkflowDefinitionV1
from .registry import WorkflowRegistry

_LOGGER = logging.getLogger(__name__)


class RegistryPersistence(Protocol):
    async def async_commit(self, next_snapshot: RegistrySnapshotV1) -> None: ...


class CandidateValidator(Protocol):
    """Trusted validator must check capability, compile and policy (B4/B5).

    May refresh missing_requirements, but must not change the proposed definition.
    No default schema-only validation is allowed to qualify executable workflows.
    """

    async def __call__(
        self, workflow: WorkflowDefinitionV1
    ) -> WorkflowDefinitionV1: ...


class RuntimeReconciler(Protocol):
    async def __call__(self, workflow_id: str) -> Mapping[str, str]: ...


class ActiveRunCanceller(Protocol):
    async def __call__(self, workflow_id: str) -> None: ...


class MutationEventPublisher(Protocol):
    async def __call__(self, kind: str, payload: Mapping[str, Any]) -> None: ...


class WorkflowCommandError(ValueError):
    """Stable error code for API adapters; never expose dependency exception text."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class WorkflowMutationResult:
    workflow_id: str
    committed_revision: int
    committed_workflow: WorkflowDefinitionV1 | None
    reconcile_status: str
    runtime_status: str
    warnings: tuple[str, ...]
    request_id: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "committed_revision": self.committed_revision,
            "committed_workflow": self.committed_workflow.as_dict()
            if self.committed_workflow
            else None,
            "reconcile_status": self.reconcile_status,
            "runtime_status": self.runtime_status,
            "warnings": list(self.warnings),
            "request_id": self.request_id,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> WorkflowMutationResult:
        data = dict(payload)
        workflow = data["committed_workflow"]
        data["committed_workflow"] = (
            WorkflowDefinitionV1.from_dict(workflow) if workflow else None
        )
        data["warnings"] = tuple(data["warnings"])
        return cls(**data)


class WorkflowCommandService:
    """Serialize validation/CAS/commit/publication; callbacks never precede disk.

    Runtime callbacks are explicitly unavailable until their owning batches wire
    them. Receipt replay restores the exact durable acknowledgement. Live reconcile
    status must be obtained from ReadService runtime enrichment.
    """

    def __init__(
        self,
        registry: WorkflowRegistry,
        persistence: RegistryPersistence,
        *,
        validator: CandidateValidator | None = None,
        reconcile: RuntimeReconciler | None = None,
        cancel_active: ActiveRunCanceller | None = None,
        publish_event: MutationEventPublisher | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._registry = registry
        self._persistence = persistence
        self._validator = validator
        self._reconcile = reconcile
        self._cancel_active = cancel_active
        self._publish_event = publish_event
        self._now = now or (lambda: datetime.now(UTC))

    async def async_create(
        self,
        candidate: WorkflowDefinitionV1,
        request_id: str,
        origin: str,
        **metadata: Any,
    ) -> WorkflowMutationResult:
        return await self._dispatch(
            "create", None, None, candidate, request_id, origin, metadata
        )

    async def async_update(
        self,
        workflow_id: str,
        expected_revision: int,
        patch: Mapping[str, Any] | WorkflowDefinitionV1,
        request_id: str,
        origin: str,
        **metadata: Any,
    ) -> WorkflowMutationResult:
        """Mapping means direct whitelist patch; a typed candidate needs validator."""
        return await self._dispatch(
            "update",
            workflow_id,
            expected_revision,
            patch,
            request_id,
            origin,
            metadata,
        )

    async def async_set_enabled(
        self,
        workflow_id: str,
        expected_revision: int,
        enabled: bool,
        request_id: str,
        origin: str,
        **metadata: Any,
    ) -> WorkflowMutationResult:
        return await self._dispatch(
            "set_enabled",
            workflow_id,
            expected_revision,
            enabled,
            request_id,
            origin,
            metadata,
        )

    async def async_copy(
        self,
        workflow_id: str,
        expected_revision: int,
        name: str,
        request_id: str,
        origin: str,
        **metadata: Any,
    ) -> WorkflowMutationResult:
        return await self._dispatch(
            "copy", workflow_id, expected_revision, name, request_id, origin, metadata
        )

    async def async_delete(
        self,
        workflow_id: str,
        expected_revision: int,
        request_id: str,
        origin: str,
        **metadata: Any,
    ) -> WorkflowMutationResult:
        return await self._dispatch(
            "delete", workflow_id, expected_revision, None, request_id, origin, metadata
        )

    async def async_complete_once(
        self, workflow_id: str, expected_revision: int, scheduled_at: str
    ) -> WorkflowMutationResult:
        """Internal scheduler-only consumption of the pinned once occurrence."""
        request_id = str(
            UUID(
                bytes=hashlib.sha256(
                    f"tivoo:complete:{workflow_id}:{expected_revision}:{scheduled_at}".encode()
                ).digest()[:16],
                version=4,
            )
        )
        return await self._dispatch(
            "complete_once",
            workflow_id,
            expected_revision,
            scheduled_at,
            request_id,
            "internal",
            {},
        )

    async def _dispatch(
        self,
        operation: str,
        target: str | None,
        expected_revision: int | None,
        payload: Any,
        request_id: str,
        origin: str,
        metadata: dict[str, Any],
    ) -> WorkflowMutationResult:
        # Cancellation of a transport must not abandon an executor-backed replace
        # and release the lock with disk ahead of memory. The transaction continues
        # under shield; callers retry with the same persisted request_id.
        task = asyncio.create_task(
            self._mutate(
                operation,
                target,
                expected_revision,
                payload,
                request_id,
                origin,
                metadata,
            )
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(_consume_exception)
            raise

    async def _mutate(
        self,
        operation: str,
        target: str | None,
        expected_revision: int | None,
        payload: Any,
        request_id: str,
        origin: str,
        metadata: dict[str, Any],
    ) -> WorkflowMutationResult:
        async with self._registry._mutation_lock:
            now = self._now().astimezone(UTC)
            stamp = now.isoformat()
            try:
                allow_degraded = metadata.get("allow_degraded", False)
                if type(allow_degraded) is not bool:
                    raise ValueError("allow_degraded must be boolean")
                provenance = {
                    key: value
                    for key, value in metadata.items()
                    if key != "allow_degraded"
                }
                mutation = MutationMetaV1(
                    origin,
                    request_id,
                    expected_revision,
                    committed_at=stamp,
                    **{
                        "source_turn_id": None,
                        "task_session_id": None,
                        "trace_id": None,
                        **provenance,
                    },
                )
                raw = (
                    payload.as_dict()
                    if isinstance(payload, WorkflowDefinitionV1)
                    else payload
                )
                digest = hashlib.sha256(
                    json.dumps(
                        {
                            "operation": operation,
                            "target": target,
                            "expected_revision": expected_revision,
                            "payload": raw,
                            "origin": origin,
                            "metadata": metadata,
                        },
                        sort_keys=True,
                        ensure_ascii=False,
                        allow_nan=False,
                    ).encode()
                ).hexdigest()
            except (ValueError, TypeError) as err:
                raise WorkflowCommandError(
                    "invalid_request", "Invalid mutation input"
                ) from err
            snapshot = self._registry.snapshot
            # B1's generic JSON receipt model deliberately permits partial records.
            # Never ignore an unrecognized request and accidentally execute it twice.
            try:
                for receipt in snapshot.recent_mutation_receipts.values():
                    _parse_time(receipt["created_at"])
                    if not isinstance(receipt["payload_hash"], str):
                        raise TypeError("Invalid receipt hash")
                    WorkflowMutationResult.from_dict(receipt["result"])
                receipts = {
                    key: value
                    for key, value in snapshot.recent_mutation_receipts.items()
                    if _parse_time(value["created_at"]) > now - timedelta(hours=24)
                }
            except (KeyError, TypeError, ValueError, AttributeError) as err:
                raise WorkflowCommandError(
                    "not_loaded", "Registry contains an incomplete mutation receipt"
                ) from err
            if request_id in receipts:
                receipt = receipts[request_id]
                if receipt["payload_hash"] != digest:
                    raise WorkflowCommandError(
                        "idempotency_conflict", "Request identity already used"
                    )
                return WorkflowMutationResult.from_dict(receipt["result"])

            current = None
            if operation != "create":
                try:
                    UUID(target)
                except (ValueError, TypeError, AttributeError) as err:
                    raise WorkflowCommandError(
                        "invalid_request", "Invalid workflow identity"
                    ) from err
                if type(expected_revision) is not int or expected_revision < 1:
                    raise WorkflowCommandError(
                        "invalid_request", "expected_revision is required"
                    )
                current = self._registry.get(target)
                if current is None:
                    raise WorkflowCommandError("not_found", "Workflow no longer exists")
                if current.revision != expected_revision:
                    raise WorkflowCommandError("conflict", "Workflow revision changed")

            workflows = dict(snapshot.workflows)
            tombstones = {
                key: value
                for key, value in snapshot.tombstones.items()
                if _parse_time(value["deleted_at"]) > now - timedelta(days=30)
            }
            try:
                if operation == "delete":
                    assert current is not None
                    workflow_id = current.workflow_id
                    revision = current.revision + 1
                    next_workflow = None
                    del workflows[workflow_id]
                    tombstones[workflow_id] = {
                        "workflow_id": workflow_id,
                        "deleted_revision": revision,
                        "deleted_at": stamp,
                        "request_id": request_id,
                        "name": current.name,
                    }
                else:
                    next_workflow = self._prepare(
                        operation, current, payload, mutation, stamp
                    )
                    # Reparse even typed candidates to detach mutable caller data.
                    next_workflow = WorkflowDefinitionV1.from_dict(
                        next_workflow.as_dict()
                    )
                    if operation != "complete_once" and (
                        operation != "set_enabled" or payload is True
                    ):
                        next_workflow = await self._validate(
                            next_workflow, allow_degraded=allow_degraded
                        )
                    workflow_id = next_workflow.workflow_id
                    revision = next_workflow.revision
                    workflows[workflow_id] = next_workflow
            except WorkflowCommandError:
                raise
            except (ValueError, TypeError, KeyError) as err:
                raise WorkflowCommandError(
                    "invalid_request", "Invalid workflow mutation"
                ) from err

            # Return the exact durable acknowledgement on every retry, including
            # after restart. Runtime status is a separate read-back fact; callback
            # completion/failure cannot rewrite this historical commit receipt.
            warnings = []
            if self._reconcile is not None:
                warnings.append("runtime_readback_required")
            if operation == "delete":
                warnings.append(
                    "active_run_cancellation_readback_required"
                    if self._cancel_active is not None
                    else "active_run_cancellation_unavailable"
                )
            result = WorkflowMutationResult(
                workflow_id,
                revision,
                next_workflow,
                "pending_readback" if self._reconcile is not None else "unavailable",
                "unavailable",
                tuple(warnings),
                request_id,
            )
            # Reserve a slot before insertion, even when the system clock moves
            # backwards; compare instants rather than Z/offset timestamp strings.
            receipts = dict(
                sorted(
                    receipts.items(),
                    key=lambda item: _parse_time(item[1]["created_at"]),
                )[-511:]
            )
            receipts[request_id] = {
                "created_at": stamp,
                "workflow_id": workflow_id,
                "operation": operation,
                "payload_hash": digest,
                "result": result.as_dict(),
            }
            next_snapshot = RegistrySnapshotV1(
                1, snapshot.generation + 1, workflows, tombstones, receipts, stamp
            )
            await self._persistence.async_commit(next_snapshot)
            self._registry._snapshot = next_snapshot

            # Each observer is isolated. Delete cancellation is attempted even if
            # scheduler cleanup/event publication fails. No run history is removed.
            if operation == "delete" and self._cancel_active is not None:
                try:
                    await self._cancel_active(workflow_id)
                except Exception:  # noqa: BLE001 - isolate post-commit observers
                    _LOGGER.warning("active_run_cancellation_failed")
            if self._publish_event is not None:
                kind = (
                    "workflow_deleted"
                    if operation == "delete"
                    else (
                        "workflow_created"
                        if operation in {"create", "copy"}
                        else "workflow_updated"
                    )
                )
                try:
                    await self._publish_event(
                        kind, {"workflow_id": workflow_id, "revision": revision}
                    )
                except Exception:  # noqa: BLE001 - isolate post-commit observers
                    _LOGGER.warning("event_publication_failed")
            if self._reconcile is not None:
                try:
                    await self._reconcile(workflow_id)
                except Exception:  # noqa: BLE001 - isolate post-commit observers
                    _LOGGER.warning("runtime_reconcile_failed")
            return result

    def _prepare(
        self,
        operation: str,
        current: WorkflowDefinitionV1 | None,
        payload: Any,
        mutation: MutationMetaV1,
        stamp: str,
    ) -> WorkflowDefinitionV1:
        if operation == "create":
            if not isinstance(payload, WorkflowDefinitionV1):
                raise WorkflowCommandError(
                    "invalid_request", "A typed candidate is required"
                )
            return replace(
                payload,
                workflow_id=str(uuid4()),
                revision=1,
                created_at=stamp,
                updated_at=stamp,
                mutation=mutation,
            )
        assert current is not None
        if operation == "copy":
            return replace(
                current,
                workflow_id=str(uuid4()),
                revision=1,
                name=payload,
                enabled=False,
                lifecycle="completed" if current.lifecycle == "completed" else "active",
                created_at=stamp,
                updated_at=stamp,
                mutation=replace(mutation, previous_revision=None),
            )
        if operation == "complete_once":
            if (
                current.trigger.type != "once_at"
                or current.lifecycle != "active"
                or _parse_time(current.trigger.data["at"]) != _parse_time(payload)
            ):
                raise WorkflowCommandError("invalid_request", "Invalid once occurrence")
            proposed = replace(current, lifecycle="completed")
        elif operation == "set_enabled":
            if type(payload) is not bool:
                raise WorkflowCommandError("invalid_request", "enabled must be boolean")
            proposed = replace(current, enabled=payload)
        elif isinstance(payload, WorkflowDefinitionV1):
            proposed = replace(
                payload,
                workflow_id=current.workflow_id,
                created_at=current.created_at,
                created_by=current.created_by,
            )
        else:
            if (
                not isinstance(payload, Mapping)
                or not payload
                or set(payload) - {"name", "description", "trigger", "output_policy"}
            ):
                raise WorkflowCommandError(
                    "invalid_request", "Unsupported direct patch"
                )
            data = current.as_dict()
            for key, value in payload.items():
                if key == "trigger":
                    trigger = data["trigger"]
                    allowed = {
                        "once_at": {"at", "timezone", "catch_up_window_seconds"},
                        "time_daily": {
                            "local_time",
                            "timezone",
                            "catch_up_window_seconds",
                        },
                        "time_weekly": {
                            "local_time",
                            "weekdays",
                            "timezone",
                            "catch_up_window_seconds",
                        },
                        "interval": {
                            "every_seconds",
                            "timezone",
                            "catch_up_window_seconds",
                        },
                    }.get(current.trigger.type, set())
                    if (
                        not isinstance(value, Mapping)
                        or not value
                        or set(value) - allowed
                    ):
                        raise WorkflowCommandError(
                            "invalid_request", "Unsupported time trigger patch"
                        )
                    trigger.update(value)
                else:
                    data[key] = value
            proposed = WorkflowDefinitionV1.from_dict(data)
        return replace(
            proposed, revision=current.revision + 1, updated_at=stamp, mutation=mutation
        )

    async def _validate(
        self, workflow: WorkflowDefinitionV1, *, allow_degraded: bool
    ) -> WorkflowDefinitionV1:
        if self._validator is None:
            raise WorkflowCommandError(
                "qualification_unavailable", "Workflow validator is unavailable"
            )
        try:
            checked = await self._validator(workflow)
            checked = WorkflowDefinitionV1.from_dict(checked.as_dict())
            if (
                replace(checked, missing_requirements=workflow.missing_requirements)
                != workflow
            ):
                raise ValueError("Validator changed definition")
            if checked.lifecycle == "invalid" or (
                checked.missing_requirements and (checked.enabled or not allow_degraded)
            ):
                raise ValueError("Workflow is not executable")
            return checked
        except WorkflowCommandError:
            raise
        except Exception as err:
            raise WorkflowCommandError(
                "validation_failed", "Workflow validation failed"
            ) from err


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _consume_exception(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()
