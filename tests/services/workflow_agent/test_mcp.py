from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services"))

from workflow_agent.mcp import (
    READ_TOOL_ALLOWLIST,
    HaMcpGateway,
    HaMcpToolError,
    StreamableHaMcpClient,
)
from workflow_agent.models import WorkflowConflict, WorkflowOwnershipError


class FakeMcp:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, dict(arguments)))
        if name == "ha_config_get_label" and not arguments:
            return {
                "success": True,
                "labels": [
                    {"label_id": "tivoo_workflow", "name": "Tivoo Workflow"},
                    {"label_id": "other", "name": "Other"},
                ],
            }
        if name == "ha_config_get_label":
            assert arguments == {"label_id": "tivoo_workflow"}
            return {
                "success": True,
                "label_id": "tivoo_workflow",
                "related": {
                    "automation": ["automation.tivoo_one"],
                    "entity": ["automation.tivoo_one", "light.ordinary"],
                },
            }
        if name == "ha_get_state":
            assert arguments == {
                "entity_id": "automation.tivoo_one",
                "fields": ["state"],
            }
            return {
                "success": True,
                "entity_id": "automation.tivoo_one",
                "state": "on",
            }
        if name == "ha_config_get_automation":
            entity_id = arguments["entity_id"]
            if entity_id == "automation.tivoo_one":
                return {
                    "success": True,
                    "automation_id": entity_id,
                    "config_hash": "hash-one",
                    "config": {"alias": "Tivoo One"},
                    "entity": {"entity_id": entity_id},
                    "validation": None,
                    "references": {},
                }
            raise AssertionError(f"ordinary automation must not be read: {entity_id}")
        raise AssertionError(f"unexpected tool call: {name} {arguments}")


@pytest.mark.asyncio
async def test_list_owned_uses_label_related_only() -> None:
    fake = FakeMcp()
    gateway = HaMcpGateway(fake)

    rows = await gateway.list_owned()

    assert {row.entity_id for row in rows} == {"automation.tivoo_one"}
    assert all(
        args.get("entity_id") != "automation.ordinary"
        for name, args in fake.calls
        if name == "ha_config_get_automation"
    )


def test_read_tool_allowlist_has_no_write_tools() -> None:
    assert "ha_config_set_automation" not in READ_TOOL_ALLOWLIST
    assert "ha_config_remove_automation" not in READ_TOOL_ALLOWLIST
    assert "ha_set_entity" not in READ_TOOL_ALLOWLIST
    assert "ha_call_service" not in READ_TOOL_ALLOWLIST


class MissingLabelMcp(FakeMcp):
    def __init__(self) -> None:
        super().__init__()
        self.list_count = 0

    async def call_tool(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, dict(arguments)))
        if name == "ha_config_get_label" and not arguments:
            self.list_count += 1
            return {"success": True, "labels": []}
        if name == "ha_config_set_label":
            assert arguments == {"name": "Tivoo Workflow"}
            return {
                "success": True,
                "label_id": "tivoo_workflow_42",
                "label_data": {
                    "label_id": "tivoo_workflow_42",
                    "name": "Tivoo Workflow",
                },
            }
        if name == "ha_config_get_label":
            assert arguments == {"label_id": "tivoo_workflow_42"}
            return {
                "success": True,
                "label_id": "tivoo_workflow_42",
                "label": {
                    "label_id": "tivoo_workflow_42",
                    "name": "Tivoo Workflow",
                },
                "related": {"automation": []},
            }
        raise AssertionError(f"unexpected tool call: {name} {arguments}")


@pytest.mark.asyncio
async def test_missing_ownership_label_is_created_and_cached() -> None:
    fake = MissingLabelMcp()
    gateway = HaMcpGateway(fake)

    assert await gateway.list_owned() == []
    assert await gateway.list_owned() == []

    assert fake.list_count == 1
    assert sum(name == "ha_config_set_label" for name, _ in fake.calls) == 1


class StateMcp(FakeMcp):
    async def call_tool(self, name: str, arguments: dict) -> dict:
        if name == "ha_get_state":
            assert arguments == {"entity_id": "automation.tivoo_one", "fields": ["state"]}
            return {
                "data": {"state": "off"},
                "metadata": {"timestamp_format": "ISO 8601 (UTC)"},
            }
        return await super().call_tool(name, arguments)


@pytest.mark.asyncio
async def test_get_reads_runtime_enabled_state_from_ha() -> None:
    gateway = HaMcpGateway(StateMcp())

    detail = await gateway.get("automation.tivoo_one")

    assert detail.enabled is False


class _Text:
    def __init__(self, text: str) -> None:
        self.text = text


class _Result:
    def __init__(self, text: str, *, is_error: bool = False) -> None:
        self.content = [_Text(text)]
        self.is_error = is_error


class _FakeServer:
    def __init__(self, result: _Result) -> None:
        self.result = result
        self.calls: list[tuple[str, dict]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, dict(arguments)))
        return self.result


@pytest.mark.asyncio
async def test_streamable_client_passes_url_auth_and_decodes_json() -> None:
    captured: dict = {}
    server = _FakeServer(_Result('{"success":true,"state":"on"}'))

    def factory(**kwargs):
        captured.update(kwargs)
        return server

    client = StreamableHaMcpClient(
        "http://ha-mcp.internal/mcp",
        authorization="Bearer test-token",
        timeout=7,
        server_factory=factory,
    )

    payload = await client.call_tool("ha_get_state", {"entity_id": "automation.x"})

    assert payload == {"success": True, "state": "on"}
    assert captured["params"] == {
        "url": "http://ha-mcp.internal/mcp",
        "timeout": 7,
        "headers": {"Authorization": "Bearer test-token"},
    }
    assert server.calls == [("ha_get_state", {"entity_id": "automation.x"})]


@pytest.mark.asyncio
async def test_streamable_client_translates_mcp_error() -> None:
    server = _FakeServer(
        _Result(
            '{"success":false,"error":{"code":"RESOURCE_NOT_FOUND","message":"gone"}}',
            is_error=True,
        )
    )
    client = StreamableHaMcpClient(
        "http://ha-mcp.internal/mcp",
        server_factory=lambda **kwargs: server,
    )

    with pytest.raises(HaMcpToolError) as error:
        await client.call_tool("ha_config_get_automation", {"entity_id": "automation.x"})

    assert error.value.code == "RESOURCE_NOT_FOUND"


@pytest.mark.asyncio
async def test_get_rejects_unowned_automation_before_reading_config() -> None:
    fake = FakeMcp()
    gateway = HaMcpGateway(fake)

    with pytest.raises(WorkflowOwnershipError):
        await gateway.get("automation.ordinary")

    assert not any(
        name == "ha_config_get_automation"
        and args.get("entity_id") == "automation.ordinary"
        for name, args in fake.calls
    )


class MutationMcp:
    def __init__(self, *, label_failure: bool = False, stale_update: bool = False) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.label_failure = label_failure
        self.stale_update = stale_update
        self.deleted: list[str] = []
        self.configs = {
            "automation.x": {
                "success": True,
                "automation_id": "automation.x",
                "config_hash": "fresh-hash",
                "config": {"alias": "X", "triggers": [], "actions": []},
                "entity": {"entity_id": "automation.x"},
                "validation": None,
                "references": {},
            }
        }
        self.owned = {"automation.x"}

    async def call_tool(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, dict(arguments)))
        if name == "ha_config_get_label" and not arguments:
            return {
                "success": True,
                "labels": [{"label_id": "tivoo_workflow", "name": "Tivoo Workflow"}],
            }
        if name == "ha_config_get_label":
            return {
                "success": True,
                "label_id": "tivoo_workflow",
                "related": {"automation": sorted(self.owned)},
            }
        if name == "ha_get_skill_guide":
            return {
                "success": True,
                "content": "Acknowledgment key: ack-now — strict best-practices mode is ON",
            }
        if name == "ha_config_set_automation" and "config" in arguments and "entity_id" not in arguments:
            assert arguments["BestPracticeKey"] == "ack-now"
            self.configs["automation.new"] = {
                "success": True,
                "automation_id": "automation.new",
                "config_hash": "new-hash",
                "config": dict(arguments["config"]),
                "entity": {"entity_id": "automation.new"},
                "validation": None,
                "references": {},
            }
            return {
                "success": True,
                "operation": "created",
                "automation_id": "automation.new",
                "config_hash": "new-hash",
            }
        if name == "ha_set_entity":
            assert arguments == {
                "entity_id": "automation.new",
                "labels": ["tivoo_workflow"],
                "label_operation": "add",
            }
            if self.label_failure:
                raise HaMcpToolError(
                    "SERVICE_CALL_FAILED",
                    "label write failed",
                )
            self.owned.add("automation.new")
            return {"success": True}
        if name == "ha_config_get_automation":
            entity_id = arguments["entity_id"]
            if entity_id not in self.configs:
                raise HaMcpToolError("RESOURCE_NOT_FOUND", "not found")
            return dict(self.configs[entity_id])
        if name == "ha_get_state":
            entity_id = arguments["entity_id"]
            return {"data": {"entity_id": entity_id, "state": "on"}}
        if name == "ha_config_remove_automation":
            entity_id = arguments["entity_id"]
            self.deleted.append(entity_id)
            self.configs.pop(entity_id, None)
            self.owned.discard(entity_id)
            return {"success": True, "automation_id": entity_id}
        if name == "ha_config_set_automation" and arguments.get("entity_id") == "automation.x":
            assert arguments["BestPracticeKey"] == "ack-now"
            if self.stale_update and "config" in arguments:
                raise HaMcpToolError(
                    "SERVICE_CALL_FAILED",
                    "Automation was modified since read; use fresh config_hash",
                )
            if "config" in arguments:
                self.configs["automation.x"] = {
                    **self.configs["automation.x"],
                    "config_hash": "updated-hash",
                    "config": dict(arguments["config"]),
                }
            return {"success": True, "automation_id": "automation.x"}
        if name == "ha_call_service":
            assert arguments["domain"] == "automation"
            assert arguments["service"] == "trigger"
            assert arguments["entity_id"] == "automation.x"
            assert arguments["data"] == {"skip_condition": False}
            assert arguments["wait"] is False
            return {"success": True, "message": "service call accepted"}
        if name == "ha_get_automation_traces":
            return {
                "success": True,
                "traces": [
                    {"run_id": "r1", "state": "stopped", "script_execution": "finished"}
                ],
            }
        raise AssertionError(f"unexpected tool call: {name} {arguments}")


@pytest.mark.asyncio
async def test_create_assigns_label_and_reads_back() -> None:
    fake = MutationMcp()
    gateway = HaMcpGateway(fake)

    detail = await gateway.create({"alias": "New", "triggers": [], "actions": []}, "req-1")

    assert detail.entity_id == "automation.new"
    assert detail.config_hash == "new-hash"
    assert "automation.new" in fake.owned
    assert fake.deleted == []


@pytest.mark.asyncio
async def test_create_leaves_automation_identity_to_ha() -> None:
    fake = MutationMcp()
    gateway = HaMcpGateway(fake)

    await gateway.create(
        {
            "id": "planner_chosen_id",
            "alias": "New",
            "triggers": [],
            "actions": [],
        },
        "req-1",
    )

    create_call = next(
        args
        for name, args in fake.calls
        if name == "ha_config_set_automation" and "config" in args
    )
    assert create_call["config"] == {
        "alias": "New",
        "triggers": [],
        "actions": [],
    }


@pytest.mark.asyncio
async def test_create_label_failure_deletes_new_automation() -> None:
    fake = MutationMcp(label_failure=True)
    gateway = HaMcpGateway(fake)

    with pytest.raises(HaMcpToolError, match="label write failed"):
        await gateway.create({"alias": "New", "triggers": [], "actions": []}, "req-1")

    assert fake.deleted == ["automation.new"]
    assert "automation.new" not in fake.configs


@pytest.mark.asyncio
async def test_update_rejects_stale_config_hash() -> None:
    fake = MutationMcp(stale_update=True)
    gateway = HaMcpGateway(fake)

    with pytest.raises(WorkflowConflict):
        await gateway.update(
            "automation.x",
            "old-hash",
            {"alias": "X2", "triggers": [], "actions": []},
        )


@pytest.mark.asyncio
async def test_enable_run_traces_and_delete_are_deterministic() -> None:
    fake = MutationMcp()
    gateway = HaMcpGateway(fake)

    enabled = await gateway.set_enabled("automation.x", True)
    run = await gateway.run("automation.x")
    traces = await gateway.traces("automation.x", 3)
    await gateway.delete("automation.x")

    assert enabled.entity_id == "automation.x"
    assert enabled.enabled is True
    assert run.status == "requested"
    assert traces[0].run_id == "r1"
    assert fake.deleted == ["automation.x"]


@pytest.mark.asyncio
async def test_update_rejects_empty_config_hash_before_write() -> None:
    fake = MutationMcp()
    gateway = HaMcpGateway(fake)

    with pytest.raises(WorkflowConflict):
        await gateway.update(
            "automation.x",
            "",
            {"alias": "X2", "triggers": [], "actions": []},
        )

    assert not any(
        name == "ha_config_set_automation" and "config" in args
        for name, args in fake.calls
    )
