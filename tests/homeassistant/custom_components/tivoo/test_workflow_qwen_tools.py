"""Qwen workflow tools read HA-native workflow-agent facts only."""

import json
from copy import deepcopy

import probatio
import pytest
from custom_components.tivoo.workflows.native_client import NativeWorkflowError
from custom_components.tivoo.workflows.orchestrator import (
    _NATIVE_ORCHESTRATOR_DATA,
    WorkflowOrchestrator,
)
from homeassistant.core import Context
from homeassistant.helpers.llm import LLMContext, ToolInput


class NativeReadClient:
    def __init__(self):
        self.rows = [
            {
                "entity_id": "automation.morning",
                "alias": "早安",
                "enabled": True,
                "config_hash": "h1",
            }
        ]
        self.details = {
            "automation.morning": {
                "entity_id": "automation.morning",
                "config": {
                    "alias": "早安",
                    "triggers": [{"trigger": "time", "at": "07:00:00"}],
                    "conditions": [],
                    "actions": [],
                },
                "config_hash": "h1",
                "enabled": True,
                "validation": {"valid": True},
                "references": {},
            }
        }
        self.trace_rows = {
            "automation.morning": [
                {
                    "run_id": "run-1",
                    "state": "stopped",
                    "timestamp": "2026-12-02T12:00:00+00:00",
                    "raw": {"private": "must-not-leak"},
                }
            ]
        }

    async def async_list(self):
        return deepcopy(self.rows)

    async def async_get(self, entity_id):
        if entity_id not in self.details:
            raise NativeWorkflowError("not_found")
        return deepcopy(self.details[entity_id])

    async def async_traces(self, entity_id, *, limit=10):
        return deepcopy(self.trace_rows.get(entity_id, []))[:limit]


def context():
    return LLMContext(
        platform="mcp_server",
        context=Context(),
        language="zh",
        assistant="mcp_server",
        device_id=None,
    )


def tools():
    from custom_components.tivoo.llm import workflow_tools

    return {tool.name.removeprefix("tivoo__"): tool for tool in workflow_tools()}


async def call(hass, name, **args):
    tool = tools()[name]
    return (await tool.async_call(hass, ToolInput(tool.name, args), context())).data


@pytest.fixture
def native(hass):
    client = NativeReadClient()
    hass.data[_NATIVE_ORCHESTRATOR_DATA] = WorkflowOrchestrator(
        hass, native_client=client
    )
    return client


async def test_qwen_reads_native_list_detail_and_traces_without_legacy_runtime(
    hass, native
):
    listed = await call(hass, "workflow_list")
    assert listed["status"] == "ok"
    assert listed["items"][0]["workflow_id"] == "automation.morning"
    assert listed["items"][0]["name"] == "早安"
    assert listed["items"][0]["enabled"] is True

    detail = await call(hass, "workflow_get", workflow_id="automation.morning")
    assert detail["status"] == "ok"
    assert detail["item"]["config_hash"] == "h1"

    runs = await call(
        hass, "workflow_recent_runs", workflow_id="automation.morning", limit=5
    )
    assert runs["status"] == "ok"
    assert runs["items"][0]["run_id"] == "run-1"
    assert runs["items"][0]["status"] == "accepted_unverified"
    assert "private" not in json.dumps(runs)

    run = await call(hass, "workflow_run_get", run_id="run-1")
    assert run["status"] == "ok"
    assert run["item"]["run_id"] == "run-1"


async def test_qwen_search_ambiguity_is_presentation_only(hass, native):
    native.rows.append(
        {
            "entity_id": "automation.morning_alt",
            "alias": "早安备用",
            "enabled": False,
            "config_hash": "h2",
        }
    )
    result = await call(hass, "workflow_search", query="早安")
    assert result["status"] == "ok"
    assert result["selection_required"] is True
    assert len(result["items"]) == 2
    assert all("presentation_id" in row for row in result["items"])
    assert "workflow_id" not in json.dumps(result)
    assert "config_hash" not in json.dumps(result)


async def test_qwen_native_read_failures_are_not_empty_truth(hass, native):
    async def fail():
        raise NativeWorkflowError("unavailable")

    native.async_list = fail
    result = await call(hass, "workflow_list")
    assert result["status"] == "unavailable"


async def test_qwen_missing_native_boundary_is_unavailable(hass):
    result = await call(hass, "workflow_list")
    assert result["status"] == "unavailable"


async def test_qwen_native_facts_are_bounded(hass, native):
    native.rows = [
        {
            "entity_id": f"automation.row_{index}",
            "alias": "汉" * 4000,
            "enabled": True,
            "config_hash": f"h{index}",
        }
        for index in range(50)
    ]
    result = await call(hass, "workflow_list", limit=50)
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 32768
    assert result["truncated"] is True


@pytest.mark.parametrize(
    "name",
    [
        "workflow_search",
        "workflow_get",
        "workflow_list",
        "workflow_recent_runs",
        "workflow_run_get",
    ],
)
def test_qwen_workflow_read_schemas_reject_mutation_parameters(name):
    tool = tools()[name]
    assert tool.annotations.read_only
    base = (
        {"query": "a"}
        if name == "workflow_search"
        else {"workflow_id": "automation.a"}
        if name == "workflow_get"
        else {"run_id": "run-a"}
        if name == "workflow_run_get"
        else {}
    )
    for key in (
        "expected_revision",
        "create",
        "delete",
        "update",
        "enable",
        "steps",
        "candidate",
    ):
        with pytest.raises(probatio.Invalid):
            tool.parameters({**base, key: True})


async def test_qwen_workflow_tool_discovery_keeps_device_tools(
    hass, enable_custom_integrations
):
    from test_tivoo_llm import _assist_api, _create_users, _loaded_entry, _setup_llm

    await _setup_llm(hass)
    await _loaded_entry(hass)
    _, user = await _create_users(hass)
    api = await _assist_api(hass, user)
    names = {tool.name for tool in api.tools}
    assert {"tivoo__StopCountdown", "tivoo__workflow_list"} <= names


def test_qwen_has_no_workflow_write_or_general_deep_routing_authority():
    names = set(tools())
    assert "handoff_workflow_request" not in names
    assert "delegate_reasoning" not in names
    assert "workflow_recent_voice_links" not in names
