"""B5: real HA response-variable bridge is scoped to a live Script owner."""

import pytest
from custom_components.tivoo.workflows.compiler import (
    WorkflowLeafActionExecutor,
    WorkflowScriptBridge,
    WorkflowScriptCompiler,
)
from custom_components.tivoo.workflows.models import WorkflowDefinitionV1
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from test_workflow_catalog import make_catalogs
from test_workflow_compiler import manifest
from test_workflow_validation import candidate


async def source(hass):
    bindings, catalog, _ = make_catalogs(hass)
    data = await candidate(catalog)
    data["steps"] = [
        {
            "step_id": "read",
            "type": "read_state",
            "entity_binding_id": "target",
            "result_var": "observed",
        },
        {
            "step_id": "return",
            "type": "return",
            "values": {"state": "{{ observed.value }}"},
        },
    ]
    bindings.async_close()
    return WorkflowDefinitionV1.from_dict(data)


async def run(hass, bridge, definition):
    from homeassistant.helpers.script import Script

    compiler = WorkflowScriptCompiler(hass)
    compiled = compiler.compile(
        definition,
        {b.binding_id: b for b in definition.capability_bindings},
        manifest(),
    )
    events = []

    async def observe(run_context, step_id, phase):
        events.append((step_id, phase))

    context = Context()
    script = Script(
        hass,
        await compiler.async_validate(compiled),
        "B5 bridge",
        "tivoo",
        top_level=True,
    )
    try:
        with bridge.owner_scope(
            definition, context, {"run_id": "test"}, observe
        ) as token:
            result = await script.async_run({"tivoo_run": token}, context=context)
        return result, events, compiled
    finally:
        await script.async_unload()


async def test_read_state_structured_response_and_stable_hooks(hass):
    definition = await source(hass)
    bridge = WorkflowScriptBridge(hass, WorkflowLeafActionExecutor(hass))
    bridge.async_register()
    try:
        result, events, compiled = await run(hass, bridge, definition)
        assert result.service_response == {"state": "on"}
        assert events == [
            ("read", "start"),
            ("read", "end"),
            ("return", "start"),
            ("return", "end"),
        ]
        assert compiled.response_mapping == {"read": "observed"}
    finally:
        bridge.async_close()


async def test_unknown_retired_and_foreign_context_cannot_execute_leaf(hass):
    bridge = WorkflowScriptBridge(hass, WorkflowLeafActionExecutor(hass))
    bridge.async_register()
    definition = await source(hass)
    context = Context()

    async def observe(*args):
        pass

    async def call(token, ctx, sid="read"):
        return await hass.services.async_call(
            "tivoo",
            "workflow_leaf",
            {"owner": token, "step_id": "s_" + sid.encode().hex(), "args": {}},
            blocking=True,
            return_response=True,
            context=ctx,
        )

    try:
        with pytest.raises(HomeAssistantError, match="run_owner_unavailable"):
            await call("unknown", context)
        with bridge.owner_scope(definition, context, {}, observe) as token:
            with pytest.raises(HomeAssistantError, match="run_owner_unavailable"):
                await call(token, Context())
            with pytest.raises(HomeAssistantError, match="step_unavailable"):
                await call(token, context, "unknown")
            with pytest.raises(HomeAssistantError, match="leaf_type_invalid"):
                await call(token, context, "return")
        with pytest.raises(HomeAssistantError, match="run_owner_unavailable"):
            await call(token, context)
    finally:
        bridge.async_close()


async def test_missing_leaf_implementation_does_not_fake_external_result(hass):
    executor = WorkflowLeafActionExecutor(hass)
    with pytest.raises(HomeAssistantError, match="qualification_unavailable"):
        await executor.async_execute({}, "announce", None, {"message": "hello"})


async def test_runtime_exposes_compiler_without_admitting_runs(hass, tmp_path):
    from custom_components.tivoo.workflows.runtime import WorkflowRuntime

    hass.config.config_dir = str(tmp_path)
    runtime = WorkflowRuntime(hass)
    await runtime.async_start()
    try:
        assert runtime.compiler is not None
        assert runtime.component_status["compiler"] == "available"
        assert runtime.component_status["runner"] == "unavailable"
        assert not hass.services.has_service("tivoo", "workflow_leaf")
    finally:
        await runtime.async_close()


@pytest.mark.parametrize(
    ("kind", "step_type"),
    [
        ("connector", "connector_call"),
        ("code_asset", "code_asset"),
        ("subworkflow", "subworkflow"),
    ],
)
async def test_external_leaf_mapping_uses_pinned_binding_and_structured_response(
    hass, kind, step_type
):
    from dataclasses import replace

    from custom_components.tivoo.workflows.catalog import (
        ExecutorPolicy,
        RuntimeExecutorManifest,
    )
    from custom_components.tivoo.workflows.models import CapabilityBindingV1
    from homeassistant.helpers.script import Script
    from test_workflow_persistence import _workflow

    binding = CapabilityBindingV1(
        "leaf",
        f"{kind}:test@7",
        "7",
        kind,
        "test.executor",
        "test@7",
        "schema",
        None,
        (),
        "read_only",
        None,
        "2026-12-01T00:00:00Z",
    )
    data = _workflow().as_dict()
    data["capability_bindings"] = [binding.as_dict()]
    data["steps"] = [
        {
            "step_id": "leaf",
            "type": step_type,
            "capability_binding_id": "leaf",
            "args": {"x": "{{ 6 * 7 }}"},
            "result_var": "out",
        },
        {
            "step_id": "return",
            "type": "return",
            "values": {"answer": "{{ out.answer }}"},
        },
    ]
    definition = WorkflowDefinitionV1.from_dict(data)
    original = manifest()
    qualified = RuntimeExecutorManifest(
        [
            *original._records.values(),
            replace(original.get("HA-SCRIPT-01"), capability_id="test.executor"),
        ],
        policies={
            **original._policies,
            "test.executor": ExecutorPolicy((kind,), ("read_only",)),
        },
    )
    received = []

    async def leaf(context, sid, pinned, args):
        received.append((sid, pinned.binding_key, args))
        return {"answer": args["x"]}

    async def observe(*args):
        pass

    compiler = WorkflowScriptCompiler(hass)
    compiled = compiler.compile(definition, {"leaf": binding}, qualified)
    bridge = WorkflowScriptBridge(hass, WorkflowLeafActionExecutor(hass, {kind: leaf}))
    bridge.async_register()
    context = Context()
    script = Script(
        hass,
        await compiler.async_validate(compiled),
        "B5 external fixture",
        "tivoo",
        top_level=True,
    )
    try:
        with bridge.owner_scope(definition, context, {}, observe) as token:
            result = await script.async_run({"tivoo_run": token}, context=context)
        assert result.service_response == {"answer": 42}
        assert received == [("leaf", "test@7", {"x": 42})]
        assert compiled.response_mapping == {"leaf": "out"}
    finally:
        await script.async_unload()
        bridge.async_close()


async def test_real_bridge_bound_failure_propagates_without_following_return(hass):
    from test_workflow_compiler import definition

    workflow = definition(
        [
            {"step_id": "bound", "type": "delay", "seconds": "{{ 90000 }}"},
            {"step_id": "bad", "type": "return", "values": {"bad": True}},
        ]
    )
    bridge = WorkflowScriptBridge(hass, WorkflowLeafActionExecutor(hass))
    bridge.async_register()
    try:
        with pytest.raises(HomeAssistantError, match="runtime_bound_exceeded"):
            await run(hass, bridge, workflow)
    finally:
        bridge.async_close()


async def test_read_attribute_and_missing_entity_fail_truthfully(hass):
    from dataclasses import replace

    definition = await source(hass)
    binding = next(
        b for b in definition.capability_bindings if b.binding_id == "target"
    )
    executor = WorkflowLeafActionExecutor(hass)
    hass.states.async_set("light.study", "on", {"level": 42})
    assert await executor.async_execute(
        {}, "read", binding, {"attribute": "level"}
    ) == {"value": 42}
    with pytest.raises(HomeAssistantError, match="binding_missing"):
        await executor.async_execute(
            {}, "read", replace(binding, binding_key="light.absent"), {}
        )


async def test_step_ids_remain_opaque_through_native_template_rendering(hass):
    definition = await source(hass)
    data = definition.as_dict()
    data["steps"][0]["step_id"] = "{{ 'return' }}"
    data["steps"][1]["step_id"] = "123"
    workflow = WorkflowDefinitionV1.from_dict(data)
    bridge = WorkflowScriptBridge(hass, WorkflowLeafActionExecutor(hass))
    bridge.async_register()
    try:
        result, events, _ = await run(hass, bridge, workflow)
        assert result.service_response == {"state": "on"}
        assert events == [
            ("{{ 'return' }}", "start"),
            ("{{ 'return' }}", "end"),
            ("123", "start"),
            ("123", "end"),
        ]
    finally:
        bridge.async_close()
