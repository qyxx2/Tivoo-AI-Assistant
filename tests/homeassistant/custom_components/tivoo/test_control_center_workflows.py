"""B5 Control Center HA-native workflow WebSocket contracts."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from custom_components.tivoo.control_center.workflow_websocket import (
    async_register_workflow_commands,
)
from custom_components.tivoo.workflows.native_client import NativeWorkflowError
from custom_components.tivoo.workflows.orchestrator import PlanningStartResult
from homeassistant.setup import async_setup_component

PREFIX = "tivoo/workflows/"


async def request(client, command, **fields):
    await client.send_json_auto_id({"type": PREFIX + command, **fields})
    return await client.receive_json()


@pytest.fixture
async def workflow_socket(hass, hass_ws_client):
    assert await async_setup_component(hass, "websocket_api", {})
    async_register_workflow_commands(hass)
    return await hass_ws_client(hass)


def orchestrator(client=None, drafts=None):
    value = SimpleNamespace(
        _native_client=client,
        _native_drafts=drafts,
        start_workflow_plan=AsyncMock(),
        start_native_selection=AsyncMock(),
        async_confirm_native=AsyncMock(),
        async_handle_native_manage=AsyncMock(),
    )
    return value


async def test_control_center_lists_only_agent_ha_facts(workflow_socket):
    native = SimpleNamespace(
        async_list=AsyncMock(
            return_value=[
                {
                    "entity_id": "automation.tivoo_morning",
                    "alias": "晨间灯光",
                    "enabled": True,
                    "config_hash": "summary-hash",
                }
            ]
        ),
        async_get=AsyncMock(
            return_value={
                "entity_id": "automation.tivoo_morning",
                "config": {
                    "alias": "晨间灯光",
                    "triggers": [
                        {"trigger": "time", "at": "07:30:00"},
                    ],
                    "actions": [{"action": "light.turn_on"}],
                },
                "config_hash": "detail-hash",
                "enabled": True,
                "validation": None,
                "references": [{"entity_id": "light.desk"}],
            }
        ),
        async_traces=AsyncMock(
            return_value=[
                {
                    "run_id": "run-1",
                    "state": "finished",
                    "timestamp": "2026-12-02T11:00:00+00:00",
                    "raw": {"large": "body-must-not-reach-list"},
                }
            ]
        ),
    )
    legacy_registry = Mock(read_count=0)
    fake = orchestrator(native)
    with patch(
        "custom_components.tivoo.control_center.workflow_websocket.WorkflowOrchestrator.async_from_hass",
        AsyncMock(return_value=fake),
    ):
        response = await request(workflow_socket, "list")

    assert response["success"]
    assert response["result"] == [
        {
            "entity_id": "automation.tivoo_morning",
            "alias": "晨间灯光",
            "enabled": True,
            "config_hash": "detail-hash",
            "trigger_summary": "time · 07:30:00",
            "validation_status": "ok",
            "validation": None,
            "recent_trace": {
                "run_id": "run-1",
                "state": "finished",
                "timestamp": "2026-12-02T11:00:00+00:00",
            },
        }
    ]
    native.async_list.assert_awaited_once()
    native.async_get.assert_awaited_once_with("automation.tivoo_morning")
    native.async_traces.assert_awaited_once_with("automation.tivoo_morning", limit=1)
    assert legacy_registry.read_count == 0


async def test_workflow_agent_unavailable_is_error_not_empty_list(workflow_socket):
    fake = orchestrator()
    with patch(
        "custom_components.tivoo.control_center.workflow_websocket.WorkflowOrchestrator.async_from_hass",
        AsyncMock(return_value=fake),
    ):
        response = await request(workflow_socket, "list")

    assert response["success"] is False
    assert response["error"]["code"] == "unavailable"


async def test_detail_and_traces_return_ha_facts_without_trace_raw(workflow_socket):
    native = SimpleNamespace(
        async_get=AsyncMock(
            return_value={
                "entity_id": "automation.a",
                "config": {
                    "alias": "A",
                    "triggers": [{"trigger": "state", "entity_id": "binary_sensor.door"}],
                    "conditions": [],
                    "actions": [{"action": "light.turn_on"}],
                },
                "config_hash": "h1",
                "enabled": False,
                "validation": {"valid": True},
                "references": [{"entity_id": "binary_sensor.door"}],
            }
        ),
        async_traces=AsyncMock(
            return_value=[
                {
                    "run_id": "r1",
                    "state": "stopped",
                    "timestamp": "2026-12-02T10:00:00+00:00",
                    "raw": {"trace": "hidden-body"},
                }
            ]
        ),
    )
    fake = orchestrator(native)
    with patch(
        "custom_components.tivoo.control_center.workflow_websocket.WorkflowOrchestrator.async_from_hass",
        AsyncMock(return_value=fake),
    ):
        detail = await request(workflow_socket, "detail", entity_id="automation.a")
        traces = await request(
            workflow_socket, "traces", entity_id="automation.a", limit=5
        )

    assert detail["success"]
    assert detail["result"]["config_hash"] == "h1"
    assert detail["result"]["references"] == [{"entity_id": "binary_sensor.door"}]
    assert detail["result"]["traces"][0] == {
        "run_id": "r1",
        "state": "stopped",
        "timestamp": "2026-12-02T10:00:00+00:00",
    }
    assert traces["result"] == detail["result"]["traces"]
    native.async_traces.assert_any_await("automation.a", limit=10)
    native.async_traces.assert_any_await("automation.a", limit=5)


async def test_deterministic_manage_and_confirmed_delete_use_native_gateway(workflow_socket):
    native = SimpleNamespace(
        async_set_enabled=AsyncMock(
            side_effect=[
                {"entity_id": "automation.a", "enabled": True},
                {"entity_id": "automation.a", "enabled": False},
            ]
        ),
        async_run=AsyncMock(return_value={"status": "succeeded", "entity_id": "automation.a"}),
        async_delete=AsyncMock(return_value={"status": "succeeded", "entity_id": "automation.a"}),
    )
    fake = orchestrator(native)
    with patch(
        "custom_components.tivoo.control_center.workflow_websocket.WorkflowOrchestrator.async_from_hass",
        AsyncMock(return_value=fake),
    ):
        enabled = await request(workflow_socket, "enable", entity_id="automation.a")
        disabled = await request(workflow_socket, "disable", entity_id="automation.a")
        run = await request(workflow_socket, "run", entity_id="automation.a")
        refused = await request(
            workflow_socket,
            "delete",
            entity_id="automation.a",
            config_hash="h1",
            confirm=False,
        )
        deleted = await request(
            workflow_socket,
            "delete",
            entity_id="automation.a",
            config_hash="h1",
            confirm=True,
        )

    assert enabled["result"]["enabled"] is True
    assert disabled["result"]["enabled"] is False
    assert run["result"]["status"] == "succeeded"
    assert refused["success"] is False
    assert refused["error"]["code"] == "confirmation_required"
    assert deleted["result"]["status"] == "succeeded"
    native.async_set_enabled.assert_any_await("automation.a", True)
    native.async_set_enabled.assert_any_await("automation.a", False)
    native.async_run.assert_awaited_once_with("automation.a")
    native.async_delete.assert_awaited_once_with("automation.a", "h1")


async def test_create_revise_draft_select_confirm_and_cancel_share_b4_state_machine(
    workflow_socket,
):
    pending_selection = SimpleNamespace(
        selection_id="select-1",
        presentations=lambda: [
            {"presentation_id": "1", "display_summary": {"name": "厨房灯"}},
            {"presentation_id": "2", "display_summary": {"name": "书房灯"}},
        ],
    )
    pending_confirmation = SimpleNamespace(
        confirmation_id="confirm-1",
        operation="update",
    )
    draft = SimpleNamespace(
        draft_id="draft-1",
        status="awaiting_user",
        planner_ms=123.4,
        current_candidate={
            "operation": "update",
            "summary": "每天 7 点打开书房灯",
            "warnings": ["示例警告"],
            "ambiguities": [],
        },
        pending_selection=pending_selection,
        pending_confirmation=pending_confirmation,
        interaction_revision=4,
    )
    drafts = SimpleNamespace(
        async_get=AsyncMock(return_value=draft),
        async_foreground=AsyncMock(return_value=draft),
    )
    native = SimpleNamespace(
        async_get=AsyncMock(
            return_value={
                "entity_id": "automation.a",
                "config": {"alias": "旧自动化"},
                "config_hash": "h1",
                "enabled": True,
                "validation": None,
                "references": [],
            }
        )
    )
    fake = orchestrator(native, drafts)
    fake.start_workflow_plan.side_effect = [
        PlanningStartResult("planning_started", "draft-create", "task-create", "req-create"),
        PlanningStartResult("planning_started", "draft-revise", "task-revise", "req-revise"),
    ]
    fake.start_native_selection.return_value = PlanningStartResult(
        "planning_started", "draft-1", "task-1", "req-select"
    )
    fake.async_confirm_native.return_value = {
        "status": "succeeded",
        "entity_id": "automation.a",
        "commit_ms": 42.0,
    }
    fake.async_handle_native_manage.return_value = SimpleNamespace(
        data={"status": "discarded", "draft_id": "draft-1"}
    )

    with patch(
        "custom_components.tivoo.control_center.workflow_websocket.WorkflowOrchestrator.async_from_hass",
        AsyncMock(return_value=fake),
    ):
        created = await request(
            workflow_socket, "plan", text="每天早上开灯", request_id="req-create"
        )
        revised = await request(
            workflow_socket,
            "revise",
            entity_id="automation.a",
            text="改成每天七点",
            request_id="req-revise",
        )
        state = await request(workflow_socket, "draft", draft_id="draft-1")
        selected = await request(
            workflow_socket,
            "select",
            draft_id="draft-1",
            selection_id="select-1",
            presentation_id="2",
            request_id="req-select",
        )
        confirmed = await request(
            workflow_socket,
            "confirm",
            draft_id="draft-1",
            confirmation_id="confirm-1",
        )
        cancelled = await request(
            workflow_socket, "cancel", draft_id="draft-1", request_id="req-cancel"
        )

    assert created["result"]["status"] == "planning_started"
    assert revised["result"]["status"] == "planning_started"
    assert state["result"] == {
        "draft_id": "draft-1",
        "status": "awaiting_user",
        "summary": "每天 7 点打开书房灯",
        "operation": "update",
        "warnings": ["示例警告"],
        "ambiguities": [],
        "planner_ms": 123.4,
        "interaction_revision": 4,
        "selection": {
            "selection_id": "select-1",
            "choices": [
                {"presentation_id": "1", "display_summary": {"name": "厨房灯"}},
                {"presentation_id": "2", "display_summary": {"name": "书房灯"}},
            ],
        },
        "confirmation": {"confirmation_id": "confirm-1", "operation": "update"},
    }
    assert selected["result"]["status"] == "planning_started"
    assert confirmed["result"]["commit_ms"] == 42.0
    assert cancelled["result"]["status"] == "discarded"

    create_kwargs = fake.start_workflow_plan.await_args_list[0].kwargs
    assert create_kwargs["endpoint_id"].startswith("control_center:")
    revise_kwargs = fake.start_workflow_plan.await_args_list[1].kwargs
    assert revise_kwargs["target_entity_id"] == "automation.a"
    assert revise_kwargs["entity_query"] == "旧自动化"
    fake.start_native_selection.assert_awaited_once()
    fake.async_confirm_native.assert_awaited_once()
    fake.async_handle_native_manage.assert_awaited_once()


async def test_stale_revise_conflict_is_explicit(workflow_socket):
    fake = orchestrator(SimpleNamespace())
    fake.async_confirm_native.side_effect = NativeWorkflowError("conflict")
    with patch(
        "custom_components.tivoo.control_center.workflow_websocket.WorkflowOrchestrator.async_from_hass",
        AsyncMock(return_value=fake),
    ):
        response = await request(
            workflow_socket,
            "confirm",
            draft_id="draft-1",
            confirmation_id="confirm-1",
        )

    assert response["success"] is False
    assert response["error"]["code"] == "conflict"
