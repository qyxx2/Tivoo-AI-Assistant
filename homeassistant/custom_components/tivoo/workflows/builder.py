"""HA-side client for the isolated Workflow Builder service."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

_ALLOWED_TOOLS = frozenset(
    {
        "workspace_read",
        "workspace_write",
        "workspace_patch",
        "workspace_exec",
        "workspace_test",
        "workspace_git_status",
        "workspace_git_diff",
        "workspace_git_commit",
        "skill_list",
        "skill_read",
    }
)
_USABLE = {"verified", "degraded"}


class BuilderClientError(RuntimeError):
    """Builder request or manifest contract failed."""


class WorkflowBuilderClient:
    """Small transport-neutral client; production transport is wired later."""

    def __init__(
        self,
        *,
        request_json: Callable[
            [str, str, Mapping[str, Any] | None], Awaitable[Mapping[str, Any]]
        ],
    ) -> None:
        self._request_json = request_json

    async def async_call(
        self,
        task_session_id: str,
        tool: str,
        arguments: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if not isinstance(task_session_id, str) or not task_session_id:
            raise BuilderClientError("task_session_id is required")
        if tool not in _ALLOWED_TOOLS:
            raise BuilderClientError("unknown tool")
        if not isinstance(arguments, Mapping):
            raise BuilderClientError("arguments must be an object")
        response = await self._request_json(
            "POST",
            "/v1/call",
            {
                "task_session_id": task_session_id,
                "tool": tool,
                "arguments": dict(arguments),
            },
        )
        if response.get("ok") is not True:
            raise BuilderClientError(
                str(response.get("error") or "builder request failed")
            )
        result = response.get("result")
        if not isinstance(result, Mapping):
            raise BuilderClientError("builder result must be an object")
        return result

    async def async_manifest(self) -> Mapping[str, Any]:
        response = await self._request_json("GET", "/v1/manifest", None)
        if response.get("ok") is not True or not isinstance(
            response.get("manifest"), Mapping
        ):
            raise BuilderClientError("invalid builder manifest response")
        return response["manifest"]


def builder_manifest_ready(manifest: Mapping[str, Any]) -> bool:
    """Apply the full create/revise Builder ready gate without promoting gaps."""
    if manifest.get("ready") is not True:
        return False

    def by_id(section: str) -> dict[str, Mapping[str, Any]]:
        value = manifest.get(section, ())
        if not isinstance(value, list):
            return {}
        return {
            str(item.get("capability_id")): item
            for item in value
            if isinstance(item, Mapping) and item.get("capability_id")
        }

    tools = by_id("tool_records")
    skills = by_id("skill_records")
    providers = by_id("provider_records")
    required_tools = (
        "builder.tool.skill_list",
        "builder.tool.skill_read",
        "builder.tool.workspace_read",
        "builder.tool.workspace_write",
        "builder.tool.workspace_patch",
        "builder.tool.workspace_test",
        "builder.tool.workflow_search",
        "builder.tool.workflow_get",
        "builder.tool.capability_search",
        "builder.tool.capability_get_schema",
        "builder.tool.ha_entity_search",
        "builder.tool.ha_service_schema",
        "builder.tool.connector_schema",
        "builder.tool.credential_availability",
        "builder.tool.docs_search",
        "builder.tool.docs_read",
        "builder.tool.validation_run",
    )
    required_providers = (
        "reasoning.provider.function_tools",
        "reasoning.provider.strict_json_schema",
        "reasoning.provider.runtime_binding",
    )
    if any(tools.get(key, {}).get("status") not in _USABLE for key in required_tools):
        return False
    if any(
        providers.get(key, {}).get("status") not in _USABLE
        for key in required_providers
    ):
        return False
    using = skills.get("builder.skill.using-superpowers", {})
    return (
        using.get("status") in _USABLE
        and using.get("loader_verified") is True
        and using.get("simulation_verified") is True
    )
