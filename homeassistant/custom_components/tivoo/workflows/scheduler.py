"""Revision-fenced HA trigger registrations derived solely from Registry facts."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5
from zoneinfo import ZoneInfo

from homeassistant.const import EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import callback
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.util import dt as dt_util

from .command import WorkflowCommandError
from .journal import RunJournalEventV1

_LOGGER = logging.getLogger(__name__)


@dataclass
class RuntimeRegistrationV1:
    registration_id: str
    workflow_id: str
    revision: int
    trigger_type: str
    status: str
    registered_at: str
    next_run_at: str | None
    next_run_reason: str
    error: str | None = None
    action: Any = field(default=None, repr=False)
    unsubscribe: list = field(default_factory=list, repr=False)
    pending_hold: Any = field(default=None, repr=False)
    hold_generation: int = field(default=0, repr=False)
    timer: Any = field(default=None, repr=False)
    use_local_pattern: bool = field(default=False, repr=False)
    seen: OrderedDict = field(default_factory=OrderedDict, repr=False)
    last_scheduled: datetime | None = field(default=None, repr=False)


# The reconcile acknowledgement is also the revision-tagged registration fact.
ReconcileResult = RuntimeRegistrationV1


class WorkflowScheduler:
    def __init__(self, hass, registry, runner, *, now=None):
        self.hass = hass
        self.registry = registry
        self.runner = runner
        self.command_service = None
        self._now = now or dt_util.utcnow
        self._registrations = {}
        self._lock = asyncio.Lock()
        self._tasks = set()
        self._history = {}
        self._once_history = {}
        self._once_admissions = {}
        # An intention to record a skip is not an authoritative missed fact.
        self._pending_missed = {}
        self._unsub_config = None
        self._closed = False

    async def async_start(self):
        # One serialized IO scan, never per trigger or audio-path IO. The journal
        # remains the only occurrence authority; this is a disposable projection.
        async with self.runner.journal._lock:
            self._history, self._once_history = await self.hass.async_add_executor_job(
                self._load_history
            )
        self._unsub_config = self.hass.bus.async_listen(
            EVENT_CORE_CONFIG_UPDATE, self._config_changed
        )

    def _load_history(self):
        history, once_history, tracked_runs = {}, {}, {}
        for event in self.runner.journal._events():
            if event.event_type == "run_terminal":
                location = tracked_runs.pop(event.run_id, None)
                if location:
                    target, key = location
                    at, run, _ = target[key]
                    target[key] = (at, run, True)
                continue
            if event.event_type not in {"run_started", "trigger_missed"}:
                continue
            trigger = event.payload.get("trigger", {})
            at = trigger.get("scheduled_at") or event.payload.get("scheduled_at")
            definition = self.registry.get(event.workflow_id)
            if (
                not definition
                or not at
                or trigger.get("type")
                not in {"once_at", "time_daily", "time_weekly", "interval"}
            ):
                continue
            try:
                instant = datetime.fromisoformat(at).astimezone(UTC)
            except (ValueError, TypeError):
                continue  # optional cropped trigger metadata is never execution IR
            if (
                trigger.get("type") == "once_at"
                and definition.trigger.type == "once_at"
                and instant
                == datetime.fromisoformat(definition.trigger.data["at"]).astimezone(UTC)
            ):
                target, key = once_history, definition.workflow_id
            elif event.workflow_revision == definition.revision:
                target, key = history, (definition.workflow_id, definition.revision)
            else:
                continue
            if key not in target or instant > target[key][0]:
                if key in target:
                    tracked_runs.pop(target[key][1], None)
                target[key] = (
                    instant,
                    event.run_id,
                    event.event_type == "trigger_missed",
                )
                if event.run_id:
                    tracked_runs[event.run_id] = (target, key)
        return history, once_history

    def _remember(self, definition, at, run_id, consumed):
        if definition.trigger.type == "once_at":
            self._once_history[definition.workflow_id] = (at, run_id, consumed)
        else:
            self._history[(definition.workflow_id, definition.revision)] = (
                at,
                run_id,
                consumed,
            )

    @callback
    def _config_changed(self, event):
        # HA pattern trackers follow the mutable global timezone. Switch existing
        # pinned-zone registrations to point timers before their next occurrence.
        for record in self._registrations.values():
            definition = self.registry.get(record.workflow_id)
            if (
                self._current(record)
                and record.use_local_pattern
                and definition.trigger.timezone != str(dt_util.get_default_time_zone())
            ):
                try:
                    replacement = async_track_point_in_utc_time(
                        self.hass,
                        record.action,
                        datetime.fromisoformat(record.next_run_at),
                    )
                except Exception:  # noqa: BLE001 - failed replacement is not a registration
                    self._fail(record, "registration_failed")
                else:
                    record.timer()
                    record.timer = replacement
                    record.use_local_pattern = False

    def _spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(self._task_done)

    @staticmethod
    def _task_done(task):
        if not task.cancelled() and task.exception():
            _LOGGER.warning("workflow_scheduler_task_failed")

    def _current(self, record):
        definition = self.registry.get(record.workflow_id)
        return (
            not self._closed
            and self._registrations.get(record.workflow_id) is record
            and record.status == "registered"
            and definition is not None
            and definition.enabled
            and definition.lifecycle == "active"
            and definition.revision == record.revision
        )

    def _retire(self, record):
        record.status = "unregistered"
        for unsubscribe in record.unsubscribe:
            try:
                unsubscribe()
            except Exception:  # noqa: BLE001 - stale guard is the safety boundary
                _LOGGER.warning("workflow_trigger_cleanup_failed")
        record.unsubscribe.clear()
        if record.timer:
            record.timer()
            record.timer = None
        if record.pending_hold:
            record.pending_hold()
            record.pending_hold = None

    def _fail(self, record, code):
        self._retire(record)
        record.status = "failed"
        record.next_run_at = None
        record.next_run_reason = "registration_failed"
        record.error = code

    async def async_unregister(self, workflow_id):
        async with self._lock:
            record = self._registrations.pop(workflow_id, None)
            if record:
                self._retire(record)

    async def async_reconcile_all(self):
        for workflow_id in tuple(
            self._registrations.keys() | self.registry.snapshot.workflows.keys()
        ):
            await self.async_reconcile(workflow_id)

    async def async_reconcile(self, workflow_id):
        async with self._lock:
            definition = self.registry.get(workflow_id)
            old = self._registrations.get(workflow_id)
            if definition is None:
                if old:
                    self._registrations.pop(workflow_id)
                    self._retire(old)
                self._once_history.pop(workflow_id, None)
                self._pending_missed = {
                    key: value
                    for key, value in self._pending_missed.items()
                    if key[0] != workflow_id
                }
                self._history = {
                    key: value
                    for key, value in self._history.items()
                    if key[0] != workflow_id
                }
                return None
            self._history = {
                key: value
                for key, value in self._history.items()
                if key[0] != workflow_id or key[1] == definition.revision
            }
            if old and old.revision == definition.revision and old.status != "failed":
                return old
            reason = (
                "disabled"
                if not definition.enabled
                else "completed"
                if definition.lifecycle == "completed"
                else "manual"
                if definition.trigger.type == "manual"
                else "scheduled"
            )
            record = RuntimeRegistrationV1(
                uuid4().hex,
                workflow_id,
                definition.revision,
                definition.trigger.type,
                "unregistered",
                self._now().isoformat(),
                None,
                reason,
            )
            try:
                if self._closed:
                    raise WorkflowCommandError("not_loaded", "not_loaded")
                if definition.enabled and definition.lifecycle == "active":
                    # Compile/binding/qualification checks remain owned by Runner.
                    await self.runner.async_validate_definition(definition)
                    if self._closed or self.registry.get(workflow_id) != definition:
                        raise WorkflowCommandError(
                            "revision_conflict", "revision_conflict"
                        )
                    record.status = "registered"
                    if definition.trigger.type != "manual":
                        self._register(record, definition)
            except Exception as err:  # noqa: BLE001 - failure of one definition is isolated
                self._retire(record)
                record.status = "failed"
                record.next_run_at = None
                record.next_run_reason = "registration_failed"
                record.error = (
                    err.code
                    if isinstance(err, WorkflowCommandError)
                    else "registration_failed"
                )
            # New registration exists before old callback cleanup. Registry and
            # registration identity fence the brief overlap and failed cleanup.
            self._registrations[workflow_id] = record
            if old:
                self._retire(old)
            return record

    def _next_wall(self, definition, after):
        trigger = definition.trigger
        hour, minute, *second = map(int, trigger.data["local_time"].split(":"))
        cursor = after.astimezone(ZoneInfo(trigger.timezone))
        while True:
            result = dt_util.find_next_time_expression_time(
                cursor, second or [0], [minute], [hour]
            )
            if (
                trigger.type != "time_weekly"
                or result.isoweekday() in trigger.data["weekdays"]
            ):
                return result.astimezone(UTC)
            cursor = (result.astimezone(UTC) + timedelta(seconds=1)).astimezone(
                ZoneInfo(trigger.timezone)
            )

    def _next_time(self, definition, after):
        trigger = definition.trigger
        if trigger.type == "once_at":
            return datetime.fromisoformat(trigger.data["at"]).astimezone(UTC)
        if trigger.type == "interval":
            anchor = datetime.fromisoformat(definition.updated_at).astimezone(UTC)
            every = trigger.data["every_seconds"]
            ticks = max(1, int((after - anchor).total_seconds() // every) + 1)
            return anchor + timedelta(seconds=ticks * every)
        return self._next_wall(definition, after)

    def _previous(self, definition, now):
        trigger = definition.trigger
        if trigger.type == "once_at":
            at = self._next_time(definition, now)
            return at if at <= now else None
        anchor = datetime.fromisoformat(definition.updated_at).astimezone(UTC)
        if trigger.type == "interval":
            every = trigger.data["every_seconds"]
            ticks = int((now - anchor).total_seconds() // every)
            return anchor + timedelta(seconds=ticks * every) if ticks >= 1 else None
        # Ask HA for matches in a bounded calendar range, including both DST
        # folds. No inverse/custom wall-clock or DST algorithm is introduced.
        cursor = max(anchor, now - timedelta(days=8)) + timedelta(microseconds=1)
        previous = None
        while (match := self._next_wall(definition, cursor)) <= now:
            previous = match
            cursor = match + timedelta(seconds=1)
        return previous

    def _register(self, record, definition):
        trigger = definition.trigger
        if trigger.type == "event":
            record.next_run_reason = "event_driven"

            async def on_event(event):
                if _subset((trigger.data.get("event_data_match") or {}), event.data):
                    identity = f"{event.time_fired.isoformat()}:{event.context.id}"
                    await self._fire(
                        record, definition, event.time_fired, identity, live=True
                    )

            record.action = on_event
            record.unsubscribe.append(
                self.hass.bus.async_listen(trigger.data["event_type"], on_event)
            )
            return
        if trigger.type == "state":
            self._register_state(record, definition)
            return
        now = self._now().astimezone(UTC)
        historical = self._history.get((definition.workflow_id, definition.revision))
        if trigger.type == "once_at":
            at = datetime.fromisoformat(trigger.data["at"]).astimezone(UTC)
            pending_missed = self._pending_missed.get((definition.workflow_id, at))
            if pending_missed is not None:
                self._spawn(self._retry_missed(record, definition, at, pending_missed))
                return
            pending = self._once_admissions.get((definition.workflow_id, at))
            if pending is not None:
                self._spawn(self._join_once_admission(record, definition, at, pending))
                return
            historical = self._once_history.get(definition.workflow_id)
            if historical and historical[0] != datetime.fromisoformat(
                trigger.data["at"]
            ).astimezone(UTC):
                historical = None
        if historical:
            record.last_scheduled = historical[0]
        previous = self._previous(definition, now)
        if trigger.type == "once_at" and historical:
            # Started before restart: recovery has already written interrupted.
            # Never replay it, even if completing the definition previously failed.
            if historical[2]:
                self._spawn(self._complete_once(record, definition, historical[0]))
            else:
                self._spawn(
                    self._wait_complete(
                        record, definition, historical[0], historical[1]
                    )
                )
            return
        if previous and (
            record.last_scheduled is None or previous > record.last_scheduled
        ):
            self._spawn(self._fire(record, definition, previous, previous.isoformat()))
        if trigger.type == "once_at" and previous:
            return
        record.next_run_at = self._next_time(
            definition, now + timedelta(microseconds=1)
        ).isoformat()

        async def on_time(fired_at):
            if not self._current(record):
                return
            # HA's wall-clock helper has bounded sub-second jitter. Preserve the
            # registered occurrence rather than converting callback arrival into it.
            if record.next_run_at is None:
                return
            at = datetime.fromisoformat(record.next_run_at)
            if fired_at.astimezone(UTC) < at:
                return  # non-matching weekday
            record.next_run_at = None
            # The occurrence was genuinely registered and is already due. A
            # failure to register its successor must not erase this trigger.
            await self._fire(record, definition, at, at.isoformat(), live=True)
            if trigger.type != "once_at" and self._current(record):
                try:
                    next_at = self._next_time(
                        definition, max(at, self._now()) + timedelta(seconds=1)
                    )
                    if not record.use_local_pattern:
                        replacement = async_track_point_in_utc_time(
                            self.hass, on_time, next_at
                        )
                        if record.timer:
                            record.timer()
                        record.timer = replacement
                    record.next_run_at = next_at.isoformat()
                except Exception:  # noqa: BLE001 - expose a missing future registration
                    self._fail(record, "registration_failed")

        record.use_local_pattern = trigger.type in {
            "time_daily",
            "time_weekly",
        } and trigger.timezone == str(dt_util.get_default_time_zone())
        record.action = on_time
        if record.use_local_pattern:
            h, m, *sec = map(int, trigger.data["local_time"].split(":"))
            record.timer = async_track_time_change(
                self.hass, on_time, hour=h, minute=m, second=sec[0] if sec else 0
            )
        else:
            record.timer = async_track_point_in_utc_time(
                self.hass, on_time, datetime.fromisoformat(record.next_run_at)
            )

    def _register_state(self, record, definition):
        trigger = definition.trigger
        binding = next(
            (
                b
                for b in definition.capability_bindings
                if b.binding_id == trigger.data["entity_binding_id"]
                and b.kind == "ha_state"
            ),
            None,
        )
        if binding is None:
            raise WorkflowCommandError("binding_missing", "binding_missing")
        entity_id = binding.binding_key
        attribute = trigger.data.get("attribute")
        record.next_run_reason = "event_driven"

        def value(state):
            return (
                None
                if state is None
                else state.attributes.get(attribute)
                if attribute
                else state.state
            )

        async def on_state(event):
            if not self._current(record):
                return
            old, new = event.data.get("old_state"), event.data.get("new_state")
            if value(old) == value(new):
                return
            record.hold_generation += 1
            generation = record.hold_generation
            if record.pending_hold:
                record.pending_hold()
                record.pending_hold = None
            if (
                new is None
                or (
                    trigger.data.get("from") is not None
                    and value(old) != trigger.data["from"]
                )
                or (
                    trigger.data.get("to") is not None
                    and value(new) != trigger.data["to"]
                )
            ):
                return
            scheduled = event.time_fired + timedelta(
                seconds=trigger.data.get("for_seconds") or 0
            )

            async def held(_):
                if generation != record.hold_generation or not self._current(record):
                    return
                record.pending_hold = None
                if value(self.hass.states.get(entity_id)) == value(new):
                    await self._fire(
                        record,
                        definition,
                        scheduled,
                        event.context.id + scheduled.isoformat(),
                        live=True,
                    )

            if trigger.data.get("for_seconds"):
                record.pending_hold = async_track_point_in_utc_time(
                    self.hass, held, scheduled
                )
            else:
                await held(scheduled)

        record.action = on_state
        record.unsubscribe.append(
            async_track_state_change_event(self.hass, entity_id, on_state)
        )

    async def _fire(self, record, definition, scheduled_at, occurrence, *, live=False):
        if not self._current(record) or occurrence in record.seen:
            return
        timed = definition.trigger.type not in {"state", "event"}
        if (
            timed
            and record.last_scheduled is not None
            and scheduled_at <= record.last_scheduled
        ):
            return
        # No yield before reserving the occurrence: concurrent duplicate delivery
        # cannot start a second run, even after the first owner has retired.
        record.seen[occurrence] = None
        if len(record.seen) > 2048:
            record.seen.popitem(last=False)
        if timed:
            record.last_scheduled = scheduled_at
        snapshot = {
            "type": definition.trigger.type,
            "revision": definition.revision,
            "registration_id": record.registration_id,
            "scheduled_at": scheduled_at.astimezone(UTC).isoformat(),
            "occurrence_id": occurrence,
        }
        if definition.trigger.type != "once_at":
            await self._execute_occurrence(
                record,
                definition,
                scheduled_at,
                occurrence,
                snapshot,
                timed=timed,
                live=live,
            )
            return
        key = (definition.workflow_id, scheduled_at)
        pending = self._once_admissions.get(key)
        if pending is not None:
            self._spawn(
                self._join_once_admission(record, definition, scheduled_at, pending)
            )
            return
        # Reservation is cross-revision and precedes Runner admission's first
        # yield. It is process coordination, never a durable occurrence fact.
        pending = self.hass.loop.create_future()
        self._once_admissions[key] = pending
        try:
            await self._execute_occurrence(
                record,
                definition,
                scheduled_at,
                occurrence,
                snapshot,
                timed=timed,
                live=live,
            )
        finally:
            pending.set_result(self._once_history.get(definition.workflow_id))
            self._once_admissions.pop(key, None)

    async def _join_once_admission(self, record, definition, at, pending):
        historical = await asyncio.shield(pending)
        if historical is None or historical[0] != at:
            # Old revision can be rejected before creating any owner. Only the
            # currently registered revision may retry this unadmitted occurrence.
            if self._current(record):
                missed = self._pending_missed.get((definition.workflow_id, at))
                if missed is not None:
                    await self._retry_missed(record, definition, at, missed)
                else:
                    await self._fire(record, definition, at, at.isoformat(), live=True)
        elif historical[2]:
            await self._complete_once(record, definition, at)
        else:
            await self._wait_complete(record, definition, at, historical[1])

    async def _missed_fact_exists(self, definition, at):
        rows = await self.runner.journal.async_recent_runs(
            {"workflow_id": definition.workflow_id, "status": "missed"}, limit=100
        )
        return any(
            row.workflow_revision == definition.revision
            and row.scheduled_at is not None
            and datetime.fromisoformat(row.scheduled_at).astimezone(UTC) == at
            for row in rows
        )

    async def _retry_missed(self, record, definition, at, pending):
        if not self._current(record):
            return
        original, snapshot, reason = pending
        if not await self._missed_fact_exists(original, at):
            await self.runner.journal.async_append(
                self._missed_event(original, snapshot, reason)
            )
        if not await self._missed_fact_exists(original, at):
            self._fail(record, "missed_fact_unavailable")
            return
        self._pending_missed.pop((definition.workflow_id, at), None)
        self._remember(definition, at, None, True)
        await self._complete_once(record, definition, at)

    def _missed_event(self, definition, snapshot, reason):
        return RunJournalEventV1(
            event_id=uuid4().hex,
            run_id=None,
            event_type="trigger_missed",
            occurred_at=self._now().isoformat(),
            workflow_id=definition.workflow_id,
            workflow_revision=definition.revision,
            payload={
                "scheduled_at": snapshot["scheduled_at"],
                "reason": reason,
                "trigger": snapshot,
            },
        )

    async def _execute_occurrence(
        self, record, definition, scheduled_at, occurrence, snapshot, *, timed, live
    ):
        window = definition.trigger.catch_up_window_seconds
        lag = (self._now() - scheduled_at).total_seconds()
        expired = timed and lag > (1 if live else 0) and (not window or lag > window)
        if expired:
            reason = "restart_window_expired"
            if definition.trigger.type == "once_at":
                self._pending_missed[(definition.workflow_id, scheduled_at)] = (
                    definition,
                    snapshot,
                    reason,
                )
            await self.runner.journal.async_append(
                self._missed_event(definition, snapshot, reason)
            )
            if definition.trigger.type == "once_at":
                if not await self._missed_fact_exists(definition, scheduled_at):
                    self._fail(record, "missed_fact_unavailable")
                    return
                self._pending_missed.pop((definition.workflow_id, scheduled_at), None)
            self._remember(definition, scheduled_at, None, True)
        else:
            try:
                result = await self.runner.async_run_workflow(
                    definition.workflow_id,
                    request_id=str(
                        uuid5(
                            NAMESPACE_URL,
                            f"tivoo:{definition.workflow_id}:{definition.revision}:{occurrence}",
                        )
                    ),
                    trigger_snapshot=snapshot,
                )
            except WorkflowCommandError as err:
                if err.code != "workflow_busy":
                    record.error = err.code
                    record.status = "failed"
                    record.next_run_at = None
                    record.next_run_reason = "registration_failed"
                    return
            else:
                self._remember(definition, scheduled_at, result.run_id, False)
                if definition.trigger.type == "once_at":
                    self._spawn(
                        self._wait_complete(
                            record, definition, scheduled_at, result.run_id
                        )
                    )
                return
            if definition.trigger.type == "once_at":
                self._pending_missed[(definition.workflow_id, scheduled_at)] = (
                    definition,
                    snapshot,
                    "busy",
                )
                if not await self._missed_fact_exists(definition, scheduled_at):
                    self._fail(record, "missed_fact_unavailable")
                    return
                self._pending_missed.pop((definition.workflow_id, scheduled_at), None)
            self._remember(definition, scheduled_at, None, True)
        if definition.trigger.type == "once_at":
            await self._complete_once(record, definition, scheduled_at)

    async def _wait_complete(self, record, definition, at, run_id):
        was_active = run_id in self.runner.active_runs
        await self.runner.async_wait(run_id)
        if not was_active:
            detail = await self.runner.journal.async_run_detail(run_id)
            if detail is None or detail.summary.status == "running":
                record.status = "failed"
                record.next_run_at = None
                record.next_run_reason = "registration_failed"
                record.error = "terminal_fact_unavailable"
                return
        # A live owner completed, or the Journal proves a recovered terminal.
        self._remember(definition, at, run_id, True)
        await self._complete_once(record, definition, at)

    async def _complete_once(self, record, definition, at):
        current = self.registry.get(definition.workflow_id)
        if (
            self._closed
            or current is None
            or current.lifecycle != "active"
            or current.trigger.type != "once_at"
            or datetime.fromisoformat(current.trigger.data["at"]).astimezone(UTC) != at
        ):
            return
        try:
            await self.command_service.async_complete_once(
                current.workflow_id, current.revision, at.isoformat()
            )
        except Exception:  # noqa: BLE001 - a failed durable write never means completed
            record.status = "failed"
            record.next_run_at = None
            record.next_run_reason = "registration_failed"
            record.error = "completion_commit_failed"

    async def async_facts(self, definition):
        record = self._registrations.get(definition.workflow_id)
        if self._closed or record is None or record.revision != definition.revision:
            return {
                "revision": definition.revision,
                "runtime_status": "unavailable",
                "registration_status": "unregistered",
                "next_run_at": None,
                "next_run_reason": "registration_failed",
            }
        return {
            "revision": record.revision,
            "runtime_status": "degraded" if record.status == "failed" else "ready",
            "registration_status": record.status,
            "next_run_at": record.next_run_at
            if definition.enabled and record.status == "registered"
            else None,
            "next_run_reason": record.next_run_reason,
        }

    async def async_close(self):
        self._closed = True
        if self._unsub_config:
            self._unsub_config()
            self._unsub_config = None
        for workflow_id in tuple(self._registrations):
            await self.async_unregister(workflow_id)
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)


def _subset(expected, actual):
    if isinstance(expected, Mapping):
        return isinstance(actual, Mapping) and all(
            key in actual and _subset(value, actual[key])
            for key, value in expected.items()
        )
    if isinstance(expected, Sequence) and not isinstance(expected, (str, bytes)):
        return (
            isinstance(actual, (list, tuple))
            and len(expected) == len(actual)
            and all(
                _subset(left, right)
                for left, right in zip(expected, actual, strict=True)
            )
        )
    return type(expected) is type(actual) and expected == actual
