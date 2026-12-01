"""B5: generated native HA scripts preserve IR behavior and qualification."""

from dataclasses import replace

import pytest
from custom_components.tivoo.workflows.compiler import (
    WorkflowCompileError,
    WorkflowScriptCompiler,
)
from custom_components.tivoo.workflows.models import WorkflowDefinitionV1
from test_workflow_catalog import manifest as base_manifest
from test_workflow_persistence import _workflow


def manifest(status="verified"):
    from custom_components.tivoo.workflows.catalog import RuntimeExecutorManifest

    original = base_manifest(status)
    return RuntimeExecutorManifest(
        [
            *original._records.values(),
            replace(original.get("HA-SCRIPT-01"), capability_id="HA-SCRIPT-09"),
        ],
        policies=original._policies,
    )


@pytest.fixture(autouse=True)
def instrumentation(hass):
    # Compiler tests collect hooks through a real HA service. Owner admission is
    # tested separately with the production bridge.
    calls = []

    async def record(call):
        calls.append(
            {**call.data, "step_id": bytes.fromhex(call.data["step_id"][2:]).decode()}
        )
        if call.data["phase"] == "bound_error":
            raise WorkflowCompileError("runtime_bound_exceeded")

    hass.services.async_register("tivoo", "workflow_step", record)
    yield calls
    hass.services.async_remove("tivoo", "workflow_step")


def definition(steps):
    data = _workflow().as_dict()
    data["steps"] = steps
    return WorkflowDefinitionV1.from_dict(data)


def compile_steps(hass, steps):
    return WorkflowScriptCompiler(hass).compile(definition(steps), {}, manifest())


async def execute(hass, compiled, variables=None):
    from homeassistant.core import Context
    from homeassistant.helpers.script import Script

    sequence = await WorkflowScriptCompiler(hass).async_validate(compiled)
    script = Script(hass, sequence, "B5", "tivoo", top_level=True)
    try:
        return await script.async_run(
            {"tivoo_run": "test", **(variables or {})}, context=Context()
        )
    finally:
        await script.async_unload()


async def test_deterministic_hash_covers_definition_binding_manifest(hass):
    compiler = WorkflowScriptCompiler(hass)
    source = _workflow()
    first = compiler.compile(source, {}, manifest())
    second = compiler.compile(source, {}, manifest())
    assert first.sequence == second.sequence
    assert first.compiled_definition_hash == second.compiled_definition_hash
    assert (
        compiler.compile(
            replace(source, revision=2), {}, manifest()
        ).compiled_definition_hash
        != first.compiled_definition_hash
    )
    assert first.step_mapping["return_result"]
    assert first.instrumentation_plan


async def test_variables_choose_condition_return_native_execution(hass):
    compiled = compile_steps(
        hass,
        [
            {"step_id": "vars", "type": "set_variable", "values": {"x": 3}},
            {
                "step_id": "choice",
                "type": "choose",
                "choices": [
                    {
                        "condition": "{{ x == 3 }}",
                        "steps": [
                            {
                                "step_id": "calc",
                                "type": "template",
                                "template": "{{ x * 7 }}",
                                "result_var": "answer",
                            }
                        ],
                    }
                ],
                "default_steps": [],
            },
            {"step_id": "check", "type": "condition", "template": "{{ answer == 21 }}"},
            {"step_id": "done", "type": "return", "values": {"answer": "{{ answer }}"}},
        ],
    )
    result = await execute(hass, compiled)
    assert result.service_response == {"answer": 21}


@pytest.mark.parametrize(
    ("mode", "fields"),
    [
        ("count", {"count": 3}),
        ("for_each", {"items": [1, 2, 3]}),
        ("while", {"condition": "{{ true }}", "max_iterations": 3}),
        ("until", {"condition": "{{ false }}", "max_iterations": 3}),
    ],
)
async def test_bounded_native_repeat(hass, mode, fields):
    compiled = compile_steps(
        hass,
        [
            {"step_id": "vars", "type": "set_variable", "values": {"total": 0}},
            {
                "step_id": "loop",
                "type": "repeat",
                "mode": mode,
                **fields,
                "body": [
                    {
                        "step_id": "add",
                        "type": "set_variable",
                        "values": {"total": "{{ total + 1 }}"},
                    }
                ],
            },
            {"step_id": "done", "type": "return", "values": {"total": "{{ total }}"}},
        ],
    )
    assert (await execute(hass, compiled)).service_response == {"total": 3}


@pytest.mark.parametrize(
    "step",
    [
        {"type": "delay", "seconds": "{{ 86401 }}"},
        {"type": "delay", "seconds": "{{ -1 }}"},
        {"type": "repeat", "mode": "count", "count": "{{ 101 }}", "body": []},
        {"type": "repeat", "mode": "count", "count": "{{ -1 }}", "body": []},
        {
            "type": "repeat",
            "mode": "for_each",
            "items": "{{ range(101) | list }}",
            "body": [],
        },
    ],
)
async def test_dynamic_bounds_fail_instead_of_clamp_or_execute(hass, step):
    from homeassistant.exceptions import HomeAssistantError

    compiled = compile_steps(hass, [{"step_id": "bad", **step}])
    with pytest.raises(HomeAssistantError):
        await execute(hass, compiled)


@pytest.mark.parametrize(
    "step",
    [
        {"type": "delay", "seconds": 60},
        {
            "type": "wait_template",
            "template": "{{ false }}",
            "timeout_seconds": 60,
            "continue_on_timeout": False,
        },
    ],
)
async def test_native_wait_cancel_never_runs_following_action(
    hass, step, instrumentation
):
    import asyncio

    from homeassistant.core import Context
    from homeassistant.helpers.script import Script

    compiled = compile_steps(
        hass,
        [
            {"step_id": "wait", **step},
            {"step_id": "done", "type": "return", "values": {"bad": True}},
        ],
    )
    script = Script(
        hass,
        await WorkflowScriptCompiler(hass).async_validate(compiled),
        "B5 cancel",
        "tivoo",
        top_level=True,
    )
    task = asyncio.create_task(
        script.async_run({"tivoo_run": "test"}, context=Context())
    )
    await hass.async_block_till_done()
    assert script.is_running
    await script.async_stop()
    assert (await task).service_response is None
    assert all(call["step_id"] != "done" for call in instrumentation)
    assert not script.is_running
    await script.async_unload()


@pytest.mark.parametrize(
    "step",
    [
        {"type": "return", "values": {}},
        {"type": "repeat", "mode": "count", "count": 1, "body": []},
        {
            "type": "wait_template",
            "template": "{{ true }}",
            "timeout_seconds": 1,
            "continue_on_timeout": True,
        },
    ],
)
async def test_unverified_manifest_never_compiles(hass, step):
    with pytest.raises(WorkflowCompileError) as exc:
        WorkflowScriptCompiler(hass).compile(
            definition([{"step_id": "x", **step}]), {}, manifest("unverified")
        )
    assert exc.value.code == "qualification_unavailable"


async def test_native_parallel_and_wait_timeout(hass):
    compiled = compile_steps(
        hass,
        [
            {
                "step_id": "parallel",
                "type": "parallel",
                "branches": [
                    [{"step_id": "a", "type": "delay", "seconds": 0}],
                    [
                        {
                            "step_id": "b",
                            "type": "wait_template",
                            "template": "{{ true }}",
                            "timeout_seconds": 1,
                            "continue_on_timeout": False,
                        }
                    ],
                ],
            },
            {"step_id": "done", "type": "return", "values": {"ok": True}},
        ],
    )
    assert (await execute(hass, compiled)).service_response == {"ok": True}


async def test_mapping_addresses_nested_native_actions_and_return_hook(hass):
    compiled = compile_steps(
        hass,
        [
            {
                "step_id": "outer",
                "type": "repeat",
                "mode": "count",
                "count": 1,
                "body": [{"step_id": "inner", "type": "delay", "seconds": 0}],
            },
            {"step_id": "done", "type": "return", "values": {}},
        ],
    )

    def lookup(path):
        node = {"sequence": compiled.sequence}
        for part in path.split("/"):
            node = node[int(part)] if isinstance(node, list) else node[part]
        return node

    for sid, paths in compiled.step_mapping.items():
        assert bytes.fromhex(lookup(paths[0])["data"]["step_id"][2:]).decode() == sid
        assert lookup(paths[0])["data"]["phase"] == "start"
    for item in compiled.instrumentation_plan:
        assert lookup(item["end"])["data"]["phase"] == "end"


async def test_wait_state_attribute_and_condition_false_stop_current_sequence(
    hass, instrumentation
):
    from test_workflow_script_bridge import source

    workflow = await source(hass)
    data = workflow.as_dict()
    data["steps"] = [
        {
            "step_id": "wait",
            "type": "wait_state",
            "entity_binding_id": "target",
            "attribute": "level",
            "to": None,
            "timeout_seconds": 1,
            "continue_on_timeout": False,
        },
        {"step_id": "false", "type": "condition", "template": "{{ false }}"},
        {"step_id": "bad", "type": "return", "values": {"bad": True}},
    ]
    compiler = WorkflowScriptCompiler(hass)
    compiled = compiler.compile(
        WorkflowDefinitionV1.from_dict(data),
        {b.binding_id: b for b in workflow.capability_bindings},
        manifest(),
    )
    assert (await execute(hass, compiled)).service_response is None
    assert any(item["step_id"] == "false" for item in instrumentation)
    assert not any(item["step_id"] == "bad" for item in instrumentation)


async def test_missing_unknown_leaf_executor_and_manifest_revision(hass):
    from custom_components.tivoo.workflows.catalog import RuntimeExecutorManifest
    from test_workflow_script_bridge import source

    workflow = await source(hass)
    compiler = WorkflowScriptCompiler(hass)
    bindings = {b.binding_id: b for b in workflow.capability_bindings}
    normal = manifest()
    original = compiler.compile(workflow, bindings, normal)
    changed = RuntimeExecutorManifest(
        [
            replace(record, version="2")
            if record.capability_id == "HA-SCRIPT-08"
            else record
            for record in normal._records.values()
        ],
        policies=normal._policies,
    )
    assert (
        compiler.compile(workflow, bindings, changed).compiled_definition_hash
        != original.compiled_definition_hash
    )
    broken = replace(
        workflow,
        capability_bindings=tuple(
            replace(b, executor_id="invented") if b.binding_id == "target" else b
            for b in workflow.capability_bindings
        ),
    )
    with pytest.raises(WorkflowCompileError, match="qualification_unavailable"):
        compiler.compile(
            broken, {b.binding_id: b for b in broken.capability_bindings}, normal
        )


async def test_until_bound_cannot_be_overwritten_by_user_repeat_variable(hass):
    compiled = compile_steps(
        hass,
        [
            {
                "step_id": "vars",
                "type": "set_variable",
                "values": {"total": 0, "repeat": {}},
            },
            {
                "step_id": "loop",
                "type": "repeat",
                "mode": "until",
                "max_iterations": 1,
                "condition": "{{ total >= 2 }}",
                "body": [
                    {
                        "step_id": "overwrite",
                        "type": "set_variable",
                        "values": {"repeat": {"index": 0}, "total": "{{ total+1 }}"},
                    }
                ],
            },
            {"step_id": "done", "type": "return", "values": {"total": "{{ total }}"}},
        ],
    )
    assert (await execute(hass, compiled)).service_response == {"total": 1}


async def test_tuple_items_normalize_before_native_for_each(hass):
    compiled = compile_steps(
        hass,
        [
            {"step_id": "vars", "type": "set_variable", "values": {"total": 0}},
            {
                "step_id": "loop",
                "type": "repeat",
                "mode": "for_each",
                "items": "{{ (1,2) }}",
                "body": [
                    {
                        "step_id": "add",
                        "type": "set_variable",
                        "values": {"total": "{{ total+1 }}"},
                    }
                ],
            },
            {"step_id": "done", "type": "return", "values": {"total": "{{ total }}"}},
        ],
    )
    assert (await execute(hass, compiled)).service_response == {"total": 2}


@pytest.mark.parametrize(
    "step",
    [
        {
            "type": "template",
            "template": "{{ 1 }}",
            "result_var": "x",
            "continue_on_error": True,
        },
        {
            "type": "repeat",
            "mode": "count",
            "count": 1,
            "body": [],
            "continue_on_error": True,
        },
        {
            "type": "choose",
            "choices": [{"condition": "{{ true }}", "steps": []}],
            "continue_on_error": True,
        },
        {"type": "delay", "seconds": 0, "timeout_seconds": 1},
        {
            "type": "repeat",
            "mode": "count",
            "count": 1,
            "body": [],
            "timeout_seconds": 1,
        },
    ],
)
async def test_unqualified_error_continuation_and_inapplicable_timeout_fail_closed(
    hass, step
):
    with pytest.raises(WorkflowCompileError, match="qualification_unavailable"):
        compile_steps(hass, [{"step_id": "unsupported", **step}])


@pytest.mark.parametrize(
    "step",
    [
        {"type": "delay", "seconds": 0},
        {"type": "return", "values": {}},
    ],
)
async def test_generated_variables_and_guards_require_script03(hass, step):
    from custom_components.tivoo.workflows.catalog import RuntimeExecutorManifest
    from custom_components.tivoo.workflows.models import QualificationStatus

    original = manifest()
    narrowed = RuntimeExecutorManifest(
        [
            replace(record, status=QualificationStatus.UNAVAILABLE)
            if record.capability_id == "HA-SCRIPT-03"
            else record
            for record in original._records.values()
        ],
        policies=original._policies,
    )
    with pytest.raises(WorkflowCompileError, match="qualification_unavailable"):
        WorkflowScriptCompiler(hass).compile(
            definition([{"step_id": "x", **step}]), {}, narrowed
        )


async def test_response_only_service_fails_before_ready(hass):
    from homeassistant.core import SupportsResponse
    from test_workflow_script_bridge import source

    async def response(call):
        return {"ok": True}

    hass.services.async_register(
        "probe", "only", response, supports_response=SupportsResponse.ONLY
    )
    workflow = await source(hass)
    data = workflow.as_dict()
    data["capability_bindings"][0]["binding_key"] = "probe.only"
    data["steps"] = [
        {
            "step_id": "only",
            "type": "ha_service",
            "service_binding_id": "svc",
            "target_binding_ids": [],
            "data": {},
        }
    ]
    workflow = WorkflowDefinitionV1.from_dict(data)
    compiler = WorkflowScriptCompiler(hass)
    compiled = compiler.compile(
        workflow, {b.binding_id: b for b in workflow.capability_bindings}, manifest()
    )
    with pytest.raises(WorkflowCompileError, match="qualification_unavailable"):
        await compiler.async_validate(compiled)


@pytest.mark.parametrize("service", ["tivoo.workflow_leaf", "tivoo.workflow_step"])
async def test_native_service_cannot_enter_internal_bridge(hass, service):
    from test_workflow_script_bridge import source

    workflow = await source(hass)
    data = workflow.as_dict()
    data["capability_bindings"][0]["binding_key"] = service
    data["steps"] = [
        {
            "step_id": "call",
            "type": "ha_service",
            "service_binding_id": "svc",
            "target_binding_ids": [],
            "data": {},
        }
    ]
    workflow = WorkflowDefinitionV1.from_dict(data)
    with pytest.raises(WorkflowCompileError, match="reserved_service"):
        WorkflowScriptCompiler(hass).compile(
            workflow,
            {b.binding_id: b for b in workflow.capability_bindings},
            manifest(),
        )


async def test_native_service_renders_then_ha_validates_actual_payload(hass):
    import voluptuous as vol
    from homeassistant.exceptions import HomeAssistantError
    from test_workflow_script_bridge import source

    calls = []

    async def capture(call):
        calls.append(dict(call.data))

    hass.services.async_register(
        "probe",
        "capture",
        capture,
        schema=vol.Schema(
            {vol.Required("level"): int, vol.Optional("entity_id"): [str]}
        ),
    )
    workflow = await source(hass)
    data = workflow.as_dict()
    data["capability_bindings"][0]["binding_key"] = "probe.capture"
    data["steps"] = [
        {
            "step_id": "call",
            "type": "ha_service",
            "service_binding_id": "svc",
            "target_binding_ids": ["target"],
            "data": {"level": "{{ 6*7 }}"},
        },
        {"step_id": "return", "type": "return", "values": {"ok": True}},
    ]
    compiler = WorkflowScriptCompiler(hass)

    def compile_current():
        workflow = WorkflowDefinitionV1.from_dict(data)
        return compiler.compile(
            workflow,
            {b.binding_id: b for b in workflow.capability_bindings},
            manifest(),
        )

    assert (await execute(hass, compile_current())).service_response == {"ok": True}
    assert calls == [{"level": 42, "entity_id": ["light.study"]}]
    data["steps"][0]["data"]["level"] = "{{ 'bad' }}"
    with pytest.raises((vol.Invalid, HomeAssistantError)):
        await execute(hass, compile_current())
    assert len(calls) == 1


async def test_wait_state_requires_generated_variable_qualification(hass):
    from custom_components.tivoo.workflows.catalog import RuntimeExecutorManifest
    from custom_components.tivoo.workflows.models import QualificationStatus
    from test_workflow_script_bridge import source

    workflow = await source(hass)
    data = workflow.as_dict()
    data["steps"] = [
        {
            "step_id": "wait",
            "type": "wait_state",
            "entity_binding_id": "target",
            "to": "on",
            "timeout_seconds": 1,
            "continue_on_timeout": True,
        }
    ]
    workflow = WorkflowDefinitionV1.from_dict(data)
    original = manifest()
    narrowed = RuntimeExecutorManifest(
        [
            replace(record, status=QualificationStatus.UNAVAILABLE)
            if record.capability_id == "HA-SCRIPT-03"
            else record
            for record in original._records.values()
        ],
        policies=original._policies,
    )
    with pytest.raises(WorkflowCompileError, match="qualification_unavailable"):
        WorkflowScriptCompiler(hass).compile(
            workflow, {b.binding_id: b for b in workflow.capability_bindings}, narrowed
        )
