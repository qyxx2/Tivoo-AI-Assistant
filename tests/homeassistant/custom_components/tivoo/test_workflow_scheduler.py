"""B8 registration facts, stale fences and durable occurrence consumption."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from custom_components.tivoo.workflows.command import WorkflowCommandService
from custom_components.tivoo.workflows.models import TriggerSpecV1
from custom_components.tivoo.workflows.persistence import RegistryPersistenceAdapter
from test_workflow_runner import setup_runner

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


@pytest.fixture
def freezer():
    from freezegun import freeze_time

    with freeze_time(NOW, real_asyncio=True) as frozen:
        yield frozen


async def setup_scheduler(hass, tmp_path, trigger=None, *, steps=None, service=False):
    from custom_components.tivoo.workflows.scheduler import WorkflowScheduler

    runner, registry, _journal, bindings = await setup_runner(
        hass, tmp_path, steps=steps, service=service
    )
    definition = next(iter(registry.snapshot.workflows.values()))
    definition = replace(
        definition,
        trigger=TriggerSpecV1.from_dict(trigger or {"type": "manual"}),
        updated_at=NOW.isoformat(),
    )
    registry._snapshot = replace(
        registry.snapshot, workflows={definition.workflow_id: definition}
    )
    persistence = RegistryPersistenceAdapter(hass)
    await persistence.async_commit(registry.snapshot)

    async def validate(value):
        await runner.async_validate_definition(value)
        return value

    scheduler = WorkflowScheduler(hass, registry, runner, now=lambda: NOW)
    command = WorkflowCommandService(
        registry,
        persistence,
        validator=validate,
        reconcile=scheduler.async_reconcile,
        now=lambda: NOW,
    )
    scheduler.command_service = command
    await scheduler.async_start()
    return scheduler, command, definition, bindings


async def close(scheduler, bindings):
    await scheduler.async_close()
    await scheduler.runner.async_close()
    bindings.async_close()


async def drain(scheduler):
    for _ in range(3):
        if scheduler._tasks:
            await asyncio.gather(*tuple(scheduler._tasks))
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    "trigger,reason,next_at",
    [
        ({"type": "manual"}, "manual", None),
        ({"type": "event", "event_type": "b8_test"}, "event_driven", None),
        (
            {"type": "once_at", "at": "2026-12-01T13:00:00Z", "timezone": "UTC"},
            "scheduled",
            "2026-12-01T13:00:00+00:00",
        ),
        (
            {"type": "time_daily", "local_time": "13:00", "timezone": "UTC"},
            "scheduled",
            "2026-12-01T13:00:00+00:00",
        ),
        (
            {
                "type": "time_weekly",
                "local_time": "13:00",
                "weekdays": [3],
                "timezone": "UTC",
            },
            "scheduled",
            "2026-12-02T13:00:00+00:00",
        ),
        (
            {"type": "interval", "every_seconds": 60, "timezone": "UTC"},
            "scheduled",
            "2026-12-01T12:01:00+00:00",
        ),
    ],
)
async def test_reconcile_idempotent_truth(hass, tmp_path, trigger, reason, next_at):
    s, _, w, b = await setup_scheduler(hass, tmp_path, trigger)
    try:
        first = await s.async_reconcile(w.workflow_id)
        second = await s.async_reconcile(w.workflow_id)
        assert first.registration_id == second.registration_id
        facts = await s.async_facts(w)
        assert facts["next_run_reason"] == reason
        assert facts["next_run_at"] == next_at
        assert facts["runtime_status"] == "ready"
    finally:
        await close(s, b)


@pytest.mark.parametrize("mutation", ["edit", "disable", "delete", "unregister"])
async def test_saved_callback_after_mutation_cannot_start(hass, tmp_path, mutation):
    s, cmd, w, b = await setup_scheduler(
        hass, tmp_path, {"type": "event", "event_type": "b8_test"}
    )
    try:
        await s.async_reconcile(w.workflow_id)
        saved = s._registrations[w.workflow_id].action
        if mutation == "edit":
            await cmd.async_update(
                w.workflow_id, 1, {"name": "changed"}, str(uuid4()), "control_center"
            )
        elif mutation == "disable":
            await cmd.async_set_enabled(
                w.workflow_id, 1, False, str(uuid4()), "control_center"
            )
        elif mutation == "delete":
            await cmd.async_delete(w.workflow_id, 1, str(uuid4()), "control_center")
        else:
            await s.async_unregister(w.workflow_id)
        from homeassistant.core import Event

        await saved(Event("b8_test", {}))
        await drain(s)
        assert await s.runner.journal.async_recent_runs() == []
    finally:
        await close(s, b)


@pytest.mark.parametrize(
    "window,runs,reason",
    [
        (0, 0, "restart_window_expired"),
        (120, 1, None),
        (30, 0, "restart_window_expired"),
    ],
)
async def test_once_recovery_consumes_durably_once(
    hass, tmp_path, window, runs, reason
):
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "once_at",
            "at": "2026-12-01T11:59:00Z",
            "timezone": "UTC",
            "catch_up_window_seconds": window,
        },
    )
    try:
        await s.async_reconcile(w.workflow_id)
        await drain(s)
        current = s.registry.get(w.workflow_id)
        assert current.lifecycle == "completed"
        assert current.revision == 2
        loaded = await RegistryPersistenceAdapter(hass).async_load()
        assert loaded.workflows[w.workflow_id].lifecycle == "completed"
        rows = await s.runner.journal.async_recent_runs()
        assert sum(row.status != "missed" for row in rows) == runs
        if reason:
            assert rows[0].status == "missed"
        await s.async_reconcile_all()
        await drain(s)
        assert len(await s.runner.journal.async_recent_runs()) == 1
        assert (await s.async_facts(current))["next_run_reason"] == "completed"
    finally:
        await close(s, b)


async def test_once_waits_for_real_terminal_and_busy_has_no_second_run(hass, tmp_path):
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "once_at", "at": "2026-12-01T12:00:00Z", "timezone": "UTC"},
        steps=[{"step_id": "wait", "type": "delay", "seconds": 60}],
    )
    try:
        await s.async_reconcile(w.workflow_id)
        for _ in range(20):
            if s.runner.active_runs:
                break
            await asyncio.sleep(0.01)
        assert s.registry.get(w.workflow_id).lifecycle == "active"
        active = next(iter(s.runner.active_runs.values()))
        await s.runner.async_cancel(active.run_id, str(uuid4()))
        await drain(s)
        assert s.registry.get(w.workflow_id).lifecycle == "completed"
    finally:
        await close(s, b)


async def test_registration_failure_keeps_durable_enabled(hass, tmp_path, monkeypatch):
    s, cmd, w, b = await setup_scheduler(
        hass, tmp_path, {"type": "event", "event_type": "b8_test"}
    )
    try:

        def fail(*args, **kwargs):
            raise RuntimeError("private diagnostic")

        monkeypatch.setattr(type(hass.bus), "async_listen", fail)
        result = await cmd.async_update(
            w.workflow_id, 1, {"name": "committed"}, str(uuid4()), "control_center"
        )
        facts = await s.async_facts(result.committed_workflow)
        assert result.committed_revision == 2
        assert result.committed_workflow.enabled
        assert facts["runtime_status"] == "degraded"
        assert facts["registration_status"] == "failed"
        assert facts["next_run_at"] is None
        assert facts["next_run_reason"] == "registration_failed"
    finally:
        await close(s, b)


async def test_event_structured_subset_and_duplicate_occurrence(hass, tmp_path):
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "event",
            "event_type": "b8_test",
            "event_data_match": {"room": {"id": 4}},
        },
    )
    try:
        await s.async_reconcile(w.workflow_id)
        hass.bus.async_fire("b8_test", {"room": {"id": 3}})
        await hass.async_block_till_done()
        assert await s.runner.journal.async_recent_runs() == []
        from homeassistant.core import Event

        event = Event("b8_test", {"room": {"id": 4, "extra": True}})
        action = s._registrations[w.workflow_id].action
        await asyncio.gather(action(event), action(event))
        await drain(s)
        assert len(await s.runner.journal.async_recent_runs()) == 1
    finally:
        await close(s, b)


async def test_disabled_readback_and_close_gate(hass, tmp_path):
    s, cmd, w, b = await setup_scheduler(
        hass, tmp_path, {"type": "interval", "every_seconds": 60, "timezone": "UTC"}
    )
    try:
        await s.async_reconcile(w.workflow_id)
        result = await cmd.async_set_enabled(
            w.workflow_id, 1, False, str(uuid4()), "control_center"
        )
        facts = await s.async_facts(result.committed_workflow)
        assert facts["next_run_at"] is None
        assert facts["next_run_reason"] == "disabled"
    finally:
        await close(s, b)


async def test_internal_once_consumption_is_cas_and_does_not_rearm(hass, tmp_path):
    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "once_at", "at": "2026-12-01T13:00:00Z", "timezone": "UTC"},
    )
    try:
        result = await cmd.async_complete_once(
            w.workflow_id, 1, "2026-12-01T13:00:00+00:00"
        )
        assert result.committed_workflow.lifecycle == "completed"
        replay = await cmd.async_complete_once(
            w.workflow_id, 1, "2026-12-01T13:00:00+00:00"
        )
        assert replay == result
        from custom_components.tivoo.workflows.command import WorkflowCommandError

        with pytest.raises(WorkflowCommandError, match="revision changed"):
            await cmd.async_complete_once(w.workflow_id, 1, "2026-12-02T13:00:00+00:00")
        manual = await s.runner.async_run_workflow(
            w.workflow_id, request_id=str(uuid4()), trigger_snapshot={"type": "manual"}
        )
        await s.runner.async_wait(manual.run_id)
        await s.async_reconcile_all()
        assert s.registry.get(w.workflow_id).revision == result.committed_revision
        assert (await s.async_facts(result.committed_workflow))[
            "next_run_reason"
        ] == "completed"
    finally:
        await close(s, b)


async def test_runtime_wires_scheduler_and_closes_global_lifetime(
    hass, tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from custom_components.tivoo.workflows import runtime
    from test_workflow_compiler import manifest

    hass.config.config_dir = str(tmp_path)
    qualified = manifest()
    record = qualified.get("HA-SCRIPT-01")
    records = {
        **qualified._records,
        "HA-SCRIPT-10": replace(record, capability_id="HA-SCRIPT-10"),
        "ha.scheduler.local_time": replace(
            record, capability_id="ha.scheduler.local_time"
        ),
    }
    monkeypatch.setattr(
        runtime,
        "async_load_qualification",
        AsyncMock(return_value=SimpleNamespace(runtime=records)),
    )
    rt = runtime.WorkflowRuntime(hass)
    await rt.async_start()
    try:
        assert rt.component_status["scheduler"] == "available"
        from test_workflow_persistence import _workflow

        result = await rt.command_service.async_create(
            _workflow(), str(uuid4()), "control_center"
        )
        view = await rt.read_service.async_get(result.workflow_id)
        assert view["registration_status"] == "registered"
        assert view["runtime_status"] == "ready"
    finally:
        await rt.async_close()
    assert rt.scheduler._closed


async def test_busy_once_records_missed_without_second_start(hass, tmp_path):
    """Catch B7 busy admission failing before it can write its required fact."""
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "once_at", "at": "2026-12-01T12:00:00Z", "timezone": "UTC"},
        steps=[{"step_id": "wait", "type": "delay", "seconds": 60}],
    )
    try:
        active = await s.runner.async_run_workflow(
            w.workflow_id, request_id=str(uuid4()), trigger_snapshot={"type": "manual"}
        )
        await s.async_reconcile(w.workflow_id)
        await drain(s)
        rows = await s.runner.journal.async_recent_runs()
        assert len(rows) == 2
        assert sum(row.status == "missed" for row in rows) == 1
        assert s.registry.get(w.workflow_id).lifecycle == "completed"
        await s.runner.async_cancel(active.run_id, str(uuid4()))
    finally:
        await close(s, b)


async def test_once_completion_write_failure_retry_never_replays(
    hass, tmp_path, monkeypatch
):
    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "once_at",
            "at": "2026-12-01T11:59:00Z",
            "timezone": "UTC",
            "catch_up_window_seconds": 120,
        },
    )
    try:
        original = cmd._persistence.async_commit

        async def failed(_):
            raise OSError("disk unavailable")

        monkeypatch.setattr(cmd._persistence, "async_commit", failed)
        await s.async_reconcile(w.workflow_id)
        await drain(s)
        assert s.registry.get(w.workflow_id).lifecycle == "active"
        assert (await s.async_facts(w))["registration_status"] == "failed"
        monkeypatch.setattr(cmd._persistence, "async_commit", original)
        await s.async_reconcile(w.workflow_id)
        await drain(s)
        assert s.registry.get(w.workflow_id).lifecycle == "completed"
        assert len(await s.runner.journal.async_recent_runs()) == 1
    finally:
        await close(s, b)


async def test_once_restart_after_terminal_before_definition_commit(
    hass, tmp_path, monkeypatch
):
    from custom_components.tivoo.workflows.scheduler import WorkflowScheduler

    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "once_at",
            "at": "2026-12-01T11:59:00Z",
            "timezone": "UTC",
            "catch_up_window_seconds": 120,
        },
    )
    try:
        original = cmd._persistence.async_commit

        async def failed(_):
            raise OSError("disk unavailable")

        monkeypatch.setattr(cmd._persistence, "async_commit", failed)
        await s.async_reconcile(w.workflow_id)
        await drain(s)
        await s.async_close()
        monkeypatch.setattr(cmd._persistence, "async_commit", original)
        restarted = WorkflowScheduler(hass, s.registry, s.runner, now=lambda: NOW)
        restarted.command_service = cmd
        cmd._reconcile = restarted.async_reconcile
        await restarted.async_start()
        await restarted.async_reconcile_all()
        await drain(restarted)
        assert s.registry.get(w.workflow_id).lifecycle == "completed"
        assert len(await s.runner.journal.async_recent_runs()) == 1
        await restarted.async_close()
    finally:
        await close(s, b)


@pytest.mark.parametrize("window,expected", [(0, "missed"), (120, "verified_success")])
async def test_interval_recovery_only_latest_once_across_restart(
    hass, tmp_path, freezer, window, expected
):
    from custom_components.tivoo.workflows.scheduler import WorkflowScheduler

    # Scheduler recovery uses the injected clock, while HA timer helpers use
    # wall-clock time. Keep both clocks on the scenario instant.
    freezer.move_to(NOW)
    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "interval",
            "every_seconds": 60,
            "timezone": "UTC",
            "catch_up_window_seconds": window,
        },
    )
    try:
        w = replace(w, updated_at="2026-12-01T11:55:10+00:00")
        s.registry._snapshot = replace(
            s.registry.snapshot, workflows={w.workflow_id: w}
        )
        await s.async_reconcile(w.workflow_id)
        await drain(s)
        for active in tuple(s.runner.active_runs.values()):
            await s.runner.async_wait(active.run_id)
        assert [r.status for r in await s.runner.journal.async_recent_runs()] == [
            expected
        ]
        await s.async_close()
        restarted = WorkflowScheduler(hass, s.registry, s.runner, now=lambda: NOW)
        restarted.command_service = cmd
        cmd._reconcile = restarted.async_reconcile
        await restarted.async_start()
        await restarted.async_reconcile_all()
        await drain(restarted)
        assert len(await s.runner.journal.async_recent_runs()) == 1
        assert (await restarted.async_facts(w))[
            "next_run_at"
        ] == "2026-12-01T12:00:10+00:00"
        await restarted.async_close()
    finally:
        await close(s, b)


async def test_duplicate_once_timer_delivery_is_noop(hass, tmp_path):
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "once_at", "at": "2026-12-01T13:00:00Z", "timezone": "UTC"},
    )
    try:
        await s.async_reconcile(w.workflow_id)
        action = s._registrations[w.workflow_id].action
        at = datetime(2026, 12, 1, 13, tzinfo=UTC)
        s._now = lambda: at
        await asyncio.gather(action(at), action(at))
        await drain(s)
        assert s.registry.get(w.workflow_id).lifecycle == "completed"
        assert len(await s.runner.journal.async_recent_runs()) == 1
    finally:
        await close(s, b)


@pytest.mark.parametrize(
    "trigger,at,next_at",
    [
        (
            {"type": "time_daily", "local_time": "13:00", "timezone": "UTC"},
            "2026-12-01T13:00:00+00:00",
            "2026-12-02T13:00:00+00:00",
        ),
        (
            {"type": "interval", "every_seconds": 60, "timezone": "UTC"},
            "2026-12-01T12:01:00+00:00",
            "2026-12-01T12:02:00+00:00",
        ),
        (
            {
                "type": "time_weekly",
                "local_time": "13:00",
                "weekdays": [3],
                "timezone": "UTC",
            },
            "2026-12-02T13:00:00+00:00",
            "2026-12-09T13:00:00+00:00",
        ),
    ],
)
async def test_real_ha_timer_fires_once_and_advances(
    hass, tmp_path, freezer, trigger, at, next_at
):
    from pytest_homeassistant.common import async_fire_time_changed

    freezer.move_to(NOW)
    s, _, w, b = await setup_scheduler(hass, tmp_path, trigger)
    try:
        await s.async_reconcile(w.workflow_id)
        instant = datetime.fromisoformat(at)
        s._now = lambda: instant
        freezer.move_to(instant + timedelta(seconds=1))
        async_fire_time_changed(hass, instant + timedelta(seconds=1))
        await hass.async_block_till_done()
        await drain(s)
        assert len(await s.runner.journal.async_recent_runs()) == 1
        assert (await s.async_facts(w))["next_run_at"] == next_at
        assert len(s._registrations[w.workflow_id].unsubscribe) <= 2
    finally:
        await close(s, b)


@pytest.mark.parametrize(
    "after,expected",
    [
        ("2026-03-29T00:00:00+00:00", "2026-03-30T00:30:00+00:00"),
        ("2026-10-25T00:45:00+00:00", "2026-10-25T01:30:00+00:00"),
    ],
)
async def test_stored_timezone_dst_uses_qualified_ha_semantics(
    hass, tmp_path, after, expected
):
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "time_daily", "local_time": "02:30", "timezone": "Europe/Berlin"},
    )
    try:
        assert s._next_time(w, datetime.fromisoformat(after)).isoformat() == expected
    finally:
        await close(s, b)


async def test_state_hold_cancels_on_change_and_ignores_unrelated_attributes(
    hass, tmp_path, freezer
):
    from pytest_homeassistant.common import async_fire_time_changed

    freezer.move_to(NOW)
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "state",
            "entity_binding_id": "target",
            "from": "on",
            "to": "off",
            "for_seconds": 10,
        },
        service=True,
        steps=[{"step_id": "result", "type": "return", "values": {"ok": True}}],
    )
    try:
        await s.async_reconcile(w.workflow_id)
        assert (await s.async_facts(w))["next_run_reason"] == "event_driven"
        hass.states.async_set("light.study", "off", {"friendly_name": "changed name"})
        await hass.async_block_till_done()
        freezer.move_to(NOW + timedelta(seconds=5))
        hass.states.async_set("light.study", "on")
        await hass.async_block_till_done()
        freezer.move_to(NOW + timedelta(seconds=11))
        async_fire_time_changed(hass, NOW + timedelta(seconds=11))
        await hass.async_block_till_done()
        assert await s.runner.journal.async_recent_runs() == []
        hass.states.async_set("light.study", "off")
        await hass.async_block_till_done()
        freezer.move_to(NOW + timedelta(seconds=16))
        hass.states.async_set("light.study", "off", {"friendly_name": "renamed again"})
        await hass.async_block_till_done()
        freezer.move_to(NOW + timedelta(seconds=22))
        async_fire_time_changed(hass, NOW + timedelta(seconds=22))
        await hass.async_block_till_done()
        await drain(s)
        assert len(await s.runner.journal.async_recent_runs()) == 1
    finally:
        await close(s, b)


async def test_state_attribute_transition_and_stale_hold(hass, tmp_path, freezer):
    from pytest_homeassistant.common import async_fire_time_changed

    freezer.move_to(NOW)
    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "state",
            "entity_binding_id": "target",
            "attribute": "friendly_name",
            "to": "ready",
            "for_seconds": 10,
        },
        service=True,
        steps=[{"step_id": "result", "type": "return", "values": {"ok": True}}],
    )
    try:
        await s.async_reconcile(w.workflow_id)
        hass.states.async_set("light.study", "on", {"friendly_name": "ready"})
        await hass.async_block_till_done()
        await cmd.async_delete(w.workflow_id, 1, str(uuid4()), "control_center")
        freezer.move_to(NOW + timedelta(seconds=11))
        async_fire_time_changed(hass, NOW + timedelta(seconds=11))
        await hass.async_block_till_done()
        assert await s.runner.journal.async_recent_runs() == []
    finally:
        await close(s, b)


async def test_once_disabled_during_run_still_consumes_after_terminal(hass, tmp_path):
    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "once_at", "at": "2026-12-01T12:00:00Z", "timezone": "UTC"},
        steps=[{"step_id": "wait", "type": "delay", "seconds": 60}],
    )
    try:
        await s.async_reconcile(w.workflow_id)
        while not s.runner.active_runs:
            await asyncio.sleep(0)
        active = next(iter(s.runner.active_runs.values()))
        await cmd.async_set_enabled(
            w.workflow_id, 1, False, str(uuid4()), "control_center"
        )
        assert s.registry.get(w.workflow_id).lifecycle == "active"
        await s.runner.async_cancel(active.run_id, str(uuid4()))
        await drain(s)
        current = s.registry.get(w.workflow_id)
        assert current.lifecycle == "completed"
        assert not current.enabled
        await cmd.async_set_enabled(
            w.workflow_id, current.revision, True, str(uuid4()), "control_center"
        )
        await drain(s)
        assert len(await s.runner.journal.async_recent_runs()) == 1
    finally:
        await close(s, b)


async def test_late_timer_default_skip_and_no_unbounded_retired_timers(hass, tmp_path):
    s, _, w, b = await setup_scheduler(
        hass, tmp_path, {"type": "interval", "every_seconds": 60, "timezone": "UTC"}
    )
    try:
        await s.async_reconcile(w.workflow_id)
        record = s._registrations[w.workflow_id]
        s._now = lambda: NOW + timedelta(minutes=2)
        await record.action(NOW + timedelta(minutes=2))
        await drain(s)
        assert [r.status for r in await s.runner.journal.async_recent_runs()] == [
            "missed"
        ]
        for i in range(3, 15):
            at = NOW + timedelta(minutes=i)
            s._now = lambda at=at: at
            await record.action(at)
            for active in tuple(s.runner.active_runs.values()):
                await s.runner.async_wait(active.run_id)
        assert len(record.unsubscribe) <= 1
    finally:
        await close(s, b)


async def test_ha_default_timezone_change_preserves_registered_wall_time(
    hass, tmp_path, freezer
):
    from pytest_homeassistant.common import async_fire_time_changed

    freezer.move_to(NOW)
    await hass.config.async_set_time_zone("UTC")
    s, _, w, b = await setup_scheduler(
        hass, tmp_path, {"type": "time_daily", "local_time": "13:00", "timezone": "UTC"}
    )
    try:
        await s.async_reconcile(w.workflow_id)
        freezer.move_to(NOW + timedelta(minutes=1))
        await hass.config.async_update(time_zone="Asia/Shanghai")
        await hass.async_block_till_done()
        at = NOW + timedelta(hours=1, seconds=1)
        s._now = lambda: at
        freezer.move_to(at)
        async_fire_time_changed(hass, at)
        await hass.async_block_till_done()
        await drain(s)
        assert len(await s.runner.journal.async_recent_runs()) == 1
        # A tracker still following Asia/Shanghai would wake at 05:00 UTC.
        # Process that earlier wake separately so a late synthetic delivery at
        # 13:00 cannot disguise an incorrectly rearmed local-time listener.
        early = NOW + timedelta(hours=17, seconds=1)
        s._now = lambda: early
        freezer.move_to(early)
        async_fire_time_changed(hass, early)
        await hass.async_block_till_done()
        assert len(await s.runner.journal.async_recent_runs()) == 1
        at2 = NOW + timedelta(days=1, hours=1, seconds=1)
        s._now = lambda: at2
        freezer.move_to(at2)
        async_fire_time_changed(hass, at2)
        await hass.async_block_till_done()
        await drain(s)
        assert len(await s.runner.journal.async_recent_runs()) == 2
        assert s.registry.get(w.workflow_id).trigger.timezone == "UTC"
    finally:
        await close(s, b)


async def test_event_json_array_match_survives_immutable_model(hass, tmp_path):
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "event",
            "event_type": "b8_array",
            "event_data_match": {"tags": ["door", {"id": 1}]},
        },
    )
    try:
        await s.async_reconcile(w.workflow_id)
        hass.bus.async_fire("b8_array", {"tags": ["door", {"id": 1}], "extra": 1})
        await hass.async_block_till_done()
        for active in tuple(s.runner.active_runs.values()):
            await s.runner.async_wait(active.run_id)
        assert len(await s.runner.journal.async_recent_runs()) == 1
    finally:
        await close(s, b)


async def test_old_once_terminal_cannot_complete_new_scheduled_occurrence(
    hass, tmp_path
):
    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "once_at", "at": "2026-12-01T12:00:00Z", "timezone": "UTC"},
        steps=[{"step_id": "wait", "type": "delay", "seconds": 60}],
    )
    try:
        await s.async_reconcile(w.workflow_id)
        while not s.runner.active_runs:
            await asyncio.sleep(0)
        active = next(iter(s.runner.active_runs.values()))
        await cmd.async_update(
            w.workflow_id,
            1,
            {"trigger": {"at": "2026-12-02T12:00:00Z"}},
            str(uuid4()),
            "control_center",
        )
        await s.runner.async_cancel(active.run_id, str(uuid4()))
        await drain(s)
        assert s.registry.get(w.workflow_id).lifecycle == "active"
        assert (await s.async_facts(s.registry.get(w.workflow_id)))[
            "next_run_at"
        ] == "2026-12-02T12:00:00+00:00"
    finally:
        await close(s, b)


async def test_once_history_without_actual_terminal_does_not_claim_completed(
    hass, tmp_path
):
    from custom_components.tivoo.workflows.scheduler import WorkflowScheduler

    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "once_at", "at": "2026-12-01T12:00:00Z", "timezone": "UTC"},
        steps=[{"step_id": "wait", "type": "delay", "seconds": 60}],
    )
    try:
        await s.async_reconcile(w.workflow_id)
        while not s.runner.active_runs:
            await asyncio.sleep(0)
        active = next(iter(s.runner.active_runs.values()))
        await s.async_close()
        # Simulate unavailable terminal/recovery facts without resuming a Script.
        retired = s.runner._active.pop(active.run_id)
        restarted = WorkflowScheduler(hass, s.registry, s.runner, now=lambda: NOW)
        restarted.command_service = cmd
        cmd._reconcile = restarted.async_reconcile
        try:
            await restarted.async_start()
            await restarted.async_reconcile_all()
            await drain(restarted)
            assert s.registry.get(w.workflow_id).lifecycle == "active"
            assert (await restarted.async_facts(w))["registration_status"] == "failed"
        finally:
            s.runner._active[active.run_id] = retired
            await restarted.async_close()
    finally:
        await close(s, b)


async def test_cancelled_state_hold_callback_cannot_consume_new_hold(
    hass, tmp_path, freezer, monkeypatch
):
    from custom_components.tivoo.workflows import scheduler as module

    saved = []
    original = module.async_track_point_in_utc_time

    def capture(hass, action, at):
        saved.append(action)
        return original(hass, action, at)

    monkeypatch.setattr(module, "async_track_point_in_utc_time", capture)
    freezer.move_to(NOW)
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "state",
            "entity_binding_id": "target",
            "to": "off",
            "for_seconds": 10,
        },
        service=True,
        steps=[{"step_id": "result", "type": "return", "values": {"ok": True}}],
    )
    try:
        await s.async_reconcile(w.workflow_id)
        hass.states.async_set("light.study", "off")
        await hass.async_block_till_done()
        old_held = saved[-1]
        freezer.move_to(NOW + timedelta(seconds=1))
        hass.states.async_set("light.study", "on")
        await hass.async_block_till_done()
        freezer.move_to(NOW + timedelta(seconds=2))
        hass.states.async_set("light.study", "off")
        await hass.async_block_till_done()
        # Already-dispatched HA timer can race cancellation; value is off again,
        # but the current occurrence has not held for ten seconds.
        await old_held(NOW + timedelta(seconds=10))
        assert await s.runner.journal.async_recent_runs() == []
        assert s._registrations[w.workflow_id].pending_hold is not None
    finally:
        await close(s, b)


async def test_same_once_rename_during_admission_joins_original_occurrence(
    hass, tmp_path, monkeypatch
):
    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "once_at", "at": "2026-12-01T12:00:00Z", "timezone": "UTC"},
        steps=[{"step_id": "wait", "type": "delay", "seconds": 60}],
    )
    entered, release = asyncio.Event(), asyncio.Event()
    original = s.runner.journal.async_append

    async def block_start(event):
        if event.event_type == "run_started":
            entered.set()
            await release.wait()
        await original(event)

    monkeypatch.setattr(s.runner.journal, "async_append", block_start)
    try:
        await s.async_reconcile(w.workflow_id)
        await asyncio.wait_for(entered.wait(), timeout=2)
        active = next(iter(s.runner.active_runs.values()))
        await cmd.async_update(
            w.workflow_id, 1, {"name": "renamed"}, str(uuid4()), "control_center"
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        release.set()
        async with s.runner._lock:
            pass
        assert len(await s.runner.journal.async_recent_runs()) == 1
        assert s.registry.get(w.workflow_id).lifecycle == "active"
        await s.runner.async_cancel(active.run_id, str(uuid4()))
        await drain(s)
        assert s.registry.get(w.workflow_id).lifecycle == "completed"
        assert s.registry.get(w.workflow_id).revision == 3
    finally:
        release.set()
        await close(s, b)


async def test_recurring_rearm_failure_keeps_due_run_but_clears_next_fact(
    hass, tmp_path, monkeypatch
):
    from custom_components.tivoo.workflows import scheduler as module

    s, _, w, b = await setup_scheduler(
        hass, tmp_path, {"type": "interval", "every_seconds": 60, "timezone": "UTC"}
    )
    try:
        await s.async_reconcile(w.workflow_id)
        record = s._registrations[w.workflow_id]

        def failed(*args, **kwargs):
            raise RuntimeError("timer setup unavailable")

        monkeypatch.setattr(module, "async_track_point_in_utc_time", failed)
        at = NOW + timedelta(seconds=60)
        s._now = lambda: at
        await record.action(at)
        for active in tuple(s.runner.active_runs.values()):
            await s.runner.async_wait(active.run_id)
        assert len(await s.runner.journal.async_recent_runs()) == 1
        facts = await s.async_facts(w)
        assert facts["registration_status"] == "failed"
        assert facts["next_run_at"] is None
        assert facts["runtime_status"] == "degraded"
    finally:
        await close(s, b)


async def test_timezone_conversion_failure_has_no_successful_registration(
    hass, tmp_path, monkeypatch
):
    from custom_components.tivoo.workflows import scheduler as module
    from homeassistant.core import Event

    await hass.config.async_set_time_zone("UTC")
    s, _, w, b = await setup_scheduler(
        hass, tmp_path, {"type": "time_daily", "local_time": "13:00", "timezone": "UTC"}
    )
    try:
        await s.async_reconcile(w.workflow_id)

        def failed(*args, **kwargs):
            raise RuntimeError("timer setup unavailable")

        monkeypatch.setattr(module, "async_track_point_in_utc_time", failed)
        await hass.config.async_set_time_zone("Asia/Shanghai")
        s._config_changed(Event("core_config_updated"))
        facts = await s.async_facts(w)
        assert facts["registration_status"] == "failed"
        assert facts["next_run_at"] is None
    finally:
        await close(s, b)


@pytest.mark.parametrize(
    "trigger,service",
    [
        ({"type": "event", "event_type": "b8_null", "event_data_match": None}, False),
        (
            {
                "type": "state",
                "entity_binding_id": "target",
                "from": None,
                "to": "off",
                "for_seconds": None,
            },
            True,
        ),
    ],
)
async def test_null_optional_trigger_fields_use_defaults(
    hass, tmp_path, trigger, service
):
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        trigger,
        service=service,
        steps=[{"step_id": "result", "type": "return", "values": {"ok": True}}],
    )
    try:
        await s.async_reconcile(w.workflow_id)
        if service:
            hass.states.async_set("light.study", "off")
        else:
            hass.bus.async_fire("b8_null", {"some": "data"})
        await hass.async_block_till_done()
        for active in tuple(s.runner.active_runs.values()):
            await s.runner.async_wait(active.run_id)
        assert len(await s.runner.journal.async_recent_runs()) == 1
    finally:
        await close(s, b)


async def test_same_once_edit_before_admission_retries_only_current_revision(
    hass, tmp_path, monkeypatch
):
    s, cmd, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {"type": "once_at", "at": "2026-12-01T12:00:00Z", "timezone": "UTC"},
    )
    entered, release = asyncio.Event(), asyncio.Event()
    original = s.runner.async_validate_definition

    async def block_validation(definition):
        if definition.revision == 1 and s.runner._lock.locked():
            entered.set()
            await release.wait()
        return await original(definition)

    monkeypatch.setattr(s.runner, "async_validate_definition", block_validation)
    try:
        await s.async_reconcile(w.workflow_id)
        await asyncio.wait_for(entered.wait(), timeout=2)
        await cmd.async_update(
            w.workflow_id, 1, {"name": "current"}, str(uuid4()), "control_center"
        )
        release.set()
        await drain(s)
        rows = await s.runner.journal.async_recent_runs()
        assert len(rows) == 1
        assert rows[0].workflow_revision == 2
        assert rows[0].status == "verified_success"
        assert s.registry.get(w.workflow_id).lifecycle == "completed"
        assert s.registry.get(w.workflow_id).name == "current"
    finally:
        release.set()
        await close(s, b)


@pytest.mark.parametrize("busy", [False, True])
async def test_once_missing_missed_fact_retries_audit_only(
    hass, tmp_path, monkeypatch, busy
):
    s, _, w, b = await setup_scheduler(
        hass,
        tmp_path,
        {
            "type": "once_at",
            "at": "2026-12-01T12:00:00Z" if busy else "2026-12-01T11:59:00Z",
            "timezone": "UTC",
            "catch_up_window_seconds": 120 if busy else 0,
        },
        steps=[{"step_id": "wait", "type": "delay", "seconds": 60}] if busy else None,
    )
    original = s.runner.journal._append

    def failed_missed(event):
        if event.event_type == "trigger_missed":
            raise OSError("missed storage unavailable")
        return original(event)

    try:
        active = None
        if busy:
            active = await s.runner.async_run_workflow(
                w.workflow_id,
                request_id=str(uuid4()),
                trigger_snapshot={"type": "manual"},
            )
        monkeypatch.setattr(s.runner.journal, "_append", failed_missed)
        await s.async_reconcile(w.workflow_id)
        await drain(s)
        assert s.registry.get(w.workflow_id).lifecycle == "active"
        assert (await s.async_facts(w))["registration_status"] == "failed"
        assert all(
            row.status != "missed" for row in await s.runner.journal.async_recent_runs()
        )
        if active:
            await s.runner.async_cancel(active.run_id, str(uuid4()))
            await s.runner.async_wait(active.run_id)
        monkeypatch.setattr(s.runner.journal, "_append", original)
        await s.async_reconcile(w.workflow_id)
        await drain(s)
        assert s.registry.get(w.workflow_id).lifecycle == "completed"
        rows = await s.runner.journal.async_recent_runs()
        assert sum(row.status == "missed" for row in rows) == 1
        assert sum(row.status != "missed" for row in rows) == int(busy)
    finally:
        await close(s, b)
