
import asyncio
from copy import deepcopy

import pytest
from custom_components.tivoo.workflows.drafts import DraftStore
from custom_components.tivoo.workflows.orchestrator import (
    AuthoritativeSpeechFacts,
    PlanningStartResult,
    WorkflowOrchestrator,
)

PROPOSAL = {
    "proposal_id": "p-b4",
    "request_id": "request-b4",
    "operation": "create",
    "target_entity_id": None,
    "source_config_hash": None,
    "automation_config": {
        "alias": "饮水机定时",
        "triggers": [{"trigger": "time", "at": "07:00:00"}],
        "actions": [
            {
                "action": "input_boolean.turn_on",
                "target": {"entity_id": "input_boolean.b4_probe"},
            }
        ],
    },
    "summary": "每天七点打开测试饮水机",
    "ambiguities": [],
    "warnings": [],
    "requires_confirmation": True,
}


class B4Client:
    def __init__(self):
        self.plan_gate = asyncio.Event()
        self.plan_started = asyncio.Event()
        self.plan_calls = []
        self.plan_error = False
        self.list_calls = 0
        self.get_calls = []
        self.manage_calls = []
        self.commit_calls = []
        self.rows = [
            {
                "entity_id": "automation.morning",
                "alias": "早安",
                "enabled": True,
                "config_hash": "h1",
            }
        ]

    async def async_plan(self, text, context):
        self.plan_calls.append((text, deepcopy(context)))
        self.plan_started.set()
        await self.plan_gate.wait()
        if self.plan_error:
            raise RuntimeError("provider unavailable")
        proposal = deepcopy(PROPOSAL)
        proposal.update(
            request_id=context["request_id"],
            operation=context["operation"],
            target_entity_id=context.get("target_entity_id"),
            source_config_hash="h1" if context["operation"] == "update" else None,
        )
        return proposal

    async def async_list(self):
        self.list_calls += 1
        return deepcopy(self.rows)

    async def async_get(self, entity_id):
        self.get_calls.append(entity_id)
        row = next(row for row in self.rows if row["entity_id"] == entity_id)
        return {
            "entity_id": entity_id,
            "config": {"alias": row["alias"]},
            "config_hash": row["config_hash"],
            "enabled": row["enabled"],
        }

    async def async_traces(self, entity_id, *, limit=10):
        self.manage_calls.append(("traces", entity_id, limit))
        return [{"run_id": "r1", "state": "stopped", "timestamp": None, "raw": None}]

    async def async_set_enabled(self, entity_id, enabled):
        self.manage_calls.append(("enabled", entity_id, enabled))
        row = self.rows[0]
        row["enabled"] = enabled
        return await self.async_get(entity_id)

    async def async_run(self, entity_id):
        self.manage_calls.append(("run", entity_id))
        return {"status": "accepted", "entity_id": entity_id, "message": "requested"}

    async def async_commit(self, proposal):
        self.commit_calls.append(deepcopy(proposal))
        return {
            "status": "succeeded",
            "entity_id": proposal.get("target_entity_id") or "automation.created",
        }


async def _boundary(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    client = B4Client()
    store = DraftStore(hass)
    return WorkflowOrchestrator(hass, native_client=client, drafts=store), store, client


async def test_b4_real_orchestrator_voice_plan_returns_before_provider(tmp_path, hass):
    orchestrator, store, client = await _boundary(hass, tmp_path)

    started = await orchestrator.async_start_voice_plan(
        "每天七点打开饮水机",
        endpoint_id="entry",
        request_id="r-create",
        source_turn_id="turn-create",
        reason="workflow_plan",
    )
    assert isinstance(started, PlanningStartResult)
    await asyncio.wait_for(client.plan_started.wait(), 1)
    draft = await store.async_get(started.draft_id)
    assert draft.status == "validating"

    waiter = asyncio.create_task(
        orchestrator.async_wait_for_plan(started.draft_id, started.request_id)
    )
    await asyncio.sleep(0)
    assert waiter.done() is False

    client.plan_gate.set()
    finished = await asyncio.wait_for(waiter, 1)
    assert finished.status == "awaiting_user"
    assert finished.pending_confirmation is not None
    assert finished.planner_ms >= 0


async def test_b4_endpoint_state_uses_native_drafts_without_legacy_runtime(tmp_path, hass):
    orchestrator, _store, _client = await _boundary(hass, tmp_path)

    assert await orchestrator.endpoint_state("entry") == {}


async def test_b4_native_read_and_run_never_call_planner(tmp_path, hass):
    orchestrator, _store, client = await _boundary(hass, tmp_path)

    listed = await orchestrator.async_handle_native_read(
        "有哪些工作流", endpoint_id="entry"
    )
    run = await orchestrator.async_handle_native_manage(
        "运行早安工作流",
        endpoint_id="entry",
        request_id="run-1",
        source_turn_id="turn-run",
    )

    assert isinstance(listed, AuthoritativeSpeechFacts)
    assert "早安" in listed.speech
    assert isinstance(run, AuthoritativeSpeechFacts)
    assert run.data["operation"] == "run"
    assert ("run", "automation.morning") in client.manage_calls
    assert client.plan_calls == []


async def test_b4_delete_stages_confirmation_without_planner(tmp_path, hass):
    orchestrator, store, client = await _boundary(hass, tmp_path)

    result = await orchestrator.async_handle_native_manage(
        "删除早安工作流",
        endpoint_id="entry",
        request_id="delete-1",
        source_turn_id="turn-delete",
    )

    assert isinstance(result, AuthoritativeSpeechFacts)
    assert result.data["status"] == "confirmation_required"
    draft = await store.async_foreground("entry")
    assert draft.current_candidate["operation"] == "delete"
    assert draft.current_candidate["target_entity_id"] == "automation.morning"
    assert draft.pending_confirmation is not None
    assert client.plan_calls == []
    assert client.commit_calls == []


async def test_b4_explicit_cancel_discards_planning_draft(tmp_path, hass):
    orchestrator, store, client = await _boundary(hass, tmp_path)
    started = await orchestrator.async_start_voice_plan(
        "每天七点打开饮水机",
        endpoint_id="entry",
        request_id="r-cancel",
        source_turn_id="turn-cancel",
        reason="workflow_plan",
    )
    await asyncio.wait_for(client.plan_started.wait(), 1)

    result = await orchestrator.async_handle_native_manage(
        "取消",
        endpoint_id="entry",
        request_id="cancel-1",
        source_turn_id="turn-cancel-2",
    )
    assert result.data["status"] == "discarded"
    assert (await store.async_get(started.draft_id)).status == "discarded"

    client.plan_gate.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert (await store.async_get(started.draft_id)).status == "discarded"


async def test_b4_draft_revision_supersedes_inflight_request(tmp_path, hass):
    orchestrator, store, client = await _boundary(hass, tmp_path)
    first = await orchestrator.async_start_voice_plan(
        "每天七点打开饮水机",
        endpoint_id="entry",
        request_id="r-old",
        source_turn_id="turn-old",
        reason="workflow_plan",
    )
    await asyncio.wait_for(client.plan_started.wait(), 1)

    newer = await orchestrator.async_start_voice_plan(
        "改成八点",
        endpoint_id="entry",
        request_id="r-new",
        source_turn_id="turn-new",
        reason="draft_revise",
    )
    assert newer.draft_id == first.draft_id
    current = await store.async_get(first.draft_id)
    assert current.planning_request_id == "r-new"
    assert len(client.plan_calls) == 2

    client.plan_gate.set()
    finished = await asyncio.wait_for(
        orchestrator.async_wait_for_plan(newer.draft_id, newer.request_id), 1
    )
    assert finished.planning_request_id == "r-new"
    assert finished.status == "awaiting_user"
    await asyncio.sleep(0)
    assert (await store.async_get(first.draft_id)).planning_request_id == "r-new"

@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("把早安工作流停用", ("enabled", "automation.morning", False)),
        ("开启早安工作流", ("enabled", "automation.morning", True)),
        ("执行早安工作流", ("run", "automation.morning")),
    ],
)
async def test_b4_native_manage_resolves_common_chinese_word_order(
    tmp_path, hass, text, expected
):
    orchestrator, _store, client = await _boundary(hass, tmp_path)

    result = await orchestrator.async_handle_native_manage(
        text,
        endpoint_id="entry",
        request_id="manage-word-order",
        source_turn_id="turn-manage",
    )

    assert result.data["status"] == "ok"
    assert expected in client.manage_calls
    assert client.plan_calls == []


async def test_b4_named_revision_resolves_target_before_background_planner(
    tmp_path, hass
):
    orchestrator, _store, client = await _boundary(hass, tmp_path)

    started = await orchestrator.async_start_voice_plan(
        "把早安工作流改成八点",
        endpoint_id="entry",
        request_id="revise-named",
        source_turn_id="turn-revise",
        reason="workflow_revise",
    )

    assert isinstance(started, PlanningStartResult)
    await asyncio.wait_for(client.plan_started.wait(), 1)
    _text, context = client.plan_calls[0]
    assert context["operation"] == "update"
    assert context["target_entity_id"] == "automation.morning"
    client.plan_gate.set()
    await asyncio.wait_for(
        orchestrator.async_wait_for_plan(started.draft_id, started.request_id), 1
    )

async def test_b4_delete_confirmation_commits_saved_proposal_and_reports_commit_stage(
    tmp_path, hass
):
    orchestrator, store, client = await _boundary(hass, tmp_path)
    staged = await orchestrator.async_handle_native_manage(
        "删除早安工作流",
        endpoint_id="entry",
        request_id="delete-confirm",
        source_turn_id="turn-delete-confirm",
    )
    assert staged.data["status"] == "confirmation_required"

    confirmed = await orchestrator.async_handle_native_manage(
        "确认",
        endpoint_id="entry",
        request_id="confirm-delete",
        source_turn_id="turn-confirm-delete",
    )

    assert confirmed.data["status"] == "succeeded"
    assert confirmed.data["operation"] == "confirm"
    assert confirmed.data["commit_ms"] >= 0
    assert len(client.commit_calls) == 1
    assert client.commit_calls[0]["operation"] == "delete"
    draft = await store.async_get(staged.data["draft_id"])
    assert draft.status == "committed"
    assert client.plan_calls == []


async def test_b4_gateway_outage_degrades_only_workflow_capability(hass):
    orchestrator = WorkflowOrchestrator(hass)

    read = await orchestrator.async_handle_native_read(
        "有哪些工作流", endpoint_id="entry"
    )
    manage = await orchestrator.async_handle_native_manage(
        "运行早安工作流",
        endpoint_id="entry",
        request_id="outage-manage",
        source_turn_id="turn-outage",
    )
    plan = await orchestrator.async_start_voice_plan(
        "每天七点打开饮水机",
        endpoint_id="entry",
        request_id="outage-plan",
        source_turn_id="turn-outage-plan",
        reason="workflow_plan",
    )

    assert read.data["status"] == "unavailable"
    assert manage.data["status"] == "unavailable"
    assert isinstance(plan, AuthoritativeSpeechFacts)
    assert plan.data["status"] == "unavailable"

async def test_b4_runtime_sidecar_settings_fall_back_to_private_ha_config(
    tmp_path, hass, monkeypatch
):
    import json
    import os

    import custom_components.tivoo.workflows.orchestrator as orchestrator_module

    hass.config.config_dir = str(tmp_path)
    monkeypatch.delenv("TIVOO_WORKFLOW_AGENT_URL", raising=False)
    monkeypatch.delenv("TIVOO_WORKFLOW_AGENT_TOKEN", raising=False)
    config_path = tmp_path / "tivoo_workflow_agent.json"
    config_path.write_text(
        json.dumps(
            {
                "url": "http://127.0.0.1:18081",
                "token": "test-only-internal-token",
            }
        )
    )
    os.chmod(config_path, 0o600)

    url, token = await orchestrator_module._async_native_agent_settings(hass)

    assert url == "http://127.0.0.1:18081"
    assert token == "test-only-internal-token"


async def test_b4_runtime_sidecar_settings_reject_world_readable_token_file(
    tmp_path, hass, monkeypatch
):
    import json
    import os

    import custom_components.tivoo.workflows.orchestrator as orchestrator_module

    hass.config.config_dir = str(tmp_path)
    monkeypatch.delenv("TIVOO_WORKFLOW_AGENT_URL", raising=False)
    monkeypatch.delenv("TIVOO_WORKFLOW_AGENT_TOKEN", raising=False)
    config_path = tmp_path / "tivoo_workflow_agent.json"
    config_path.write_text(
        json.dumps(
            {
                "url": "http://127.0.0.1:18081",
                "token": "test-only-internal-token",
            }
        )
    )
    os.chmod(config_path, 0o644)

    assert await orchestrator_module._async_native_agent_settings(hass) == ("", "")

async def test_b4_explicit_natural_cancel_phrase_discards_current_draft(tmp_path, hass):
    orchestrator, store, client = await _boundary(hass, tmp_path)
    started = await orchestrator.async_start_voice_plan(
        "每天七点打开饮水机",
        endpoint_id="entry",
        request_id="cancel-natural-start",
        source_turn_id="turn-cancel-natural",
        reason="workflow_plan",
    )
    await asyncio.wait_for(client.plan_started.wait(), 1)

    result = await orchestrator.async_handle_native_manage(
        "取消刚才那个任务",
        endpoint_id="entry",
        request_id="cancel-natural",
        source_turn_id="turn-cancel-natural-2",
    )

    assert result.data["status"] == "discarded"
    assert (await store.async_get(started.draft_id)).status == "discarded"
    client.plan_gate.set()
    await asyncio.sleep(0)


async def test_b4_draft_status_query_reads_current_draft_without_planner(tmp_path, hass):
    orchestrator, _store, client = await _boundary(hass, tmp_path)
    started = await orchestrator.async_start_voice_plan(
        "每天七点打开饮水机",
        endpoint_id="entry",
        request_id="status-start",
        source_turn_id="turn-status",
        reason="workflow_plan",
    )
    await asyncio.wait_for(client.plan_started.wait(), 1)
    client.plan_gate.set()
    await asyncio.wait_for(
        orchestrator.async_wait_for_plan(started.draft_id, started.request_id), 1
    )
    before = len(client.plan_calls)

    result = await orchestrator.async_handle_native_manage(
        "刚才那个任务怎么样了",
        endpoint_id="entry",
        request_id="status-query",
        source_turn_id="turn-status-query",
    )

    assert result.data["status"] == "awaiting_user"
    assert result.data["draft_id"] == started.draft_id
    assert "每天七点打开测试饮水机" in result.speech
    assert len(client.plan_calls) == before

async def test_b4_provider_outage_keeps_deterministic_read_manage_and_commit(
    tmp_path, hass
):
    orchestrator, store, client = await _boundary(hass, tmp_path)
    client.plan_error = True

    started = await orchestrator.async_start_voice_plan(
        "每天七点打开饮水机",
        endpoint_id="entry",
        request_id="provider-down-plan",
        source_turn_id="turn-provider-down",
        reason="workflow_plan",
    )
    await asyncio.wait_for(client.plan_started.wait(), 1)
    client.plan_gate.set()
    failed = await asyncio.wait_for(
        orchestrator.async_wait_for_plan(started.draft_id, started.request_id), 1
    )
    assert failed.status == "failed"
    assert orchestrator.plan_result_speech(failed) == "工作流规划失败，请稍后再试。"

    listed = await orchestrator.async_handle_native_read(
        "有哪些工作流", endpoint_id="entry"
    )
    run = await orchestrator.async_handle_native_manage(
        "运行早安工作流",
        endpoint_id="entry",
        request_id="provider-down-run",
        source_turn_id="turn-provider-down-run",
    )
    staged = await orchestrator.async_handle_native_manage(
        "删除早安工作流",
        endpoint_id="entry",
        request_id="provider-down-delete",
        source_turn_id="turn-provider-down-delete",
    )
    confirmed = await orchestrator.async_handle_native_manage(
        "确认",
        endpoint_id="entry",
        request_id="provider-down-confirm",
        source_turn_id="turn-provider-down-confirm",
    )

    assert listed.data["status"] == "ok"
    assert run.data["status"] == "ok"
    assert staged.data["status"] == "confirmation_required"
    assert confirmed.data["status"] == "succeeded"
    assert len(client.commit_calls) == 1
    assert (await store.async_get(staged.data["draft_id"])).status == "committed"
async def test_b4_multi_match_manage_waits_for_selection_then_runs_exact_target(
    tmp_path, hass
):
    orchestrator, _store, client = await _boundary(hass, tmp_path)
    client.rows = [
        {
            "entity_id": "automation.morning_living",
            "alias": "早安客厅",
            "enabled": True,
            "config_hash": "h1",
        },
        {
            "entity_id": "automation.morning_bedroom",
            "alias": "早安卧室",
            "enabled": True,
            "config_hash": "h2",
        },
    ]

    first = await orchestrator.async_handle_native_manage(
        "运行早安工作流",
        endpoint_id="entry",
        request_id="multi-run-1",
        source_turn_id="turn-multi-run-1",
    )
    assert first.data["status"] == "selection_required"
    assert first.data["draft_id"]
    assert client.manage_calls == []

    second = await orchestrator.async_handle_native_manage(
        "第二个",
        endpoint_id="entry",
        request_id="multi-run-2",
        source_turn_id="turn-multi-run-2",
    )

    assert second.data["status"] == "ok"
    assert second.data["operation"] == "run"
    assert ("run", "automation.morning_bedroom") in client.manage_calls
    assert client.plan_calls == []


async def test_b4_multi_match_revision_waits_for_selection_then_starts_planner(
    tmp_path, hass
):
    orchestrator, _store, client = await _boundary(hass, tmp_path)
    client.rows = [
        {
            "entity_id": "automation.morning_living",
            "alias": "早安客厅",
            "enabled": True,
            "config_hash": "h1",
        },
        {
            "entity_id": "automation.morning_bedroom",
            "alias": "早安卧室",
            "enabled": True,
            "config_hash": "h2",
        },
    ]

    first = await orchestrator.async_start_voice_plan(
        "把早安工作流改成八点",
        endpoint_id="entry",
        request_id="multi-revise-1",
        source_turn_id="turn-multi-revise-1",
        reason="workflow_revise",
    )
    assert isinstance(first, AuthoritativeSpeechFacts)
    assert first.data["status"] == "selection_required"

    second = await orchestrator.async_handle_native_manage(
        "第二个",
        endpoint_id="entry",
        request_id="multi-revise-2",
        source_turn_id="turn-multi-revise-2",
    )
    assert isinstance(second, PlanningStartResult)
    await asyncio.wait_for(client.plan_started.wait(), 1)
    _text, context = client.plan_calls[-1]
    assert context["operation"] == "update"
    assert context["target_entity_id"] == "automation.morning_bedroom"

    client.plan_gate.set()
    await asyncio.wait_for(
        orchestrator.async_wait_for_plan(second.draft_id, second.request_id), 1
    )
async def test_b4_multi_match_read_waits_for_selection_then_reads_exact_target(
    tmp_path, hass
):
    orchestrator, _store, client = await _boundary(hass, tmp_path)
    client.rows = [
        {
            "entity_id": "automation.morning_living",
            "alias": "早安客厅",
            "enabled": True,
            "config_hash": "h1",
        },
        {
            "entity_id": "automation.morning_bedroom",
            "alias": "早安卧室",
            "enabled": False,
            "config_hash": "h2",
        },
    ]

    first = await orchestrator.async_handle_native_read(
        "查看早安工作流状态",
        endpoint_id="entry",
        request_id="multi-read-1",
        source_turn_id="turn-multi-read-1",
    )
    assert first.data["status"] == "selection_required"
    assert first.data["draft_id"]

    second = await orchestrator.async_handle_native_manage(
        "第二个",
        endpoint_id="entry",
        request_id="multi-read-2",
        source_turn_id="turn-multi-read-2",
    )

    assert second.data["status"] == "ok"
    assert second.data["item"]["entity_id"] == "automation.morning_bedroom"
    assert "早安卧室" in second.speech
    assert client.plan_calls == []
