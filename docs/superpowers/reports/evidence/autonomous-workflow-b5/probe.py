"""B5 isolated Script smoke; no production HA/config/entity/service access."""

import asyncio
import hashlib
import importlib.metadata
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from b5_workflows.catalog import ExecutorPolicy, RuntimeExecutorManifest
from b5_workflows.compiler import (
    WorkflowLeafActionExecutor,
    WorkflowScriptBridge,
    WorkflowScriptCompiler,
)
from b5_workflows.models import (
    CapabilityBindingV1,
    QualificationRecord,
    WorkflowDefinitionV1,
)
from baseline import _build_hass
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.script import Script

ROOT = Path(__file__).parent


async def main():
    with tempfile.TemporaryDirectory(prefix="tivoo-b5-ha-") as config:
        hass = await _build_hass(config)
        bridge = WorkflowScriptBridge(hass, WorkflowLeafActionExecutor(hass))
        bridge.async_register()
        records = [
            QualificationRecord.from_dict(r)
            for r in json.loads((ROOT / "qualification.json").read_text())["runtime"]
        ]
        version = importlib.metadata.version("homeassistant")
        assert all(
            r.version == version
            for r in records
            if r.capability_id.startswith("HA-SCRIPT-")
        )
        manifest = RuntimeExecutorManifest(
            records,
            policies={"HA-SCRIPT-08": ExecutorPolicy(("ha_state",), ("read_only",))},
        )
        binding = CapabilityBindingV1(
            "state",
            "ha_state:probe.b5",
            "1",
            "ha_state",
            "HA-SCRIPT-08",
            "probe.b5",
            "test",
            None,
            (),
            "read_only",
            None,
            "2026-12-01T00:00:00Z",
        )
        compiler = WorkflowScriptCompiler(hass)
        events = []
        samples = []

        async def observe(ctx, sid, phase):
            events.append((sid, phase))

        def definition(steps):
            data = json.loads((ROOT / "definition.json").read_text())
            data["steps"] = steps
            data["capability_bindings"] = [binding.as_dict()]
            return WorkflowDefinitionV1.from_dict(data)

        async def run(name, steps, cancel=False):
            source = definition(steps)
            compiled = compiler.compile(source, {"state": binding}, manifest)
            assert (
                compiled.compiled_definition_hash
                == compiler.compile(
                    source, {"state": binding}, manifest
                ).compiled_definition_hash
            )
            context = Context()
            script = Script(
                hass,
                await compiler.async_validate(compiled),
                "B5 " + name,
                "tivoo",
                top_level=True,
            )
            before = len(events)
            try:
                with bridge.owner_scope(source, context, {}, observe) as token:
                    if cancel:
                        task = asyncio.create_task(
                            script.async_run({"tivoo_run": token}, context=context)
                        )
                        for _ in range(200):
                            await asyncio.sleep(0.001)
                            if any(
                                sid == "pause" and phase == "start"
                                for sid, phase in events[before:]
                            ):
                                break
                        assert script.is_running
                        await script.async_stop()
                        result = await task
                        assert not any(sid == "bad" for sid, phase in events[before:])
                    else:
                        result = await script.async_run(
                            {"tivoo_run": token}, context=context
                        )
                samples.append(
                    {
                        "name": name,
                        "status": "pass",
                        "hash": compiled.compiled_definition_hash,
                        "response": result.service_response if result else None,
                        "events": events[before:],
                    }
                )
                return result
            finally:
                await script.async_unload()

        try:
            hass.states.async_set("probe.b5", "on", {"level": 7})
            result = await run(
                "native-read-choose-repeat-wait-parallel",
                [
                    {"step_id": "vars", "type": "set_variable", "values": {"total": 0}},
                    {
                        "step_id": "read",
                        "type": "read_state",
                        "entity_binding_id": "state",
                        "attribute": "level",
                        "result_var": "state_value",
                    },
                    {
                        "step_id": "choose",
                        "type": "choose",
                        "choices": [
                            {
                                "condition": "{{ state_value.value == 7 }}",
                                "steps": [
                                    {
                                        "step_id": "repeat",
                                        "type": "repeat",
                                        "mode": "count",
                                        "count": "{{ 3 }}",
                                        "body": [
                                            {
                                                "step_id": "add",
                                                "type": "set_variable",
                                                "values": {"total": "{{ total + 1 }}"},
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                        "default_steps": [],
                    },
                    {
                        "step_id": "wait",
                        "type": "wait_state",
                        "entity_binding_id": "state",
                        "to": "on",
                        "timeout_seconds": 1,
                        "continue_on_timeout": False,
                    },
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
                    {
                        "step_id": "return",
                        "type": "return",
                        "values": {
                            "total": "{{ total }}",
                            "read": "{{ state_value.value }}",
                        },
                    },
                ],
            )
            assert result.service_response == {"total": 3, "read": 7}
            for mode, fields in [
                ("for_each", {"items": "{{ [1,2] }}"}),
                ("while", {"condition": "{{ true }}", "max_iterations": 2}),
                ("until", {"condition": "{{ false }}", "max_iterations": 2}),
            ]:
                result = await run(
                    "bounded-" + mode,
                    [
                        {
                            "step_id": "vars",
                            "type": "set_variable",
                            "values": {"total": 0},
                        },
                        {
                            "step_id": "loop",
                            "type": "repeat",
                            "mode": mode,
                            **fields,
                            "body": [
                                {
                                    "step_id": "add",
                                    "type": "set_variable",
                                    "values": {"total": "{{ total+1 }}"},
                                }
                            ],
                        },
                        {
                            "step_id": "return",
                            "type": "return",
                            "values": {"total": "{{ total }}"},
                        },
                    ],
                )
                assert result.service_response == {"total": 2}
            result = await run(
                "until-overwritten-native-repeat-variable",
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
                                "values": {
                                    "repeat": {"index": 0},
                                    "total": "{{ total+1 }}",
                                },
                            }
                        ],
                    },
                    {
                        "step_id": "return",
                        "type": "return",
                        "values": {"total": "{{ total }}"},
                    },
                ],
            )
            assert result.service_response == {"total": 1}
            await run(
                "cancel-native-wait",
                [
                    {
                        "step_id": "pause",
                        "type": "wait_template",
                        "template": "{{ false }}",
                        "timeout_seconds": 60,
                        "continue_on_timeout": False,
                    },
                    {"step_id": "bad", "type": "return", "values": {"bad": True}},
                ],
                cancel=True,
            )
            try:
                await run(
                    "reject-over-limit",
                    [
                        {
                            "step_id": "bound",
                            "type": "repeat",
                            "mode": "count",
                            "count": "{{ 101 }}",
                            "body": [],
                        }
                    ],
                )
                raise AssertionError("over-limit accepted")
            except HomeAssistantError as err:
                assert str(err) == "runtime_bound_exceeded"
                samples.append(
                    {
                        "name": "reject-over-limit",
                        "status": "pass",
                        "error_code": str(err),
                    }
                )
            payload = {
                "batch": "B5",
                "tested_at": datetime.now(UTC).isoformat(),
                "ha_core": version,
                "isolation": "separate in-process HA inside NAS image; temporary config; probe.b5 only; no production HA changes",
                "compiler_sha256": hashlib.sha256(
                    (ROOT / "b5_workflows/compiler.py").read_bytes()
                ).hexdigest(),
                "samples": samples,
                "status": "pass",
            }
            (ROOT / "result.json").write_text(json.dumps(payload, indent=2))
            print(json.dumps(payload, indent=2))
        finally:
            bridge.async_close()
            await hass.async_stop()


asyncio.run(main())
