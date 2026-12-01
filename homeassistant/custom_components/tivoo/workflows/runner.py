"""Pinned revision admission and native HA Script ownership; no IR interpreter."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from heapq import nlargest
from typing import Any
from uuid import uuid4

from homeassistant.core import Context
from homeassistant.helpers.script import Script
from homeassistant.util import dt as dt_util

from .catalog import schema_hash
from .command import WorkflowCommandError
from .compiler import (
    WorkflowLeafActionExecutor,
    WorkflowScriptBridge,
    WorkflowScriptCompiler,
)
from .journal import RunJournalEventV1
from .models import WorkflowDefinitionV1
from .validation import WorkflowValidator

_MISSING = object()


@dataclass(frozen=True)
class RunAdmissionResult:
    run_id: str
    replayed: bool = False


@dataclass(frozen=True)
class CancelResult:
    run_id: str
    cancel_requested: bool


@dataclass(frozen=True)
class VerificationResult:
    status: str
    observed: Any = None


class VerificationExecutor:
    """Only explicit, qualified structured observations can verify a write."""

    async def async_verify(self, binding, expected, observed) -> VerificationResult:
        if not binding.verification or observed is _MISSING or expected is _MISSING:
            return VerificationResult("unverified")
        # No evidence is inferred from service acceptance. Owning executor
        # adapters supply real observations; unsupported modes fail closed.
        if binding.verification.get("mode") not in {"result_equals", "state_equals"}:
            return VerificationResult("unverified")
        return VerificationResult(
            "verified" if observed == expected else "failed", observed
        )


@dataclass
class ActiveRunRecordV1:
    run_id: str
    workflow_id: str | None
    revision: int | None
    definition: WorkflowDefinitionV1
    definition_hash: str
    trigger_snapshot: Mapping
    started_at: str
    started_mono: float
    request_id: str
    ephemeral_definition_id: str | None = None
    parent_run_id: str | None = None
    task_session_id: str | None = None
    script_owner: Script | None = None
    current_step_id: str | None = None
    cancel_requested: bool = False
    stop_reason: str | None = None
    task: asyncio.Task | None = None
    pending: dict = field(default_factory=dict)
    effects: int = 0
    unverified: bool = False
    outputs: dict = field(default_factory=dict)
    payload_hash: str = ""


class _ObservedLeafExecutor(WorkflowLeafActionExecutor):
    def __init__(self, delegate):
        self.delegate = delegate

    async def async_execute(self, record, step_id, binding, args):
        result = await self.delegate.async_execute(record, step_id, binding, args)
        record.outputs[step_id] = result
        return result


class WorkflowRunner:
    def __init__(
        self,
        hass,
        registry,
        catalog,
        journal,
        *,
        compiler=None,
        leaf_executor=None,
        verification=None,
        lifecycle_seconds=86400,
    ):
        self.hass, self.registry, self.catalog, self.journal = (
            hass,
            registry,
            catalog,
            journal,
        )
        self.compiler = compiler or WorkflowScriptCompiler(hass)
        self.validator = WorkflowValidator(hass, catalog)
        self.verification = verification or VerificationExecutor()
        self.bridge = WorkflowScriptBridge(
            hass,
            _ObservedLeafExecutor(leaf_executor or WorkflowLeafActionExecutor(hass)),
        )
        self.lifecycle_seconds = min(lifecycle_seconds, 86400)
        self._active = {}
        self._requests = OrderedDict()
        self._lock = asyncio.Lock()
        self._closed = True

    @property
    def active_runs(self):
        from types import MappingProxyType

        return MappingProxyType(self._active)

    async def async_start(self):
        # Journal owns recovery; no Script is resumed from a partial history.
        await self.journal.async_recover_interrupted(dt_util.utcnow())
        # Reuse the journal's validated fact reader at its serialized IO
        # boundary; never perform one full history scan per request.
        async with self.journal._lock:
            self._requests = await self.hass.async_add_executor_job(self._load_requests)
        self._prune()
        self.bridge.async_register()
        self._closed = False

    def _load_requests(self):
        cutoff = dt_util.utcnow() - timedelta(hours=24)
        starts = (
            event
            for event in self.journal._events()
            if event.event_type == "run_started"
            and dt_util.parse_datetime(event.payload["started_at"]) >= cutoff
            and event.payload.get("request_id")
            and event.payload.get("payload_hash")
        )
        selected = nlargest(
            2048,
            starts,
            key=lambda e: (dt_util.parse_datetime(e.payload["started_at"]), e.event_id),
        )
        result = OrderedDict()
        for event in reversed(selected):
            result[event.payload["request_id"]] = (
                event.payload["payload_hash"],
                event.run_id,
                event.payload["started_at"],
            )
        return result

    def _check_ancestry(self, definition, ancestors=()):
        if len(ancestors) >= 8 or definition.workflow_id in ancestors:
            raise WorkflowCommandError("subworkflow_ancestry", "subworkflow_ancestry")
        path = (*ancestors, definition.workflow_id)
        for binding in definition.capability_bindings:
            if binding.kind != "subworkflow":
                continue
            child_id, _, revision = binding.binding_key.rpartition("@")
            if child_id in path or len(path) >= 8:
                raise WorkflowCommandError(
                    "subworkflow_ancestry", "subworkflow_ancestry"
                )
            child = self.registry.get(child_id)
            if child is not None and str(child.revision) == revision:
                self._check_ancestry(child, path)

    def _prune(self):
        cutoff = dt_util.utcnow() - timedelta(hours=24)
        self._requests = OrderedDict(
            sorted(
                (
                    (k, v)
                    for k, v in self._requests.items()
                    if dt_util.parse_datetime(v[2]) >= cutoff or v[1] in self._active
                ),
                key=lambda item: item[1][2],
            )[-2048:]
        )

    async def async_validate_definition(self, definition):
        if any(
            self.catalog.manifest.check(gate)[0]
            for gate in ("HA-SCRIPT-02", "HA-SCRIPT-10")
        ):
            raise WorkflowCommandError(
                "qualification_unavailable", "qualification_unavailable"
            )
        self._check_ancestry(definition)
        for binding in definition.capability_bindings:
            spec = binding.verification
            if spec is None:
                continue
            target = next(
                (
                    b
                    for b in definition.capability_bindings
                    if b.binding_id == spec.get("entity_binding_id")
                    and b.kind == "ha_state"
                ),
                None,
            )
            if (
                "expected" not in spec
                or spec.get("mode") not in {"state_equals", "result_equals"}
                or (spec.get("mode") == "state_equals" and target is None)
            ):
                raise WorkflowCommandError(
                    "postcondition_invalid", "postcondition_invalid"
                )
        result = await self.validator.async_validate(definition, mode="run")
        if result.status != "ready":
            code = result.issues[0].code if result.issues else "validation_failed"
            raise WorkflowCommandError(code, code)
        compiled = self.compiler.compile(
            definition,
            {b.binding_id: b for b in definition.capability_bindings},
            self.catalog.manifest,
        )
        sequence = await self.compiler.async_validate(compiled)
        return compiled, sequence

    async def async_run_workflow(
        self,
        workflow_id,
        *,
        request_id,
        trigger_snapshot,
        ancestry=(),
        parent_run_id=None,
    ):
        return await self._admit(
            workflow_id,
            None,
            request_id,
            dict(trigger_snapshot),
            None,
            ancestry,
            parent_run_id,
        )

    async def async_run_ephemeral(self, definition, *, task_session_id, request_id):
        definition = WorkflowDefinitionV1.from_dict(definition.as_dict())
        return await self._admit(
            None,
            definition,
            request_id,
            {"type": "ephemeral"},
            task_session_id,
            (),
            None,
        )

    async def _admit(
        self, workflow_id, ephemeral, request_id, trigger, session, ancestry, parent
    ):
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            raise WorkflowCommandError("invalid_request", "invalid_request")
        digest = schema_hash(
            {
                "operation": "ephemeral" if ephemeral else "run",
                "target": ephemeral.as_dict() if ephemeral else workflow_id,
                "trigger": trigger,
                "task_session_id": session,
                "ancestry": list(ancestry),
                "parent_run_id": parent,
            }
        )
        # Caller cancellation cannot abandon a durable start before its owner exists.
        task = asyncio.create_task(
            self._admit_serialized(
                workflow_id,
                ephemeral,
                request_id,
                trigger,
                session,
                ancestry,
                parent,
                digest,
            )
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def _admit_serialized(
        self,
        workflow_id,
        ephemeral,
        request_id,
        trigger,
        session,
        ancestry,
        parent,
        digest,
    ):
        async with self._lock:
            if self._closed:
                raise WorkflowCommandError("not_loaded", "not_loaded")
            self._prune()
            for active in self._active.values():
                if active.request_id == request_id:
                    if active.payload_hash != digest:
                        raise WorkflowCommandError(
                            "idempotency_conflict", "idempotency_conflict"
                        )
                    return RunAdmissionResult(active.run_id, True)
            if request_id in self._requests:
                previous = self._requests[request_id]
                if previous[0] != digest:
                    raise WorkflowCommandError(
                        "idempotency_conflict", "idempotency_conflict"
                    )
                return RunAdmissionResult(previous[1], True)
            definition = ephemeral or self.registry.get(workflow_id)
            if definition is None:
                raise WorkflowCommandError("not_found", "not_found")
            if not definition.enabled:
                raise WorkflowCommandError("workflow_disabled", "workflow_disabled")
            if trigger.get("revision", definition.revision) != definition.revision:
                raise WorkflowCommandError("revision_conflict", "revision_conflict")
            if len(ancestry) >= 8 or definition.workflow_id in ancestry:
                raise WorkflowCommandError(
                    "subworkflow_ancestry", "subworkflow_ancestry"
                )
            if workflow_id and any(
                r.workflow_id == workflow_id for r in self._active.values()
            ):
                if trigger.get("type") != "manual":
                    await self.journal.async_append(
                        RunJournalEventV1(
                            event_id=uuid4().hex,
                            event_type="trigger_missed",
                            run_id=None,
                            occurred_at=dt_util.utcnow().isoformat(),
                            workflow_id=workflow_id,
                            workflow_revision=definition.revision,
                            payload={
                                "scheduled_at": trigger.get(
                                    "scheduled_at", dt_util.utcnow().isoformat()
                                ),
                                "reason": "busy",
                                "trigger": trigger,
                            },
                        )
                    )
                raise WorkflowCommandError("workflow_busy", "workflow_busy")
            compiled, sequence = await self.async_validate_definition(definition)
            # Revalidation yields: edits/delete/disable must fence the final start.
            if workflow_id and self.registry.get(workflow_id) != definition:
                raise WorkflowCommandError("revision_conflict", "revision_conflict")
            stamp = dt_util.utcnow().isoformat()
            record = ActiveRunRecordV1(
                str(uuid4()),
                workflow_id,
                definition.revision if workflow_id else None,
                definition,
                compiled.compiled_definition_hash,
                trigger,
                stamp,
                self.hass.loop.time(),
                request_id,
                definition.workflow_id if ephemeral else None,
                parent,
                session,
            )
            record.payload_hash = digest
            self._active[record.run_id] = record
            try:
                await self._event(
                    record,
                    "run_started",
                    {
                        "workflow_name_snapshot": definition.name,
                        "trigger": trigger,
                        "request_id": request_id,
                        "operation": "ephemeral" if ephemeral else "run",
                        "payload_hash": digest,
                        "definition_hash": record.definition_hash,
                        "started_at": stamp,
                        "task_session_id": session,
                    },
                )
                self._requests[request_id] = (digest, record.run_id, stamp)
                self._prune()
                record.task = asyncio.create_task(self._execute(record, sequence))
            except BaseException:
                self._active.pop(record.run_id, None)
                raise
            return RunAdmissionResult(record.run_id)

    async def _event(self, record, kind, payload, step_id=None):
        await self.journal.async_append(
            RunJournalEventV1(
                event_id=uuid4().hex,
                event_type=kind,
                occurred_at=dt_util.utcnow().isoformat(),
                run_id=record.run_id,
                workflow_id=record.workflow_id,
                workflow_revision=record.revision,
                ephemeral_definition_id=record.ephemeral_definition_id,
                parent_run_id=record.parent_run_id,
                step_id=step_id,
                payload=payload,
            )
        )

    def _steps(self, definition):
        return {s.step_id: s for s in WorkflowValidator._steps(definition.steps)}

    def _external_pending(self, record):
        steps = self._steps(record.definition)
        return any(
            steps[sid].type
            in {"ha_service", "connector_call", "code_asset", "subworkflow", "announce"}
            for sid in record.pending
        )

    async def _observe(self, record, step_id, phase):
        step = self._steps(record.definition)[step_id]
        if phase == "start":
            if record.cancel_requested or (
                record.workflow_id and self.registry.get(record.workflow_id) is None
            ):
                record.cancel_requested = True
                raise asyncio.CancelledError
            record.pending.setdefault(step_id, []).append(dt_util.utcnow().isoformat())
            record.current_step_id = step_id
        elif phase == "end":
            started = record.pending[step_id][-1]
            verification_unavailable = False
            verification = VerificationResult("verified")
            bindings = {b.binding_id: b for b in record.definition.capability_bindings}
            binding = bindings.get(
                step.data.get(
                    "service_binding_id", step.data.get("capability_binding_id")
                )
            )
            effect = (
                step.type == "ha_service"
                or step.type == "announce"
                or (binding and binding.side_effect_class != "read_only")
            )
            if effect:
                record.effects += 1
                verification = VerificationResult("unverified")
                if binding and binding.verification:
                    spec = binding.verification
                    observed = record.outputs.get(step_id, _MISSING)
                    if spec.get("mode") == "state_equals":
                        target = bindings.get(spec.get("entity_binding_id"))
                        state = (
                            self.hass.states.get(target.binding_key)
                            if target and target.kind == "ha_state"
                            else None
                        )
                        if state is None or state.state in {"unknown", "unavailable"}:
                            verification_unavailable = True
                            observed = _MISSING
                        else:
                            observed = (
                                state.attributes.get(spec["attribute"], _MISSING)
                                if spec.get("attribute")
                                else state.state
                            )
                    verification = await self.verification.async_verify(
                        binding, spec.get("expected"), observed
                    )
                record.unverified |= verification.status != "verified"
            record.pending[step_id].pop()
            if not record.pending[step_id]:
                del record.pending[step_id]
            await self._event(
                record,
                "step_completed",
                {
                    "step_type": step.type,
                    "started_at": started,
                    "finished_at": dt_util.utcnow().isoformat(),
                    "status": "accepted_unverified"
                    if verification.status == "unverified"
                    else "completed",
                    "output_values": record.outputs.pop(step_id, None),
                    "verification": asdict(verification),
                },
                step_id,
            )
            if verification_unavailable:
                raise WorkflowCommandError(
                    "postcondition_unavailable", "postcondition_unavailable"
                )
            if verification.status == "failed":
                raise WorkflowCommandError(
                    "postcondition_failed", "postcondition_failed"
                )
            if record.cancel_requested:
                if not self._external_pending(record):
                    asyncio.create_task(
                        self._request_stop(record, record.stop_reason or "cancel")
                    )
                raise asyncio.CancelledError

    async def _execute(self, record, sequence):
        script = record.script_owner = Script(
            self.hass, sequence, "Tivoo workflow", "tivoo", top_level=True
        )
        status, error, output = "failed", None, None
        timer = self.hass.loop.call_later(
            self.lifecycle_seconds,
            lambda: asyncio.create_task(self._request_stop(record, "timeout")),
        )
        try:
            context = Context()
            with self.bridge.owner_scope(
                record.definition, context, record, self._observe
            ) as token:
                result = await script.async_run({"tivoo_run": token}, context=context)
            if record.cancel_requested:
                status = "cancelled"
            elif result is None or record.pending:
                error = {"category": "execution", "code": "script_aborted"}
            else:
                status = (
                    "accepted_unverified" if record.unverified else "verified_success"
                )
                output = result.service_response
        except asyncio.CancelledError:
            status = "cancelled" if record.cancel_requested else "interrupted"
            error = {"category": "runtime", "code": "owner_interrupted"}
        except Exception as err:  # noqa: BLE001 - normalize without exception payloads
            status = "cancelled" if record.cancel_requested else "failed"
            error = {
                "category": "execution",
                "code": getattr(err, "code", "script_failed"),
            }
        finally:
            timer.cancel()
            if record.stop_reason == "timeout":
                status, error = "failed", {"category": "timeout"}
            elif record.stop_reason == "shutdown":
                status, error = (
                    "interrupted",
                    {"category": "runtime", "code": "runtime_closed"},
                )
            elif record.effects and status in {"failed", "cancelled"}:
                status = "partial"
            for sid, starts in list(record.pending.items()):
                for started in starts:
                    await self._event(
                        record,
                        "step_failed",
                        {
                            "step_type": self._steps(record.definition)[sid].type,
                            "started_at": started,
                            "finished_at": dt_util.utcnow().isoformat(),
                            "error": error or {"category": "cancelled"},
                            "partial_output": {"issued": True, "outcome": "unknown"}
                            if self._steps(record.definition)[sid].type
                            in {
                                "ha_service",
                                "connector_call",
                                "code_asset",
                                "subworkflow",
                                "announce",
                            }
                            else None,
                        },
                        sid,
                    )
            await script.async_unload()
            await self._event(
                record,
                "run_terminal",
                {
                    "status": status,
                    "finished_at": dt_util.utcnow().isoformat(),
                    "output_values": output,
                    "error": error,
                },
            )
            self._active.pop(record.run_id, None)

    async def _request_stop(self, record, reason):
        record.cancel_requested = True
        if reason in {"timeout", "shutdown"} or record.stop_reason is None:
            record.stop_reason = reason
        # Already issued calls settle and their end hook records the real fact.
        # Native wait/delay may stop immediately. A hard deadline/shutdown also
        # retires external owners, recording unknown outcome rather than rollback.
        if record.script_owner and (
            reason in {"timeout", "shutdown"} or not self._external_pending(record)
        ):
            await record.script_owner.async_stop()

    async def async_cancel(self, run_id, request_id):
        record = self._active.get(run_id)
        if record:
            await self._request_stop(record, "cancel")
            return CancelResult(run_id, True)
        if await self.journal.async_run_detail(run_id):
            return CancelResult(run_id, False)
        raise WorkflowCommandError("not_found", "not_found")

    async def async_cancel_workflow(self, workflow_id):
        for record in tuple(self._active.values()):
            if record.workflow_id == workflow_id:
                await self._request_stop(record, "delete")

    async def async_wait(self, run_id):
        record = self._active.get(run_id)
        if record and record.task:
            await asyncio.shield(record.task)

    async def async_facts(self, definition):
        active = [
            r for r in self._active.values() if r.workflow_id == definition.workflow_id
        ]
        rows = await self.journal.async_recent_runs(
            {"workflow_id": definition.workflow_id}, limit=1
        )
        return {
            "revision": definition.revision,
            "runtime_status": "running" if active else "degraded",
            "active_run_count": len(active),
            "recent_run_summary": asdict(rows[0]) if rows else None,
            "audit_health": self.journal.audit_health,
        }

    async def async_close(self):
        async with self._lock:
            self._closed = True
        records = tuple(self._active.values())
        for record in records:
            await self._request_stop(record, "shutdown")
        await asyncio.gather(*(r.task for r in records if r.task))
        self.bridge.async_close()
