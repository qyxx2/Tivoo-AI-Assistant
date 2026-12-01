"""B4 discovery is read-only, bounded and qualification-aware."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
import voluptuous as vol
from custom_components.tivoo.workflows.catalog import (
    CapabilityCatalog,
    ExecutorPolicy,
    RuntimeBindingCatalog,
    RuntimeExecutorManifest,
)
from custom_components.tivoo.workflows.models import (
    EnvironmentFingerprint,
    QualificationRecord,
    QualificationStatus,
)


def manifest(status="verified", limitations=(), allowed_limitations=()):
    records = [
        QualificationRecord(
            key,
            QualificationStatus(status),
            "1",
            limitations,
            ("test://B4",),
            "2026-12-01T00:00:00Z",
            EnvironmentFingerprint({}),
        )
        for key in (
            "HA-SCRIPT-01",
            "HA-SCRIPT-02",
            "HA-SCRIPT-03",
            "HA-SCRIPT-04",
            "HA-SCRIPT-05",
            "HA-SCRIPT-06",
            "HA-SCRIPT-07",
            "HA-SCRIPT-08",
        )
    ]
    return RuntimeExecutorManifest(
        records,
        policies={
            "HA-SCRIPT-07": ExecutorPolicy(
                kinds=("ha_service",),
                side_effect_classes=("destructive",),
                allowed_limitations=allowed_limitations,
            ),
            "HA-SCRIPT-08": ExecutorPolicy(
                kinds=("ha_state",),
                side_effect_classes=("read_only",),
                allowed_limitations=allowed_limitations,
            ),
        },
    )


def make_catalogs(hass):
    hass.states.async_set("light.study", "on", {"friendly_name": "Study light"})
    handler = Mock()
    hass.services.async_register(
        "light",
        "turn_off",
        handler,
        schema=vol.Schema({vol.Optional("entity_id"): str, vol.Optional("level"): int}),
    )
    bindings = RuntimeBindingCatalog(hass)
    return bindings, CapabilityCatalog(manifest(), bindings), handler


@pytest.fixture
def catalogs(hass):
    return make_catalogs(hass)


async def test_discovery_uses_stable_ids_real_schema_without_calls(catalogs):
    bindings, capabilities, handler = catalogs
    results = await capabilities.async_search("study", ("ha_state",), 10)
    assert len(results) == 1
    assert results[0].capability_id == "ha_state:light.study"
    assert results[0].binding_key == "light.study"
    assert results[0].status == "ready"
    service = await capabilities.async_get_schema("ha_service:light.turn_off")
    assert service.input_schema["ha_schema"]
    assert service.input_schema_hash
    assert service.qualification.version == "1"
    handler.assert_not_called()
    bindings.async_close()


@pytest.mark.parametrize("status", ["unverified", "unavailable"])
async def test_unqualified_executor_never_ready(hass, catalogs, status):
    bindings, _, _ = catalogs
    catalog = CapabilityCatalog(manifest(status), bindings)
    result = await catalog.async_get_schema("ha_service:light.turn_off")
    assert result.status == "blocked"
    assert result.issues == ("executor_unqualified",)


async def test_degraded_requires_explicit_machine_policy(catalogs):
    bindings, _, _ = catalogs
    unknown = CapabilityCatalog(manifest("degraded", ("opaque limitation",)), bindings)
    assert (
        await unknown.async_get_schema("ha_service:light.turn_off")
    ).status == "blocked"
    allowed = CapabilityCatalog(
        manifest("degraded", ("boundary_only",), ("boundary_only",)), bindings
    )
    record = await allowed.async_get_schema("ha_service:light.turn_off")
    assert record.status == "ready"
    assert record.warnings == ("boundary_only",)


async def test_refresh_detects_schema_drift_and_deletion(hass, catalogs):
    bindings, catalog, _ = catalogs
    old = await catalog.async_get_schema("ha_service:light.turn_off")
    hass.services.async_register(
        "light", "turn_off", Mock(), schema=vol.Schema({"level": str})
    )
    new = await catalog.async_get_schema(old.capability_id)
    assert old.input_schema_hash != new.input_schema_hash
    hass.services.async_remove("light", "turn_off")
    assert await catalog.async_get_schema(old.capability_id) is None
    hass.states.async_remove("light.study")
    assert await catalog.async_get_schema("ha_state:light.study") is None
    refreshed = await bindings.async_refresh_required([old.capability_id])
    assert refreshed[old.capability_id] is None


async def test_lookup_does_not_copy_or_serialize_whole_ha_schema(
    hass, catalogs, monkeypatch
):
    _, catalog, _ = catalogs
    monkeypatch.setattr(
        type(hass.services),
        "async_services",
        Mock(side_effect=AssertionError("full schema copy")),
    )
    other = Mock()
    hass.services.async_register("other", "expensive", Mock(), schema=other)
    for _ in range(100):
        assert (
            await catalog.async_get_schema("ha_service:light.turn_off")
        ).status == "ready"
    other.assert_not_called()
    with pytest.raises(ValueError):
        await catalog.async_search("", (), 10000)


async def test_refresh_is_event_driven_and_close_removes_hooks(hass, catalogs):
    bindings, catalog, _ = catalogs
    await catalog.async_get_schema("ha_state:light.study")
    assert bindings.cached_keys == ("ha_state:light.study",)
    hass.states.async_remove("light.study")
    await hass.async_block_till_done()
    assert bindings.cached_keys == ()
    bindings.async_close()
    bindings.async_close()


async def test_external_sources_are_trusted_and_rechecked(hass):
    from custom_components.tivoo.workflows.catalog import BindingRecord

    state = [
        BindingRecord(
            capability_id="connector:billing.read",
            binding_key="billing.read",
            kind="connector",
            display_name="Billing",
            executor_id="connector.read",
            revision="1",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            credential_refs=("billing",),
            credential_availability="missing",
            side_effect_class="read_only",
        )
    ]

    async def lookup(key):
        return state[0] if key == state[0].capability_id else None

    bindings = RuntimeBindingCatalog(hass, sources={"connector": lookup})
    record = manifest().get("HA-SCRIPT-07")
    executors = RuntimeExecutorManifest(
        [replace(record, capability_id="connector.read")],
        policies={
            "connector.read": ExecutorPolicy(
                kinds=("connector",), side_effect_classes=("read_only",)
            )
        },
    )
    catalog = CapabilityCatalog(executors, bindings)
    assert (await catalog.async_get_schema("connector:billing.read")).issues == (
        "missing_credential",
    )
    state[0] = replace(state[0], credential_availability="ready")
    assert (await catalog.async_get_schema("connector:billing.read")).status == "ready"
    bindings.async_close()


async def test_ha_service_risk_is_conservative(catalogs):
    _, catalog, _ = catalogs
    assert (
        await catalog.async_get_schema("ha_service:light.turn_off")
    ).side_effect_class == "destructive"


async def test_callable_schema_closure_drift_and_unknown_schema(hass, catalogs):
    _, catalog, _ = catalogs

    def bounded(maximum):
        def check(value):
            if value > maximum:
                raise vol.Invalid("out of range")
            return value

        return check

    hass.services.async_register(
        "light", "custom", Mock(), schema=vol.Schema({"level": bounded(10)})
    )
    before = await catalog.async_get_schema("ha_service:light.custom")
    hass.services.async_register(
        "light", "custom", Mock(), schema=vol.Schema({"level": bounded(20)})
    )
    after = await catalog.async_get_schema("ha_service:light.custom")
    assert before.input_schema_hash != after.input_schema_hash
    hass.services.async_register("light", "custom", Mock(), schema=object())
    assert (await catalog.async_get_schema("ha_service:light.custom")).status != "ready"


def test_manifest_exposes_executor_contract():
    record = manifest().get("HA-SCRIPT-07")
    assert record.executor_id == "HA-SCRIPT-07"
    assert record.kind == "ha_service"
    assert record.input_schema is not None
    assert record.cancellation == "boundary_only"
    assert record.side_effect_classes == ("destructive",)
    assert record.postcondition_modes == ()


async def test_external_search_uses_bounded_authoritative_ids(hass):
    from custom_components.tivoo.workflows.catalog import BindingRecord

    calls = []
    record = BindingRecord(
        "connector:account.read",
        "account.read",
        "connector",
        "Account",
        "connector.read",
        "1",
        {},
    )

    async def lookup(key):
        return record if key == record.capability_id else None

    async def search(query, limit):
        calls.append((query, limit))
        return [record.capability_id]

    bindings = RuntimeBindingCatalog(
        hass, sources={"connector": lookup}, source_searches={"connector": search}
    )
    results = await bindings.async_search("Account", ("connector",), 1)
    assert results == (record,)
    assert calls == [("account", 1)]
    bindings.async_close()


def test_executor_record_serialization_keeps_machine_policy():
    payload = manifest().get("HA-SCRIPT-07").as_dict()
    assert payload["executor_id"] == "HA-SCRIPT-07"
    assert payload["side_effect_classes"] == ["destructive"]
    assert payload["cancellation"] == "boundary_only"


async def test_marker_semantics_change_schema_hash(hass, catalogs):
    _, catalog, _ = catalogs
    hass.services.async_register(
        "test",
        "markers",
        Mock(),
        schema=vol.Schema({vol.Optional("a"): int, vol.Optional("b"): int}),
    )
    before = await catalog.async_get_schema("ha_service:test.markers")
    hass.services.async_register(
        "test",
        "markers",
        Mock(),
        schema=vol.Schema({vol.Exclusive("a", "g"): int, vol.Exclusive("b", "g"): int}),
    )
    after = await catalog.async_get_schema("ha_service:test.markers")
    assert before.input_schema_hash != after.input_schema_hash
