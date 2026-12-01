"""Deterministic IR → native HA Script; no Python control-flow interpreter.

Consumes B4-validated definitions and resolved immutable bindings. Compilation
alone neither admits a run nor publishes a Registry definition. The caller must
validate actions via ``async_validate`` before treating this product as ready.
B0 HA-SCRIPT-08 qualifies service response_variable; 09 qualifies explicit hooks.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.script import async_validate_actions_config

from .catalog import RuntimeExecutorManifest, schema_hash
from .models import CapabilityBindingV1, StepSpecV1, WorkflowDefinitionV1, _thaw_json

BRIDGE_SERVICE = "workflow_leaf"
HOOK_SERVICE = "workflow_step"
DOMAIN = "tivoo"


def _transport_step_id(step_id: str) -> str:
    """Keep identity out of HA's user-template/native-number parser."""
    return "s_" + step_id.encode("utf-8").hex()


class WorkflowCompileError(HomeAssistantError):
    """Stable closed-failure code, without user/provider payloads."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class CompiledWorkflow:
    sequence: list[dict[str, Any]]
    step_mapping: Mapping[str, tuple[str, ...]]
    response_mapping: Mapping[str, str]
    instrumentation_plan: tuple[Mapping[str, Any], ...]
    compiled_definition_hash: str


_GATES = {
    "ha_service": ("HA-SCRIPT-07",),
    "read_state": ("HA-SCRIPT-08",),
    "set_variable": ("HA-SCRIPT-03",),
    "template": ("HA-SCRIPT-03",),
    "condition": ("HA-SCRIPT-03",),
    "choose": ("HA-SCRIPT-03",),
    "delay": ("HA-SCRIPT-02", "HA-SCRIPT-03", "HA-SCRIPT-04", "HA-SCRIPT-07"),
    "wait_state": ("HA-SCRIPT-02", "HA-SCRIPT-03", "HA-SCRIPT-04"),
    "wait_template": ("HA-SCRIPT-02", "HA-SCRIPT-04"),
    "repeat": ("HA-SCRIPT-03", "HA-SCRIPT-05", "HA-SCRIPT-07"),
    "parallel": ("HA-SCRIPT-06",),
    "connector_call": ("HA-SCRIPT-08",),
    "code_asset": ("HA-SCRIPT-08",),
    "subworkflow": ("HA-SCRIPT-08",),
    "announce": ("HA-SCRIPT-08", "announcement_owner_arbitration"),
    "return": ("HA-SCRIPT-03", "HA-SCRIPT-08"),
}


class WorkflowScriptCompiler:
    """Pure synchronous translation followed by explicit HA async validation."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def async_validate(self, compiled: CompiledWorkflow) -> list[dict]:
        # B1 binding snapshots pin a schema hash, not service response mode.
        # Check this at HA validation time without making compilation depend on
        # live state or inventing response metadata absent from that snapshot.
        for paths in compiled.step_mapping.values():
            for path in paths:
                node = {"sequence": compiled.sequence}
                for part in path.split("/"):
                    node = node[int(part)] if isinstance(node, list) else node[part]
                service = node.get("action")
                if not service or "response_variable" in node:
                    continue
                domain, name = service.split(".", 1)
                if (
                    self.hass.services.has_service(domain, name)
                    and self.hass.services.supports_response(domain, name)
                    == SupportsResponse.ONLY
                ):
                    raise WorkflowCompileError("qualification_unavailable")
        try:
            return await async_validate_actions_config(
                self.hass, cv.SCRIPT_SCHEMA(compiled.sequence)
            )
        except (vol.Invalid, HomeAssistantError, ValueError) as err:
            raise WorkflowCompileError("script_invalid") from err

    def compile(
        self,
        definition: WorkflowDefinitionV1,
        bindings: Mapping[str, CapabilityBindingV1],
        executor_manifest: RuntimeExecutorManifest,
    ) -> CompiledWorkflow:
        # Reconstruct even typed input: model construction is not admission.
        definition = WorkflowDefinitionV1.from_dict(definition.as_dict())
        if dict(bindings) != {b.binding_id: b for b in definition.capability_bindings}:
            raise WorkflowCompileError("binding_snapshot_mismatch")
        used_gates = set()

        def require(gate, **policy):
            errors, _ = executor_manifest.check(gate, **policy)
            if errors:
                raise WorkflowCompileError("qualification_unavailable")
            used_gates.add(gate)

        require("HA-SCRIPT-01")
        require("HA-SCRIPT-09")
        mapping, responses, hooks = {}, {}, []

        def binding(key, kind):
            found = bindings.get(key)
            if found is None or found.kind != kind:
                raise WorkflowCompileError("binding_reference_invalid")
            require(
                found.executor_id,
                kind=found.kind,
                side_effect_class=found.side_effect_class,
            )
            return found

        def hook(step_id, phase):
            return {
                "action": f"{DOMAIN}.{HOOK_SERVICE}",
                "data": {
                    "owner": "{{ tivoo_run }}",
                    "step_id": _transport_step_id(step_id),
                    "phase": phase,
                },
            }

        def condition(value):
            return {"condition": "template", "value_template": value}

        def steps(items, path):
            result = []
            for index, raw in enumerate(items):
                step = raw if isinstance(raw, StepSpecV1) else StepSpecV1.from_dict(raw)
                data, kind, sid = _thaw_json(step.data), step.type, step.step_id
                # B0 did not qualify ignored-failure outcome collection. Do not
                # emit indistinguishable end hooks or silently omit this flag.
                if step.continue_on_error or (
                    step.timeout_seconds is not None
                    and kind
                    not in {
                        "wait_state",
                        "wait_template",
                        "read_state",
                        "connector_call",
                        "code_asset",
                        "subworkflow",
                        "announce",
                    }
                ):
                    raise WorkflowCompileError("qualification_unavailable")
                for gate in _GATES[kind]:
                    require(gate)
                start = len(result)
                result.append(hook(sid, "start"))
                prefix = f"{path}/{start}"
                actions = []
                # Temporary names use a reserved prefix, so user variables cannot
                # collide. Resolve dynamic bounds exactly once before checking.
                tmp = "tivoo_run_tmp_" + str(len(mapping))
                mapping[sid] = ()
                if kind == "set_variable":
                    actions = [{"variables": data["values"]}]
                elif kind == "template":
                    actions = [{"variables": {data["result_var"]: data["template"]}}]
                elif kind == "condition":
                    actions = [condition(data["template"])]
                elif kind == "choose":
                    actions = [
                        {
                            "choose": [
                                {
                                    "conditions": [condition(c["condition"])],
                                    "sequence": steps(
                                        c["steps"], f"{prefix}/choose/{i}/sequence"
                                    ),
                                }
                                for i, c in enumerate(data["choices"])
                            ],
                            "default": steps(
                                data.get("default_steps", []), f"{prefix}/default"
                            ),
                        }
                    ]
                elif kind == "delay":
                    actions = self._bounded(
                        sid,
                        tmp,
                        data["seconds"],
                        f"{tmp} is number and {tmp} is not boolean and 0 <= {tmp} <= 86400",
                    )
                    actions.append({"delay": {"seconds": "{{ " + tmp + " }}"}})
                elif kind in {"wait_template", "wait_state"}:
                    if kind == "wait_template":
                        expression = data["template"]
                    else:
                        target = binding(
                            data["entity_binding_id"], "ha_state"
                        ).binding_key
                        # JSON/Jinja literals avoid quote/attribute injection.
                        entity = json.dumps(target, ensure_ascii=False)
                        expected = tmp
                        actions = [{"variables": {tmp: data["to"]}}]
                        if data.get("attribute"):
                            attr = json.dumps(data["attribute"], ensure_ascii=False)
                            expression = (
                                "{{ state_attr("
                                + entity
                                + ", "
                                + attr
                                + ") == "
                                + expected
                                + " }}"
                            )
                        else:
                            expression = (
                                "{{ states(" + entity + ") == " + expected + " }}"
                            )
                    actions.append(
                        {
                            "wait_template": expression,
                            "timeout": {"seconds": step.timeout_seconds},
                            "continue_on_timeout": data["continue_on_timeout"],
                        }
                    )
                elif kind == "repeat":
                    mode = data["mode"]
                    rep = {"sequence": steps(data["body"], f"{prefix}/repeat/sequence")}
                    if mode in {"count", "for_each"}:
                        field = "count" if mode == "count" else "items"
                        valid = (
                            f"{tmp} is integer and {tmp} is not boolean and 0 <= {tmp} <= 100"
                            if mode == "count"
                            else f"{tmp} is sequence and {tmp} is not string and {tmp} is not mapping and {tmp}|length <= 100"
                        )
                        actions = self._bounded(sid, tmp, data[field], valid)
                        if mode == "for_each":
                            # HA's native action accepts list only; bounded
                            # tuple/sequence template results normalize to JSON.
                            actions.append(
                                {"variables": {tmp: "{{ " + tmp + " | list }}"}}
                            )
                        rep[mode] = "{{ " + tmp + " }}"
                    elif mode == "while":
                        rep["while"] = [
                            condition(
                                "{{ repeat.index <= "
                                + str(data["max_iterations"])
                                + " }}"
                            ),
                            condition(data["condition"]),
                        ]
                    else:
                        iteration = tmp + "_iteration"
                        rep["sequence"].insert(
                            0, {"variables": {iteration: "{{ repeat.index }}"}}
                        )
                        rep["until"] = [
                            {
                                "condition": "or",
                                "conditions": [
                                    condition(
                                        "{{ "
                                        + iteration
                                        + " >= "
                                        + str(data["max_iterations"])
                                        + " }}"
                                    ),
                                    condition(data["condition"]),
                                ],
                            }
                        ]
                    actions.append({"repeat": rep})
                elif kind == "parallel":
                    actions = [
                        {
                            "parallel": [
                                {
                                    "sequence": steps(
                                        branch, f"{prefix}/parallel/{i}/sequence"
                                    )
                                }
                                for i, branch in enumerate(data["branches"])
                            ]
                        }
                    ]
                elif kind == "ha_service":
                    service = binding(
                        data["service_binding_id"], "ha_service"
                    ).binding_key
                    if service in {
                        f"{DOMAIN}.{BRIDGE_SERVICE}",
                        f"{DOMAIN}.{HOOK_SERVICE}",
                    }:
                        raise WorkflowCompileError("reserved_service")
                    targets = [
                        binding(key, "ha_state").binding_key
                        for key in data["target_binding_ids"]
                    ]
                    if set(data["data"]) & {
                        "entity_id",
                        "device_id",
                        "area_id",
                        "floor_id",
                        "label_id",
                        "target",
                    }:
                        raise WorkflowCompileError("unbound_service_target")
                    action = {"action": service, "data": data["data"]}
                    if targets:
                        action["target"] = {"entity_id": targets}
                    if step.timeout_seconds is not None:
                        # HA service actions have no coroutine timeout field.
                        # Never silently drop this contract or invent an executor.
                        raise WorkflowCompileError("qualification_unavailable")
                    actions = [action]
                elif kind == "return":
                    actions = [
                        {"variables": {"tivoo_run_output": data["values"]}},
                        hook(sid, "end"),
                        {
                            "stop": "workflow return",
                            "response_variable": "tivoo_run_output",
                        },
                    ]
                else:
                    if kind == "read_state":
                        binding(data["entity_binding_id"], "ha_state")
                        args = {key: data[key] for key in ("attribute",) if key in data}
                    elif kind == "announce":
                        args = {key: data[key] for key in ("message", "mode")}
                    else:
                        binding(
                            data["capability_binding_id"],
                            {
                                "connector_call": "connector",
                                "code_asset": "code_asset",
                                "subworkflow": "subworkflow",
                            }[kind],
                        )
                        args = data.get("args", {})
                    action = {
                        "action": f"{DOMAIN}.{BRIDGE_SERVICE}",
                        "data": {
                            "owner": "{{ tivoo_run }}",
                            "step_id": _transport_step_id(sid),
                            "args": args,
                        },
                    }
                    if data.get("result_var"):
                        action["response_variable"] = data["result_var"]
                        responses[sid] = data["result_var"]
                    actions = [action]
                for action in actions:
                    action["alias"] = step.alias or sid
                result.extend(actions)
                if kind != "return":
                    result.append(hook(sid, "end"))
                mapping[sid] = tuple(result[start:])
                hooks.append(
                    {
                        "step_id": sid,
                        "failure_owner": "runner",
                        "end_index": -2 if kind == "return" else -1,
                    }
                )
            return result

        sequence = steps(definition.steps, "sequence")
        # Derive exact paths from the finished native tree, including generated
        # bound guards. Never guess offsets for nested Script action sequences.
        paths = {}

        def index_paths(node, path):
            if isinstance(node, dict):
                paths[id(node)] = path
                for key, value in node.items():
                    index_paths(value, path + "/" + key)
            elif isinstance(node, list):
                for index, value in enumerate(node):
                    index_paths(value, path + "/" + str(index))

        index_paths(sequence, "sequence")
        mapping = {
            sid: tuple(paths[id(action)] for action in actions)
            for sid, actions in mapping.items()
        }
        for item in hooks:
            positions = mapping[item["step_id"]]
            item["start"] = positions[0]
            item["end"] = positions[item.pop("end_index")]

        records = [executor_manifest.get(gate).as_dict() for gate in sorted(used_gates)]
        digest = schema_hash(
            {
                "definition": definition.as_dict(),
                "bindings": {
                    key: value.as_dict() for key, value in sorted(bindings.items())
                },
                "executors": records,
                "compiler_version": 1,
                "sequence": sequence,
            }
        )
        return CompiledWorkflow(sequence, mapping, responses, tuple(hooks), digest)

    @staticmethod
    def _bounded(step_id, name, value, valid):
        return [
            {"variables": {name: value}},
            {
                "if": [
                    {
                        "condition": "template",
                        "value_template": "{{ not (" + valid + ") }}",
                    }
                ],
                "then": [
                    {
                        "action": f"{DOMAIN}.{HOOK_SERVICE}",
                        "data": {
                            "owner": "{{ tivoo_run }}",
                            "step_id": _transport_step_id(step_id),
                            "phase": "bound_error",
                        },
                    }
                ],
            },
        ]


class WorkflowLeafActionExecutor:
    """Trusted leaf dispatch only. No choose/repeat/wait/delay execution here.

    External handlers are injected by their owning batches, never inferred from
    qualification. Every call receives the pinned binding, not a model target.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        handlers: Mapping[str, Callable[..., Awaitable[dict]]] | None = None,
    ) -> None:
        self.hass = hass
        self.handlers = dict(handlers or {})

    async def async_execute(self, run_context, step_id, capability_binding, args):
        if capability_binding is not None and capability_binding.kind == "ha_state":
            state = self.hass.states.get(capability_binding.binding_key)
            if state is None:
                raise WorkflowCompileError("binding_missing")
            attr = args.get("attribute")
            return {"value": state.attributes.get(attr) if attr else state.state}
        kind = capability_binding.kind if capability_binding is not None else "announce"
        handler = self.handlers.get(kind)
        if handler is None:
            raise WorkflowCompileError("qualification_unavailable")
        result = await handler(run_context, step_id, capability_binding, args)
        if not isinstance(result, dict):
            raise WorkflowCompileError("leaf_response_invalid")
        return result


@dataclass
class _BridgeOwner:
    definition: WorkflowDefinitionV1
    context: Any
    run_context: Any
    observe: Callable[..., Awaitable[None]]


class WorkflowScriptBridge:
    """Internal service adapter; absent/retired owners fail closed.

    Runner must hold owner scope for exactly the Script lifetime and retain stop
    intent. Scope is deliberately separate from run admission (B7). No services
    are registered by compiler construction or compilation.
    """

    def __init__(
        self, hass: HomeAssistant, executor: WorkflowLeafActionExecutor
    ) -> None:
        self.hass = hass
        self.executor = executor
        self._owners = {}

    def async_register(self):
        schema = vol.Schema(
            {
                vol.Required("owner"): str,
                vol.Required("step_id"): str,
                vol.Optional("args", default=dict): dict,
            }
        )
        self.hass.services.async_register(
            DOMAIN,
            BRIDGE_SERVICE,
            self._leaf,
            schema=schema,
            supports_response=SupportsResponse.OPTIONAL,
        )
        self.hass.services.async_register(
            DOMAIN,
            HOOK_SERVICE,
            self._hook,
            schema=vol.Schema(
                {
                    vol.Required("owner"): str,
                    vol.Required("step_id"): str,
                    vol.Required("phase"): vol.In({"start", "end", "bound_error"}),
                }
            ),
        )

    def async_close(self):
        self._owners.clear()
        self.hass.services.async_remove(DOMAIN, BRIDGE_SERVICE)
        self.hass.services.async_remove(DOMAIN, HOOK_SERVICE)

    @contextmanager
    def owner_scope(self, definition, context, run_context, observe):
        token = "owner_" + uuid4().hex
        self._owners[token] = _BridgeOwner(definition, context, run_context, observe)
        try:
            yield token
        finally:
            self._owners.pop(token, None)

    def _resolve(self, call):
        owner = self._owners.get(call.data["owner"])
        if owner is None or call.context.id != owner.context.id:
            raise WorkflowCompileError("run_owner_unavailable")

        def find(items):
            for step in items:
                if _transport_step_id(step.step_id) == call.data["step_id"]:
                    return step
                nested = find(step.child_steps())
                if nested is not None:
                    return nested
            return None

        step = find(owner.definition.steps)
        if step is None:
            raise WorkflowCompileError("step_unavailable")
        return owner, step

    async def _hook(self, call: ServiceCall):
        owner, step = self._resolve(call)
        await owner.observe(owner.run_context, step.step_id, call.data["phase"])
        if call.data["phase"] == "bound_error":
            raise WorkflowCompileError("runtime_bound_exceeded")

    async def _leaf(self, call: ServiceCall):
        owner, step = self._resolve(call)
        if step.type not in {
            "read_state",
            "connector_call",
            "code_asset",
            "subworkflow",
            "announce",
        }:
            raise WorkflowCompileError("leaf_type_invalid")
        key = step.data.get("entity_binding_id", step.data.get("capability_binding_id"))
        bindings = {b.binding_id: b for b in owner.definition.capability_bindings}
        bound = bindings.get(key)
        if step.type != "announce" and bound is None:
            raise WorkflowCompileError("binding_reference_invalid")

        async def execute():
            return await self.executor.async_execute(
                owner.run_context, step.step_id, bound, call.data["args"]
            )

        if step.timeout_seconds is not None:
            async with asyncio.timeout(step.timeout_seconds):
                return await execute()
        return await execute()
