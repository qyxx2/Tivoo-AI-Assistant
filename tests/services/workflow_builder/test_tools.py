from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services"))

from workflow_builder.tools import BuilderTools, ToolExecutionError, ToolPolicyError
from workflow_builder.workspace import WorkspaceManager


def _tools(
    tmp_path: Path, *, timeout: float = 1.0, output_limit: int = 4096
) -> BuilderTools:
    skills = tmp_path / "skills"
    templates = tmp_path / "templates"
    skill = skills / "superpowers" / "using-superpowers"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "# using-superpowers\nCheck skills first.\n", encoding="utf-8"
    )
    templates.mkdir()
    manager = WorkspaceManager(
        tmp_path / "workspace",
        skills_root=skills,
        templates_root=templates,
        uid_isolation=False,
    )
    manager.materialize("task-a", {"current-draft.json": "{}"})
    return BuilderTools(manager, timeout_seconds=timeout, output_limit=output_limit)


def test_builder_tools_reject_shell_absolute_paths_and_unknown_operations(
    tmp_path: Path,
) -> None:
    tools = _tools(tmp_path)

    with pytest.raises(ToolPolicyError):
        tools.call(
            "task-a", "workspace_exec", {"command": "shell", "argv": ["sh", "-c", "id"]}
        )
    with pytest.raises(ToolPolicyError):
        tools.call(
            "task-a",
            "workspace_exec",
            {"command": "python_file", "path": "/etc/passwd"},
        )
    with pytest.raises(ToolPolicyError):
        tools.call(
            "task-a",
            "workspace_exec",
            {"command": "python_file", "path": "../task-b/x.py"},
        )
    with pytest.raises(ToolPolicyError):
        tools.call("task-a", "unknown_tool", {})


def test_exec_timeout_and_output_are_bounded(tmp_path: Path) -> None:
    tools = _tools(tmp_path, timeout=0.15, output_limit=96)
    tools.call(
        "task-a",
        "workspace_write",
        {"path": "spam.py", "content": "print('x' * 500)\n"},
    )
    result = tools.call(
        "task-a", "workspace_exec", {"command": "python_file", "path": "spam.py"}
    )
    assert result["returncode"] == 0
    assert result["truncated"] is True
    assert len(result["stdout"].encode()) <= 96

    tools.call(
        "task-a",
        "workspace_write",
        {"path": "slow.py", "content": "import time\ntime.sleep(2)\n"},
    )
    with pytest.raises(ToolExecutionError, match="timeout"):
        tools.call(
            "task-a", "workspace_exec", {"command": "python_file", "path": "slow.py"}
        )


def test_skill_loader_lists_and_reads_only_pinned_skill_root(tmp_path: Path) -> None:
    tools = _tools(tmp_path)

    listed = tools.call("task-a", "skill_list", {})
    assert listed == {"skills": ["superpowers/using-superpowers"]}
    loaded = tools.call(
        "task-a", "skill_read", {"skill_ref": "superpowers/using-superpowers"}
    )
    assert loaded["skill_ref"] == "superpowers/using-superpowers"
    assert "Check skills first" in loaded["content"]
    with pytest.raises(ToolPolicyError):
        tools.call("task-a", "skill_read", {"skill_ref": "../outside"})


def test_compose_is_internal_limited_and_mounts_no_host_control_or_secrets() -> None:
    path = ROOT / "deploy/nas/compose/workflow-builder.yml"
    compose = yaml.safe_load(path.read_text(encoding="utf-8"))
    service = compose["services"]["workflow-builder"]

    assert "ports" not in service
    assert "cpus" not in service
    assert service["cpu_shares"] == 512
    assert service["mem_limit"] == "512m"
    assert "pids_limit" not in service
    environment = service["environment"]
    assert environment["WORKFLOW_BUILDER_PIDS_LIMIT_SUPPORTED"] == "false"
    assert "WORKFLOW_BUILDER_PIDS_LIMIT" not in environment
    assert environment["WORKFLOW_BUILDER_IMAGE_DIGEST"].startswith(
        "${WORKFLOW_BUILDER_IMAGE_DIGEST:?"
    )
    for key in (
        "WORKFLOW_BUILDER_OBSERVED_IDLE_MEMORY_MIB",
        "WORKFLOW_BUILDER_OBSERVED_TEST_PEAK_MEMORY_MIB",
        "WORKFLOW_BUILDER_OBSERVED_TEST_PEAK_CPU_PERCENT",
        "WORKFLOW_BUILDER_OBSERVED_TEST_PIDS",
        "WORKFLOW_BUILDER_HOST_CPU_COUNT",
        "WORKFLOW_BUILDER_HOST_MEMORY_BYTES",
    ):
        assert environment[key].startswith(f"${{{key}:?")
    assert service["networks"]["builder-internal"]["ipv4_address"] == "172.25.0.2"
    assert compose["networks"]["builder-internal"]["internal"] is True
    assert compose["networks"]["builder-internal"]["ipam"]["config"] == [
        {"subnet": "172.25.0.0/24"}
    ]
    mounts = {item["target"]: item for item in service["volumes"]}
    assert mounts["/workspace"]["read_only"] is False
    assert mounts["/skills"]["read_only"] is True
    assert mounts["/templates"]["read_only"] is True
    assert mounts["/qualification"]["read_only"] is True
    assert "/var/run/docker.sock" not in path.read_text(encoding="utf-8")
    assert "/config" not in {item["target"] for item in service["volumes"]}
    assert not any(
        token in key.upper()
        for key in service.get("environment", {})
        for token in ("API_KEY", "TOKEN", "PASSWORD", "SECRET")
    )


def test_manifest_ready_uses_only_qualified_records_and_contains_no_secret_values(
    tmp_path: Path,
) -> None:
    from workflow_builder.server import build_manifest

    tools = _tools(tmp_path)
    qualification = tmp_path / "qualification"
    qualification.mkdir()
    provider = {
        "records": [
            {
                "capability_id": "reasoning.provider.function_tools",
                "status": "verified",
                "version": "qwen3.8-flash@test",
            },
            {
                "capability_id": "reasoning.provider.strict_json_schema",
                "status": "verified",
                "version": "qwen3.8-flash@test",
            },
            {
                "capability_id": "reasoning.provider.runtime_binding",
                "status": "verified",
                "version": "selected-env-v1",
            },
        ]
    }
    skills = {
        "records": [
            {
                "capability_id": "builder.skill.using-superpowers",
                "skill_ref": "superpowers/using-superpowers",
                "status": "verified",
                "version": "7.0.1",
                "loader_verified": True,
                "simulation_verified": True,
                "environment_fingerprint": {
                    "builder_image": "sha256:test",
                    "superpowers": "7.0.1",
                },
            },
            {
                "capability_id": "builder.skill.unqualified-example",
                "skill_ref": "superpowers/unqualified-example",
                "status": "unverified",
                "version": "7.0.1",
                "loader_verified": False,
                "simulation_verified": False,
            },
        ]
    }
    tool_records = {
        "records": [
            {
                "capability_id": "builder.tool.workspace_read",
                "status": "verified",
                "version": "1",
                "environment_fingerprint": {"builder_image": "sha256:test"},
            },
            {
                "capability_id": "builder.tool.workspace_write",
                "status": "verified",
                "version": "1",
                "environment_fingerprint": {"builder_image": "sha256:test"},
            },
            {
                "capability_id": "builder.tool.workspace_test",
                "status": "verified",
                "version": "1",
                "environment_fingerprint": {"builder_image": "sha256:test"},
            },
        ]
    }
    (qualification / "tools.json").write_text(
        json.dumps(tool_records), encoding="utf-8"
    )
    (qualification / "provider.json").write_text(json.dumps(provider), encoding="utf-8")
    (qualification / "skills.json").write_text(json.dumps(skills), encoding="utf-8")

    manifest = build_manifest(
        tools,
        qualification_root=qualification,
        environment_id="test-builder",
        image_digest="sha256:test",
        superpowers_version="7.0.1",
        resource_facts={
            "cpu_control": "shares",
            "cpu_shares": 512,
            "cpu_hard_limit_supported": False,
            "memory_limit_bytes": 536870912,
            "pids_limit_supported": False,
            "pids_limit": None,
            "observed_idle_memory_mib": 16.48,
            "observed_test_peak_memory_mib": 52.47,
            "observed_test_peak_cpu_percent": 69.07,
            "observed_test_pids": 2,
            "host_cpu_count": 2,
            "host_memory_bytes": 3984138240,
        },
        network_facts={"mode": "internal", "public_egress": False},
    )

    assert manifest["ready"] is False
    assert manifest["builder_image"] == "sha256:test"
    assert manifest["environment_id"] == "test-builder"
    assert manifest["resource_facts"]["pids_limit"] is None
    assert manifest["resource_facts"]["pids_limit_supported"] is False
    assert manifest["resource_facts"]["observed_test_pids"] == 2
    assert manifest["network_facts"]["public_egress"] is False
    by_tool = {row["capability_id"]: row for row in manifest["tool_records"]}
    canonical = {
        "builder.tool.skill_list",
        "builder.tool.skill_read",
        "builder.tool.workspace_read",
        "builder.tool.workspace_write",
        "builder.tool.workspace_patch",
        "builder.tool.workspace_exec",
        "builder.tool.workspace_test",
        "builder.tool.workspace_git_status",
        "builder.tool.workspace_git_diff",
        "builder.tool.workspace_git_commit",
        "builder.tool.workflow_search",
        "builder.tool.workflow_get",
        "builder.tool.workflow_runs",
        "builder.tool.capability_search",
        "builder.tool.capability_get_schema",
        "builder.tool.ha_entity_search",
        "builder.tool.ha_service_schema",
        "builder.tool.connector_schema",
        "builder.tool.credential_availability",
        "builder.tool.docs_search",
        "builder.tool.docs_read",
        "builder.tool.validation_run",
    }
    assert set(by_tool) == canonical
    for capability_id in (
        "builder.tool.workflow_search",
        "builder.tool.capability_search",
        "builder.tool.validation_run",
    ):
        assert by_tool[capability_id]["status"] == "unavailable"
        assert "planned_b12" in by_tool[capability_id]["limitations"]
        assert "input_schema" in by_tool[capability_id]
        assert "output_schema" in by_tool[capability_id]
    assert by_tool["builder.tool.workspace_read"]["input_schema"] == {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
        "additionalProperties": False,
    }
    assert by_tool["builder.tool.workspace_read"]["output_schema"]["required"] == [
        "content"
    ]
    by_skill = {row["capability_id"]: row for row in manifest["skill_records"]}
    assert by_skill["builder.skill.unqualified-example"]["status"] == "unverified"
    assert "api_key" not in json.dumps(manifest).lower()
    assert "token" not in json.dumps(manifest).lower()

    stale = build_manifest(
        tools,
        qualification_root=qualification,
        environment_id="test-builder",
        image_digest="sha256:changed",
        superpowers_version="7.0.1",
        resource_facts=manifest["resource_facts"],
        network_facts=manifest["network_facts"],
    )
    assert stale["ready"] is False
    stale_tools = {row["capability_id"]: row for row in stale["tool_records"]}
    assert stale_tools["builder.tool.workspace_read"]["status"] == "unverified"
    stale_skills = {row["capability_id"]: row for row in stale["skill_records"]}
    assert stale_skills["builder.skill.using-superpowers"]["status"] == "unverified"


def test_manifest_is_not_ready_when_image_or_required_qualification_is_missing(
    tmp_path: Path,
) -> None:
    from workflow_builder.server import build_manifest

    tools = _tools(tmp_path)
    qualification = tmp_path / "qualification"
    qualification.mkdir()
    (qualification / "tools.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "capability_id": "builder.tool.workspace_read",
                        "status": "verified",
                    },
                    {
                        "capability_id": "builder.tool.workspace_write",
                        "status": "verified",
                    },
                    {
                        "capability_id": "builder.tool.workspace_test",
                        "status": "verified",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (qualification / "provider.json").write_text(
        json.dumps(
            {
                "records": [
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
                        "status": "unverified",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (qualification / "skills.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "capability_id": "builder.skill.using-superpowers",
                        "status": "verified",
                        "loader_verified": True,
                        "simulation_verified": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    manifest = build_manifest(
        tools,
        qualification_root=qualification,
        environment_id="test-builder",
        image_digest="pending",
        superpowers_version="7.0.1",
        resource_facts={},
        network_facts={},
    )
    assert manifest["ready"] is False
    assert any(
        row["capability_id"] == "reasoning.provider.runtime_binding"
        and row["status"] == "unverified"
        for row in manifest["provider_records"]
    )


@pytest.mark.enable_socket
def test_http_service_exposes_only_builder_calls_workspace_lifecycle_and_manifest(
    tmp_path: Path,
) -> None:
    from threading import Thread
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from workflow_builder.server import create_server

    tools = _tools(tmp_path)
    manifest = {
        "manifest_version": 1,
        "ready": False,
        "environment_id": "test",
        "tool_records": [],
        "skill_records": [],
        "provider_records": [],
    }
    server = create_server(
        "127.0.0.1", 0, tools.workspace, tools, manifest, control_token="test-control"
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def request(method: str, path: str, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        req = Request(base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
            req.add_header("Authorization", "Bearer test-control")
        with urlopen(req, timeout=2) as response:
            return response.status, json.load(response)

    try:
        status, body = request("GET", "/v1/health")
        assert status == 200
        assert body == {"ok": True}

        status, body = request(
            "POST",
            "/v1/workspace/materialize",
            {
                "task_session_id": "task-http",
                "refs": {"current-draft.json": '{"revision":1}'},
            },
        )
        assert status == 200 and body["ok"] is True

        status, body = request(
            "POST",
            "/v1/call",
            {
                "task_session_id": "task-http",
                "tool": "workspace_read",
                "arguments": {"path": "current-draft.json"},
            },
        )
        assert status == 200
        assert body["result"] == {"content": '{"revision":1}'}

        status, body = request("GET", "/v1/manifest")
        assert status == 200
        assert body == {"ok": True, "manifest": manifest}

        with pytest.raises(HTTPError) as err:
            request(
                "POST",
                "/v1/call",
                {
                    "task_session_id": "task-http",
                    "tool": "registry_publish",
                    "arguments": {},
                },
            )
        assert err.value.code == 400
        err.value.close()

        with pytest.raises(HTTPError) as err:
            request("GET", "/v1/registry")
        assert err.value.code == 404
        err.value.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_output_collection_memory_is_bounded(tmp_path: Path) -> None:
    import tracemalloc

    tools = _tools(tmp_path, timeout=5, output_limit=32)
    tools.workspace.write_text(
        "task-a",
        "spam.py",
        "import os\nfor _ in range(1024): os.write(1, b'x'*8192); os.write(2, b'y'*8192)\n",
    )
    tracemalloc.start()
    try:
        result = tools.call(
            "task-a", "workspace_exec", {"command": "python_file", "path": "spam.py"}
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result["stdout"] == "x" * 32
    assert result["stderr"] == "y" * 32
    assert result["truncated"] is True
    assert peak < 2_000_000


def test_detached_pipe_holder_does_not_extend_deadline(tmp_path: Path) -> None:
    import time

    tools = _tools(tmp_path, timeout=0.05)
    tools.workspace.write_text(
        "task-a",
        "detach.py",
        "import os,time\nif os.fork() == 0:\n os.setsid()\n time.sleep(0.8)\n os._exit(0)\ntime.sleep(2)\n",
    )
    started = time.monotonic()
    with pytest.raises(ToolExecutionError, match="timeout"):
        tools.call(
            "task-a", "workspace_exec", {"command": "python_file", "path": "detach.py"}
        )
    assert time.monotonic() - started < 0.5


def test_provider_qualification_requires_current_binding_fingerprint(
    tmp_path: Path,
) -> None:
    from workflow_builder.server import build_manifest

    tools = _tools(tmp_path)
    qualification = tmp_path / "qualification"
    qualification.mkdir()
    (qualification / "provider.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "capability_id": "reasoning.provider.function_tools",
                        "status": "verified",
                        "environment_fingerprint": {
                            "provider_model": "old-model",
                            "provider_endpoint": "old-endpoint",
                        },
                    }
                ]
            }
        )
    )
    manifest = build_manifest(
        tools,
        qualification_root=qualification,
        environment_id="test",
        image_digest="sha256:test",
        superpowers_version="7.0.1",
        resource_facts={},
        network_facts={},
    )
    record = manifest["provider_records"][0]
    assert record["status"] == "unverified"
    assert "current_provider_binding_unavailable" in record["limitations"]


@pytest.mark.parametrize("status", ["verified", "degraded"])
@pytest.mark.parametrize(
    "current,recorded,expected",
    [
        (None, {"provider_model": "m", "provider_endpoint": "ep"}, "unverified"),
        (
            {"provider_model": "m"},
            {"provider_model": "m", "provider_endpoint": "ep"},
            "unverified",
        ),
        ({"provider_model": "m", "provider_endpoint": "ep"}, {}, "unverified"),
        (
            {"provider_model": "changed", "provider_endpoint": "ep"},
            {"provider_model": "m", "provider_endpoint": "ep"},
            "unverified",
        ),
        (
            {"provider_model": "m", "provider_endpoint": "changed"},
            {"provider_model": "m", "provider_endpoint": "ep"},
            "unverified",
        ),
        (
            {"provider_model": "m", "provider_endpoint": "ep"},
            {"provider_model": "m", "provider_endpoint": "ep"},
            None,
        ),
    ],
)
def test_provider_binding_preserves_only_matching_qualifications(
    tmp_path: Path, status, current, recorded, expected
) -> None:
    from workflow_builder.server import build_manifest

    tools = _tools(tmp_path)
    qualification = tmp_path / "qualification"
    qualification.mkdir()
    (qualification / "provider.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "capability_id": "reasoning.provider.runtime_binding",
                        "status": status,
                        "environment_fingerprint": recorded,
                    }
                ]
            }
        )
    )
    manifest = build_manifest(
        tools,
        qualification_root=qualification,
        environment_id="test",
        image_digest="sha256:test",
        superpowers_version="7.0.1",
        resource_facts={},
        network_facts={},
        provider_fingerprint=current,
    )
    record = manifest["provider_records"][0]
    assert record["status"] == (expected or status)
    assert manifest["ready"] is False
