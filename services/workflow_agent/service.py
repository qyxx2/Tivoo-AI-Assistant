from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .mcp import HaMcpGateway
from .models import (
    AutomationDetail,
    AutomationSummary,
    CommitResult,
    ManageResult,
    PlannerContext,
    TraceSummary,
    WorkflowAgentError,
    WorkflowConflict,
    WorkflowProposalV2,
)


class WorkflowAgentService:
    def __init__(self, gateway: HaMcpGateway, *, planner: Any = None) -> None:
        self.gateway = gateway
        self.planner = planner

    async def plan(self, text: str, context: PlannerContext) -> WorkflowProposalV2:
        if self.planner is None:
            raise WorkflowAgentError(
                "workflow planner unavailable", code="planner_unavailable"
            )
        return await self.planner.plan(text, context)

    async def list_owned(self) -> list[AutomationSummary]:
        return await self.gateway.list_owned()

    async def get(self, entity_id: str) -> AutomationDetail:
        return await self.gateway.get(entity_id)

    async def create(self, config: Mapping[str, Any], request_id: str) -> CommitResult:
        try:
            detail = await self.gateway.create(config, request_id)
        except WorkflowAgentError as exc:
            return CommitResult(
                status="failed",
                error_code=exc.code,
                message=str(exc),
                request_id=request_id,
            )
        except Exception as exc:
            return CommitResult(
                status="failed",
                error_code="ha_mcp_error",
                message=str(exc),
                request_id=request_id,
            )
        return CommitResult(
            status="succeeded",
            detail=detail,
            entity_id=detail.entity_id,
            request_id=request_id,
        )

    async def update(
        self,
        entity_id: str,
        config_hash: str,
        config: Mapping[str, Any],
        request_id: str | None = None,
    ) -> CommitResult:
        detail = await self.gateway.update(entity_id, config_hash, config)
        return CommitResult(
            status="succeeded",
            detail=detail,
            entity_id=detail.entity_id,
            request_id=request_id,
        )

    async def run(self, entity_id: str) -> ManageResult:
        return await self.gateway.run(entity_id)

    async def traces(self, entity_id: str, limit: int = 10) -> list[TraceSummary]:
        return await self.gateway.traces(entity_id, limit)

    async def delete(self, entity_id: str, config_hash: str) -> CommitResult:
        current = await self.gateway.get(entity_id)
        if current.config_hash != config_hash:
            raise WorkflowConflict(f"{entity_id} changed since delete confirmation")
        await self.gateway.delete(entity_id)
        return CommitResult(status="succeeded", entity_id=entity_id)

    async def set_enabled(self, entity_id: str, enabled: bool) -> AutomationDetail:
        return await self.gateway.set_enabled(entity_id, enabled)

    async def commit(self, proposal: WorkflowProposalV2) -> CommitResult:
        if proposal.ambiguities or proposal.requires_confirmation is not True:
            return CommitResult(
                status="failed",
                error_code="invalid_proposal",
                message="proposal requires resolved explicit confirmation",
                request_id=proposal.request_id,
            )
        if proposal.operation == "create":
            if proposal.automation_config is None:
                return CommitResult(
                    status="failed",
                    error_code="invalid_proposal",
                    message="create proposal requires automation_config",
                    request_id=proposal.request_id,
                )
            return await self.create(proposal.automation_config, proposal.request_id)

        if proposal.operation == "update":
            if (
                proposal.target_entity_id is None
                or proposal.source_config_hash is None
                or proposal.automation_config is None
            ):
                return CommitResult(
                    status="failed",
                    error_code="invalid_proposal",
                    message="update proposal requires target, config hash, and config",
                    request_id=proposal.request_id,
                )
            return await self.update(
                proposal.target_entity_id,
                proposal.source_config_hash,
                proposal.automation_config,
                proposal.request_id,
            )

        if proposal.operation == "delete":
            if proposal.target_entity_id is None or proposal.source_config_hash is None:
                return CommitResult(
                    status="failed",
                    error_code="invalid_proposal",
                    message="delete proposal requires target_entity_id and source_config_hash",
                    request_id=proposal.request_id,
                )
            result = await self.delete(
                proposal.target_entity_id,
                proposal.source_config_hash,
            )
            return CommitResult(
                status=result.status,
                entity_id=result.entity_id,
                error_code=result.error_code,
                message=result.message,
                request_id=proposal.request_id,
            )

        return CommitResult(
            status="failed",
            error_code="invalid_proposal",
            message=f"unsupported operation: {proposal.operation}",
            request_id=proposal.request_id,
        )
