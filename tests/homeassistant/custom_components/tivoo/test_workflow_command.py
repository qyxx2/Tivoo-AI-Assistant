"""B2 authoritative command contracts, using real atomic persistence."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_workflow_persistence import _workflow


def rid():
    return str(uuid4())


@pytest.fixture
def system(hass, tmp_path):
    from custom_components.tivoo.workflows.command import WorkflowCommandService
    from custom_components.tivoo.workflows.persistence import RegistryPersistenceAdapter
    from custom_components.tivoo.workflows.registry import WorkflowRegistry

    hass.config.config_dir = str(tmp_path)
    adapter = RegistryPersistenceAdapter(hass)
    registry = WorkflowRegistry()
    events, reconciles, cancellations = [], [], []
    clock = [datetime(2026, 12, 1, tzinfo=UTC)]

    async def validate(workflow):
        return workflow

    async def reconcile(workflow_id):
        reconciles.append((workflow_id, registry.get(workflow_id)))
        return {"reconcile_status": "reconciled", "runtime_status": "ready"}

    async def cancel(workflow_id):
        cancellations.append((workflow_id, registry.get(workflow_id)))

    async def event(kind, payload):
        events.append((kind, payload, registry.snapshot.generation))

    service = WorkflowCommandService(
        registry,
        adapter,
        validator=validate,
        reconcile=reconcile,
        cancel_active=cancel,
        publish_event=event,
        now=lambda: clock[0],
    )
    return service, registry, adapter, events, reconciles, cancellations, clock


async def create(system, **kwargs):
    return await system[0].async_create(_workflow(), rid(), "control_center", **kwargs)


async def test_full_mutation_lifecycle_and_pinned_old_snapshot(system):
    service, registry, adapter, events, reconciles, cancellations, _ = system
    first = await create(system)
    wid = first.workflow_id
    assert wid != _workflow().workflow_id
    assert first.committed_revision == 1
    assert first.committed_workflow == registry.get(wid)
    old = registry.snapshot
    updated = await service.async_update(wid, 1, {"name": "changed"}, rid(), "voice")
    assert updated.committed_revision == 2
    assert old.workflows[wid].name == "persisted"
    assert updated.committed_workflow.mutation.previous_revision == 1
    assert updated.committed_workflow.mutation.origin == "voice"
    for revision, enabled in [(2, False), (3, True)]:
        result = await service.async_set_enabled(
            wid, revision, enabled, rid(), "control_center"
        )
        assert result.committed_revision == revision + 1
        assert registry.get(wid).enabled is enabled
    assert not cancellations
    copied = await service.async_copy(wid, 4, "copy", rid(), "control_center")
    assert copied.workflow_id != wid
    assert copied.committed_revision == 1
    assert copied.committed_workflow.enabled is False
    assert copied.committed_workflow.steps == registry.get(wid).steps
    deleted = await service.async_delete(wid, 4, rid(), "control_center")
    assert deleted.committed_revision == 5
    assert deleted.committed_workflow is None
    assert registry.get(wid) is None
    assert cancellations == [(wid, None)]
    assert reconciles[-1] == (wid, None)
    tomb = registry.snapshot.tombstones[wid]
    assert set(tomb) == {
        "workflow_id",
        "deleted_revision",
        "deleted_at",
        "request_id",
        "name",
    }
    assert tomb["deleted_revision"] == 5
    assert events[-1][0] == "workflow_deleted"
    assert registry.snapshot.generation == 6
    assert await adapter.async_load() == registry.snapshot
    assert not registry.is_runnable(wid, 4)


@pytest.mark.parametrize("operation", ["update", "set_enabled", "copy", "delete"])
async def test_stale_revision_has_no_effect(system, operation):
    from custom_components.tivoo.workflows.command import WorkflowCommandError

    created = await create(system)
    service, registry, _, events, reconciles, _, _ = system
    before = registry.snapshot
    args = {
        "update": ({"name": "stale"},),
        "set_enabled": (False,),
        "copy": ("copy",),
        "delete": (),
    }
    with pytest.raises(WorkflowCommandError) as err:
        await getattr(service, f"async_{operation}")(
            created.workflow_id, 99, *args[operation], rid(), "control_center"
        )
    assert err.value.code == "conflict"
    assert registry.snapshot is before
    assert len(events) == len(reconciles) == 1


async def test_idempotency_survives_reload_and_later_update(system):
    from custom_components.tivoo.workflows.command import (
        WorkflowCommandError,
        WorkflowCommandService,
    )
    from custom_components.tivoo.workflows.registry import WorkflowRegistry

    service, _registry, adapter, events, reconciles, _, clock = system
    request = rid()
    first = await service.async_create(_workflow(), request, "control_center")
    await service.async_update(first.workflow_id, 1, {"name": "new"}, rid(), "voice")
    reloaded = WorkflowRegistry(await adapter.async_load())
    restarted = WorkflowCommandService(reloaded, adapter, now=lambda: clock[0])
    replay = await restarted.async_create(_workflow(), request, "control_center")
    assert replay.committed_revision == 1
    assert replay.committed_workflow.name == "persisted"
    assert reloaded.get(first.workflow_id).revision == 2
    assert reloaded.snapshot.generation == 2
    assert len(events) == len(reconciles) == 2
    with pytest.raises(WorkflowCommandError) as err:
        await restarted.async_create(
            replace(_workflow(), name="different"), request, "control_center"
        )
    assert err.value.code == "idempotency_conflict"
    with pytest.raises(WorkflowCommandError) as err:
        await restarted.async_delete(first.workflow_id, 2, request, "control_center")
    assert err.value.code == "idempotency_conflict"


@pytest.mark.parametrize(
    "operation", ["create", "update", "set_enabled", "copy", "delete"]
)
@pytest.mark.parametrize("failure", ["write", "replace"])
async def test_disk_failure_preserves_memory_events_and_runtime(
    system, monkeypatch, operation, failure
):
    from custom_components.tivoo.workflows import persistence

    created = await create(system)
    service, registry, adapter, events, reconciles, cancellations, _ = system
    before = registry.snapshot

    def fail(*args, **kwargs):
        raise OSError("injected disk failure")

    if failure == "write":
        monkeypatch.setattr(persistence, "open", fail, raising=False)
    else:
        monkeypatch.setattr(persistence.os, "replace", fail)
    args = {
        "create": (_workflow(),),
        "update": (created.workflow_id, 1, {"name": "failed"}),
        "set_enabled": (created.workflow_id, 1, False),
        "copy": (created.workflow_id, 1, "copy"),
        "delete": (created.workflow_id, 1),
    }
    with pytest.raises(OSError):
        await getattr(service, f"async_{operation}")(
            *args[operation], rid(), "control_center"
        )
    assert registry.snapshot is before
    assert await adapter.async_load() == before
    assert len(events) == len(reconciles) == 1
    assert not cancellations


@pytest.mark.parametrize(
    "patch",
    [
        {"steps": []},
        {"capability_bindings": []},
        {"enabled": False},
        {"workflow_id": rid()},
        {"trigger": {"type": "event", "event_type": "go"}},
        {"trigger": {"entity_binding_id": "x"}},
        {},
    ],
)
async def test_direct_patch_rejects_arbitrary_ir(system, patch):
    from custom_components.tivoo.workflows.command import WorkflowCommandError

    first = await create(system)
    with pytest.raises(WorkflowCommandError) as err:
        await system[0].async_update(
            first.workflow_id, 1, patch, rid(), "control_center"
        )
    assert err.value.code == "invalid_request"
    assert system[1].snapshot.generation == 1


async def test_time_output_patch_and_provenance(system):
    from custom_components.tivoo.workflows.models import TriggerSpecV1

    candidate = replace(
        _workflow(),
        trigger=TriggerSpecV1(
            "time_daily", timezone="Asia/Shanghai", data={"local_time": "07:00"}
        ),
    )
    first = await system[0].async_create(candidate, rid(), "voice", trace_id=rid())
    out = candidate.output_policy.as_dict()
    out["terminal_notification"] = "success_and_failure"
    result = await system[0].async_update(
        first.workflow_id,
        1,
        {
            "trigger": {"local_time": "08:30"},
            "description": "morning",
            "output_policy": out,
        },
        rid(),
        "control_center",
    )
    assert result.committed_workflow.trigger.data["local_time"] == "08:30"
    assert result.committed_workflow.trigger.timezone == "Asia/Shanghai"
    assert (
        result.committed_workflow.output_policy.terminal_notification
        == "success_and_failure"
    )


async def test_deep_reasoner_is_not_a_writer(system):
    from custom_components.tivoo.workflows.command import WorkflowCommandError

    with pytest.raises(WorkflowCommandError) as err:
        await system[0].async_create(_workflow(), rid(), "deep_reasoner")
    assert err.value.code == "invalid_request"
    assert system[1].snapshot.generation == 0


async def test_concurrent_cas_and_duplicate_create(system):
    service, registry, *_ = system
    request = rid()
    results = await asyncio.gather(
        *(service.async_create(_workflow(), request, "voice") for _ in range(3))
    )
    assert len({result.workflow_id for result in results}) == 1
    assert registry.snapshot.generation == 1
    outcomes = await asyncio.gather(
        *(
            service.async_update(
                results[0].workflow_id, 1, {"name": str(i)}, rid(), "voice"
            )
            for i in range(2)
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(result, Exception) for result in outcomes) == 1
    assert registry.snapshot.generation == 2


async def test_tombstone_and_receipt_expiry(system):
    service, registry, _, _, _, _, clock = system
    first = await create(system)
    request = rid()
    await service.async_delete(first.workflow_id, 1, request, "voice")
    replay = await service.async_delete(first.workflow_id, 1, request, "voice")
    assert replay.committed_workflow is None
    assert registry.snapshot.generation == 2
    clock[0] += timedelta(hours=25)
    await create(system)
    assert request not in registry.snapshot.recent_mutation_receipts
    assert first.workflow_id in registry.snapshot.tombstones
    clock[0] += timedelta(days=30)
    await create(system)
    assert first.workflow_id not in registry.snapshot.tombstones


async def test_validator_missing_or_rejecting_fails_closed(system):
    from custom_components.tivoo.workflows.command import (
        WorkflowCommandError,
        WorkflowCommandService,
    )

    service = WorkflowCommandService(system[1], system[2])
    with pytest.raises(WorkflowCommandError) as err:
        await service.async_create(_workflow(), rid(), "voice")
    assert err.value.code == "qualification_unavailable"
    assert system[1].snapshot.generation == 0


async def test_reconcile_failure_does_not_rollback_or_prevent_delete_cancel(
    system, caplog
):
    service, registry, _, events, _, cancellations, _ = system
    first = await create(system)

    async def failed(wid):
        raise RuntimeError("private diagnostic")

    service._reconcile = failed
    result = await service.async_delete(first.workflow_id, 1, rid(), "voice")
    assert result.reconcile_status == "pending_readback"
    assert result.runtime_status == "unavailable"
    assert "runtime_reconcile_failed" in caplog.text
    assert result.warnings
    assert registry.get(first.workflow_id) is None
    assert cancellations == [(first.workflow_id, None)]
    assert events[-1][0] == "workflow_deleted"
    assert "private diagnostic" not in str(result)


async def test_disabled_missing_requirements_need_explicit_user_consent(system):
    from custom_components.tivoo.workflows.command import WorkflowCommandError

    candidate = replace(
        _workflow(),
        enabled=False,
        missing_requirements=({"type": "credential", "ref": "test"},),
    )
    with pytest.raises(WorkflowCommandError) as err:
        await system[0].async_create(candidate, rid(), "voice")
    assert err.value.code == "validation_failed"
    result = await system[0].async_create(
        candidate, rid(), "voice", allow_degraded=True
    )
    assert result.committed_workflow.enabled is False
    with pytest.raises(WorkflowCommandError):
        await system[0].async_set_enabled(result.workflow_id, 1, True, rid(), "voice")
    assert system[1].get(result.workflow_id).revision == 1


async def test_receipts_keep_only_latest_512(system):
    service, registry, adapter, *_rest, clock = system
    # Seed through the production serializer to avoid 513 executor writes.
    first_request = rid()
    first = await service.async_create(_workflow(), first_request, "voice")
    snapshot = registry.snapshot.as_dict()
    template = next(iter(snapshot["recent_mutation_receipts"].values()))
    for _ in range(511):
        snapshot["recent_mutation_receipts"][rid()] = dict(template)
    from custom_components.tivoo.workflows.command import WorkflowCommandService
    from custom_components.tivoo.workflows.models import RegistrySnapshotV1
    from custom_components.tivoo.workflows.registry import WorkflowRegistry

    loaded = RegistrySnapshotV1.from_dict(snapshot)
    await adapter.async_commit(loaded)
    restored = WorkflowRegistry(await adapter.async_load())
    service = WorkflowCommandService(restored, adapter, now=lambda: clock[0])
    await service.async_delete(first.workflow_id, 1, rid(), "voice")
    assert len(restored.snapshot.recent_mutation_receipts) == 512
    assert first_request not in restored.snapshot.recent_mutation_receipts


async def test_validation_failure_and_completed_copy(system):
    from custom_components.tivoo.workflows.command import WorkflowCommandError

    with pytest.raises(WorkflowCommandError):
        await system[0].async_create(
            replace(_workflow(), lifecycle="invalid"), rid(), "voice"
        )
    first = await system[0].async_create(
        replace(_workflow(), lifecycle="completed"), rid(), "voice"
    )
    result = await system[0].async_copy(
        first.workflow_id, 1, "completed copy", rid(), "voice"
    )
    assert result.committed_workflow.lifecycle == "completed"
    assert result.committed_workflow.enabled is False


async def test_shared_registry_serializes_multiple_command_facades(system):
    from custom_components.tivoo.workflows.command import WorkflowCommandService

    first = await create(system)
    service = WorkflowCommandService(system[1], system[2])
    # Disable needs no compilation; both compete on one revision across facades.
    outcomes = await asyncio.gather(
        system[0].async_set_enabled(first.workflow_id, 1, False, rid(), "voice"),
        service.async_set_enabled(first.workflow_id, 1, False, rid(), "voice"),
        return_exceptions=True,
    )
    assert sum(isinstance(result, Exception) for result in outcomes) == 1
    assert (await system[2].async_load()).generation == 2


async def test_transport_cancel_during_disk_commit_still_publishes(system, monkeypatch):
    service, registry, adapter, _events, *_ = system
    started, release, published = asyncio.Event(), asyncio.Event(), asyncio.Event()
    real_commit = adapter.async_commit

    async def delayed(snapshot):
        started.set()
        await release.wait()
        await real_commit(snapshot)

    async def event(*args):
        published.set()

    monkeypatch.setattr(adapter, "async_commit", delayed)
    service._publish_event = event
    request = rid()
    task = asyncio.create_task(service.async_create(_workflow(), request, "voice"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    await asyncio.wait_for(published.wait(), 2)
    result = await service.async_create(_workflow(), request, "voice")
    assert registry.get(result.workflow_id).revision == 1
    assert await adapter.async_load() == registry.snapshot
    assert registry.snapshot.generation == 1


async def test_all_mutation_replays_skip_validation_and_callbacks(system):
    service, registry, _, events, reconciles, cancellations, _ = system
    first = await create(system)
    for operation, args in [
        ("update", (first.workflow_id, 1, {"name": "edited"})),
        ("set_enabled", (first.workflow_id, 2, False)),
        ("copy", (first.workflow_id, 3, "copy")),
        ("delete", (first.workflow_id, 3)),
    ]:
        request = rid()
        result = await getattr(service, f"async_{operation}")(*args, request, "voice")
        before = (registry.snapshot, len(events), len(reconciles), len(cancellations))
        replay = await getattr(service, f"async_{operation}")(*args, request, "voice")
        assert replay.committed_revision == result.committed_revision
        assert replay.committed_workflow == result.committed_workflow
        assert replay == result
        assert (
            registry.snapshot,
            len(events),
            len(reconciles),
            len(cancellations),
        ) == before


@pytest.mark.parametrize("target", [None, "", "bad-id", 123])
async def test_invalid_mutation_identity_returns_stable_error(system, target):
    from custom_components.tivoo.workflows.command import WorkflowCommandError

    with pytest.raises(WorkflowCommandError) as err:
        await system[0].async_delete(target, 1, rid(), "voice")
    assert err.value.code == "invalid_request"
    assert system[1].snapshot.generation == 0


async def test_replay_preserves_complete_acknowledgement_with_failed_observers(system):
    from custom_components.tivoo.workflows.command import WorkflowCommandService
    from custom_components.tivoo.workflows.registry import WorkflowRegistry

    service, _registry, adapter, *_rest, clock = system
    first = await create(system)

    async def fail(*args):
        raise RuntimeError("observer failed")

    service._reconcile = service._cancel_active = service._publish_event = fail
    request = rid()
    original = await service.async_delete(first.workflow_id, 1, request, "voice")
    replay = await service.async_delete(first.workflow_id, 1, request, "voice")
    assert replay == original
    restored = WorkflowCommandService(
        WorkflowRegistry(await adapter.async_load()),
        adapter,
        now=lambda: clock[0],
    )
    assert (
        await restored.async_delete(first.workflow_id, 1, request, "voice") == original
    )


@pytest.mark.parametrize("missing", ["created_at", "result", "payload_hash"])
async def test_incomplete_restored_receipt_fails_closed_without_duplicate_mutation(
    system, missing
):
    from custom_components.tivoo.workflows.command import (
        WorkflowCommandError,
        WorkflowCommandService,
    )
    from custom_components.tivoo.workflows.models import RegistrySnapshotV1
    from custom_components.tivoo.workflows.registry import WorkflowRegistry

    service, _, adapter, *_ = system
    request = rid()
    await service.async_create(_workflow(), request, "voice")
    raw = (await adapter.async_load()).as_dict()
    del raw["recent_mutation_receipts"][request][missing]
    snapshot = RegistrySnapshotV1.from_dict(raw)
    registry = WorkflowRegistry(snapshot)
    restored = WorkflowCommandService(registry, adapter)
    with pytest.raises(WorkflowCommandError) as err:
        await restored.async_create(_workflow(), request, "voice")
    assert err.value.code == "not_loaded"
    assert registry.snapshot is snapshot


async def test_clock_rollback_cannot_evict_current_request_receipt(system):
    from custom_components.tivoo.workflows.command import WorkflowCommandService
    from custom_components.tivoo.workflows.models import RegistrySnapshotV1
    from custom_components.tivoo.workflows.registry import WorkflowRegistry

    service, registry, adapter, _, _, _, clock = system
    await create(system)
    snapshot = registry.snapshot.as_dict()
    template = next(iter(snapshot["recent_mutation_receipts"].values()))
    snapshot["recent_mutation_receipts"] = {rid(): dict(template) for _ in range(512)}
    registry = WorkflowRegistry(RegistrySnapshotV1.from_dict(snapshot))
    service = WorkflowCommandService(
        registry, adapter, validator=service._validator, now=lambda: clock[0]
    )
    clock[0] -= timedelta(hours=1)
    request = rid()
    first = await service.async_create(_workflow(), request, "voice")
    replay = await service.async_create(_workflow(), request, "voice")
    assert replay == first
    assert registry.snapshot.generation == 2
    assert len(registry.snapshot.recent_mutation_receipts) == 512
    assert len(registry.snapshot.workflows) == 2
