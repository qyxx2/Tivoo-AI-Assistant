from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import urllib.request
from collections.abc import Mapping
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .mcp import HaMcpGateway, StreamableHaMcpClient
from .models import PlannerContext, WorkflowAgentError, WorkflowProposalV2
from .service import WorkflowAgentService

_MAX_REQUEST_BYTES = 1_048_576


def create_server(
    host: str,
    port: int,
    service: WorkflowAgentService,
    *,
    control_token: str,
) -> ThreadingHTTPServer:
    if not control_token:
        raise ValueError("control_token is required")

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

        def _authorized(self) -> bool:
            supplied = self.headers.get("Authorization", "")
            return secrets.compare_digest(supplied, f"Bearer {control_token}")

        def _require_auth(self) -> bool:
            if self._authorized():
                return True
            self.close_connection = True
            self._send(401, {"ok": False, "error": "unauthorized"})
            return False

        def _body(self) -> Mapping[str, Any]:
            raw_length = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_length)
            except ValueError as exc:
                raise ValueError("invalid content length") from exc
            if length == 0:
                return {}
            if length < 0 or length > _MAX_REQUEST_BYTES:
                raise ValueError("request body size is invalid")
            try:
                payload = json.loads(self.rfile.read(length))
            except json.JSONDecodeError as exc:
                raise ValueError("request body is not valid JSON") from exc
            if not isinstance(payload, Mapping):
                raise ValueError("request body must be an object")
            return payload

        def _parts(self) -> tuple[list[str], dict[str, list[str]]]:
            parsed = urlsplit(self.path)
            parts = [unquote(value) for value in parsed.path.split("/") if value]
            return parts, parse_qs(parsed.query)

        def _run(self, awaitable: Any) -> Any:
            return asyncio.run(awaitable)

        def _failure(self, exc: Exception) -> None:
            if isinstance(exc, WorkflowAgentError):
                status = {
                    "conflict": 409,
                    "not_found": 404,
                    "not_owned": 403,
                }.get(exc.code, 422)
                self._send(
                    status,
                    {"ok": False, "error": exc.code, "message": str(exc)},
                )
                return
            self._send(
                502,
                {
                    "ok": False,
                    "error": "workflow_backend_unavailable",
                    "message": str(exc),
                },
            )

        def do_GET(self) -> None:
            parts, query = self._parts()
            if parts == ["v1", "health"]:
                self._send(200, {"ok": True})
                return
            if not self._require_auth():
                return
            try:
                if parts == ["v1", "workflows"]:
                    rows = self._run(service.list_owned())
                    self._send(
                        200,
                        {"ok": True, "workflows": [asdict(row) for row in rows]},
                    )
                    return
                if len(parts) == 3 and parts[:2] == ["v1", "workflows"]:
                    detail = self._run(service.get(parts[2]))
                    self._send(200, {"ok": True, "workflow": asdict(detail)})
                    return
                if (
                    len(parts) == 4
                    and parts[:2] == ["v1", "workflows"]
                    and parts[3] == "traces"
                ):
                    limit = int(query.get("limit", ["10"])[0])
                    if limit < 1 or limit > 50:
                        raise ValueError("limit must be between 1 and 50")
                    rows = self._run(service.traces(parts[2], limit))
                    self._send(
                        200,
                        {"ok": True, "traces": [asdict(row) for row in rows]},
                    )
                    return
                self._send(404, {"ok": False, "error": "not_found"})
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._failure(exc)

        def do_POST(self) -> None:
            parts, _ = self._parts()
            if not self._require_auth():
                return
            try:
                body = self._body()
                if (
                    len(parts) == 4
                    and parts[:2] == ["v1", "workflows"]
                    and parts[3] in {"enable", "disable"}
                ):
                    detail = self._run(
                        service.set_enabled(parts[2], parts[3] == "enable")
                    )
                    self._send(200, {"ok": True, "workflow": asdict(detail)})
                    return
                if (
                    len(parts) == 4
                    and parts[:2] == ["v1", "workflows"]
                    and parts[3] == "run"
                ):
                    result = self._run(service.run(parts[2]))
                    self._send(200, {"ok": True, "result": asdict(result)})
                    return
                if parts == ["v1", "plan"]:
                    context = PlannerContext(**body.get("context", {}))
                    text = body.get("text")
                    if (
                        not isinstance(text, str)
                        or not text.strip()
                        or len(text) > 16000
                    ):
                        raise ValueError("text must contain 1..16000 characters")
                    proposal = self._run(service.plan(text, context))
                    self._send(200, {"ok": True, "proposal": asdict(proposal)})
                    return
                if parts == ["v1", "commit"]:
                    proposal = WorkflowProposalV2(**dict(body))
                    result = self._run(service.commit(proposal))
                    status = 200 if result.status == "succeeded" else 409
                    self._send(
                        status,
                        {"ok": result.status == "succeeded", "result": asdict(result)},
                    )
                    return
                self._send(404, {"ok": False, "error": "not_found"})
            except (TypeError, ValueError) as exc:
                self._send(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._failure(exc)

        def do_DELETE(self) -> None:
            parts, _ = self._parts()
            if not self._require_auth():
                return
            try:
                if len(parts) == 3 and parts[:2] == ["v1", "workflows"]:
                    body = self._body()
                    config_hash = body.get("config_hash")
                    if not isinstance(config_hash, str) or not config_hash:
                        raise ValueError("config_hash is required")
                    result = self._run(service.delete(parts[2], config_hash))
                    self._send(200, {"ok": True, "result": asdict(result)})
                    return
                self._send(404, {"ok": False, "error": "not_found"})
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._failure(exc)

    return ThreadingHTTPServer((host, port), Handler)


def _healthcheck(port: int) -> int:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/v1/health", timeout=3
        ) as response:
            payload = json.load(response)
    except (OSError, ValueError):
        return 1
    return 0 if payload.get("ok") is True else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args(argv)

    port = int(os.environ.get("WORKFLOW_AGENT_PORT", "8081"))
    if args.healthcheck:
        return _healthcheck(port)

    ha_mcp_url = os.environ.get("HA_MCP_URL", "").strip()
    control_token = os.environ.get("WORKFLOW_AGENT_TOKEN", "")
    if not ha_mcp_url:
        raise RuntimeError("HA_MCP_URL is required")
    if not control_token:
        raise RuntimeError("WORKFLOW_AGENT_TOKEN is required")

    client = StreamableHaMcpClient(
        ha_mcp_url,
        authorization=os.environ.get("HA_MCP_AUTHORIZATION") or None,
        timeout=float(os.environ.get("HA_MCP_TIMEOUT_SECONDS", "15")),
    )
    gateway = HaMcpGateway(client)
    # Provider configuration is optional; read/manage/commit stay independent.
    planner = None
    if all(
        os.environ.get(key)
        for key in (
            "WORKFLOW_MODEL_BASE_URL",
            "WORKFLOW_MODEL_API_KEY",
            "WORKFLOW_MODEL_NAME",
        )
    ):
        from .agent import ProviderSettings, WorkflowPlanner

        planner = WorkflowPlanner(
            ProviderSettings(
                base_url=os.environ["WORKFLOW_MODEL_BASE_URL"],
                api_key=os.environ["WORKFLOW_MODEL_API_KEY"],
                model=os.environ["WORKFLOW_MODEL_NAME"],
                api_mode=os.environ.get("WORKFLOW_MODEL_API_MODE", "chat_completions"),
                responses_qualified=os.environ.get("WORKFLOW_MODEL_RESPONSES_QUALIFIED")
                == "true",
                timeout_seconds=float(
                    os.environ.get("WORKFLOW_MODEL_TIMEOUT_SECONDS", "90")
                ),
            ),
            mcp_url=ha_mcp_url,
            authorization=os.environ.get("HA_MCP_AUTHORIZATION") or None,
            facts=client,
            gateway=gateway,
        )
    service = WorkflowAgentService(gateway, planner=planner)
    server = create_server(
        os.environ.get("WORKFLOW_AGENT_HOST", "127.0.0.1"),
        port,
        service,
        control_token=control_token,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
