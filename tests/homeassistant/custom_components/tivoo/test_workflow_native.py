"""B2 Proposal payloads reuse durable drafts, ownership and one-shot confirmation."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from custom_components.tivoo.workflows.drafts import DraftStore
from custom_components.tivoo.workflows.errors import WorkflowCommandError
from custom_components.tivoo.workflows.native_client import (
    NativeWorkflowError,
    WorkflowAgentClient,
)
from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator


@pytest.fixture
def proposal():
    return {
        "proposal_id": "p1",
        "request_id": "request1",
        "operation": "create",
        "target_entity_id": None,
        "source_config_hash": None,
        "automation_config": {
            "alias": "Test",
            "triggers": [{"trigger": "time", "at": "09:00:00"}],
            "actions": [
                {
                    "action": "input_boolean.turn_on",
                    "target": {"entity_id": "input_boolean.test"},
                }
            ],
        },
        "summary": "每天九点打开测试开关",
        "ambiguities": [],
        "warnings": [],
        "requires_confirmation": True,
    }


class Client:
    def __init__(self, proposal):
        self.proposal = proposal
        self.committed = []
        self.plans = 0
        self.config_hash = "h1"
        self.fail = False

    async def async_plan(self, text, context):
        self.plans += 1
        return deepcopy({**self.proposal, "request_id": context["request_id"]})

    async def async_commit(self, proposal):
        self.committed.append(deepcopy(proposal))
        if self.fail:
            raise NativeWorkflowError("unavailable")
        return {
            "status": "succeeded",
            "entity_id": "automation.test",
            "detail": {"config_hash": "h2"},
        }

    async def async_get(self, entity_id):
        return {"entity_id": entity_id, "config_hash": self.config_hash}


@pytest.fixture
def boundary(hass, tmp_path, proposal):
    hass.config.config_dir = str(tmp_path)
    store = DraftStore(hass)
    client = Client(proposal)
    return WorkflowOrchestrator(hass, native_client=client, drafts=store), store, client


async def stage(boundary):
    orchestrator, _store, _client = boundary
    return await orchestrator.async_plan_native(
        "每天九点", endpoint_id="living", request_id="request1", source_turn_id="turn"
    )


async def test_confirm_commits_exact_saved_proposal_without_second_model_call(boundary):
    orchestrator, store, client = boundary
    draft = await stage(boundary)
    assert client.committed == []
    saved = deepcopy(draft.current_candidate)
    assert draft.proposal_id == saved["proposal_id"] == "p1"
    client.proposal["automation_config"]["alias"] = "Changed model output"
    result = await orchestrator.async_confirm_native(
        draft.draft_id, draft.pending_confirmation.confirmation_id, endpoint_id="living"
    )
    assert result["status"] == "succeeded"
    assert client.committed == [saved]
    assert client.plans == 1
    assert (await store.async_get(draft.draft_id)).status == "committed"
    with pytest.raises(WorkflowCommandError):
        await orchestrator.async_confirm_native(
            draft.draft_id,
            draft.pending_confirmation.confirmation_id,
            endpoint_id="living",
        )
    assert len(client.committed) == 1


async def test_native_wrong_endpoint_or_modified_payload_cannot_confirm(boundary):
    orchestrator, store, client = boundary
    draft = await stage(boundary)
    token = draft.pending_confirmation.confirmation_id
    with pytest.raises(WorkflowCommandError, match="no_foreground"):
        await orchestrator.async_confirm_native(
            draft.draft_id, token, endpoint_id="bedroom"
        )
    mutated = deepcopy(draft.current_candidate)
    mutated["automation_config"]["alias"] = "Silent change"
    await store.async_update(draft.draft_id, current_candidate=mutated)
    with pytest.raises(WorkflowCommandError, match="stale|conflict"):
        await orchestrator.async_confirm_native(
            draft.draft_id, token, endpoint_id="living"
        )
    assert client.committed == []


async def test_native_ambiguities_wait_for_user_and_cannot_commit(boundary):
    orchestrator, _store, client = boundary
    client.proposal.update(
        automation_config=None, ambiguities=["台灯 light.one", "台灯 light.two"]
    )
    draft = await stage(boundary)
    assert draft.status == "awaiting_user"
    assert draft.pending_confirmation is None
    assert draft.current_candidate["ambiguities"] == [
        "台灯 light.one",
        "台灯 light.two",
    ]
    with pytest.raises(WorkflowCommandError):
        await orchestrator.async_confirm_native(
            draft.draft_id, "invented", endpoint_id="living"
        )
    assert client.committed == []


async def test_native_update_retains_hash_and_stale_confirmation_rejected(boundary):
    orchestrator, _store, client = boundary
    client.proposal.update(
        operation="update", target_entity_id="automation.test", source_config_hash="h1"
    )
    draft = await orchestrator.async_plan_native(
        "改成九点",
        endpoint_id="living",
        request_id="request1",
        source_turn_id="turn",
        target_entity_id="automation.test",
    )
    client.config_hash = "external-change"
    with pytest.raises(WorkflowCommandError, match="conflict"):
        await orchestrator.async_confirm_native(
            draft.draft_id,
            draft.pending_confirmation.confirmation_id,
            endpoint_id="living",
        )
    assert client.committed == []


async def test_native_confirmation_expires_and_restart_requires_new_confirmation(
    boundary, hass
):
    orchestrator, store, client = boundary
    draft = await stage(boundary)
    expired = replace(
        draft.pending_confirmation,
        expires_at=(datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
    )
    await store.async_update(draft.draft_id, pending_confirmation=expired)
    store._clock = lambda: datetime.now(UTC) + timedelta(minutes=3)
    with pytest.raises(WorkflowCommandError, match="expired"):
        await orchestrator.async_confirm_native(
            draft.draft_id, expired.confirmation_id, endpoint_id="living"
        )
    restored = DraftStore(hass)
    await restored.async_recover()
    recovered = await restored.async_get(draft.draft_id)
    assert recovered.current_candidate["proposal_id"] == "p1"
    assert recovered.status == "paused"
    assert recovered.pending_confirmation is None
    assert client.committed == []


async def test_http_client_keeps_long_total_but_bounds_sidecar_connect_timeout():
    import aiohttp

    class FailingSession:
        def __init__(self):
            self.timeout = None

        def request(self, *args, timeout=None, **kwargs):
            self.timeout = timeout
            raise aiohttp.ClientConnectionError("sidecar unavailable")

    session = FailingSession()
    client = WorkflowAgentClient(
        session, "http://agent", "internal-token", timeout_seconds=100
    )

    with pytest.raises(NativeWorkflowError) as err:
        await client.async_list()

    assert err.value.code == "unavailable"
    assert session.timeout.total == 100
    assert session.timeout.connect == 3


async def test_http_client_uses_bearer_and_translates_conflict(
    aioclient_mock, proposal
):
    import asyncio

    aioclient_mock.post("http://agent/v1/plan", json={"ok": True, "proposal": proposal})
    aioclient_mock.post(
        "http://agent/v1/commit", status=409, json={"ok": False, "error": "conflict"}
    )
    async with aioclient_mock.create_session(asyncio.get_running_loop()) as session:
        client = WorkflowAgentClient(session, "http://agent", "internal-token")
        result = await client.async_plan("test", {"request_id": "r"})
        assert result["proposal_id"] == "p1"
        assert (
            aioclient_mock.mock_calls[0][3]["Authorization"] == "Bearer internal-token"
        )
        with pytest.raises(NativeWorkflowError) as err:
            await client.async_commit(proposal)
        assert err.value.code == "conflict"


async def test_native_entity_selection_uses_saved_candidates_and_one_shot_token(
    boundary,
):
    from custom_components.tivoo.workflows.interaction import NativeProposalResolver

    _orchestrator, store, client = boundary
    client.proposal.update(
        automation_config=None, ambiguities=["台灯 (light.one)", "台灯 (light.two)"]
    )
    draft = await stage(boundary)
    pending = draft.pending_selection
    assert pending is not None
    selected = await store.async_select(
        draft.draft_id,
        "2",
        selection_id=pending.selection_id,
        endpoint_id="living",
        resolver=NativeProposalResolver(client, draft.current_candidate),
    )
    assert selected.stable_ref == "light.two"
    with pytest.raises(WorkflowCommandError):
        await store.async_select(
            draft.draft_id,
            "1",
            selection_id=pending.selection_id,
            endpoint_id="living",
            resolver=NativeProposalResolver(client, draft.current_candidate),
        )
    assert client.committed == []


async def test_selection_replans_same_draft_from_saved_request_then_confirms(boundary):
    orchestrator, _store, client = boundary
    complete = deepcopy(client.proposal)
    client.proposal.update(
        automation_config=None, ambiguities=["台灯 (light.one)", "台灯 (light.two)"]
    )
    draft = await stage(boundary)
    original_task = draft.task_session_id
    contexts = []

    async def selected_plan(text, context):
        assert text == "每天九点"
        contexts.append(deepcopy(context))
        return deepcopy(complete)

    client.async_plan = selected_plan
    selected = await orchestrator.async_select_native(
        draft.draft_id,
        "2",
        selection_id=draft.pending_selection.selection_id,
        endpoint_id="living",
    )
    assert selected.draft_id == draft.draft_id
    assert selected.task_session_id == original_task
    assert contexts[0]["selected_entity_id"] == "light.two"
    assert contexts[0]["request_id"] == "request1"
    assert selected.pending_confirmation is not None
    result = await orchestrator.async_confirm_native(
        selected.draft_id,
        selected.pending_confirmation.confirmation_id,
        endpoint_id="living",
    )
    assert result["status"] == "succeeded"
    assert len(client.committed) == 1


async def test_selection_plan_failure_releases_foreground_instead_of_stranding(
    boundary,
):
    orchestrator, store, client = boundary
    client.proposal.update(
        automation_config=None, ambiguities=["台灯 (light.one)", "台灯 (light.two)"]
    )
    draft = await stage(boundary)

    async def fail(*args, **kwargs):
        raise NativeWorkflowError("planner_unavailable")

    client.async_plan = fail
    with pytest.raises(NativeWorkflowError):
        await orchestrator.async_select_native(
            draft.draft_id,
            "1",
            selection_id=draft.pending_selection.selection_id,
            endpoint_id="living",
        )
    updated = await store.async_get(draft.draft_id)
    assert updated.status == "failed"
    assert updated.pending_selection is None
    assert store.foreground.get("living") is None


async def test_http_client_supports_native_read_manage_without_planner(
    aioclient_mock,
):
    import asyncio

    aioclient_mock.get(
        "http://agent/v1/workflows",
        json={
            "ok": True,
            "workflows": [
                {
                    "entity_id": "automation.morning",
                    "alias": "早安",
                    "enabled": True,
                    "config_hash": "h1",
                }
            ],
        },
    )
    aioclient_mock.get(
        "http://agent/v1/workflows/automation.morning/traces?limit=3",
        json={
            "ok": True,
            "traces": [{"run_id": "r1", "state": "stopped", "timestamp": None, "raw": None}],
        },
    )
    aioclient_mock.post(
        "http://agent/v1/workflows/automation.morning/disable",
        json={
            "ok": True,
            "workflow": {
                "entity_id": "automation.morning",
                "config": {"alias": "早安"},
                "config_hash": "h2",
                "enabled": False,
                "validation": None,
                "references": None,
                "entity": None,
            },
        },
    )
    aioclient_mock.post(
        "http://agent/v1/workflows/automation.morning/run",
        json={
            "ok": True,
            "result": {
                "status": "accepted",
                "entity_id": "automation.morning",
                "message": "requested",
            },
        },
    )
    aioclient_mock.delete(
        "http://agent/v1/workflows/automation.morning",
        json={
            "ok": True,
            "result": {
                "status": "succeeded",
                "entity_id": "automation.morning",
                "message": "",
            },
        },
    )

    async with aioclient_mock.create_session(asyncio.get_running_loop()) as session:
        client = WorkflowAgentClient(session, "http://agent", "internal-token")
        rows = await client.async_list()
        traces = await client.async_traces("automation.morning", limit=3)
        detail = await client.async_set_enabled("automation.morning", False)
        run = await client.async_run("automation.morning")
        deleted = await client.async_delete("automation.morning", "h2")

    assert rows[0]["entity_id"] == "automation.morning"
    assert traces[0]["run_id"] == "r1"
    assert detail["enabled"] is False
    assert run["status"] == "accepted"
    assert deleted["status"] == "succeeded"


class NativeReadClient:
    async def async_list(self):
        return [
            {
                "entity_id": "automation.morning",
                "alias": "早安",
                "enabled": True,
                "config_hash": "h1",
            }
        ]

    async def async_get(self, entity_id):
        assert entity_id == "automation.morning"
        return {
            "entity_id": entity_id,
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

    async def async_traces(self, entity_id, *, limit=10):
        assert entity_id == "automation.morning"
        assert limit >= 1
        return [{"run_id": "run-1", "state": "stopped", "timestamp": "2026-12-02T12:00:00+00:00"}]


async def test_b6_native_read_does_not_require_legacy_runtime(hass):
    orchestrator = WorkflowOrchestrator(hass, native_client=NativeReadClient())

    listed = await orchestrator.async_read("workflow_list", {})
    assert listed["status"] == "ok"
    assert listed["items"][0]["workflow_id"] == "automation.morning"
    assert listed["items"][0]["name"] == "早安"
    assert listed["items"][0]["enabled"] is True

    detail = await orchestrator.async_read(
        "workflow_get", {"workflow_id": "automation.morning"}
    )
    assert detail["status"] == "ok"
    assert detail["item"]["config_hash"] == "h1"

    runs = await orchestrator.async_read(
        "workflow_recent_runs", {"workflow_id": "automation.morning", "limit": 5}
    )
    assert runs["status"] == "ok"
    assert runs["items"][0]["run_id"] == "run-1"
