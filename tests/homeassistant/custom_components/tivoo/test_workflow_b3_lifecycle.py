"""B3 background planner lifecycle and stale-result fencing."""

from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest
from custom_components.tivoo.workflows.command import WorkflowCommandError
from custom_components.tivoo.workflows.drafts import DraftStore
from custom_components.tivoo.workflows.orchestrator import WorkflowOrchestrator


def _proposal(request_id: str, summary: str) -> dict:
    return {
        "proposal_id": f"proposal-{request_id}",
        "request_id": request_id,
        "operation": "create",
        "target_entity_id": None,
        "source_config_hash": None,
        "automation_config": {
            "alias": summary,
            "triggers": [{"trigger": "time", "at": "21:00:00"}],
            "actions": [
                {
                    "action": "input_boolean.turn_on",
                    "target": {"entity_id": "input_boolean.test"},
                }
            ],
        },
        "summary": summary,
        "ambiguities": [],
        "warnings": [],
        "requires_confirmation": True,
    }


class BlockingPlanner:
    def __init__(self) -> None:
        self.entered: dict[str, asyncio.Event] = {}
        self.release: dict[str, asyncio.Event] = {}
        self.finished: set[str] = set()
        self.calls: list[tuple[str, dict]] = []

    async def async_plan(self, text, context):
        request_id = context["request_id"]
        entered = self.entered.setdefault(request_id, asyncio.Event())
        release = self.release.setdefault(request_id, asyncio.Event())
        self.calls.append((text, deepcopy(context)))
        entered.set()
        await release.wait()
        self.finished.add(request_id)
        return _proposal(request_id, f"{text}-{request_id}")


@pytest.fixture
def boundary(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    store = DraftStore(hass)
    planner = BlockingPlanner()
    return WorkflowOrchestrator(hass, native_client=planner, drafts=store), store, planner


async def _wait_for_draft(store, draft_id, predicate, timeout=1.0):
    async def wait():
        while True:
            draft = await store.async_get(draft_id)
            if predicate(draft):
                return draft
            await asyncio.sleep(0)

    return await asyncio.wait_for(wait(), timeout)


async def test_workflow_plan_returns_started_before_planner_finishes(boundary):
    orchestrator, store, planner = boundary
    result = await orchestrator.start_workflow_plan(
        "每天晚上关灯",
        endpoint_id="living",
        request_id="r1",
        source_turn_id="turn-1",
    )
    assert result.status == "planning_started"
    draft = await store.async_get(result.draft_id)
    assert draft.status == "validating"
    assert draft.planning_request_id == "r1"
    assert "r1" not in planner.finished

    await asyncio.wait_for(planner.entered["r1"].wait(), 1)
    assert "r1" not in planner.finished
    planner.release["r1"].set()
    ready = await _wait_for_draft(
        store, result.draft_id, lambda row: row.status == "awaiting_user"
    )
    assert ready.current_candidate["request_id"] == "r1"
    assert ready.planner_ms is not None and ready.planner_ms >= 0


async def test_cancel_makes_late_planner_completion_a_noop(boundary):
    orchestrator, store, planner = boundary
    started = await orchestrator.start_workflow_plan(
        "每天晚上关灯",
        endpoint_id="living",
        request_id="r1",
        source_turn_id="turn-1",
    )
    await asyncio.wait_for(planner.entered["r1"].wait(), 1)
    cancelled = await store.async_discard(started.draft_id)
    assert cancelled.status == "discarded"

    planner.release["r1"].set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    final = await store.async_get(started.draft_id)
    assert final.status == "discarded"
    assert final.current_candidate is None


async def test_new_revision_wins_when_older_planner_finishes_last(boundary):
    orchestrator, store, planner = boundary
    first = await orchestrator.start_workflow_plan(
        "每天晚上九点关灯",
        endpoint_id="living",
        request_id="r1",
        source_turn_id="turn-1",
    )
    await asyncio.wait_for(planner.entered["r1"].wait(), 1)

    second = await orchestrator.revise_workflow_plan(
        first.draft_id,
        "改成每天晚上十点关灯",
        endpoint_id="living",
        request_id="r2",
        source_turn_id="turn-2",
    )
    assert second.status == "planning_started"
    await asyncio.wait_for(planner.entered["r2"].wait(), 1)

    planner.release["r2"].set()
    newer = await _wait_for_draft(
        store,
        first.draft_id,
        lambda row: row.status == "awaiting_user"
        and row.current_candidate
        and row.current_candidate["request_id"] == "r2",
    )
    newer_revision = newer.interaction_revision

    planner.release["r1"].set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    final = await store.async_get(first.draft_id)
    assert final.interaction_revision == newer_revision
    assert final.current_candidate["request_id"] == "r2"
    assert final.current_candidate["summary"].endswith("-r2")


async def test_revision_requires_same_endpoint_and_active_draft(boundary):
    orchestrator, store, planner = boundary
    first = await orchestrator.start_workflow_plan(
        "每天晚上九点关灯",
        endpoint_id="living",
        request_id="r1",
        source_turn_id="turn-1",
    )
    await asyncio.wait_for(planner.entered["r1"].wait(), 1)
    with pytest.raises(WorkflowCommandError, match="no_foreground"):
        await orchestrator.revise_workflow_plan(
            first.draft_id,
            "改成十点",
            endpoint_id="bedroom",
            request_id="r2",
            source_turn_id="turn-2",
        )
    await store.async_discard(first.draft_id)
    with pytest.raises(WorkflowCommandError, match="invalid_state"):
        await orchestrator.revise_workflow_plan(
            first.draft_id,
            "改成十点",
            endpoint_id="living",
            request_id="r3",
            source_turn_id="turn-3",
        )
    planner.release["r1"].set()
    await asyncio.sleep(0)


async def test_planner_failure_marks_only_current_request_failed(boundary):
    orchestrator, store, planner = boundary

    async def fail(_text, _context):
        raise RuntimeError("planner failed")

    planner.async_plan = fail
    started = await orchestrator.start_workflow_plan(
        "每天晚上关灯",
        endpoint_id="living",
        request_id="r1",
        source_turn_id="turn-1",
    )
    failed = await _wait_for_draft(store, started.draft_id, lambda row: row.status == "failed")
    assert failed.current_candidate is None
