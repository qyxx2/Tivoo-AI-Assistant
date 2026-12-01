"""B4 validator checks syntax before live dependencies, without executing."""

import pytest
from custom_components.tivoo.workflows.catalog import CapabilityCatalog
from custom_components.tivoo.workflows.validation import WorkflowValidator
from test_workflow_catalog import make_catalogs, manifest
from test_workflow_persistence import _workflow


@pytest.fixture
def catalogs(hass):
    return make_catalogs(hass)


async def candidate(catalog):
    service = await catalog.async_get_schema("ha_service:light.turn_off")
    entity = await catalog.async_get_schema("ha_state:light.study")
    data = _workflow().as_dict()
    data["steps"] = [
        {
            "step_id": "off",
            "type": "ha_service",
            "service_binding_id": "svc",
            "target_binding_ids": ["target"],
            "data": {"level": 1},
        }
    ]
    data["capability_bindings"] = [
        {
            "binding_id": bid,
            "capability_id": record.capability_id,
            "capability_revision": "1",
            "kind": kind,
            "executor_id": record.executor_id,
            "binding_key": record.binding_key,
            "input_schema_hash": record.input_schema_hash,
            "output_schema_hash": record.output_schema_hash,
            "credential_refs": [],
            "side_effect_class": record.side_effect_class,
            "verification": None,
            "bound_at": "2026-12-01T00:00:00Z",
        }
        for bid, kind, record in [
            ("svc", "ha_service", service),
            ("target", "ha_state", entity),
        ]
    ]
    return data


async def test_valid_candidate_and_dynamic_dependency_loss(hass, catalogs):
    _, catalog, handler = catalogs
    validator = WorkflowValidator(hass, catalog)
    data = await candidate(catalog)
    result = await validator.async_validate(data, mode="create")
    assert result.status == "ready"
    assert result.candidate.capability_bindings[0].binding_key == "light.turn_off"
    hass.states.async_remove("light.study")
    result = await validator.async_validate(data, mode="run")
    assert result.status == "degraded"
    assert "binding_missing" in [issue.code for issue in result.issues]
    handler.assert_not_called()


async def test_drift_and_wrong_binding_identity_fail_closed(hass, catalogs):
    _, catalog, _ = catalogs
    validator = WorkflowValidator(hass, catalog)
    data = await candidate(catalog)
    data["capability_bindings"][0]["input_schema_hash"] = "stale"
    result = await validator.async_validate(data, mode="run")
    assert result.status == "degraded"
    assert result.issues[0].code == "schema_drift"
    data["capability_bindings"][0]["input_schema_hash"] = (
        await catalog.async_get_schema("ha_service:light.turn_off")
    ).input_schema_hash
    data["capability_bindings"][0]["binding_key"] = "light.other"
    result = await validator.async_validate(data, mode="create")
    assert result.status == "invalid"
    assert result.issues[0].code == "binding_identity_mismatch"


@pytest.mark.parametrize(
    "step",
    [
        {"type": "workspace_exec", "command": "true"},
        {"type": "template", "template": "{{ broken", "result_var": "answer"},
        {"type": "repeat", "mode": "while", "condition": "{{ true }}", "body": []},
        {"type": "set_variable", "values": {"tivoo_run_secret": 1}},
    ],
)
async def test_schema_template_and_policy_rejected_before_discovery(
    hass, catalogs, step
):
    from unittest.mock import AsyncMock

    _, catalog, _ = catalogs
    catalog.async_get_schema = AsyncMock(
        side_effect=AssertionError("must validate syntax first")
    )
    data = _workflow().as_dict()
    data["steps"] = [{"step_id": "bad", **step}]
    result = await WorkflowValidator(hass, catalog).async_validate(data, mode="create")
    assert result.status == "invalid"
    catalog.async_get_schema.assert_not_called()


async def test_missing_reference_wrong_kind_and_invalid_service_data(hass, catalogs):
    _, catalog, _ = catalogs
    validator = WorkflowValidator(hass, catalog)
    for mutation, expected in [
        ("missing", "binding_reference_invalid"),
        ("wrong_kind", "binding_reference_invalid"),
        ("bad_data", "service_data_invalid"),
    ]:
        data = await candidate(catalog)
        if mutation == "missing":
            data["steps"][0]["service_binding_id"] = "absent"
        elif mutation == "wrong_kind":
            data["steps"][0]["service_binding_id"] = "target"
        else:
            data["steps"][0]["data"] = {"level": "bad"}
        result = await validator.async_validate(data, mode="create")
        assert result.status == "invalid"
        assert expected in [issue.code for issue in result.issues]


async def test_limits_timezone_and_no_mutation_of_input(hass, catalogs):
    _, catalog, _ = catalogs
    validator = WorkflowValidator(hass, catalog)
    data = _workflow().as_dict()
    data["trigger"] = {"type": "time_daily", "local_time": "09:00"}
    result = await validator.async_validate(data, mode="create")
    assert result.candidate.trigger.timezone == hass.config.time_zone
    assert "timezone" not in data["trigger"]
    data["steps"] = [
        {"step_id": str(i), "type": "return", "values": {}} for i in range(129)
    ]
    assert (await validator.async_validate(data, mode="create")).status == "invalid"
    data = _workflow().as_dict()
    data["steps"] = [
        {
            "step_id": "p",
            "type": "parallel",
            "branches": [
                [
                    {"step_id": str(i), "type": "return", "values": {}}
                    for i in range(128)
                ],
                [
                    {"step_id": str(i + 128), "type": "return", "values": {}}
                    for i in range(128)
                ],
            ],
        }
    ]
    assert (await validator.async_validate(data, mode="create")).status == "invalid"


async def test_unqualified_control_flow_and_unknown_mode(hass, catalogs):
    bindings, _, _ = catalogs
    catalog = CapabilityCatalog(manifest("unverified"), bindings)
    validator = WorkflowValidator(hass, catalog)
    assert (await validator.async_validate(_workflow(), mode="run")).status == "blocked"
    with pytest.raises(ValueError):
        await validator.async_validate(_workflow(), mode="pretend")


async def test_subworkflow_requires_exact_revision(hass):
    from custom_components.tivoo.workflows.catalog import RuntimeBindingCatalog
    from custom_components.tivoo.workflows.models import RegistrySnapshotV1
    from custom_components.tivoo.workflows.registry import WorkflowRegistry

    child = _workflow()
    registry = WorkflowRegistry(
        RegistrySnapshotV1(
            1, 1, {child.workflow_id: child}, {}, {}, "2026-12-01T00:00:00Z"
        )
    )
    bindings = RuntimeBindingCatalog(hass, registry=registry)
    key = f"subworkflow:{child.workflow_id}@1"
    record = (await bindings.async_refresh_required([key]))[key]
    assert record.revision == 1
    assert (
        await bindings.async_refresh_required([f"subworkflow:{child.workflow_id}@2"])
    )[f"subworkflow:{child.workflow_id}@2"] is None
    bindings.async_close()


@pytest.mark.parametrize(
    "key", ["entity_id", "device_id", "area_id", "floor_id", "label_id", "target"]
)
async def test_service_targets_cannot_bypass_stable_bindings(hass, catalogs, key):
    _, catalog, _ = catalogs
    data = await candidate(catalog)
    data["steps"][0]["target_binding_ids"] = []
    data["steps"][0]["data"] = {key: "light.unbound"}
    result = await WorkflowValidator(hass, catalog).async_validate(data, mode="create")
    assert "unbound_service_target" in [issue.code for issue in result.issues]


async def test_template_keys_are_compiled(hass, catalogs):
    _, catalog, _ = catalogs
    data = await candidate(catalog)
    data["steps"][0]["data"] = {"{{ broken": "{{ value }}"}
    assert (
        await WorkflowValidator(hass, catalog).async_validate(data, mode="create")
    ).status == "invalid"


async def test_discovery_failure_is_blocked_not_uncaught(hass, catalogs):
    from unittest.mock import AsyncMock

    _, catalog, _ = catalogs
    data = await candidate(catalog)
    catalog.async_get_schema = AsyncMock(side_effect=RuntimeError("source unavailable"))
    result = await WorkflowValidator(hass, catalog).async_validate(data, mode="run")
    assert result.status == "blocked"
    assert result.issues[0].code == "catalog_unavailable"


async def test_validator_missing_credential_and_revision_drift(hass):
    from dataclasses import replace

    from custom_components.tivoo.workflows.catalog import (
        BindingRecord,
        ExecutorPolicy,
        RuntimeBindingCatalog,
        RuntimeExecutorManifest,
    )

    record = BindingRecord(
        "connector:account.read",
        "account.read",
        "connector",
        "Account",
        "connector.read",
        "1",
        {},
        credential_refs=("account",),
        credential_availability="missing",
    )

    async def lookup(key):
        return record

    executors = RuntimeExecutorManifest(
        [
            *manifest()._records.values(),
            replace(manifest().get("HA-SCRIPT-07"), capability_id="connector.read"),
        ],
        policies={
            "connector.read": ExecutorPolicy(
                kinds=("connector",), side_effect_classes=("read_only",)
            )
        },
    )
    bindings = RuntimeBindingCatalog(hass, sources={"connector": lookup})
    catalog = CapabilityCatalog(executors, bindings)
    data = _workflow().as_dict()
    data["steps"] = [
        {
            "step_id": "read",
            "type": "connector_call",
            "capability_binding_id": "account",
            "args": {},
        }
    ]
    data["capability_bindings"] = [
        {
            "binding_id": "account",
            "capability_id": record.capability_id,
            "capability_revision": "1",
            "kind": "connector",
            "executor_id": record.executor_id,
            "binding_key": record.binding_key,
            "input_schema_hash": record.input_schema_hash,
            "output_schema_hash": None,
            "credential_refs": ["account"],
            "side_effect_class": "read_only",
            "verification": None,
            "bound_at": "2026-12-01T00:00:00Z",
        }
    ]
    validator = WorkflowValidator(hass, catalog)
    result = await validator.async_validate(data, mode="run")
    assert result.status == "degraded"
    assert result.issues[0].code == "missing_credential"
    record = replace(record, credential_availability="ready", revision="2")
    result = await validator.async_validate(data, mode="run")
    assert result.status == "degraded"
    assert result.issues[0].code == "revision_drift"
    bindings.async_close()


async def test_control_flow_depth_limit_and_nested_template(hass, catalogs):
    _, catalog, _ = catalogs
    data = _workflow().as_dict()
    step = {
        "step_id": "leaf",
        "type": "template",
        "template": "{{ broken",
        "result_var": "x",
    }
    for index in range(17):
        step = {
            "step_id": f"repeat_{index}",
            "type": "repeat",
            "mode": "count",
            "count": 1,
            "body": [step],
        }
    data["steps"] = [step]
    assert (
        await WorkflowValidator(hass, catalog).async_validate(data, mode="create")
    ).status == "invalid"
    data["steps"] = [step["body"][0]]
    assert (
        await WorkflowValidator(hass, catalog).async_validate(data, mode="create")
    ).status == "invalid"


@pytest.mark.parametrize(
    ("step", "gate"),
    [
        (
            {
                "type": "read_state",
                "entity_binding_id": "target",
                "result_var": "value",
            },
            "HA-SCRIPT-08",
        ),
        ({"type": "delay", "seconds": 1}, "HA-SCRIPT-04"),
        (
            {
                "type": "wait_state",
                "entity_binding_id": "target",
                "to": "on",
                "timeout_seconds": 1,
                "continue_on_timeout": False,
            },
            "HA-SCRIPT-02",
        ),
    ],
)
async def test_each_used_semantic_requires_its_qualification(
    hass, catalogs, step, gate
):
    from dataclasses import replace

    from custom_components.tivoo.workflows.catalog import RuntimeExecutorManifest
    from custom_components.tivoo.workflows.models import QualificationStatus

    bindings, catalog, _ = catalogs
    data = await candidate(catalog)
    data["steps"] = [{"step_id": "qualified", **step}]
    original = manifest()
    records = [
        record for record in original._records.values() if record.capability_id != gate
    ]
    records.append(
        replace(
            original.get("HA-SCRIPT-01"),
            capability_id=gate,
            status=QualificationStatus.UNAVAILABLE,
        )
    )
    executors = RuntimeExecutorManifest(records, policies=original._policies)
    result = await WorkflowValidator(
        hass, CapabilityCatalog(executors, bindings)
    ).async_validate(data, mode="create")
    assert result.status == "blocked"
    assert any(
        issue.path == gate and issue.code == "executor_unqualified"
        for issue in result.issues
    )


@pytest.mark.parametrize(
    "data",
    [
        {"level": "wrong", "extra": "{{ value }}"},
        {"{{ selector }}": "{{ value }}"},
        {"extra": "{{ value }}"},
    ],
)
async def test_service_templates_do_not_bypass_static_schema(hass, catalogs, data):
    from unittest.mock import Mock

    import voluptuous as vol

    _, catalog, _ = catalogs
    hass.services.async_register(
        "light",
        "turn_off",
        Mock(),
        schema=vol.Schema(
            {
                vol.Required("level"): int,
                vol.Optional("extra"): str,
                vol.Optional("entity_id"): str,
            }
        ),
    )
    workflow = await candidate(catalog)
    workflow["steps"][0]["data"] = data
    result = await WorkflowValidator(hass, catalog).async_validate(
        workflow, mode="create"
    )
    assert result.status == "invalid"


async def test_valid_service_template_and_nested_static_values(hass, catalogs):
    from unittest.mock import Mock

    import voluptuous as vol

    _, catalog, _ = catalogs
    hass.services.async_register(
        "light",
        "turn_off",
        Mock(),
        schema=vol.Schema(
            {
                vol.Optional("level"): int,
                vol.Optional("items"): [{"x": int}],
                vol.Optional("entity_id"): str,
            }
        ),
    )
    data = await candidate(catalog)
    data["steps"][0]["data"] = {"level": "{{ value }}", "items": [{"x": 1}]}
    assert (
        await WorkflowValidator(hass, catalog).async_validate(data, mode="create")
    ).status == "ready"
    data["steps"][0]["data"] = {"items": [{"x": 1}]}
    assert (
        await WorkflowValidator(hass, catalog).async_validate(data, mode="create")
    ).status == "ready"


async def test_unsupported_postcondition_never_ready(hass, catalogs):
    _, catalog, _ = catalogs
    data = await candidate(catalog)
    data["capability_bindings"][0]["verification"] = {"mode": "made_up"}
    result = await WorkflowValidator(hass, catalog).async_validate(data, mode="create")
    assert result.status == "blocked"
    assert "postcondition_unqualified" in [issue.code for issue in result.issues]


async def test_external_arguments_require_authoritative_validation(hass):
    from dataclasses import replace

    import voluptuous as vol
    from custom_components.tivoo.workflows.catalog import (
        BindingRecord,
        ExecutorPolicy,
        RuntimeBindingCatalog,
        RuntimeExecutorManifest,
    )

    record = BindingRecord(
        "connector:read",
        "read",
        "connector",
        "Read",
        "connector.read",
        "1",
        {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]},
    )

    async def lookup(key):
        return record

    executors = RuntimeExecutorManifest(
        [
            *manifest()._records.values(),
            replace(manifest().get("HA-SCRIPT-07"), capability_id="connector.read"),
        ],
        policies={
            "connector.read": ExecutorPolicy(
                kinds=("connector",), side_effect_classes=("read_only",)
            )
        },
    )
    bindings = RuntimeBindingCatalog(hass, sources={"connector": lookup})
    catalog = CapabilityCatalog(executors, bindings)
    data = _workflow().as_dict()
    data["steps"] = [
        {
            "step_id": "read",
            "type": "connector_call",
            "capability_binding_id": "c",
            "args": {"x": []},
        }
    ]
    data["capability_bindings"] = [
        {
            "binding_id": "c",
            "capability_id": record.capability_id,
            "capability_revision": "1",
            "kind": "connector",
            "executor_id": record.executor_id,
            "binding_key": record.binding_key,
            "input_schema_hash": record.input_schema_hash,
            "output_schema_hash": None,
            "credential_refs": [],
            "side_effect_class": "read_only",
            "verification": None,
            "bound_at": "2026-12-01T00:00:00Z",
        }
    ]
    validator = WorkflowValidator(hass, catalog)
    assert (await validator.async_validate(data, mode="create")).status == "blocked"
    record = replace(record, input_validator=vol.Schema({vol.Required("x"): int}))
    assert (await validator.async_validate(data, mode="create")).status == "invalid"
    data["steps"][0]["args"] = {"x": 1}
    assert (await validator.async_validate(data, mode="create")).status == "ready"
    bindings.async_close()
