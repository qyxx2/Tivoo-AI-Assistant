"""B1 contracts for workflow V1 value models."""

from __future__ import annotations

from copy import deepcopy

import pytest

from custom_components.tivoo.workflows import models


WORKFLOW_ID = "11111111-1111-4111-8111-111111111111"
REQUEST_ID = "22222222-2222-4222-8222-222222222222"


def _workflow_payload() -> dict:
    return {
        "schema_version": 1,
        "workflow_id": WORKFLOW_ID,
        "revision": 1,
        "name": "test workflow",
        "description": "",
        "enabled": True,
        "lifecycle": "active",
        "created_at": "2026-11-30T12:00:00Z",
        "updated_at": "2026-11-30T12:00:00Z",
        "created_by": "control_center",
        "source_text": None,
        "trigger": {
            "type": "manual",
            "catch_up_window_seconds": 0,
            "timezone": None,
        },
        "steps": [
            {
                "step_id": "return_result",
                "type": "return",
                "alias": None,
                "timeout_seconds": None,
                "continue_on_error": False,
                "metadata": {},
                "values": {"ok": True},
            }
        ],
        "output_policy": {
            "terminal_notification": "failure_only",
            "speech_mode": "natural",
            "endpoint_policy": "default",
            "include_result_fields": [],
            "max_spoken_chars": 180,
        },
        "capability_bindings": [],
        "missing_requirements": [],
        "mutation": {
            "origin": "control_center",
            "request_id": REQUEST_ID,
            "previous_revision": None,
            "source_turn_id": None,
            "task_session_id": None,
            "trace_id": None,
            "committed_at": "2026-11-30T12:00:00Z",
        },
    }


def _return_step(step_id: str) -> dict:
    return {
        "step_id": step_id,
        "type": "return",
        "alias": None,
        "timeout_seconds": None,
        "continue_on_error": False,
        "metadata": {},
        "values": {"ok": True},
    }


def test_b1_model_types_are_available():
    required = (
        "WorkflowDefinitionV1",
        "TriggerSpecV1",
        "StepSpecV1",
        "OutputPolicyV1",
        "CapabilityBindingV1",
        "MutationMetaV1",
        "RegistrySnapshotV1",
    )

    missing = [name for name in required if not hasattr(models, name)]

    assert missing == []


def test_workflow_definition_round_trips_contract_payload():
    payload = _workflow_payload()

    workflow = models.WorkflowDefinitionV1.from_dict(payload)

    assert workflow.as_dict() == payload


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [("name", 123), ("description", []), ("source_text", {"raw": "object"})],
)
def test_workflow_scalar_types_are_not_coerced(field, bad_value):
    payload = _workflow_payload()
    payload[field] = bad_value

    with pytest.raises(ValueError):
        models.WorkflowDefinitionV1.from_dict(payload)


def test_step_identity_type_is_not_coerced():
    step = _return_step("return_result")
    step["step_id"] = 123

    with pytest.raises(ValueError):
        models.StepSpecV1.from_dict(step)


@pytest.mark.parametrize(
    "step",
    [
        {
            "step_id": "read",
            "type": "read_state",
            "entity_binding_id": "entity.test",
        },
        {
            "step_id": "template",
            "type": "template",
            "template": "{{ 1 }}",
        },
        {
            "step_id": "connector",
            "type": "connector_call",
            "capability_binding_id": "connector.test",
        },
        {
            "step_id": "asset",
            "type": "code_asset",
            "capability_binding_id": "asset.test",
        },
    ],
)
def test_required_step_fields_fail_closed(step):
    with pytest.raises(ValueError):
        models.StepSpecV1.from_dict(step)


def test_capability_binding_ids_are_unique_within_workflow():
    payload = _workflow_payload()
    binding = {
        "binding_id": "duplicate",
        "capability_id": "ha_state:sensor.test",
        "capability_revision": 1,
        "kind": "ha_state",
        "executor_id": "ha_state",
        "binding_key": "sensor.test",
        "input_schema_hash": "abc",
        "output_schema_hash": None,
        "credential_refs": [],
        "side_effect_class": "read_only",
        "verification": None,
        "bound_at": "2026-11-30T12:00:00Z",
    }
    payload["capability_bindings"] = [binding, deepcopy(binding)]

    with pytest.raises(ValueError):
        models.WorkflowDefinitionV1.from_dict(payload)


@pytest.mark.parametrize(("section", "bad_type"), [("trigger", "cron"), ("step", "python")])
def test_unknown_trigger_and_step_types_fail_closed(section, bad_type):
    payload = _workflow_payload()
    if section == "trigger":
        payload["trigger"]["type"] = bad_type
    else:
        payload["steps"][0]["type"] = bad_type

    with pytest.raises(ValueError):
        models.WorkflowDefinitionV1.from_dict(payload)


@pytest.mark.parametrize(
    "step",
    [
        {
            "step_id": "repeat_missing_bound",
            "type": "repeat",
            "alias": None,
            "timeout_seconds": None,
            "continue_on_error": False,
            "metadata": {},
            "mode": "while",
            "condition": "{{ true }}",
            "body": [_return_step("body")],
        },
        {
            "step_id": "repeat_too_large",
            "type": "repeat",
            "alias": None,
            "timeout_seconds": None,
            "continue_on_error": False,
            "metadata": {},
            "mode": "until",
            "condition": "{{ false }}",
            "max_iterations": 101,
            "body": [_return_step("body")],
        },
    ],
)
def test_repeat_requires_a_hard_bound_at_or_below_100(step):
    with pytest.raises(ValueError):
        models.StepSpecV1.from_dict(step)


def test_workflow_static_node_limit_is_256():
    payload = _workflow_payload()
    payload["steps"] = [
        {
            "step_id": "parallel_root",
            "type": "parallel",
            "alias": None,
            "timeout_seconds": None,
            "continue_on_error": False,
            "metadata": {},
            "branches": [
                [_return_step(f"a_{index}") for index in range(128)],
                [_return_step(f"b_{index}") for index in range(128)],
            ],
        }
    ]

    with pytest.raises(ValueError):
        models.WorkflowDefinitionV1.from_dict(payload)


def test_control_flow_nesting_limit_is_16():
    child = _return_step("leaf")
    for depth in range(17):
        child = {
            "step_id": f"repeat_{depth}",
            "type": "repeat",
            "alias": None,
            "timeout_seconds": None,
            "continue_on_error": False,
            "metadata": {},
            "mode": "while",
            "condition": "{{ true }}",
            "max_iterations": 1,
            "body": [child],
        }
    payload = _workflow_payload()
    payload["steps"] = [child]

    with pytest.raises(ValueError):
        models.WorkflowDefinitionV1.from_dict(payload)


@pytest.mark.parametrize("reserved", ["tivoo_run", "tivoo_run_value", "tivoo_workflow_x"])
def test_reserved_variable_prefixes_cannot_be_written(reserved):
    payload = _workflow_payload()
    payload["steps"] = [
        {
            "step_id": "read",
            "type": "read_state",
            "alias": None,
            "timeout_seconds": None,
            "continue_on_error": False,
            "metadata": {},
            "entity_binding_id": "entity.kettle",
            "attribute": None,
            "result_var": reserved,
        }
    ]

    with pytest.raises(ValueError):
        models.WorkflowDefinitionV1.from_dict(payload)


def test_step_ids_are_unique_across_nested_workflow():
    payload = _workflow_payload()
    payload["steps"] = [
        {
            "step_id": "parallel",
            "type": "parallel",
            "alias": None,
            "timeout_seconds": None,
            "continue_on_error": False,
            "metadata": {},
            "branches": [[_return_step("same")], [_return_step("same")]],
        }
    ]

    with pytest.raises(ValueError):
        models.WorkflowDefinitionV1.from_dict(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("workflow_id", "not-a-uuid"),
        ("created_at", "2026-11-30T20:00:00+08:00"),
        ("updated_at", "2026-11-30T20:00:00"),
    ],
)
def test_workflow_identity_and_persisted_times_are_strict(field, value):
    payload = _workflow_payload()
    payload[field] = value

    with pytest.raises(ValueError):
        models.WorkflowDefinitionV1.from_dict(payload)


def test_time_trigger_requires_valid_iana_timezone():
    payload = _workflow_payload()
    payload["trigger"] = {
        "type": "time_daily",
        "catch_up_window_seconds": 0,
        "timezone": "Mars/Olympus",
        "local_time": "07:00",
    }

    with pytest.raises(ValueError):
        models.WorkflowDefinitionV1.from_dict(payload)


def test_snapshot_round_trips_workflow_and_auxiliary_records():
    workflow = models.WorkflowDefinitionV1.from_dict(_workflow_payload())
    payload = {
        "registry_schema_version": 1,
        "generation": 3,
        "workflows": {WORKFLOW_ID: workflow.as_dict()},
        "tombstones": {
            "33333333-3333-4333-8333-333333333333": {
                "workflow_id": "33333333-3333-4333-8333-333333333333",
                "deleted_revision": 2,
                "deleted_at": "2026-11-30T12:00:00Z",
                "request_id": REQUEST_ID,
                "name": "old",
            }
        },
        "recent_mutation_receipts": {
            REQUEST_ID: {
                "operation": "create",
                "workflow_id": WORKFLOW_ID,
                "payload_hash": "abc",
                "created_at": "2026-11-30T12:00:00Z",
            }
        },
        "written_at": "2026-11-30T12:00:00Z",
    }

    snapshot = models.RegistrySnapshotV1.from_dict(deepcopy(payload))

    assert snapshot.as_dict() == payload
