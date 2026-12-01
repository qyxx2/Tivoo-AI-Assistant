"""HA process-wide assembly and reference-counted workflow lifetime."""

from __future__ import annotations

import asyncio
import logging
from types import MappingProxyType

from homeassistant.core import HomeAssistant

from ..const import WORKFLOW_RUNTIME_DATA
from .command import WorkflowCommandError, WorkflowCommandService
from .compiler import WorkflowScriptCompiler
from .endpoint import EndpointRegistry
from .models import RegistrySnapshotV1
from .persistence import RegistryPersistenceAdapter
from .qualification import async_load_qualification
from .read_service import WorkflowReadService
from .registry import WorkflowRegistry

_LOGGER = logging.getLogger(__name__)
_RUNTIME_LOCK_DATA = f"{WORKFLOW_RUNTIME_DATA}_lock"
_UNAVAILABLE_COMPONENTS = (
    "scheduler",
    "runner",
    "run_journal",
    "drafts",
    "reasoning_gateway",
    "reasoning_trace",
    "capability_catalog",
    "announcement_service",
    "voice_events",
    "interaction_links",
)


class _RuntimePersistenceAdapter(RegistryPersistenceAdapter):
    """Revoke durable publication by command facades from a closed lifetime."""

    accepting_writes = True

    async def async_commit(self, next_snapshot: RegistrySnapshotV1) -> None:
        if not self.accepting_writes:
            raise WorkflowCommandError("not_loaded", "Workflow runtime is closed")
        await super().async_commit(next_snapshot)


class WorkflowRuntime:
    """Assemble only qualified, implemented components; never execute workflows."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self.ref_count = 0
        self.status = "not_started"
        self.persistence = _RuntimePersistenceAdapter(hass)
        self.qualification = None
        self.compiler: WorkflowScriptCompiler | None = None
        self.registry: WorkflowRegistry | None = None
        self.command_service: WorkflowCommandService | None = None
        self.read_service: WorkflowReadService | None = None
        self.endpoint_registry = EndpointRegistry()
        self._component_status = {
            name: "unavailable" for name in _UNAVAILABLE_COMPONENTS
        }
        self._component_status.update(
            registry="unavailable",
            command_service="unavailable",
            read_service="unavailable",
            qualification="unavailable",
            endpoint_registry="available",
            compiler="unavailable",
        )
        self.component_status = MappingProxyType(self._component_status)

    async def async_start(self) -> None:
        """Load facts before publication; corrupt storage never becomes empty truth."""
        if self.status != "not_started":
            return
        try:
            snapshot = await self.persistence.async_load()
        except Exception:  # noqa: BLE001 - workflow failure must not break voice
            self.status = "unavailable"
            _LOGGER.error("Tivoo workflow Registry load failed; subsystem unavailable")
            return
        try:
            self.qualification = await async_load_qualification(self._hass)
        except Exception:  # noqa: BLE001 - definitions remain readable
            _LOGGER.warning("Tivoo workflow qualification unavailable")
        else:
            self._component_status["qualification"] = "loaded"
        self.registry = WorkflowRegistry(snapshot)
        self.compiler = WorkflowScriptCompiler(self._hass)
        self._component_status["compiler"] = "available"
        # Compiler is available for owning consumers; B7 still owns admission.
        # No permissive validator or Runner substitute opens production writes.
        self.command_service = WorkflowCommandService(self.registry, self.persistence)
        self.read_service = WorkflowReadService(self.registry)
        for name in ("registry", "command_service", "read_service"):
            self._component_status[name] = "available"
        self.status = "loaded"

    async def async_close(self) -> None:
        """Release runtime endpoint references, retaining durable files untouched."""
        if self.registry is not None:
            # B2 keeps even shielded/caller-cancelled commits under this lock.
            # Drain them before revoking writes and reopening another snapshot.
            async with self.registry._mutation_lock:
                self.persistence.accepting_writes = False
        else:
            self.persistence.accepting_writes = False
        self.endpoint_registry.clear()
        for name in self._component_status:
            self._component_status[name] = "unavailable"
        self.status = "closed"


def _lifecycle_lock(hass: HomeAssistant) -> asyncio.Lock:
    # Keep the lock across the final release so a waiting acquire cannot race
    # a new lock and create a second runtime. Never store it in hass.data[DOMAIN].
    return hass.data.setdefault(_RUNTIME_LOCK_DATA, asyncio.Lock())


async def async_get_or_create_workflow_runtime(hass: HomeAssistant) -> WorkflowRuntime:
    """Acquire one entry reference, serializing initialization and final close."""
    async with _lifecycle_lock(hass):
        runtime = hass.data.get(WORKFLOW_RUNTIME_DATA)
        if runtime is None:
            runtime = WorkflowRuntime(hass)
            await runtime.async_start()
            hass.data[WORKFLOW_RUNTIME_DATA] = runtime
        runtime.ref_count += 1
        return runtime


async def async_release_workflow_runtime(
    hass: HomeAssistant, *, entry_id: str | None = None
) -> None:
    """Finish release even if the unloading caller is cancelled while draining."""
    task = asyncio.create_task(_async_release(hass, entry_id))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def _async_release(hass: HomeAssistant, entry_id: str | None) -> None:
    async with _lifecycle_lock(hass):
        runtime = hass.data.get(WORKFLOW_RUNTIME_DATA)
        if runtime is None:
            return
        if entry_id is not None and runtime.endpoint_registry.get(entry_id) is None:
            return
        runtime.ref_count -= 1
        if runtime.ref_count == 0:
            await runtime.async_close()
            hass.data.pop(WORKFLOW_RUNTIME_DATA)
        if entry_id is not None:
            runtime.endpoint_registry.unregister(entry_id)
