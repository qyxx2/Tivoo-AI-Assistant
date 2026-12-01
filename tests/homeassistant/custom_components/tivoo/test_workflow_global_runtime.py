"""B3 global ownership, endpoint lifetime and entry compatibility contracts."""

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from custom_components.tivoo.const import DOMAIN
from custom_components.tivoo.workflows.persistence import RegistryPersistenceAdapter
from pytest_homeassistant.common import MockConfigEntry
from test_workflow_persistence import _snapshot


@pytest.fixture(autouse=True)
def isolated_config(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)


def runtime_module():
    return importlib.import_module("custom_components.tivoo.workflows.runtime")


def entry(hass, name):
    value = MockConfigEntry(domain=DOMAIN, title=name, data={}, unique_id=name)
    value.add_to_hass(hass)
    return value


async def test_first_setup_and_last_unload(hass, enable_custom_integrations):
    module = runtime_module()
    device = entry(hass, "one")
    assert await hass.config_entries.async_setup(device.entry_id)
    runtime = hass.data["tivoo_workflow_runtime"]
    assert runtime.ref_count == 1
    assert runtime.status == "loaded"
    assert runtime.endpoint_registry.get(device.entry_id).display_name == "one"
    assert await runtime.read_service.async_list() == []
    assert runtime.component_status["scheduler"] == "unavailable"
    assert runtime.component_status["runner"] == "unavailable"
    assert await hass.config_entries.async_unload(device.entry_id)
    assert "tivoo_workflow_runtime" not in hass.data
    assert runtime.ref_count == 0
    assert runtime.status == "closed"
    assert runtime.endpoint_registry.get(device.entry_id) is None
    await module.async_release_workflow_runtime(hass)  # unmatched release is safe


async def test_two_entries_reload_preserves_registry_and_domain_shape(
    hass, enable_custom_integrations
):
    runtime_module()
    snapshot = _snapshot(7)
    await RegistryPersistenceAdapter(hass).async_commit(snapshot)
    one = entry(hass, "one")
    assert await hass.config_entries.async_setup(one.entry_id)
    two = entry(hass, "two")
    runtime = hass.data["tivoo_workflow_runtime"]
    registry = runtime.registry
    assert await hass.config_entries.async_setup(two.entry_id)
    assert hass.data["tivoo_workflow_runtime"] is runtime
    assert runtime.ref_count == 2
    assert set(hass.data[DOMAIN]) == {one.entry_id, two.entry_id}
    assert next(iter(hass.data[DOMAIN].values()))["qwen_bridge"] is not None
    endpoint = runtime.endpoint_registry.get(two.entry_id)
    assert endpoint.qwen_bridge is hass.data[DOMAIN][two.entry_id]["qwen_bridge"]
    assert endpoint.adapter is hass.data[DOMAIN][two.entry_id]["connection_adapter"]
    assert await hass.config_entries.async_unload(one.entry_id)
    assert runtime.ref_count == 1
    assert runtime.registry is registry
    assert runtime.endpoint_registry.get(one.entry_id) is None
    assert runtime.endpoint_registry.get(two.entry_id) is not None
    assert (await runtime.read_service.async_list())[0][
        "runtime_status"
    ] == "unavailable"
    assert runtime.registry.snapshot.as_dict() == snapshot.as_dict()
    assert await hass.config_entries.async_setup(one.entry_id)
    assert hass.data["tivoo_workflow_runtime"] is runtime
    assert runtime.registry is registry
    assert runtime.ref_count == 2
    assert await hass.config_entries.async_unload(two.entry_id)
    assert await hass.config_entries.async_unload(one.entry_id)


async def test_concurrent_acquisition_publishes_one_initialized_runtime(hass):
    module = runtime_module()
    one, two = await asyncio.gather(
        module.async_get_or_create_workflow_runtime(hass),
        module.async_get_or_create_workflow_runtime(hass),
    )
    assert one is two
    assert one.ref_count == 2
    assert one.registry is not None
    await module.async_release_workflow_runtime(hass)
    assert one.status == "loaded"
    await module.async_release_workflow_runtime(hass)
    assert one.status == "closed"


async def test_failed_platform_unload_keeps_endpoint_and_reference(
    hass, enable_custom_integrations, monkeypatch
):
    runtime_module()
    device = entry(hass, "one")
    assert await hass.config_entries.async_setup(device.entry_id)
    runtime = hass.data["tivoo_workflow_runtime"]
    with monkeypatch.context() as patch:
        patch.setattr(
            hass.config_entries, "async_unload_platforms", AsyncMock(return_value=False)
        )
        from custom_components.tivoo import async_unload_entry

        assert not await async_unload_entry(hass, device)
    assert runtime.ref_count == 1
    assert runtime.endpoint_registry.get(device.entry_id) is not None
    assert await hass.config_entries.async_unload(device.entry_id)


async def test_failed_entry_setup_does_not_acquire_global_reference(
    hass, enable_custom_integrations, monkeypatch
):
    runtime_module()
    one = entry(hass, "one")
    assert await hass.config_entries.async_setup(one.entry_id)
    two = entry(hass, "two")
    runtime = hass.data["tivoo_workflow_runtime"]
    with monkeypatch.context() as patch:
        patch.setattr(
            hass.config_entries,
            "async_forward_entry_setups",
            AsyncMock(side_effect=RuntimeError("platform failed")),
        )
        assert not await hass.config_entries.async_setup(two.entry_id)
    assert runtime.ref_count == 1
    assert runtime.endpoint_registry.get(two.entry_id) is None
    assert await hass.config_entries.async_unload(one.entry_id)


async def test_registry_load_failure_is_unavailable_without_breaking_device(
    hass, enable_custom_integrations, tmp_path
):
    runtime_module()
    persistence = RegistryPersistenceAdapter(hass)
    persistence.path.parent.mkdir(parents=True)
    persistence.path.write_text("{broken", encoding="utf-8")
    device = entry(hass, "one")
    assert await hass.config_entries.async_setup(device.entry_id)
    runtime = hass.data["tivoo_workflow_runtime"]
    assert runtime.status == "unavailable"
    assert runtime.registry is None
    assert runtime.command_service is None
    assert runtime.read_service is None
    assert runtime.component_status["registry"] == "unavailable"
    assert persistence.path.read_text(encoding="utf-8") == "{broken"
    assert await hass.config_entries.async_unload(device.entry_id)


async def test_endpoint_transport_availability_does_not_mutate_definition(hass):
    module = runtime_module()
    snapshot = _snapshot(3)
    await RegistryPersistenceAdapter(hass).async_commit(snapshot)
    runtime = await module.async_get_or_create_workflow_runtime(hass)
    adapter = SimpleNamespace(states={"control": "disconnected"})
    bridge = object()
    endpoints = runtime.endpoint_registry
    endpoints.register("one", bridge, adapter, "Bedroom")
    assert not endpoints.get("one").available
    adapter.states["control"] = "connected"
    assert endpoints.get("one").available
    # Registration/transport alone does not qualify Qwen speech or owner arbitration.
    assert not endpoints.get("one").qwen_ready
    assert endpoints.get("one").output_owner_state == "unavailable"
    endpoints.unregister("one")
    endpoints.unregister("one")
    assert endpoints.get("one") is None
    assert runtime.registry.snapshot.as_dict() == snapshot.as_dict()
    await module.async_release_workflow_runtime(hass)


async def test_unqualified_runtime_does_not_accept_creation(hass):
    from custom_components.tivoo.workflows.command import WorkflowCommandError
    from test_workflow_persistence import _workflow

    module = runtime_module()
    runtime = await module.async_get_or_create_workflow_runtime(hass)
    with pytest.raises(WorkflowCommandError) as error:
        await runtime.command_service.async_create(
            _workflow(),
            request_id="33333333-3333-4333-8333-333333333333",
            origin="control_center",
        )
    assert error.value.code == "qualification_unavailable"
    assert runtime.registry.snapshot.generation == 0
    await module.async_release_workflow_runtime(hass)


async def test_cleanup_failure_keeps_ownership_until_successful_retry(
    hass, enable_custom_integrations, monkeypatch
):
    from custom_components.tivoo import async_unload_entry

    runtime_module()
    device = entry(hass, "one")
    assert await hass.config_entries.async_setup(device.entry_id)
    runtime = hass.data["tivoo_workflow_runtime"]
    bridge = hass.data[DOMAIN][device.entry_id]["qwen_bridge"]
    with monkeypatch.context() as patch:
        patch.setattr(
            bridge, "async_close", AsyncMock(side_effect=RuntimeError("close failed"))
        )
        with pytest.raises(RuntimeError, match="close failed"):
            await async_unload_entry(hass, device)
    assert runtime.ref_count == 1
    assert runtime.endpoint_registry.get(device.entry_id) is not None
    assert await async_unload_entry(hass, device)
    assert runtime.ref_count == 0
    assert runtime.status == "closed"
    assert "tivoo_workflow_runtime" not in hass.data


async def test_closed_runtime_cannot_write_after_reopen(hass):
    from custom_components.tivoo.workflows.command import WorkflowCommandError

    module = runtime_module()
    snapshot = _snapshot(1)
    await RegistryPersistenceAdapter(hass).async_commit(snapshot)
    old = await module.async_get_or_create_workflow_runtime(hass)
    await module.async_release_workflow_runtime(hass)
    current = await module.async_get_or_create_workflow_runtime(hass)
    with pytest.raises(WorkflowCommandError) as error:
        await old.command_service.async_delete(
            next(iter(snapshot.workflows)),
            1,
            request_id="33333333-3333-4333-8333-333333333333",
            origin="control_center",
        )
    assert error.value.code == "not_loaded"
    assert current.registry.snapshot.as_dict() == snapshot.as_dict()
    assert (await current.persistence.async_load()).as_dict() == snapshot.as_dict()
    await module.async_release_workflow_runtime(hass)


async def test_close_drains_cancelled_callers_durable_mutation_before_reopen(
    hass, monkeypatch
):
    module = runtime_module()
    snapshot = _snapshot(1)
    await RegistryPersistenceAdapter(hass).async_commit(snapshot)
    old = await module.async_get_or_create_workflow_runtime(hass)
    entered, finish, closing = asyncio.Event(), asyncio.Event(), asyncio.Event()
    close = old.async_close

    async def observed_close():
        closing.set()
        await close()

    monkeypatch.setattr(old, "async_close", observed_close)
    commit = old.persistence.async_commit

    async def delayed_commit(value):
        entered.set()
        await finish.wait()
        await commit(value)

    monkeypatch.setattr(old.persistence, "async_commit", delayed_commit)
    mutation = asyncio.create_task(
        old.command_service.async_delete(
            next(iter(snapshot.workflows)),
            1,
            request_id="33333333-3333-4333-8333-333333333333",
            origin="control_center",
        )
    )
    await entered.wait()
    mutation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await mutation
    release = asyncio.create_task(module.async_release_workflow_runtime(hass))
    await closing.wait()
    release_was_draining = (
        old.status != "closed" and hass.data["tivoo_workflow_runtime"] is old
    )
    reopen = asyncio.create_task(module.async_get_or_create_workflow_runtime(hass))
    finish.set()
    await release
    current = await reopen
    assert release_was_draining
    assert current is not old
    assert current.registry.snapshot.generation == 2
    assert not current.registry.snapshot.workflows
    await module.async_release_workflow_runtime(hass)
