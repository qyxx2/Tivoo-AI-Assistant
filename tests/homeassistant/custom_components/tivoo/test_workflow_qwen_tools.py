"""Qwen receives bounded authoritative facts, never workflow write authority."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import probatio
import pytest
from homeassistant.core import Context
from homeassistant.helpers.llm import LLMContext, ToolInput
from test_workflow_command import create
from test_workflow_command import system as workflow_system  # noqa: F401


@pytest.fixture
async def runtime(hass, workflow_system):  # noqa: F811
    from custom_components.tivoo.const import WORKFLOW_RUNTIME_DATA
    from custom_components.tivoo.workflows.read_service import WorkflowReadService

    await create(workflow_system)
    runtime = SimpleNamespace(
        status="loaded",
        read_service=WorkflowReadService(workflow_system[1]),
        run_journal=None,
    )
    hass.data[WORKFLOW_RUNTIME_DATA] = runtime
    # An entry-local impostor must not become the authority.
    hass.data["tivoo"] = {"entry": {"read_service": AsyncMock()}}
    return runtime, workflow_system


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


async def test_read_uses_global_authority_and_preserves_unknown(hass, runtime):
    result = await call(hass, "workflow_list")
    assert result["items"][0]["name"] == "persisted"
    assert result["items"][0]["next_run_at"] is None
    assert result["items"][0]["recent_run_summary"] is None
    assert result["items"][0]["runtime_status"] == "unavailable"
    assert "steps" not in json.dumps(result)
    assert (await call(hass, "workflow_run_get", run_id="absent"))[
        "status"
    ] == "unavailable"
    assert (await call(hass, "workflow_recent_voice_links"))["status"] == "unavailable"


async def test_natural_read_and_reasoning_placeholder_have_no_cloud_or_commit(
    hass, runtime
):
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator

    orchestrator = WorkflowOrchestrator(hass)
    facts = await orchestrator.async_handle_read("有哪些工作流", endpoint_id="entry")
    assert facts.data["items"][0]["name"] == "persisted"
    assert "persisted" in facts.speech
    assert "unknown" in json.dumps(facts.data)
    before = runtime[1][1].snapshot.generation
    request = orchestrator.create_request(
        "每天七点开灯",
        endpoint_id="entry",
        source_turn_id="turn",
        route="WORKFLOW_REASONING",
    )
    assert request["status"] == "unavailable"
    assert request["reason"] == "reasoner_not_connected"
    assert request["request_id"]
    assert runtime[1][1].snapshot.generation == before


@pytest.mark.parametrize(
    "name",
    [
        "workflow_search",
        "workflow_get",
        "workflow_list",
        "workflow_recent_runs",
        "workflow_run_get",
        "workflow_recent_voice_links",
    ],
)
def test_read_schemas_reject_mutation_parameters(name):
    tool = tools()[name]
    assert tool.annotations.read_only
    base = (
        {"query": "a"}
        if name == "workflow_search"
        else {"workflow_id": "a"}
        if name == "workflow_get"
        else {"run_id": "a"}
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


async def test_direct_tool_call_cannot_bypass_schema(hass, runtime):
    result = await call(hass, "workflow_list", expected_revision=1)
    assert result["status"] == "invalid_request"
    assert (await call(hass, "workflow_search", query="", limit=11))[
        "status"
    ] == "invalid_request"


async def test_multiple_candidates_are_presentations_not_model_authorization(
    hass, runtime
):
    await create(runtime[1])
    result = await call(hass, "workflow_search", query="persisted")
    assert result["selection_required"] is True
    assert len(result["items"]) == 2
    assert all("presentation_id" in row for row in result["items"])
    assert "workflow_id" not in json.dumps(result)
    assert "revision" not in json.dumps(result)


async def test_large_facts_are_utf8_bounded_and_explicitly_truncated(hass, runtime):
    runtime[0].read_service = SimpleNamespace(
        async_list=AsyncMock(
            return_value=[
                {"name": "汉" * 40000, "workflow_id": "id"} for _ in range(50)
            ]
        )
    )
    result = await call(hass, "workflow_list", limit=50)
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 32768
    assert result["truncated"] is True


async def test_missing_runtime_is_unavailable_not_empty_truth(hass):
    assert (await call(hass, "workflow_list"))["status"] == "unavailable"


async def test_handoff_schema_rejects_ir_and_only_returns_request(hass, runtime):
    for name in ("handoff_workflow_request", "delegate_reasoning"):
        result = await call(
            hass,
            name,
            original_user_text="创建工作流",
            reason="misroute",
            source_turn_id="turn",
        )
        assert result["request_id"]
        assert result["status"] == "unavailable"
        assert (
            await call(
                hass,
                name,
                original_user_text="创建",
                reason="misroute",
                source_turn_id="turn",
                candidate={},
            )
        )["status"] == "invalid_request"


async def test_real_journal_pages_and_detail_preserve_run_facts(hass, runtime):
    from datetime import timedelta

    from custom_components.tivoo.workflows.journal import RunJournal
    from test_workflow_journal import NOW, event

    journal = RunJournal(hass)
    runtime[0].run_journal = journal
    await journal.async_append(event(run="older"))
    await journal.async_append(event("step_completed", run="older"))
    await journal.async_append(event("run_terminal", run="older"))
    await journal.async_append(event(run="newer", at=NOW + timedelta(seconds=2)))
    page = await call(hass, "workflow_recent_runs", limit=1)
    assert page["items"][0]["run_id"] == "newer"
    assert page["next_before"] == "newer"
    next_page = await call(
        hass, "workflow_recent_runs", limit=1, before=page["next_before"]
    )
    assert next_page["items"][0]["run_id"] == "older"
    assert next_page["items"][0]["status"] == "verified_success"
    filtered = await call(hass, "workflow_recent_runs", status="verified_success")
    assert [row["run_id"] for row in filtered["items"]] == ["older"]
    detail = await call(hass, "workflow_run_get", run_id="older")
    assert detail["item"]["status"] == "verified_success"
    assert detail["items"][0]["step_id"] == "step-1"
    assert detail["items"][0]["result_summary"] == "read"
    assert "output_values" not in json.dumps(detail)
    assert (await call(hass, "workflow_run_get", run_id="absent"))[
        "status"
    ] == "not_found"
    assert (await call(hass, "workflow_recent_runs", before="bad-cursor"))[
        "status"
    ] == "invalid_request"


async def test_io_failure_is_unavailable_in_natural_read(hass, runtime):
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator

    runtime[0].read_service = SimpleNamespace(
        async_list=AsyncMock(side_effect=OSError("private-path"))
    )
    result = await WorkflowOrchestrator(hass).async_handle_read(
        "有哪些工作流", endpoint_id="entry"
    )
    assert result.data["status"] == "unavailable"
    assert "private-path" not in result.speech


async def test_recent_reference_uses_endpoint_links_and_reloads_authority(
    hass, runtime
):
    from custom_components.tivoo.workflows.interaction import InteractionLinkIndex
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator

    links = InteractionLinkIndex(hass, runtime[0].read_service)
    runtime[0].interaction_links = links
    wid = next(iter(runtime[1][1].snapshot.workflows))
    await links.record(
        endpoint_id="entry",
        turn_id="turn",
        task_session_id="task",
        draft_id=None,
        workflow_id=wid,
        revision=1,
        run_ids=[],
        operation="read",
    )
    result = await WorkflowOrchestrator(hass).async_handle_read(
        "刚刚那个完成了吗", endpoint_id="entry"
    )
    assert result.data["item"]["workflow_id"] == wid
    assert result.data["item"]["recent_run_summary"] is None
    private = await WorkflowOrchestrator(hass).async_handle_read(
        "刚刚那个完成了吗", endpoint_id="other"
    )
    assert private.data["status"] == "not_found"


async def test_tool_discovery_preserves_device_tools_and_adds_workflow_tools(
    hass, enable_custom_integrations
):
    from test_tivoo_llm import _assist_api, _create_users, _loaded_entry, _setup_llm

    await _setup_llm(hass)
    await _loaded_entry(hass)
    _, user = await _create_users(hass)
    api = await _assist_api(hass, user)
    names = {tool.name for tool in api.tools}
    assert {
        "tivoo__StopCountdown",
        "tivoo__workflow_list",
        "tivoo__handoff_workflow_request",
    } <= names


async def test_get_speech_uses_run_summary_instead_of_step_rows(hass, runtime):
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator

    facts = {
        "status": "ok",
        "item": {"workflow_name_snapshot": "早安", "status": "verified_success"},
        "items": [{"step_id": "step", "result_summary": "read"}],
    }
    speech = WorkflowOrchestrator._speech(facts)
    assert "早安" in speech
    assert "已验证成功" in speech
    assert "已停用" not in speech


async def test_oversize_page_cursor_tracks_last_emitted_row(hass, runtime):
    from dataclasses import replace

    from custom_components.tivoo.workflows.journal import RunJournal
    from test_workflow_journal import event

    journal = RunJournal(hass)
    await journal.async_append(event())
    base = (await journal.async_recent_runs())[0]
    rows = [
        replace(
            base,
            run_id=f"run-{index}",
            workflow_name_snapshot="汉" * 2000,
            result_summary="字" * 2000,
            error="错" * 2000,
        )
        for index in range(20)
    ]
    runtime[0].run_journal = SimpleNamespace(
        async_recent_runs=AsyncMock(return_value=rows), audit_health="healthy"
    )
    result = await call(hass, "workflow_recent_runs", limit=20)
    assert result["truncated"]
    assert result["next_before"] == result["items"][-1]["run_id"]


async def test_named_natural_read_uses_registry_search(hass, runtime):
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator

    facts = await WorkflowOrchestrator(hass).async_handle_read(
        "查看 persisted 工作流的运行状态", endpoint_id="entry"
    )
    assert facts.data["items"][0]["name"] == "persisted"
    assert "未知" in facts.speech


async def test_search_limit_cannot_hide_backend_ambiguity(hass, runtime):
    await create(runtime[1])
    result = await call(hass, "workflow_search", query="persisted", limit=1)
    assert result["selection_required"] is True
    assert len(result["items"]) == 1
    assert result["truncated"] is True
    assert "workflow_id" not in json.dumps(result)
    assert "revision" not in json.dumps(result)


@pytest.mark.parametrize(
    "tool,args",
    [("workflow_recent_runs", {}), ("workflow_run_get", {"run_id": "run-1"})],
)
async def test_journal_swallowed_io_failure_is_not_empty_truth(
    hass, runtime, monkeypatch, tool, args
):
    from custom_components.tivoo.workflows.journal import RunJournal

    journal = RunJournal(hass)
    runtime[0].run_journal = journal

    def broken_events():
        raise OSError("private-path")

    monkeypatch.setattr(journal, "_events", broken_events)
    result = await call(hass, tool, **args)
    assert journal.audit_health == "degraded"
    assert result["status"] == "unavailable"
    assert "private-path" not in json.dumps(result)


async def test_nested_recent_run_uses_same_safe_projection(hass, runtime):
    from custom_components.tivoo.workflows.read_service import WorkflowReadService

    wid = next(iter(runtime[1][1].snapshot.workflows))

    async def enrich(workflow):
        return {
            "revision": workflow.revision,
            "recent_run_summary": {
                "run_id": "run",
                "status": "verified_success",
                "output_values": {"private": "do-not-return"},
                "result_summary": "done",
            },
        }

    runtime[0].read_service = WorkflowReadService(
        runtime[1][1], runtime_enrichment=enrich
    )
    for tool, args in [
        ("workflow_list", {}),
        ("workflow_get", {"workflow_id": wid}),
        ("workflow_search", {"query": "persisted"}),
    ]:
        result = await call(hass, tool, **args)
        assert "do-not-return" not in json.dumps(result)
        assert "output_values" not in json.dumps(result)
        assert "verified_success" in json.dumps(result)


async def test_named_run_history_never_reads_other_workflows_aloud(hass, runtime):
    from dataclasses import replace
    from datetime import timedelta

    from custom_components.tivoo.workflows.journal import RunJournal
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator
    from test_workflow_journal import NOW, event

    wid = next(iter(runtime[1][1].snapshot.workflows))
    journal = RunJournal(hass)
    runtime[0].run_journal = journal
    await journal.async_append(replace(event(run="wanted"), workflow_id=wid))
    await journal.async_append(event(run="other", at=NOW + timedelta(seconds=2)))
    facts = await WorkflowOrchestrator(hass).async_handle_read(
        "查看“persisted”工作流的运行记录", endpoint_id="entry"
    )
    assert [row["run_id"] for row in facts.data["items"]] == ["wanted"]


async def test_recent_completed_request_does_not_present_running_as_completed(
    hass, runtime
):
    from custom_components.tivoo.workflows.journal import RunJournal
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator
    from test_workflow_journal import event

    journal = RunJournal(hass)
    runtime[0].run_journal = journal
    await journal.async_append(event(run="still-running"))
    facts = await WorkflowOrchestrator(hass).async_handle_read(
        "最近完成哪些工作流", endpoint_id="entry"
    )
    assert facts.data["status"] == "unknown" or all(
        row["status"] != "running" for row in facts.data.get("items", [])
    )
    assert "运行中" not in facts.speech


async def test_read_returning_after_runtime_unload_is_unavailable(hass, runtime):
    import asyncio

    from custom_components.tivoo.const import WORKFLOW_RUNTIME_DATA
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator

    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_list(**kwargs):
        entered.set()
        await release.wait()
        return [{"name": "old workflow"}]

    runtime[0].read_service = SimpleNamespace(async_list=delayed_list)
    task = asyncio.create_task(
        WorkflowOrchestrator(hass).async_read("workflow_list", {})
    )
    await entered.wait()
    runtime[0].status = "closed"
    hass.data.pop(WORKFLOW_RUNTIME_DATA)
    release.set()
    assert (await task)["status"] == "unavailable"


async def test_stale_foreground_read_cannot_authorize_local_side_effect(hass, runtime):
    import asyncio

    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator

    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_foreground(endpoint_id):
        entered.set()
        await release.wait()

    runtime[0].drafts = SimpleNamespace(async_foreground=delayed_foreground)
    task = asyncio.create_task(WorkflowOrchestrator(hass).endpoint_state("entry"))
    await entered.wait()
    runtime[0].status = "closed"
    release.set()
    assert (await task)["pending_interaction"] == "unavailable"


async def test_degraded_links_do_not_claim_no_match(hass, runtime):
    from custom_components.tivoo.workflows.interaction import InteractionLinkIndex
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator

    links = InteractionLinkIndex(hass, runtime[0].read_service)
    runtime[0].interaction_links = links
    links._file.load = AsyncMock(side_effect=OSError("private-path"))
    await links.async_recover()
    assert links.degraded
    facts = await WorkflowOrchestrator(hass).async_handle_read(
        "刚刚那个完成了吗", endpoint_id="entry"
    )
    assert facts.data["status"] == "unavailable"


async def test_generic_completed_history_keeps_positive_terminal_facts(hass, runtime):
    from custom_components.tivoo.workflows.journal import RunJournal
    from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator
    from test_workflow_journal import event

    journal = RunJournal(hass)
    runtime[0].run_journal = journal
    await journal.async_append(event(run="done"))
    await journal.async_append(event("run_terminal", run="done"))
    await journal.async_append(event(run="active"))
    facts = await WorkflowOrchestrator(hass).async_handle_read(
        "最近完成哪些工作流", endpoint_id="entry"
    )
    assert facts.data["status"] == "ok"
    assert [row["run_id"] for row in facts.data["items"]] == ["done"]
    assert "已验证成功" in facts.speech
    assert "运行中" not in facts.speech
