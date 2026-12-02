"""HTTP service and qualification manifest for the isolated Workflow Builder."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import stat
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .tools import BuilderTools, ToolExecutionError, ToolPolicyError
from .workspace import WorkspaceAccessError, WorkspaceManager

_USABLE = {"verified", "degraded"}
_CANONICAL_TOOL_NAMES = (
    "skill_list",
    "skill_read",
    "workspace_read",
    "workspace_write",
    "workspace_patch",
    "workspace_exec",
    "workspace_test",
    "workspace_git_status",
    "workspace_git_diff",
    "workspace_git_commit",
    "workflow_search",
    "workflow_get",
    "workflow_runs",
    "capability_search",
    "capability_get_schema",
    "ha_entity_search",
    "ha_service_schema",
    "connector_schema",
    "credential_availability",
    "docs_search",
    "docs_read",
    "validation_run",
)
_REQUIRED_TOOLS = {
    f"builder.tool.{name}"
    for name in (
        "skill_list",
        "skill_read",
        "workspace_read",
        "workspace_write",
        "workspace_patch",
        "workspace_test",
        "workflow_search",
        "workflow_get",
        "capability_search",
        "capability_get_schema",
        "ha_entity_search",
        "ha_service_schema",
        "connector_schema",
        "credential_availability",
        "docs_search",
        "docs_read",
        "validation_run",
    )
}
_REQUIRED_PROVIDER = {
    "reasoning.provider.function_tools",
    "reasoning.provider.strict_json_schema",
    "reasoning.provider.runtime_binding",
}


def _read_records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    values = payload.get("records", ()) if isinstance(payload, Mapping) else ()
    if not isinstance(values, list):
        return []
    records: list[dict[str, Any]] = []
    for value in values:
        if not isinstance(value, Mapping) or not value.get("capability_id"):
            continue
        record = dict(value)
        record.setdefault("status", "unverified")
        record.setdefault("version", "")
        record.setdefault("limitations", [])
        record.setdefault("evidence_refs", [])
        record.setdefault("validated_at", "")
        record.setdefault("environment_fingerprint", {})
        records.append(record)
    return records


def _records_by_id(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(record["capability_id"]): record for record in records}


def _invalidate_stale_records(
    records: list[dict[str, Any]],
    expected_fingerprint: Mapping[str, str],
) -> None:
    """Downgrade usable records whose measured environment no longer matches."""
    for record in records:
        if record.get("status") not in _USABLE:
            continue
        fingerprint = record.get("environment_fingerprint")
        if not isinstance(fingerprint, Mapping) or any(
            fingerprint.get(key) != value for key, value in expected_fingerprint.items()
        ):
            record["status"] = "unverified"
            limitations = list(record.get("limitations") or ())
            if "environment_fingerprint_mismatch" not in limitations:
                limitations.append("environment_fingerprint_mismatch")
            record["limitations"] = limitations


def _positive_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _resource_facts_ready(resource_facts: Mapping[str, Any]) -> bool:
    pids_supported = resource_facts.get("pids_limit_supported")
    pids_ok = (
        _positive_number(resource_facts.get("pids_limit"))
        if pids_supported is True
        else pids_supported is False
        and resource_facts.get("pids_limit") is None
        and _positive_number(resource_facts.get("observed_test_pids"))
    )
    return (
        resource_facts.get("cpu_control") == "shares"
        and _positive_number(resource_facts.get("cpu_shares"))
        and isinstance(resource_facts.get("cpu_hard_limit_supported"), bool)
        and _positive_number(resource_facts.get("memory_limit_bytes"))
        and pids_ok
        and _positive_number(resource_facts.get("observed_idle_memory_mib"))
        and _positive_number(resource_facts.get("observed_test_peak_memory_mib"))
        and _positive_number(resource_facts.get("observed_test_peak_cpu_percent"))
        and _positive_number(resource_facts.get("host_cpu_count"))
        and _positive_number(resource_facts.get("host_memory_bytes"))
    )


def _network_facts_ready(network_facts: Mapping[str, Any]) -> bool:
    return (
        isinstance(network_facts.get("mode"), str)
        and bool(network_facts.get("mode"))
        and network_facts.get("public_egress") is False
    )


def build_manifest(
    tools: BuilderTools,
    *,
    qualification_root: Path,
    environment_id: str,
    image_digest: str,
    superpowers_version: str,
    resource_facts: Mapping[str, Any],
    network_facts: Mapping[str, Any],
    provider_fingerprint: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build BuilderCapabilityManifestV1 from measured qualification evidence only."""
    qualified_tools = _records_by_id(_read_records(qualification_root / "tools.json"))
    direct_specs = tools.tool_specs()
    tool_records: list[dict[str, Any]] = []
    for name in _CANONICAL_TOOL_NAMES:
        capability_id = f"builder.tool.{name}"
        spec = direct_specs.get(name)
        record = {
            "capability_id": capability_id,
            "status": "unverified" if spec is not None else "unavailable",
            "version": "",
            "input_schema": {},
            "output_schema": {},
            "limitations": ["not_qualified"] if spec is not None else ["planned_b12"],
            "evidence_refs": [],
            "validated_at": "",
            "environment_fingerprint": {},
        }
        if spec is not None:
            record.update(spec)
        record.update(qualified_tools.get(capability_id, {}))
        if spec is not None:
            record["input_schema"] = spec["input_schema"]
            record["output_schema"] = spec["output_schema"]
        else:
            record.setdefault("input_schema", {})
            record.setdefault("output_schema", {})
        tool_records.append(record)
    _invalidate_stale_records(tool_records, {"builder_image": image_digest})

    skill_records = _read_records(qualification_root / "skills.json")
    _invalidate_stale_records(
        skill_records,
        {"builder_image": image_digest, "superpowers": superpowers_version},
    )
    provider_records = _read_records(qualification_root / "provider.json")
    if provider_fingerprint and all(
        provider_fingerprint.get(key) for key in ("provider_model", "provider_endpoint")
    ):
        _invalidate_stale_records(provider_records, provider_fingerprint)
    else:
        for record in provider_records:
            if record.get("status") in _USABLE:
                record["status"] = "unverified"
                record["limitations"] = [
                    *record.get("limitations", []),
                    "current_provider_binding_unavailable",
                ]
    by_tool = _records_by_id(tool_records)
    by_skill = _records_by_id(skill_records)
    by_provider = _records_by_id(provider_records)

    using = by_skill.get("builder.skill.using-superpowers", {})
    ready = (
        image_digest.startswith("sha256:")
        and all(
            by_tool.get(key, {}).get("status") in _USABLE for key in _REQUIRED_TOOLS
        )
        and all(
            by_provider.get(key, {}).get("status") in _USABLE
            for key in _REQUIRED_PROVIDER
        )
        and using.get("status") in _USABLE
        and using.get("loader_verified") is True
        and using.get("simulation_verified") is True
        and _resource_facts_ready(resource_facts)
        and _network_facts_ready(network_facts)
    )
    generated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return {
        "manifest_version": 1,
        "environment_id": environment_id,
        "builder_image": image_digest,
        "workspace_root": str(tools.workspace.root),
        "superpowers_version": superpowers_version,
        "tool_records": tool_records,
        "skill_records": skill_records,
        "provider_records": provider_records,
        "resource_facts": dict(resource_facts),
        "network_facts": dict(network_facts),
        "generated_at": generated_at,
        "environment_fingerprint": {
            "builder_image": image_digest,
            "superpowers": superpowers_version,
            "tools": {
                key: value.get("version", "") for key, value in sorted(by_tool.items())
            },
            "skills": {
                key: value.get("version", "") for key, value in sorted(by_skill.items())
            },
            "provider": {
                key: value.get("version", "")
                for key, value in sorted(by_provider.items())
            },
        },
        "ready": ready,
    }


_MAX_REQUEST_BYTES = 2_097_152


def create_server(
    host: str,
    port: int,
    workspace: WorkspaceManager,
    tools: BuilderTools,
    manifest: Mapping[str, Any],
    *,
    control_token: str | None = None,
) -> ThreadingHTTPServer:
    """Create the loopback/internal Builder HTTP server."""

    token = control_token or secrets.token_urlsafe(48)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, status: int, payload: Mapping[str, Any]) -> None:
            body = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> Mapping[str, Any]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise ToolPolicyError("invalid content length") from exc
            if length <= 0 or length > _MAX_REQUEST_BYTES:
                raise ToolPolicyError("request body size is invalid")
            try:
                payload = json.loads(self.rfile.read(length))
            except json.JSONDecodeError as exc:
                raise ToolPolicyError("request body is not valid JSON") from exc
            if not isinstance(payload, Mapping):
                raise ToolPolicyError("request body must be an object")
            return payload

        def do_GET(self) -> None:
            if self.path == "/v1/health":
                self._send(200, {"ok": True})
                return
            if self.path == "/v1/manifest":
                self._send(200, {"ok": True, "manifest": dict(manifest)})
                return
            self._send(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:
            authorization = self.headers.get("Authorization", "")
            if not secrets.compare_digest(
                authorization.encode(), f"Bearer {token}".encode()
            ):
                self.close_connection = True
                self._send(401, {"ok": False, "error": "unauthorized"})
                return
            try:
                payload = self._body()
                if self.path == "/v1/call":
                    task = payload.get("task_session_id")
                    tool = payload.get("tool")
                    arguments = payload.get("arguments", {})
                    if not isinstance(task, str) or not task:
                        raise ToolPolicyError("task_session_id is required")
                    if not isinstance(tool, str) or not tool:
                        raise ToolPolicyError("tool is required")
                    if not isinstance(arguments, Mapping):
                        raise ToolPolicyError("arguments must be an object")
                    result = tools.call(task, tool, arguments)
                    self._send(200, {"ok": True, "result": result})
                    return
                if self.path == "/v1/workspace/materialize":
                    task = payload.get("task_session_id")
                    refs = payload.get("refs", {})
                    if not isinstance(task, str) or not task:
                        raise ToolPolicyError("task_session_id is required")
                    if not isinstance(refs, Mapping) or any(
                        not isinstance(k, str) or not isinstance(v, str)
                        for k, v in refs.items()
                    ):
                        raise ToolPolicyError("refs must be a string mapping")
                    workspace.materialize(task, refs)
                    self._send(200, {"ok": True})
                    return
                if self.path == "/v1/workspace/terminal":
                    task = payload.get("task_session_id")
                    status = payload.get("status")
                    if not isinstance(task, str) or not isinstance(status, str):
                        raise ToolPolicyError("task_session_id and status are required")
                    workspace.mark_terminal(task, status)
                    self._send(200, {"ok": True})
                    return
                if self.path == "/v1/workspace/cleanup":
                    if payload:
                        raise ToolPolicyError("cleanup accepts an empty object")
                    self._send(
                        200, {"ok": True, "removed": list(workspace.cleanup_expired())}
                    )
                    return
                self._send(404, {"ok": False, "error": "not_found"})
            except (ToolPolicyError, WorkspaceAccessError, ValueError) as exc:
                self._send(400, {"ok": False, "error": str(exc)})
            except ToolExecutionError as exc:
                self._send(422, {"ok": False, "error": str(exc)})

    return ThreadingHTTPServer((host, port), Handler)


def _environment() -> tuple[WorkspaceManager, BuilderTools, dict[str, Any]]:
    if os.geteuid() != 0:
        raise RuntimeError(
            "Builder requires root supervisor for per-task UID isolation"
        )
    workspace = WorkspaceManager(
        Path(os.environ.get("WORKFLOW_BUILDER_WORKSPACE_ROOT", "/workspace")),
        skills_root=Path(os.environ.get("WORKFLOW_BUILDER_SKILLS_ROOT", "/skills")),
        templates_root=Path(
            os.environ.get("WORKFLOW_BUILDER_TEMPLATES_ROOT", "/templates")
        ),
    )
    tools = BuilderTools(workspace)
    qualification_root = Path(
        os.environ.get("WORKFLOW_BUILDER_QUALIFICATION_ROOT", "/qualification")
    )
    resource_facts = {
        "cpu_control": os.environ.get("WORKFLOW_BUILDER_CPU_CONTROL", ""),
        "cpu_shares": _int_env("WORKFLOW_BUILDER_CPU_SHARES"),
        "cpu_hard_limit_supported": _bool_env(
            "WORKFLOW_BUILDER_CPU_HARD_LIMIT_SUPPORTED"
        ),
        "memory_limit_bytes": _int_env("WORKFLOW_BUILDER_MEMORY_LIMIT_BYTES"),
        "pids_limit_supported": _bool_env("WORKFLOW_BUILDER_PIDS_LIMIT_SUPPORTED"),
        "pids_limit": _int_env("WORKFLOW_BUILDER_PIDS_LIMIT"),
        "observed_idle_memory_mib": _float_env(
            "WORKFLOW_BUILDER_OBSERVED_IDLE_MEMORY_MIB"
        ),
        "observed_test_peak_memory_mib": _float_env(
            "WORKFLOW_BUILDER_OBSERVED_TEST_PEAK_MEMORY_MIB"
        ),
        "observed_test_peak_cpu_percent": _float_env(
            "WORKFLOW_BUILDER_OBSERVED_TEST_PEAK_CPU_PERCENT"
        ),
        "observed_test_pids": _int_env("WORKFLOW_BUILDER_OBSERVED_TEST_PIDS"),
        "host_cpu_count": _int_env("WORKFLOW_BUILDER_HOST_CPU_COUNT"),
        "host_memory_bytes": _int_env("WORKFLOW_BUILDER_HOST_MEMORY_BYTES"),
    }
    network_facts = {
        "mode": os.environ.get("WORKFLOW_BUILDER_NETWORK_MODE", ""),
        "public_egress": _bool_env("WORKFLOW_BUILDER_PUBLIC_EGRESS"),
        "subnet": os.environ.get("WORKFLOW_BUILDER_NETWORK_SUBNET", ""),
        "builder_ip": os.environ.get("WORKFLOW_BUILDER_IP", ""),
    }
    manifest = build_manifest(
        tools,
        qualification_root=qualification_root,
        environment_id=os.environ.get("WORKFLOW_BUILDER_ENVIRONMENT_ID", "unknown"),
        image_digest=os.environ.get("WORKFLOW_BUILDER_IMAGE_DIGEST", "pending"),
        superpowers_version=os.environ.get("WORKFLOW_BUILDER_SUPERPOWERS_VERSION", ""),
        resource_facts=resource_facts,
        network_facts=network_facts,
        provider_fingerprint={
            "provider_model": os.environ.get("WORKFLOW_BUILDER_PROVIDER_MODEL", ""),
            "provider_endpoint": os.environ.get(
                "WORKFLOW_BUILDER_PROVIDER_ENDPOINT_FINGERPRINT", ""
            ),
        },
    )
    return workspace, tools, manifest


def _int_env(name: str) -> int | None:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return None


def _float_env(name: str) -> float | None:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return None


def _bool_env(name: str) -> bool | None:
    value = os.environ.get(name, "").strip().lower()
    if value in {"1", "true", "yes"}:
        return True
    if value in {"0", "false", "no"}:
        return False
    return None


def _healthcheck(port: int) -> int:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/v1/health", timeout=3
        ) as response:
            payload = json.load(response)
    except (OSError, ValueError):
        return 1
    return 0 if payload.get("ok") is True else 1


def _create_control_token(directory: Path) -> str:
    """Rotate the internal transport credential without exposing it to tasks."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = secrets.token_urlsafe(48)
    parent = None
    try:
        parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if os.fstat(parent).st_uid != os.geteuid():
            raise RuntimeError("unsafe control credential directory")
        os.fchmod(parent, 0o700)
        fd = os.open(
            "control-token",
            os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=parent,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            metadata = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_uid != os.geteuid()
            ):
                raise RuntimeError("unsafe control credential file")
            os.fchmod(stream.fileno(), 0o600)
            stream.truncate(0)
            stream.write(token)
    except OSError as exc:
        raise RuntimeError("unsafe control credential path") from exc
    finally:
        if parent is not None:
            os.close(parent)
    return token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args(argv)
    port = int(os.environ.get("WORKFLOW_BUILDER_PORT", "8080"))
    if args.healthcheck:
        return _healthcheck(port)
    workspace, tools, manifest = _environment()
    host = os.environ.get("WORKFLOW_BUILDER_HOST", "127.0.0.1")
    token = _create_control_token(Path("/run/workflow-builder"))
    server = create_server(host, port, workspace, tools, manifest, control_token=token)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
