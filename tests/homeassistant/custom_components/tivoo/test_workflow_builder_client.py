"""B11 HA-side client and Builder manifest qualification contracts."""

from __future__ import annotations

import pytest
from custom_components.tivoo.workflows.builder import (
    BuilderClientError,
    WorkflowBuilderClient,
    builder_manifest_ready,
)
from custom_components.tivoo.workflows.models import QualificationStatus
from custom_components.tivoo.workflows.qualification import (
    qualification_records_from_builder_manifest,
)


async def test_client_sends_task_scoped_calls_and_never_accepts_unknown_tool() -> None:
    calls = []

    async def request_json(method, path, payload):
        calls.append((method, path, payload))
        return {"ok": True, "result": {"content": "{}"}}

    client = WorkflowBuilderClient(request_json=request_json)
    result = await client.async_call(
        "task-1", "workspace_read", {"path": "current-draft.json"}
    )

    assert result == {"content": "{}"}
    assert calls == [
        (
            "POST",
            "/v1/call",
            {
                "task_session_id": "task-1",
                "tool": "workspace_read",
                "arguments": {"path": "current-draft.json"},
            },
        )
    ]
    with pytest.raises(BuilderClientError, match="unknown tool"):
        await client.async_call("task-1", "registry_publish", {})
    with pytest.raises(BuilderClientError, match="task_session_id"):
        await client.async_call("", "workspace_read", {"path": "x"})


def test_manifest_ready_requires_using_superpowers_workspace_and_provider_gates() -> (
    None
):
    manifest = {
        "manifest_version": 1,
        "ready": True,
        "tool_records": [
            {"capability_id": "builder.tool.workspace_read", "status": "verified"},
            {"capability_id": "builder.tool.workspace_write", "status": "verified"},
            {"capability_id": "builder.tool.workspace_patch", "status": "verified"},
            {"capability_id": "builder.tool.workspace_test", "status": "verified"},
            {"capability_id": "builder.tool.skill_list", "status": "verified"},
            {"capability_id": "builder.tool.skill_read", "status": "verified"},
            {"capability_id": "builder.tool.workflow_search", "status": "verified"},
            {"capability_id": "builder.tool.workflow_get", "status": "verified"},
            {"capability_id": "builder.tool.capability_search", "status": "verified"},
            {
                "capability_id": "builder.tool.capability_get_schema",
                "status": "verified",
            },
            {"capability_id": "builder.tool.ha_entity_search", "status": "verified"},
            {"capability_id": "builder.tool.ha_service_schema", "status": "verified"},
            {"capability_id": "builder.tool.connector_schema", "status": "verified"},
            {
                "capability_id": "builder.tool.credential_availability",
                "status": "verified",
            },
            {"capability_id": "builder.tool.docs_search", "status": "verified"},
            {"capability_id": "builder.tool.docs_read", "status": "verified"},
            {"capability_id": "builder.tool.validation_run", "status": "verified"},
        ],
        "skill_records": [
            {
                "capability_id": "builder.skill.using-superpowers",
                "status": "verified",
                "loader_verified": True,
                "simulation_verified": True,
            }
        ],
        "provider_records": [
            {
                "capability_id": "reasoning.provider.function_tools",
                "status": "verified",
            },
            {
                "capability_id": "reasoning.provider.strict_json_schema",
                "status": "verified",
            },
            {
                "capability_id": "reasoning.provider.runtime_binding",
                "status": "verified",
            },
        ],
    }
    assert builder_manifest_ready(manifest) is True

    manifest["tool_records"][-1]["status"] = "unavailable"
    assert builder_manifest_ready(manifest) is False
    manifest["tool_records"][-1]["status"] = "verified"

    manifest["skill_records"][0]["simulation_verified"] = False
    assert builder_manifest_ready(manifest) is False


def test_manifest_conversion_does_not_promote_unverified_records() -> None:
    payload = {
        "tool_records": [
            {
                "capability_id": "builder.tool.workspace_read",
                "status": "verified",
                "version": "1",
                "limitations": [],
                "evidence_refs": ["builder://probe/workspace-read"],
                "validated_at": "2026-12-02T00:00:00Z",
                "environment_fingerprint": {"builder_image": "sha256:abc"},
            },
            {
                "capability_id": "builder.tool.workspace_exec",
                "status": "unverified",
                "version": "1",
                "limitations": ["not_qualified"],
                "evidence_refs": [],
                "validated_at": "2026-12-02T00:00:00Z",
                "environment_fingerprint": {"builder_image": "sha256:abc"},
            },
        ],
        "skill_records": [],
        "provider_records": [],
    }

    records = qualification_records_from_builder_manifest(payload)
    by_id = {record.capability_id: record for record in records}
    assert by_id["builder.tool.workspace_read"].status is QualificationStatus.VERIFIED
    assert by_id["builder.tool.workspace_exec"].status is QualificationStatus.UNVERIFIED
    assert not by_id["builder.tool.workspace_exec"].is_usable
