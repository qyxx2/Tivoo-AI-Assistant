#!/usr/bin/env python3
"""Side-effect-free autonomous workflow qualification probe.

The probe creates an isolated in-process Home Assistant instance and only
registers temporary probe services. It never calls services or entities from
the user's running HA instance.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import importlib
import importlib.metadata
import inspect
import json
from pathlib import Path
import sys
import tempfile
from typing import Any



def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha256(path: Path) -> str:
    if not path.is_file():
        return "missing"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    if not root.is_dir():
        return "missing"
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts or "workflows" in path.parts:
            continue
        digest.update(str(path.relative_to(root)).encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _status(ok: bool) -> str:
    return "verified" if ok else "unverified"


def _gate(gate_id: str, ok: bool, summary: str, **details: Any) -> dict[str, Any]:
    return {
        "gate_id": gate_id,
        "status": _status(ok),
        "summary": summary,
        "evidence_ref": f"probe://{gate_id}",
        "details": details,
    }


async def _build_hass(config_dir: str):
    from homeassistant import config_entries, loader
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers import condition, entity, trigger
    from homeassistant.setup import async_setup_component

    hass = HomeAssistant(config_dir)
    hass.config_entries = config_entries.ConfigEntries(hass, {"_": "workflow-probe"})
    hass.config_entries._initialized.set()
    entity.async_setup(hass)
    loader.async_setup(hass)
    await condition.async_setup(hass)
    await trigger.async_setup(hass)
    if not await async_setup_component(hass, "homeassistant", {}):
        raise RuntimeError("homeassistant core setup failed")
    await hass.async_start()
    return hass


async def _validated_script(hass, sequence, name):
    from homeassistant.helpers import config_validation as cv
    from homeassistant.helpers.script import Script, async_validate_actions_config

    prepared = cv.SCRIPT_SCHEMA(sequence)
    validated = await async_validate_actions_config(hass, prepared)
    return Script(hass, validated, name, "tivoo_workflow_probe")


async def _run_sequence(hass, sequence, name):
    from homeassistant.core import Context

    script = await _validated_script(hass, sequence, name)
    try:
        return await script.async_run(context=Context())
    finally:
        await script.async_unload()


async def _cancel_sequence(hass, sequence, name):
    from homeassistant.core import Context

    script = await _validated_script(hass, sequence, name)
    task = asyncio.create_task(script.async_run(context=Context()))
    await asyncio.sleep(0.05)
    was_running = script.is_running
    await script.async_stop()
    terminal = "returned"
    result_type = None
    try:
        result = await task
        result_type = type(result).__name__
    except asyncio.CancelledError:
        terminal = "cancelled_error"
    except Exception as err:
        terminal = f"raised:{type(err).__name__}"
    finally:
        await script.async_unload()
    return {
        "was_running_before_stop": was_running,
        "is_running_after_stop": script.is_running,
        "task_terminal": terminal,
        "result_type": result_type,
    }


async def _probe_script_gates() -> list[dict[str, Any]]:
    from homeassistant.core import SupportsResponse
    import voluptuous as vol
    from homeassistant.exceptions import HomeAssistantError

    gates: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="tivoo-workflow-probe-") as config_dir:
        hass = await _build_hass(config_dir)
        calls: list[dict[str, Any]] = []

        async def capture(call):
            payload = dict(call.data)
            calls.append({"service": call.service, **payload})
            return {"value": payload.get("value")}

        async def fail(_call):
            raise HomeAssistantError("intentional workflow probe failure")

        hass.services.async_register(
            "probe",
            "capture",
            capture,
            supports_response=SupportsResponse.OPTIONAL,
        )
        hass.services.async_register(
            "probe",
            "strict",
            capture,
            schema=vol.Schema({vol.Required("value"): int, vol.Optional("device_id"): vol.Any(str, [str])}),
            supports_response=SupportsResponse.OPTIONAL,
        )
        hass.services.async_register("probe", "fail", fail)

        try:
            try:
                result = await _run_sequence(
                    hass, [{"variables": {"probe_value": 1}}], "HA-SCRIPT-01"
                )
                gates.append(_gate(
                    "HA-SCRIPT-01",
                    result is not None,
                    "minimal validated Script constructs and async_run completes",
                    result_type=type(result).__name__,
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-01", False, "minimal Script failed", error=type(err).__name__))

            try:
                before = len(calls)
                cancel = await _cancel_sequence(
                    hass,
                    [{"delay": 5}, {"action": "probe.capture", "data": {"value": 999}}],
                    "HA-SCRIPT-02",
                )
                no_follow_on = len(calls) == before
                ok = cancel["was_running_before_stop"] and not cancel["is_running_after_stop"] and no_follow_on
                gates.append(_gate(
                    "HA-SCRIPT-02",
                    ok,
                    "async_stop cancels delay owner without executing following action",
                    **cancel,
                    follow_on_executed=not no_follow_on,
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-02", False, "cancel probe failed", error=type(err).__name__))

            try:
                before = len(calls)
                await _run_sequence(
                    hass,
                    [
                        {"variables": {"x": 2}},
                        {"condition": "template", "value_template": "{{ x == 2 }}"},
                        {
                            "choose": [{
                                "conditions": [{"condition": "template", "value_template": "{{ x == 2 }}"}],
                                "sequence": [{
                                    "action": "probe.capture",
                                    "data": {"value": "{{ x + 3 }}"},
                                    "response_variable": "chosen",
                                }],
                            }]
                        },
                    ],
                    "HA-SCRIPT-03",
                )
                observed = calls[before:]
                gates.append(_gate(
                    "HA-SCRIPT-03",
                    bool(observed) and observed[-1].get("value") == 5,
                    "variables/template/condition/choose preserve expected structured control flow",
                    observed=observed,
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-03", False, "control-flow probe failed", error=type(err).__name__))

            try:
                timeout_result = await _run_sequence(
                    hass,
                    [
                        {"wait_template": "{{ false }}", "timeout": 0.05, "continue_on_timeout": True},
                        {
                            "wait_for_trigger": [{
                                "trigger": "state",
                                "entity_id": "sensor.workflow_probe_never",
                                "to": "on",
                            }],
                            "timeout": 0.05,
                            "continue_on_timeout": True,
                        },
                    ],
                    "HA-SCRIPT-04-timeout",
                )
                cancel_wait = await _cancel_sequence(
                    hass,
                    [{"wait_template": "{{ false }}", "timeout": 5}],
                    "HA-SCRIPT-04-cancel",
                )
                ok = (
                    timeout_result is not None
                    and cancel_wait["was_running_before_stop"]
                    and not cancel_wait["is_running_after_stop"]
                )
                gates.append(_gate(
                    "HA-SCRIPT-04",
                    ok,
                    "wait_template/state-trigger timeout and wait cancellation are observable",
                    timeout_result_type=type(timeout_result).__name__,
                    cancel=cancel_wait,
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-04", False, "bounded wait probe failed", error=type(err).__name__))

            try:
                before = len(calls)
                sequences = [
                    {"repeat": {"count": 2, "sequence": [{"action": "probe.capture", "data": {"value": "count"}}]}},
                    {"repeat": {"for_each": ["a", "b"], "sequence": [{"action": "probe.capture", "data": {"value": "{{ repeat.item }}"}}]}},
                    {"repeat": {"while": [{"condition": "template", "value_template": "{{ repeat.index <= 2 }}"}], "sequence": [{"action": "probe.capture", "data": {"value": "{{ repeat.index }}"}}]}},
                    {"repeat": {"sequence": [{"action": "probe.capture", "data": {"value": "{{ repeat.index }}"}}], "until": [{"condition": "template", "value_template": "{{ repeat.index >= 2 }}"}]}},
                ]
                await _run_sequence(hass, sequences, "HA-SCRIPT-05")
                observed = calls[before:]
                values = [item.get("value") for item in observed]
                ok = (
                    values[:2] == ["count", "count"]
                    and "a" in values
                    and "b" in values
                    and values.count(1) >= 2
                    and values.count(2) >= 2
                )
                gates.append(_gate(
                    "HA-SCRIPT-05",
                    ok,
                    "repeat count/for_each/while/until execute bounded iterations",
                    values=values,
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-05", False, "repeat probe failed", error=type(err).__name__))

            try:
                propagated = None
                try:
                    await _run_sequence(
                        hass,
                        [{"parallel": [[{"delay": 0.01}], [{"action": "probe.fail"}]]}],
                        "HA-SCRIPT-06",
                    )
                except Exception as err:
                    propagated = type(err).__name__
                gates.append(_gate(
                    "HA-SCRIPT-06",
                    propagated is not None,
                    "parallel branch exception propagates to Script owner",
                    propagated_exception=propagated,
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-06", False, "parallel probe failed", error=type(err).__name__))

            try:
                before = len(calls)
                await _run_sequence(
                    hass,
                    [{
                        "action": "probe.strict",
                        "target": {"device_id": "00000000000000000000000000000001"},
                        "data": {"value": 7},
                    }],
                    "HA-SCRIPT-07-good",
                )
                bad_error = None
                try:
                    await _run_sequence(
                        hass,
                        [{"action": "probe.strict", "data": {"value": "bad"}}],
                        "HA-SCRIPT-07-bad",
                    )
                except Exception as err:
                    bad_error = type(err).__name__
                observed = calls[before:]
                expected_device = "00000000000000000000000000000001"
                target_observed = any(
                    (
                        expected_device in item.get("device_id", [])
                        if isinstance(item.get("device_id"), list)
                        else item.get("device_id") == expected_device
                    )
                    for item in observed
                )
                gates.append(_gate(
                    "HA-SCRIPT-07",
                    any(item.get("value") == 7 for item in observed)
                    and target_observed
                    and bad_error is not None,
                    "service target/data schema accepts valid data and exposes invalid-call failure",
                    bad_error=bad_error,
                    target_observed=target_observed,
                    observed=observed,
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-07", False, "service schema probe failed", error=type(err).__name__))

            try:
                before = len(calls)
                await _run_sequence(
                    hass,
                    [
                        {
                            "action": "probe.capture",
                            "data": {"value": 42},
                            "response_variable": "leaf_result",
                        },
                        {
                            "action": "probe.strict",
                            "data": {"value": "{{ leaf_result.value }}"},
                        },
                    ],
                    "HA-SCRIPT-08",
                )
                observed = calls[before:]
                gates.append(_gate(
                    "HA-SCRIPT-08",
                    len(observed) >= 2 and observed[-1].get("value") == 42,
                    "service response_variable feeds a later Script action as structured data",
                    observed=observed,
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-08", False, "response-variable probe failed", error=type(err).__name__))

            try:
                before = len(calls)
                await _run_sequence(
                    hass,
                    [
                        {"alias": "probe-step-start", "action": "probe.capture", "data": {"value": "step-1:start"}},
                        {"variables": {"payload": "ok"}},
                        {"alias": "probe-step-end", "action": "probe.capture", "data": {"value": "step-1:end"}},
                    ],
                    "HA-SCRIPT-09",
                )
                observed = [item.get("value") for item in calls[before:]]
                gates.append(_gate(
                    "HA-SCRIPT-09",
                    observed == ["step-1:start", "step-1:end"],
                    "compiler-inserted instrumentation service can carry stable step identity",
                    observed=observed,
                    limitation="uses explicit instrumentation service; HA trace is not authoritative",
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-09", False, "instrumentation probe failed", error=type(err).__name__))

            try:
                success = await _run_sequence(hass, [{"delay": 0}], "HA-SCRIPT-10-success")
                failure = None
                try:
                    await _run_sequence(hass, [{"action": "probe.fail"}], "HA-SCRIPT-10-fail")
                except Exception as err:
                    failure = type(err).__name__
                cancelled = await _cancel_sequence(hass, [{"delay": 5}], "HA-SCRIPT-10-cancel")
                distinguishable = (
                    success is not None
                    and failure is not None
                    and cancelled["was_running_before_stop"]
                    and not cancelled["is_running_after_stop"]
                )
                gates.append(_gate(
                    "HA-SCRIPT-10",
                    distinguishable,
                    "completed/failed/cancel-requested owners are distinguishable with runner-owned cancel intent",
                    success_type=type(success).__name__,
                    failure_exception=failure,
                    cancelled=cancelled,
                    limitation="Script cancel has no independent terminal enum; Runner must retain its stop intent",
                ))
            except Exception as err:
                gates.append(_gate("HA-SCRIPT-10", False, "terminal probe failed", error=type(err).__name__))
        finally:
            await hass.async_stop(force=True)

    by_id = {gate["gate_id"]: gate for gate in gates}
    return [by_id[f"HA-SCRIPT-{i:02d}"] for i in range(1, 11)]


async def _probe_qwen(integration_root: Path) -> dict[str, Any]:
    result = {
        "async_run_text": {"status": "unverified", "evidence_ref": "probe://qwen/async_run_text"},
        "single_owner_guard": {"status": "unverified", "evidence_ref": "probe://qwen/single_owner_guard"},
        "text_to_pcm_playback": {"status": "unverified", "evidence_ref": "probe://qwen/text_to_pcm_playback"},
        "tool_disable": {"status": "unverified", "evidence_ref": "probe://qwen/tool_disable"},
        "verbatim": {"status": "unverified", "evidence_ref": "probe://qwen/verbatim"},
        "owner_arbitration": {"status": "unverified", "evidence_ref": "probe://qwen/owner_arbitration"},
        "user_context": {"status": "unverified", "evidence_ref": "probe://qwen/user_context"},
    }
    try:
        config_root = integration_root.parents[1]
        if str(config_root) not in sys.path:
            sys.path.insert(0, str(config_root))
        module = importlib.import_module("custom_components.tivoo.qwen_realtime")
        bridge_type = module.QwenRealtimeBridge
        result["async_run_text"] = {
            "status": "verified",
            "evidence_ref": "probe://qwen/async_run_text",
            "signature": str(inspect.signature(bridge_type.async_run_text)),
        }

        bridge = bridge_type(
            None,
            None,
            {},
            "workflow-probe",
            gateway_url="ws://127.0.0.1:9/api/realtime",
            gateway_token="",
        )
        owner = bridge.create_turn("probe", 1, current=lambda: True)
        bridge._owner = object()
        guard = None
        try:
            await bridge.async_run_text(owner, "probe", lambda _event: None)
        except Exception as err:
            guard = f"{type(err).__name__}:{err}"
        result["single_owner_guard"] = {
            "status": "verified" if guard and "Previous Qwen owner" in guard else "unverified",
            "evidence_ref": "probe://qwen/single_owner_guard",
            "observation": guard,
        }
    except Exception as err:
        result["async_run_text"] = {
            "status": "unverified",
            "evidence_ref": "probe://qwen/async_run_text",
            "error": type(err).__name__,
        }
    return result


def _probe_admin_websocket() -> dict[str, Any]:
    from homeassistant.components import websocket_api
    from homeassistant.components.websocket_api import commands

    source = inspect.getsource(commands.handle_execute_script)
    uses_admin_gate = "require_admin" in source
    return {
        "status": "verified" if uses_admin_gate else "unverified",
        "evidence_ref": "probe://ha/admin-websocket",
        "require_admin_api": "require_admin",
        "signature": str(inspect.signature(websocket_api.require_admin)),
        "execute_script_handler": str(inspect.signature(commands.handle_execute_script)),
        "execute_script_uses_admin_gate": uses_admin_gate,
        "execute_script_schema_path": "cv.SCRIPT_SCHEMA -> async_validate_actions_config -> Script.async_run",
    }


async def _main(args) -> dict[str, Any]:
    integration_root = Path(args.integration_root).resolve()
    qwen_path = integration_root / "qwen_realtime.py"
    ha_version = importlib.metadata.version("homeassistant")
    tivoo_digest = _tree_digest(integration_root)
    qwen_digest = _sha256(qwen_path)
    generated_at = _now()

    script_gates = await _probe_script_gates()
    qwen = await _probe_qwen(integration_root)
    admin = _probe_admin_websocket()

    runtime = []
    for gate in script_gates:
        limitations = []
        if gate["status"] != "verified":
            limitations.append("probe_not_verified")
        if limitation := gate.get("details", {}).get("limitation"):
            limitations.append(str(limitation))
        runtime.append({
            "capability_id": gate["gate_id"],
            "status": gate["status"],
            "version": ha_version,
            "limitations": limitations,
            "evidence_refs": [f"probe://{gate['gate_id']}"],
            "validated_at": generated_at,
            "environment_fingerprint": {"ha_core": ha_version},
        })

    for key in ("async_run_text", "single_owner_guard"):
        item = qwen[key]
        runtime.append({
            "capability_id": f"qwen.{key}",
            "status": item["status"],
            "version": qwen_digest[:16],
            "limitations": [] if item["status"] == "verified" else ["probe_not_verified"],
            "evidence_refs": [f"probe://qwen/{key}"],
            "validated_at": generated_at,
            "environment_fingerprint": {"qwen_bridge": qwen_digest},
        })

    observation = args.builder_observation.strip()
    builder_status = args.builder_status
    builder = [{
        "capability_id": "builder.container",
        "status": builder_status,
        "version": "",
        "limitations": ["no_qualified_builder_environment"],
        "evidence_refs": ["probe://builder/observation"],
        "validated_at": generated_at,
        "environment_fingerprint": {
            "builder_environment": "missing" if builder_status == "unavailable" else "unverified"
        },
    }]

    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "environment": {
            "ha_version": ha_version,
            "integration_root": str(integration_root),
            "tivoo_tree_sha256": tivoo_digest,
            "qwen_sha256": qwen_digest,
        },
        "script_gates": script_gates,
        "admin_websocket": admin,
        "qwen": qwen,
        "builder_observation": observation,
        "runtime": runtime,
        "builder": builder,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--integration-root", required=True)
    parser.add_argument("--builder-observation", default="not-observed")
    parser.add_argument(
        "--builder-status",
        choices=("unverified", "unavailable"),
        default="unverified",
    )
    args = parser.parse_args()

    payload = asyncio.run(_main(args))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
