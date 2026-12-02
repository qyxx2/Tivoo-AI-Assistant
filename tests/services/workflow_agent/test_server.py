from __future__ import annotations

import json
import sys
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services"))

from workflow_agent.models import (
    AutomationDetail,
    AutomationSummary,
    CommitResult,
    ManageResult,
    TraceSummary,
)
from workflow_agent.server import create_server


class FakeService:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def list_owned(self):
        self.calls.append(("list",))
        return [
            AutomationSummary(
                entity_id="automation.one",
                alias="One",
                enabled=True,
                config_hash="hash-one",
            )
        ]

    async def get(self, entity_id: str):
        self.calls.append(("get", entity_id))
        return AutomationDetail(
            entity_id=entity_id,
            config={"alias": "One", "triggers": [], "actions": []},
            config_hash="hash-one",
            enabled=True,
            validation=None,
            references={"entity": []},
        )

    async def traces(self, entity_id: str, limit: int = 10):
        self.calls.append(("traces", entity_id, limit))
        return [TraceSummary(run_id="run-1", state="stopped")]

    async def set_enabled(self, entity_id: str, enabled: bool):
        self.calls.append(("enabled", entity_id, enabled))
        return await self.get(entity_id)

    async def run(self, entity_id: str):
        self.calls.append(("run", entity_id))
        return ManageResult(status="requested", entity_id=entity_id)

    async def commit(self, proposal):
        self.calls.append(("commit", proposal.operation, proposal.request_id))
        return CommitResult(
            status="succeeded",
            entity_id="automation.created",
            request_id=proposal.request_id,
        )

    async def delete(self, entity_id: str, config_hash: str):
        self.calls.append(("delete", entity_id, config_hash))
        return CommitResult(status="succeeded", entity_id=entity_id)


class RunningServer:
    def __init__(self, service: FakeService) -> None:
        self.server = create_server(
            "127.0.0.1",
            0,
            service,
            control_token="internal-token",
        )
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _json(url: str, *, method: str = "GET", body=None, auth=True):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": "Bearer internal-token"} if auth else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=2) as response:
        return response.status, json.load(response)


def test_health_is_available_without_auth() -> None:
    with RunningServer(FakeService()) as base:
        status, payload = _json(f"{base}/v1/health", auth=False)
    assert status == 200
    assert payload == {"ok": True}


def test_workflow_api_rejects_missing_bearer() -> None:
    with RunningServer(FakeService()) as base:
        req = Request(f"{base}/v1/workflows")
        try:
            urlopen(req, timeout=2)
        except HTTPError as exc:
            assert exc.code == 401
            exc.close()
        else:
            raise AssertionError("workflow API accepted an anonymous request")


def test_list_detail_and_traces_use_service_facts() -> None:
    service = FakeService()
    with RunningServer(service) as base:
        _, listing = _json(f"{base}/v1/workflows")
        _, detail = _json(f"{base}/v1/workflows/automation.one")
        _, traces = _json(f"{base}/v1/workflows/automation.one/traces?limit=3")

    assert listing["workflows"][0]["entity_id"] == "automation.one"
    assert detail["workflow"]["config_hash"] == "hash-one"
    assert traces["traces"][0]["run_id"] == "run-1"
    assert service.calls == [
        ("list",),
        ("get", "automation.one"),
        ("traces", "automation.one", 3),
    ]


def test_manage_and_commit_endpoints_are_deterministic_service_calls() -> None:
    service = FakeService()
    with RunningServer(service) as base:
        _, enabled = _json(
            f"{base}/v1/workflows/automation.one/enable",
            method="POST",
            body={},
        )
        _, run = _json(
            f"{base}/v1/workflows/automation.one/run",
            method="POST",
            body={},
        )
        _, commit = _json(
            f"{base}/v1/commit",
            method="POST",
            body={
                "proposal_id": "proposal-1",
                "request_id": "request-1",
                "operation": "create",
                "automation_config": {
                    "alias": "New",
                    "triggers": [],
                    "actions": [],
                },
            },
        )

    assert enabled["workflow"]["enabled"] is True
    assert run["result"]["status"] == "requested"
    assert commit["result"]["status"] == "succeeded"
    assert ("enabled", "automation.one", True) in service.calls
    assert ("run", "automation.one") in service.calls
    assert ("commit", "create", "request-1") in service.calls


def test_delete_endpoint_requires_confirmed_config_hash() -> None:
    service = FakeService()
    with RunningServer(service) as base:
        _, result = _json(
            base + "/v1/workflows/automation.one",
            method="DELETE",
            body={"config_hash": "hash-one"},
        )

    assert result["result"]["status"] == "succeeded"
    assert service.calls == [("delete", "automation.one", "hash-one")]


def test_deployment_files_pin_b0_stack_without_provider_dependency() -> None:
    dockerfile = (ROOT / "services/workflow_agent/Dockerfile").read_text()
    requirements = (ROOT / "services/workflow_agent/requirements.txt").read_text()
    compose = (ROOT / "deploy/nas/compose/workflow-agent.yml").read_text()

    assert "openai-agents==0.26.2" in requirements
    assert "openai==3.62.2" in requirements
    assert "mcp==2.3.0" in requirements
    assert "workflow_agent.server" in dockerfile
    assert "HA_MCP_URL" in compose
    assert "WORKFLOW_AGENT_TOKEN" in compose
    assert "${WORKFLOW_MODEL_API_KEY:-}" in compose
    assert "PROVIDER_" not in compose


def test_plan_endpoint_uses_validated_context_and_never_commit():
    from workflow_agent.models import WorkflowProposalV2

    class PlanningService(FakeService):
        async def plan(self, text, context):
            self.calls.append(("plan", text, context.request_id, context.operation))
            return WorkflowProposalV2(
                proposal_id="p",
                request_id=context.request_id,
                operation=context.operation,
                summary="待确认",
            )

    service = PlanningService()
    with RunningServer(service) as base:
        status, payload = _json(
            f"{base}/v1/plan",
            method="POST",
            body={"text": "每天九点", "context": {"request_id": "r"}},
        )
        assert status == 200
        assert payload["proposal"]["proposal_id"] == "p"
        try:
            _json(
                f"{base}/v1/plan",
                method="POST",
                body={
                    "text": "delete",
                    "context": {"request_id": "r", "operation": "delete"},
                },
            )
            assert False, "invalid plan operation accepted"
        except HTTPError as exc:
            assert exc.code == 400
    assert service.calls == [("plan", "每天九点", "r", "create")]
