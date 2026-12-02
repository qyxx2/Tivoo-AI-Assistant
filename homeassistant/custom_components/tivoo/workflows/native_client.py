"""HA-side JSON boundary; no Agents/OpenAI/MCP dependencies or provider keys."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import aiohttp


class NativeWorkflowError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def validate_proposal(proposal: Any) -> dict[str, Any]:
    if not isinstance(proposal, dict):
        raise NativeWorkflowError("invalid_proposal")
    if any(
        not isinstance(proposal.get(key), str) or not proposal[key]
        for key in ("proposal_id", "request_id", "operation", "summary")
    ):
        raise NativeWorkflowError("invalid_proposal")
    if (
        proposal["operation"] not in {"create", "update", "delete"}
        or proposal.get("requires_confirmation") is not True
    ):
        raise NativeWorkflowError("invalid_proposal")
    for key in ("ambiguities", "warnings"):
        if not isinstance(proposal.get(key), list) or any(
            not isinstance(v, str) for v in proposal[key]
        ):
            raise NativeWorkflowError("invalid_proposal")
    if not proposal["ambiguities"]:
        if proposal["operation"] != "delete" and not isinstance(
            proposal.get("automation_config"), dict
        ):
            raise NativeWorkflowError("invalid_proposal")
        if proposal["operation"] in {"update", "delete"} and (
            not isinstance(proposal.get("target_entity_id"), str)
            or not proposal["target_entity_id"].startswith("automation.")
            or not isinstance(proposal.get("source_config_hash"), str)
            or not proposal["source_config_hash"]
        ):
            raise NativeWorkflowError("invalid_proposal")
    return proposal


class WorkflowAgentClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        token: str,
        *,
        timeout_seconds: float = 100,
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            async with self._session.request(
                method,
                self._base_url + path,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=self._timeout,
                **kwargs,
            ) as response:
                payload = await response.json()
                if not isinstance(payload, dict):
                    raise NativeWorkflowError("invalid_response")
                if response.status >= 400 or payload.get("ok") is not True:
                    code = payload.get("error") or payload.get("result", {}).get(
                        "error_code"
                    )
                    # Backend messages/credentials never become HA-side errors.
                    safe_codes = {
                        "conflict",
                        "not_found",
                        "not_owned",
                        "invalid_proposal",
                        "planner_unavailable",
                    }
                    raise NativeWorkflowError(
                        code if code in safe_codes else "unavailable"
                    )
                return payload
        except (TimeoutError, aiohttp.ClientError, ValueError):
            raise NativeWorkflowError("unavailable") from None

    async def async_plan(self, text: str, context: dict[str, Any]) -> dict[str, Any]:
        payload = await self._request(
            "POST", "/v1/plan", json={"text": text, "context": context}
        )
        return validate_proposal(payload.get("proposal"))

    async def async_commit(self, proposal: dict[str, Any]) -> dict[str, Any]:
        validate_proposal(proposal)
        if proposal["ambiguities"]:
            raise NativeWorkflowError("invalid_proposal")
        payload = await self._request("POST", "/v1/commit", json=proposal)
        return payload["result"]

    async def async_get(self, entity_id: str) -> dict[str, Any]:
        payload = await self._request(
            "GET", "/v1/workflows/" + quote(entity_id, safe="")
        )
        return payload["workflow"]
