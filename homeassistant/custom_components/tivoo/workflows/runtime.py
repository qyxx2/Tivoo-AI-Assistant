"""HA process-wide assembly and reference-counted workflow lifetime."""

from __future__ import annotations

import asyncio
import logging
from types import MappingProxyType

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..const import WORKFLOW_RUNTIME_DATA
from .catalog import (
    CapabilityCatalog,
    ExecutorPolicy,
    RuntimeBindingCatalog,
    RuntimeExecutorManifest,
)
from .command import WorkflowCommandError, WorkflowCommandService
from .compiler import WorkflowScriptCompiler
from .endpoint import EndpointRegistry
from .journal import RunJournal
from .models import RegistrySnapshotV1
from .persistence import RegistryPersistenceAdapter
from .qualification import async_load_qualification
from .read_service import WorkflowReadService
from .registry import WorkflowRegistry
from .runner import WorkflowRunner
from .scheduler import WorkflowScheduler

_LOGGER = logging.getLogger(__name__)
_RUNTIME_LOCK_DATA = f"{WORKFLOW_RUNTIME_DATA}_lock"
_UNAVAILABLE_COMPONENTS = (
    "scheduler",
    "runner",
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
    """Assemble one qualified execution lifetime shared by all Tivoo entries."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self.ref_count = 0
        self.status = "not_started"
        self.persistence = _RuntimePersistenceAdapter(hass)
        self.qualification = None
        self.compiler: WorkflowScriptCompiler | None = None
        self.scheduler: WorkflowScheduler | None = None
        self.runner: WorkflowRunner | None = None
        self.run_journal: RunJournal | None = None
        self.binding_catalog: RuntimeBindingCatalog | None = None
        self.capability_catalog: CapabilityCatalog | None = None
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
            run_journal="unavailable",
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
        self.run_journal = RunJournal(self._hass)
        await self.run_journal.async_start()
        await self.run_journal.async_recover_interrupted(dt_util.utcnow())
        self._component_status["run_journal"] = "available"
        self.binding_catalog = RuntimeBindingCatalog(self._hass, registry=self.registry)
        manifest = RuntimeExecutorManifest(
            self.qualification.runtime.values() if self.qualification else (),
            policies={
                "HA-SCRIPT-07": ExecutorPolicy(("ha_service",), ("destructive",)),
                "HA-SCRIPT-08": ExecutorPolicy(("ha_state",), ("read_only",)),
            },
        )
        self.capability_catalog = CapabilityCatalog(manifest, self.binding_catalog)
        self._component_status["capability_catalog"] = "available"
        # No owner services/admission without all required lifecycle evidence.
        if all(
            not manifest.check(gate)[0]
            for gate in ("HA-SCRIPT-01", "HA-SCRIPT-02", "HA-SCRIPT-09", "HA-SCRIPT-10")
        ):
            self.runner = WorkflowRunner(
                self._hass,
                self.registry,
                self.capability_catalog,
                self.run_journal,
                compiler=self.compiler,
            )
            await self.runner.async_start()
            self._component_status["runner"] = "available"

        async def validate(definition):
            if self.runner is None:
                raise WorkflowCommandError(
                    "qualification_unavailable", "qualification_unavailable"
                )
            await self.runner.async_validate_definition(definition)
            return definition

        if self.runner and not manifest.check("ha.scheduler.local_time")[0]:
            self.scheduler = WorkflowScheduler(self._hass, self.registry, self.runner)
            await self.scheduler.async_start()
            self._component_status["scheduler"] = "available"

        self.command_service = WorkflowCommandService(
            self.registry,
            self.persistence,
            validator=validate,
            reconcile=self.scheduler.async_reconcile if self.scheduler else None,
            cancel_active=self.runner.async_cancel_workflow if self.runner else None,
        )
        if self.scheduler:
            self.scheduler.command_service = self.command_service
            await self.scheduler.async_reconcile_all()

        async def runtime_facts(definition):
            facts = await self.runner.async_facts(definition) if self.runner else {}
            if self.scheduler:
                scheduling = await self.scheduler.async_facts(definition)
                if facts.get("active_run_count"):
                    scheduling["runtime_status"] = "running"
                facts.update(scheduling)
            return facts

        self.read_service = WorkflowReadService(
            self.registry,
            runtime_enrichment=runtime_facts,
        )
        for name in ("registry", "command_service", "read_service"):
            self._component_status[name] = "available"
        self.status = "loaded"

    async def async_close(self) -> None:
        """Release runtime endpoint references, retaining durable files untouched."""
        if self.scheduler is not None:
            await self.scheduler.async_close()
        if self.registry is not None:
            # B2 keeps even shielded/caller-cancelled commits under this lock.
            # Drain them before revoking writes and reopening another snapshot.
            async with self.registry._mutation_lock:
                self.persistence.accepting_writes = False
        else:
            self.persistence.accepting_writes = False
        if self.runner is not None:
            await self.runner.async_close()
        if self.binding_catalog is not None:
            self.binding_catalog.async_close()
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
