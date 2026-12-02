from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Protocol

from .models import (
    AutomationDetail,
    AutomationSummary,
    ManageResult,
    TraceSummary,
    WorkflowAgentError,
    WorkflowConflict,
    WorkflowOwnershipError,
)

OWNERSHIP_LABEL_NAME = "Tivoo Workflow"
OWNERSHIP_LABEL_KEY = "tivoo_workflow"
_AUTOMATION_SKILL_FILE = "references/triggers-and-conditions.md"
_ACK_RE = re.compile(r"Acknowledgment key:\s*(\S+)")

READ_TOOL_ALLOWLIST = frozenset(
    {
        "ha_get_skill_guide",
        "ha_search",
        "ha_get_device",
        "ha_list_floors_areas",
        "ha_get_state",
        "ha_get_entity",
        "ha_config_get_automation",
        "ha_get_automation_traces",
        "ha_config_get_label",
    }
)


class HaMcpToolError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.payload = dict(payload or {})


class ToolClient(Protocol):
    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> Mapping[str, Any]: ...


class StreamableHaMcpClient:
    """Small direct client over the Agents SDK Streamable HTTP transport."""

    def __init__(
        self,
        url: str,
        *,
        authorization: str | None = None,
        timeout: float = 15.0,
        server_factory: Any = None,
    ) -> None:
        self._url = url
        self._authorization = authorization
        self._timeout = timeout
        self._server_factory = server_factory

    def _factory(self) -> Any:
        if self._server_factory is not None:
            return self._server_factory
        from agents.mcp import MCPServerStreamableHttp

        return MCPServerStreamableHttp

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> Mapping[str, Any]:
        params: dict[str, Any] = {
            "url": self._url,
            "timeout": self._timeout,
        }
        if self._authorization:
            params["headers"] = {"Authorization": self._authorization}

        server = self._factory()(
            name="workflow-agent",
            params=params,
            cache_tools_list=True,
        )
        async with server:
            result = await server.call_tool(name, arguments)
        payload = self._decode_result(result)
        if getattr(result, "is_error", False) or payload.get("success") is False:
            error = payload.get("error")
            if isinstance(error, Mapping):
                code = str(error.get("code") or payload.get("code") or "MCP_TOOL_ERROR")
                message = str(error.get("message") or payload.get("message") or error)
            else:
                code = str(payload.get("code") or "MCP_TOOL_ERROR")
                message = str(payload.get("message") or error or "HA-MCP tool failed")
            raise HaMcpToolError(code, message, payload)
        return payload

    @staticmethod
    def _decode_result(result: Any) -> dict[str, Any]:
        structured = getattr(result, "structured_content", None)
        if isinstance(structured, Mapping):
            return dict(structured)

        texts: list[str] = []
        for part in getattr(result, "content", ()) or ():
            value = getattr(part, "text", None)
            if isinstance(value, str) and value.strip():
                texts.append(value)
        for text in texts:
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, Mapping):
                return dict(payload)
        if texts:
            joined = "\n".join(texts)
            try:
                payload = json.loads(joined)
            except json.JSONDecodeError as exc:
                raise HaMcpToolError(
                    "INVALID_RESPONSE", "HA-MCP returned non-JSON tool content"
                ) from exc
            if isinstance(payload, Mapping):
                return dict(payload)
        raise HaMcpToolError("INVALID_RESPONSE", "HA-MCP returned no JSON object")


class HaMcpGateway:
    def __init__(self, client: ToolClient) -> None:
        self._client = client
        self._label_id: str | None = None

    async def _ownership_label_id(self, *, initialize_label: bool = True) -> str:
        if self._label_id:
            return self._label_id
        payload = await self._client.call_tool("ha_config_get_label", {})
        labels = payload.get("labels", ())
        if not isinstance(labels, list):
            labels = ()
        for label in labels:
            if not isinstance(label, Mapping):
                continue
            if (
                label.get("label_id") == OWNERSHIP_LABEL_KEY
                or label.get("name") == OWNERSHIP_LABEL_NAME
            ):
                label_id = str(label.get("label_id") or "")
                if label_id:
                    self._label_id = label_id
                    return label_id
        if not initialize_label:
            raise WorkflowOwnershipError("Tivoo ownership label does not exist")
        created = await self._client.call_tool(
            "ha_config_set_label", {"name": OWNERSHIP_LABEL_NAME}
        )
        label_id = str(created.get("label_id") or "")
        if not label_id:
            label_data = created.get("label_data")
            if isinstance(label_data, Mapping):
                label_id = str(label_data.get("label_id") or "")
        if not label_id:
            raise WorkflowAgentError(
                "HA-MCP did not return the created ownership label id",
                code="ownership_label_failed",
            )
        self._label_id = label_id
        return label_id

    async def _owned_entity_ids(self, *, initialize_label: bool = True) -> set[str]:
        label_id = await self._ownership_label_id(initialize_label=initialize_label)
        payload = await self._client.call_tool(
            "ha_config_get_label", {"label_id": label_id}
        )
        related = payload.get("related")
        if not isinstance(related, Mapping):
            return set()
        raw_ids = related.get("automation", ())
        if isinstance(raw_ids, str):
            return {raw_ids}
        if isinstance(raw_ids, list):
            return {str(value) for value in raw_ids if isinstance(value, str)}
        return set()

    async def _assert_owned(self, entity_id: str) -> None:
        if entity_id not in await self._owned_entity_ids():
            raise WorkflowOwnershipError(f"{entity_id} is not owned by Tivoo")

    async def _best_practice_key(self) -> str:
        payload = await self._client.call_tool(
            "ha_get_skill_guide", {"file": _AUTOMATION_SKILL_FILE}
        )
        guide = payload.get("content")
        if not isinstance(guide, str):
            raise WorkflowAgentError(
                "HA-MCP skill guide did not return content",
                code="best_practice_key_missing",
            )
        match = _ACK_RE.search(guide)
        if not match:
            raise WorkflowAgentError(
                "HA-MCP skill guide did not publish BestPracticeKey",
                code="best_practice_key_missing",
            )
        return match.group(1)

    async def get(
        self, entity_id: str, *, initialize_label: bool = True
    ) -> AutomationDetail:
        if entity_id not in await self._owned_entity_ids(
            initialize_label=initialize_label
        ):
            raise WorkflowOwnershipError(f"{entity_id} is not owned by Tivoo")
        return await self._get_unchecked(entity_id)

    async def _get_unchecked(self, entity_id: str) -> AutomationDetail:
        payload = await self._client.call_tool(
            "ha_config_get_automation", {"entity_id": entity_id}
        )
        config = payload.get("config")
        if not isinstance(config, Mapping):
            config = {}
        entity = payload.get("entity")
        if not isinstance(entity, Mapping):
            entity = None
        state_payload = await self._client.call_tool(
            "ha_get_state", {"entity_id": entity_id, "fields": ["state"]}
        )
        state = state_payload.get("state")
        if not isinstance(state, str):
            data = state_payload.get("data")
            if isinstance(data, Mapping):
                state = data.get("state")
        enabled = state == "on" if isinstance(state, str) else None
        return AutomationDetail(
            entity_id=str(payload.get("automation_id") or entity_id),
            config=dict(config),
            config_hash=(
                str(payload["config_hash"])
                if payload.get("config_hash") is not None
                else None
            ),
            enabled=enabled,
            validation=payload.get("validation"),
            references=payload.get("references"),
            entity=dict(entity) if entity is not None else None,
        )

    async def list_owned(self) -> list[AutomationSummary]:
        rows: list[AutomationSummary] = []
        for entity_id in sorted(await self._owned_entity_ids()):
            detail = await self._get_unchecked(entity_id)
            rows.append(
                AutomationSummary(
                    entity_id=detail.entity_id,
                    alias=str(detail.config.get("alias") or detail.entity_id),
                    enabled=detail.enabled,
                    config_hash=detail.config_hash,
                )
            )
        return rows

    async def create(
        self, config: Mapping[str, Any], request_id: str
    ) -> AutomationDetail:
        del request_id
        key = await self._best_practice_key()
        create_config = dict(config)
        # HA owns the durable Automation identity. A model-supplied top-level
        # id makes HA-MCP treat a create as a write to that config id.
        create_config.pop("id", None)
        created = await self._client.call_tool(
            "ha_config_set_automation",
            {"config": create_config, "wait": True, "BestPracticeKey": key},
        )
        entity_id = str(created.get("automation_id") or "")
        if not entity_id:
            raise WorkflowAgentError(
                "HA-MCP create did not return automation_id",
                code="create_failed",
            )
        try:
            label_id = await self._ownership_label_id()
            await self._client.call_tool(
                "ha_set_entity",
                {
                    "entity_id": entity_id,
                    "labels": [label_id],
                    "label_operation": "add",
                },
            )
            if entity_id not in await self._owned_entity_ids():
                raise WorkflowAgentError(
                    "ownership label read-back did not include new automation",
                    code="ownership_readback_failed",
                )
            return await self._get_unchecked(entity_id)
        except Exception as original:
            try:
                await self._cleanup_created(entity_id)
            except WorkflowAgentError as cleanup_error:
                raise cleanup_error from original
            raise

    async def _cleanup_created(self, entity_id: str) -> None:
        remove_error: Exception | None = None
        try:
            await self._client.call_tool(
                "ha_config_remove_automation",
                {"entity_id": entity_id, "wait": True},
            )
        except Exception as exc:
            remove_error = exc

        try:
            await self._client.call_tool(
                "ha_config_get_automation", {"entity_id": entity_id}
            )
        except HaMcpToolError as exc:
            if exc.code == "RESOURCE_NOT_FOUND":
                return
            raise WorkflowAgentError(
                f"create cleanup could not verify absence: {exc}",
                code="create_cleanup_failed",
            ) from exc
        except Exception as exc:
            raise WorkflowAgentError(
                f"create cleanup could not verify absence: {exc}",
                code="create_cleanup_failed",
            ) from exc

        if remove_error is not None:
            raise WorkflowAgentError(
                f"create cleanup failed and automation still exists: {remove_error}",
                code="create_cleanup_failed",
            ) from remove_error
        raise WorkflowAgentError(
            "create cleanup did not remove the new automation",
            code="create_cleanup_failed",
        )

    async def update(
        self,
        entity_id: str,
        config_hash: str,
        config: Mapping[str, Any],
    ) -> AutomationDetail:
        if not config_hash:
            raise WorkflowConflict("config_hash is required for update")
        await self._assert_owned(entity_id)
        key = await self._best_practice_key()
        try:
            await self._client.call_tool(
                "ha_config_set_automation",
                {
                    "entity_id": entity_id,
                    "config_hash": config_hash,
                    "config": dict(config),
                    "wait": True,
                    "BestPracticeKey": key,
                },
            )
        except HaMcpToolError as exc:
            message = str(exc).lower()
            if exc.code == "SERVICE_CALL_FAILED" and (
                "modified since" in message or "config_hash" in message
            ):
                raise WorkflowConflict(str(exc)) from exc
            raise
        return await self._get_unchecked(entity_id)

    async def delete(self, entity_id: str) -> None:
        await self._assert_owned(entity_id)
        await self._client.call_tool(
            "ha_config_remove_automation", {"entity_id": entity_id, "wait": True}
        )
        try:
            await self._client.call_tool(
                "ha_config_get_automation", {"entity_id": entity_id}
            )
        except HaMcpToolError as exc:
            if exc.code == "RESOURCE_NOT_FOUND":
                return
            raise
        raise WorkflowAgentError(
            f"{entity_id} still exists after delete",
            code="delete_readback_failed",
        )

    async def set_enabled(self, entity_id: str, enabled: bool) -> AutomationDetail:
        await self._assert_owned(entity_id)
        key = await self._best_practice_key()
        await self._client.call_tool(
            "ha_config_set_automation",
            {
                "entity_id": entity_id,
                "enabled": enabled,
                "wait": True,
                "BestPracticeKey": key,
            },
        )
        detail = await self._get_unchecked(entity_id)
        if detail.enabled is not enabled:
            raise WorkflowAgentError(
                f"{entity_id} enabled state read-back mismatch",
                code="enabled_readback_failed",
            )
        return detail

    async def run(self, entity_id: str) -> ManageResult:
        await self._assert_owned(entity_id)
        await self._client.call_tool(
            "ha_call_service",
            {
                "domain": "automation",
                "service": "trigger",
                "entity_id": entity_id,
                "data": {"skip_condition": False},
                "wait": False,
            },
        )
        return ManageResult(
            status="requested",
            entity_id=entity_id,
            message="Home Assistant accepted the run request",
        )

    async def traces(self, entity_id: str, limit: int) -> list[TraceSummary]:
        await self._assert_owned(entity_id)
        payload = await self._client.call_tool(
            "ha_get_automation_traces",
            {"entity_id": entity_id, "limit": limit},
        )
        raw_rows = payload.get("traces")
        if not isinstance(raw_rows, list):
            raw_rows = payload.get("runs")
        if not isinstance(raw_rows, list):
            raw_rows = []
        rows: list[TraceSummary] = []
        for value in raw_rows:
            if not isinstance(value, Mapping):
                continue
            run_id = str(value.get("run_id") or value.get("id") or "")
            if not run_id:
                continue
            rows.append(
                TraceSummary(
                    run_id=run_id,
                    state=(
                        str(value["state"]) if value.get("state") is not None else None
                    ),
                    timestamp=(
                        str(value["timestamp"])
                        if value.get("timestamp") is not None
                        else None
                    ),
                    raw=dict(value),
                )
            )
        return rows
