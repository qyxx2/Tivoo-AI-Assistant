"""Planner safety is enforced around the SDK/provider boundary, offline."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "services"))
from workflow_agent import agent as module
from workflow_agent.models import AutomationDetail, PlannerContext, WorkflowAgentError

CONFIG = {
    "alias": "Test",
    "triggers": [{"trigger": "time", "at": "09:00:00"}],
    "actions": [
        {
            "action": "input_boolean.turn_on",
            "target": {"entity_id": "input_boolean.test"},
        }
    ],
}


class Facts:
    def __init__(self, rows=None):
        self.calls = []
        self.rows = (
            rows
            if rows is not None
            else [{"entity_id": "input_boolean.test", "friendly_name": "Test"}]
        )

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "ha_get_skill_guide":
            return {"success": True, "content": "Use native HA triggers/actions."}
        if name == "ha_search":
            return {"success": True, "results": self.rows}
        if name == "ha_get_state":
            if arguments["entity_id"] != "input_boolean.test":
                raise RuntimeError("missing entity")
            return {
                "success": True,
                "data": {"entity_id": arguments["entity_id"], "state": "off"},
            }
        raise AssertionError(name)


class Gateway:
    async def get(self, entity_id, *, initialize_label=True):
        assert initialize_label is False
        return AutomationDetail(entity_id, CONFIG, "real-source-hash", False)


def settings(mode="chat_completions", **kwargs):
    return module.ProviderSettings(
        base_url="https://provider.example/v1",
        api_key="private-key",
        model="configured-model",
        api_mode=mode,
        **kwargs,
    )


@pytest.mark.parametrize(
    "mode,kind",
    [
        ("chat_completions", "OpenAIChatCompletionsModel"),
        ("responses", "OpenAIResponsesModel"),
    ],
)
def test_configured_provider_model_and_qualified_mode(mode, kind):
    model = module.build_model(
        settings(mode, responses_qualified=(mode == "responses"))
    )
    assert type(model).__name__ == kind
    assert model.model == "configured-model"
    assert str(model._client.base_url) == "https://provider.example/v1/"
    assert model._client.api_key == "private-key"


def test_unqualified_responses_and_secrets_in_repr_rejected():
    with pytest.raises(ValueError, match="qualified"):
        module.build_model(settings("responses"))
    assert "private-key" not in repr(settings())


@pytest.fixture
def planned(monkeypatch):
    async def enter(self):
        return self

    async def leave(self, *args):
        return None

    monkeypatch.setattr(module.MCPServerStreamableHttp, "__aenter__", enter)
    monkeypatch.setattr(module.MCPServerStreamableHttp, "__aexit__", leave)

    async def run(agent, input, **kwargs):
        assert kwargs["run_config"].tracing_disabled is True
        return SimpleNamespace(
            final_output=module.PlannerOutput(
                automation_config_json=json.dumps(CONFIG),
                summary="每天九点打开测试开关",
                ambiguities=[],
                warnings=[],
            )
        )

    monkeypatch.setattr(module.Runner, "run", run)


@pytest.fixture
def planner(planned):
    return module.WorkflowPlanner(
        settings(), mcp_url="http://ha-mcp/mcp", facts=Facts(), gateway=Gateway()
    )


async def test_only_explicit_read_catalog_exposed(planner, monkeypatch):
    from mcp.types import Tool

    async def raw_list(*args, **kwargs):
        return SimpleNamespace(
            next_cursor=None,
            tools=[
                Tool(name=n, inputSchema={"type": "object"})
                for n in (
                    "ha_get_skill_guide",
                    "ha_search",
                    "ha_config_get_automation",
                    "ha_config_set_automation",
                    "ha_config_remove_automation",
                    "ha_set_entity",
                    "ha_call_service",
                    "new_future_write",
                )
            ],
        )

    monkeypatch.setattr(module.MCPServerStreamableHttp, "_list_tools_page", raw_list)
    server = planner._server()
    assert server.tool_filter["allowed_tool_names"] == sorted(module.PLANNER_READ_TOOLS)
    # The same SDK filter used by planning filters a catalog containing write tools.
    server.session = SimpleNamespace()
    tools = await server.list_tools()
    assert {t.name for t in tools} == {
        "ha_get_skill_guide",
        "ha_search",
        "ha_config_get_automation",
    }


async def test_create_reads_guide_and_facts_before_model_and_never_writes(
    planner, monkeypatch
):
    async def run(agent, input, **kwargs):
        assert [c[0] for c in planner.facts.calls][:2] == [
            "ha_get_skill_guide",
            "ha_search",
        ]
        assert "Use native HA" in input
        return SimpleNamespace(
            final_output=module.PlannerOutput(
                automation_config_json=json.dumps(CONFIG),
                summary="Test",
                ambiguities=[],
                warnings=[],
            )
        )

    monkeypatch.setattr(module.Runner, "run", run)
    proposal = await planner.plan(
        "每天九点打开测试开关", PlannerContext(request_id="req")
    )
    assert proposal.request_id == "req"
    assert proposal.requires_confirmation is True
    assert proposal.automation_config == CONFIG
    assert proposal.proposal_id
    assert {c[0] for c in planner.facts.calls} <= module.PLANNER_READ_TOOLS


async def test_update_keeps_owned_target_and_real_hash(planner):
    result = await planner.plan(
        "改成九点",
        PlannerContext(
            request_id="update", operation="update", target_entity_id="automation.test"
        ),
    )
    assert result.target_entity_id == "automation.test"
    assert result.source_config_hash == "real-source-hash"
    assert result.operation == "update"


async def test_ambiguous_entities_return_candidates_without_model(planner, monkeypatch):
    planner.facts.rows = [
        {"entity_id": "light.one", "friendly_name": "台灯"},
        {"entity_id": "light.two", "friendly_name": "台灯"},
    ]

    async def forbidden(*args, **kwargs):
        raise AssertionError("Ambiguity must be resolved first")

    monkeypatch.setattr(module.Runner, "run", forbidden)
    result = await planner.plan(
        "回家后打开台灯", PlannerContext(request_id="r", entity_query="台灯")
    )
    assert result.automation_config is None
    assert len(result.ambiguities) == 2
    assert "light.one" in result.ambiguities[0]


@pytest.mark.parametrize(
    "config",
    [
        None,
        {},
        {"alias": "x", "actions": []},
        {
            **CONFIG,
            "actions": [
                {"action": "light.turn_on", "target": {"entity_id": "light.invented"}}
            ],
        },
    ],
)
async def test_invalid_or_unresolved_model_config_fails_closed(
    planner, monkeypatch, config
):
    async def run(*args, **kwargs):
        return SimpleNamespace(
            final_output=module.PlannerOutput(
                automation_config_json=json.dumps(config),
                summary="Test",
                ambiguities=[],
                warnings=[],
            )
        )

    monkeypatch.setattr(module.Runner, "run", run)
    with pytest.raises(WorkflowAgentError, match="proposal|config|reference"):
        await planner.plan("test", PlannerContext(request_id="r"))


async def test_provider_error_does_not_echo_key(planner, monkeypatch):
    async def run(*args, **kwargs):
        raise RuntimeError("private-key from provider")

    monkeypatch.setattr(module.Runner, "run", run)
    with pytest.raises(WorkflowAgentError) as exc:
        await planner.plan("test", PlannerContext(request_id="r"))
    assert "private-key" not in str(exc.value)
    assert exc.value.code == "planner_unavailable"


@pytest.mark.parametrize(
    "error", [ValueError("private-key"), RuntimeError("private-key")]
)
async def test_all_provider_exceptions_are_sanitized(planner, monkeypatch, error):
    async def run(*args, **kwargs):
        raise error

    monkeypatch.setattr(module.Runner, "run", run)
    with pytest.raises(WorkflowAgentError) as exc:
        await planner.plan("test", PlannerContext(request_id="r"))
    assert "private-key" not in str(exc.value)


async def test_ambiguity_output_cannot_store_credentials(planner, monkeypatch):
    async def run(*args, **kwargs):
        return SimpleNamespace(
            final_output=module.PlannerOutput(
                automation_config_json=None,
                summary="private-key",
                ambiguities=["which entity?"],
                warnings=[],
            )
        )

    monkeypatch.setattr(module.Runner, "run", run)
    with pytest.raises(WorkflowAgentError, match="proposal"):
        await planner.plan("test", PlannerContext(request_id="r"))


async def test_default_discovery_with_duplicate_names_never_guesses(
    planner, monkeypatch
):
    planner.facts.rows = [
        {"entity_id": "light.one", "friendly_name": "台灯"},
        {"entity_id": "light.two", "friendly_name": "台灯"},
    ]

    async def forbidden(*args, **kwargs):
        raise AssertionError("ambiguous discovery reached model")

    monkeypatch.setattr(module.Runner, "run", forbidden)
    result = await planner.plan("回家后打开台灯", PlannerContext(request_id="r"))
    assert result.automation_config is None
    assert len(result.ambiguities) == 2


async def test_model_cannot_replace_users_selected_entity(planner):
    # Stub returns input_boolean.test; both entities exist, but user chose other.
    planner.facts.rows.append(
        {"entity_id": "input_boolean.other", "friendly_name": "Other"}
    )
    with pytest.raises(WorkflowAgentError, match="selected"):
        await planner.plan(
            "test",
            PlannerContext(
                request_id="r",
                entity_query="switch",
                selected_entity_id="input_boolean.other",
            ),
        )


@pytest.mark.parametrize(
    "config",
    [
        {"alias": 7, "triggers": "x", "actions": 120},
        {**CONFIG, "actions": [{"action": "script.fictional"}]},
        {
            **CONFIG,
            "actions": [{"action": "light.turn_on", "target": {"area_id": "invented"}}],
        },
        {
            **CONFIG,
            "actions": [
                {"action": "light.turn_on", "target": {"device_id": "invented"}}
            ],
        },
    ],
)
async def test_malformed_or_unresolved_native_references_rejected(
    planner, monkeypatch, config
):
    async def facts(name, arguments):
        if name == "ha_list_floors_areas":
            return {
                "success": True,
                "floors": [],
                "unassigned_areas": [],
                "orphaned_areas": [],
            }
        if name == "ha_get_device":
            raise RuntimeError("device not found")
        return await Facts().call_tool(name, arguments)

    planner.facts.call_tool = facts

    async def run(*args, **kwargs):
        return SimpleNamespace(
            final_output=module.PlannerOutput(
                automation_config_json=json.dumps(config),
                summary="test",
                ambiguities=[],
                warnings=[],
            )
        )

    monkeypatch.setattr(module.Runner, "run", run)
    with pytest.raises(WorkflowAgentError, match="config|reference"):
        await planner.plan("test", PlannerContext(request_id="r"))


async def test_update_planning_without_label_never_initializes_it(planner):
    from workflow_agent.mcp import HaMcpGateway

    calls = []

    class NoLabel:
        async def call_tool(self, name, arguments):
            calls.append(name)
            return {"success": True, "labels": []}

    planner.gateway = HaMcpGateway(NoLabel())
    with pytest.raises(WorkflowAgentError):
        await planner.plan(
            "update",
            PlannerContext(
                request_id="r",
                operation="update",
                target_entity_id="automation.unowned",
            ),
        )
    assert calls == ["ha_config_get_label"]
