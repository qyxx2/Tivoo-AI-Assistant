from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services"))

from workflow_agent.models import AutomationDetail, WorkflowConflict, WorkflowProposalV2
from workflow_agent.service import WorkflowAgentService


class FakeGateway:
    def __init__(self, *, current_hash: str = "delete-hash") -> None:
        self.created = None
        self.updated = None
        self.deleted = None
        self.reads: list[str] = []
        self.current_hash = current_hash

    async def create(self, config, request_id):
        self.created = (dict(config), request_id)
        return AutomationDetail("automation.new", dict(config), "h1", True)

    async def update(self, entity_id, config_hash, config):
        self.updated = (entity_id, config_hash, dict(config))
        return AutomationDetail(entity_id, dict(config), "h2", True)

    async def get(self, entity_id):
        self.reads.append(entity_id)
        return AutomationDetail(entity_id, {"alias": "X"}, self.current_hash, True)

    async def delete(self, entity_id):
        self.deleted = entity_id

    async def list_owned(self):
        return []

    async def traces(self, entity_id, limit):
        return []

    async def set_enabled(self, entity_id, enabled):
        return AutomationDetail(entity_id, {"alias": "X"}, "h", enabled)

    async def run(self, entity_id):
        from workflow_agent.models import ManageResult

        return ManageResult(entity_id=entity_id, status="requested")


@pytest.mark.asyncio
async def test_commit_create_is_deterministic_and_does_not_call_model() -> None:
    gateway = FakeGateway()
    service = WorkflowAgentService(gateway)
    proposal = WorkflowProposalV2(
        proposal_id="p1",
        request_id="r1",
        operation="create",
        automation_config={"alias": "New", "triggers": [], "actions": []},
        requires_confirmation=True,
    )

    result = await service.commit(proposal)

    assert result.status == "succeeded"
    assert result.entity_id == "automation.new"
    assert gateway.created == (proposal.automation_config, "r1")


@pytest.mark.asyncio
async def test_commit_update_passes_saved_hash_exactly() -> None:
    gateway = FakeGateway()
    service = WorkflowAgentService(gateway)
    proposal = WorkflowProposalV2(
        proposal_id="p2",
        request_id="r2",
        operation="update",
        target_entity_id="automation.x",
        source_config_hash="source-hash",
        automation_config={"alias": "X2", "triggers": [], "actions": []},
        requires_confirmation=True,
    )

    result = await service.commit(proposal)

    assert result.status == "succeeded"
    assert gateway.updated == (
        "automation.x",
        "source-hash",
        proposal.automation_config,
    )


@pytest.mark.asyncio
async def test_commit_delete_rechecks_confirmed_hash_before_delete() -> None:
    gateway = FakeGateway(current_hash="delete-hash")
    service = WorkflowAgentService(gateway)
    proposal = WorkflowProposalV2(
        proposal_id="p3",
        request_id="r3",
        operation="delete",
        target_entity_id="automation.x",
        source_config_hash="delete-hash",
        requires_confirmation=True,
    )

    result = await service.commit(proposal)

    assert result.status == "succeeded"
    assert gateway.reads == ["automation.x"]
    assert gateway.deleted == "automation.x"


@pytest.mark.asyncio
async def test_commit_delete_rejects_changed_workflow() -> None:
    gateway = FakeGateway(current_hash="fresh-hash")
    service = WorkflowAgentService(gateway)
    proposal = WorkflowProposalV2(
        proposal_id="p4",
        request_id="r4",
        operation="delete",
        target_entity_id="automation.x",
        source_config_hash="stale-hash",
        requires_confirmation=True,
    )

    with pytest.raises(WorkflowConflict):
        await service.commit(proposal)

    assert gateway.reads == ["automation.x"]
    assert gateway.deleted is None


@pytest.mark.asyncio
async def test_unresolved_proposal_never_reaches_mutation():
    gateway = FakeGateway()
    service = WorkflowAgentService(gateway)
    result = await service.commit(
        WorkflowProposalV2(
            proposal_id="p",
            request_id="r",
            operation="create",
            automation_config={"alias": "Do not commit"},
            ambiguities=("choose an entity",),
        )
    )
    assert result.status == "failed"
    assert result.error_code == "invalid_proposal"
    assert gateway.created is None


@pytest.mark.asyncio
async def test_plan_uses_optional_planner_while_gateway_stays_available():
    from workflow_agent.models import PlannerContext, WorkflowAgentError

    service = WorkflowAgentService(FakeGateway())
    with pytest.raises(WorkflowAgentError) as err:
        await service.plan("test", PlannerContext(request_id="r"))
    assert err.value.code == "planner_unavailable"
    assert await service.list_owned() == []
