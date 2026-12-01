"""Reads use committed definitions and explicitly injected runtime facts."""

import pytest
from test_workflow_command import create, rid
from test_workflow_command import system as workflow_system  # noqa: F401 - imported pytest fixture


@pytest.fixture
def system(workflow_system):  # noqa: F811 - pytest resolves imported fixture
    return workflow_system


async def test_read_list_search_and_get_use_registry_without_runtime_guessing(system):
    from custom_components.tivoo.workflows.command import WorkflowCommandError
    from custom_components.tivoo.workflows.read_service import WorkflowReadService

    first = await create(system)
    reads = WorkflowReadService(system[1])
    rows = await reads.async_list()
    assert len(rows) == 1
    assert rows[0]["workflow_id"] == first.workflow_id
    assert rows[0]["runtime_status"] == "unavailable"
    assert rows[0]["next_run_at"] is None
    assert rows[0]["recent_run_summary"] is None
    assert "steps" not in rows[0]
    assert len(await reads.async_search("PERSIST")) == 1
    assert await reads.async_search("absent") == []
    assert await reads.async_list(enabled=False) == []
    detail = await reads.async_get(first.workflow_id)
    assert detail["definition"]["revision"] == 1
    detail["definition"]["name"] = "client edit"
    assert system[1].get(first.workflow_id).name == "persisted"
    await system[0].async_delete(first.workflow_id, 1, rid(), "voice")
    assert await reads.async_list() == []
    with pytest.raises(WorkflowCommandError) as err:
        await reads.async_get(first.workflow_id)
    assert err.value.code == "not_found"


async def test_runtime_facts_are_revision_checked_and_cannot_overwrite_definition(
    system,
):
    from dataclasses import replace

    from custom_components.tivoo.workflows.models import TriggerSpecV1
    from custom_components.tivoo.workflows.read_service import WorkflowReadService
    from test_workflow_persistence import _workflow

    candidate = replace(
        _workflow(),
        trigger=TriggerSpecV1(
            "time_daily", timezone="Asia/Shanghai", data={"local_time": "07:00"}
        ),
    )
    await system[0].async_create(candidate, rid(), "voice")

    async def runtime(workflow):
        return {
            "revision": workflow.revision,
            "runtime_status": "degraded",
            "registration_status": "failed",
            "next_run_at": None,
            "next_run_reason": "registration_failed",
            "name": "forged",
            "recent_run_summary": {"status": "failed"},
        }

    reads = WorkflowReadService(system[1], runtime_enrichment=runtime)
    rows = await reads.async_list(runtime_status="degraded")
    assert rows[0]["name"] == "persisted"
    assert rows[0]["next_run_reason"] == "registration_failed"
    assert rows[0]["recent_run_summary"]["status"] == "failed"

    async def stale(workflow):
        return {
            "revision": 0,
            "runtime_status": "ready",
            "next_run_at": "2026-12-02T00:00:00Z",
        }

    rows = await WorkflowReadService(system[1], runtime_enrichment=stale).async_list()
    assert rows[0]["runtime_status"] == "unavailable"
    assert rows[0]["next_run_at"] is None


@pytest.mark.parametrize(
    "method,args",
    [
        ("async_list", {"limit": 0}),
        ("async_list", {"limit": 51}),
        ("async_search", {"query": ""}),
        ("async_search", {"query": "a", "limit": 11}),
    ],
)
async def test_reads_reject_unbounded_or_invalid_requests(system, method, args):
    from custom_components.tivoo.workflows.command import WorkflowCommandError
    from custom_components.tivoo.workflows.read_service import WorkflowReadService

    with pytest.raises(WorkflowCommandError):
        await getattr(WorkflowReadService(system[1]), method)(**args)
