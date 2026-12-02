"""HA-native workflow management commands for Tivoo Control Center."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any
from uuid import uuid4

import probatio as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from ..workflows.command import WorkflowCommandError
from ..workflows.native_client import NativeWorkflowError
from ..workflows.orchestrator import WorkflowOrchestrator

_PREFIX = "tivoo/workflows/"


def _endpoint_id(connection) -> str:
    user = getattr(connection, "user", None)
    user_id = getattr(user, "id", None)
    return f"control_center:{user_id or id(connection)}"


async def _orchestrator(hass: HomeAssistant) -> WorkflowOrchestrator:
    return await WorkflowOrchestrator.async_from_hass(hass)


def _client(orchestrator: WorkflowOrchestrator):
    client = getattr(orchestrator, "_native_client", None)
    if client is None:
        raise NativeWorkflowError("unavailable")
    return client


def _drafts(orchestrator: WorkflowOrchestrator):
    drafts = getattr(orchestrator, "_native_drafts", None)
    if drafts is None:
        raise NativeWorkflowError("unavailable")
    return drafts


def _send_error(connection, msg, exc: Exception) -> None:
    code = getattr(exc, "code", "unavailable")
    messages = {
        "unavailable": "工作流管理暂不可用",
        "conflict": "工作流已被外部修改，请刷新后重试",
        "not_found": "工作流不存在",
        "not_owned": "该自动化不属于 Tivoo",
        "invalid_proposal": "工作流草稿无效",
        "planner_unavailable": "工作流规划暂不可用",
        "no_foreground": "当前工作流草稿已失效",
        "no_pending_interaction": "当前没有待处理的工作流确认",
        "stale_interaction": "工作流草稿已更新，请刷新后重试",
        "invalid_confirmation": "确认已失效，请刷新后重试",
    }
    connection.send_error(msg["id"], code, messages.get(code, "工作流操作失败"))


def _trigger_summary(config: dict[str, Any]) -> str:
    triggers = config.get("triggers", config.get("trigger"))
    if not triggers:
        return "无触发器"
    rows = triggers if isinstance(triggers, list) else [triggers]
    parts: list[str] = []
    for item in rows[:2]:
        if not isinstance(item, dict):
            parts.append(str(item))
            continue
        kind = item.get("trigger") or item.get("platform") or "trigger"
        value = (
            item.get("at")
            or item.get("entity_id")
            or item.get("event_type")
            or item.get("webhook_id")
        )
        if isinstance(value, list):
            value = ", ".join(str(entry) for entry in value[:2])
        parts.append(f"{kind} · {value}" if value else str(kind))
    if len(rows) > 2:
        parts.append(f"+{len(rows) - 2}")
    return " / ".join(parts)


def _validation_status(validation: Any) -> str:
    if validation in (None, True, {}, []):
        return "ok"
    if (
        isinstance(validation, dict)
        and validation.get("valid") is True
        and not validation.get("errors")
    ):
        return "ok"
    return "error"


def _public_trace(trace: dict[str, Any]) -> dict[str, Any]:
    return {
        key: trace.get(key)
        for key in ("run_id", "state", "timestamp")
        if key in trace
    }


def _draft_payload(draft) -> dict[str, Any]:
    proposal = draft.current_candidate if isinstance(draft.current_candidate, dict) else {}
    selection = None
    if draft.pending_selection is not None:
        selection = {
            "selection_id": draft.pending_selection.selection_id,
            "choices": draft.pending_selection.presentations(),
        }
    confirmation = None
    if draft.pending_confirmation is not None:
        confirmation = {
            "confirmation_id": draft.pending_confirmation.confirmation_id,
            "operation": draft.pending_confirmation.operation,
        }
    return {
        "draft_id": draft.draft_id,
        "status": draft.status,
        "summary": proposal.get("summary"),
        "operation": proposal.get("operation"),
        "warnings": list(proposal.get("warnings") or []),
        "ambiguities": list(proposal.get("ambiguities") or []),
        "planner_ms": draft.planner_ms,
        "interaction_revision": draft.interaction_revision,
        "selection": selection,
        "confirmation": confirmation,
    }


def _started_payload(value) -> dict[str, Any]:
    if is_dataclass(value):
        return asdict(value)
    return {
        key: getattr(value, key)
        for key in ("status", "draft_id", "task_session_id", "request_id")
    }


async def _list_rows(orchestrator: WorkflowOrchestrator) -> list[dict[str, Any]]:
    client = _client(orchestrator)
    summaries = await client.async_list()
    rows = []
    for summary in summaries:
        entity_id = summary["entity_id"]
        detail = await client.async_get(entity_id)
        traces = await client.async_traces(entity_id, limit=1)
        config = detail.get("config") if isinstance(detail.get("config"), dict) else {}
        rows.append(
            {
                "entity_id": entity_id,
                "alias": config.get("alias") or summary.get("alias") or entity_id,
                "enabled": detail.get("enabled"),
                "config_hash": detail.get("config_hash"),
                "trigger_summary": _trigger_summary(config),
                "validation_status": _validation_status(detail.get("validation")),
                "validation": detail.get("validation"),
                "recent_trace": _public_trace(traces[0]) if traces else None,
            }
        )
    return rows


async def _handle(connection, msg, operation):
    try:
        result = await operation()
    except (NativeWorkflowError, WorkflowCommandError) as exc:
        _send_error(connection, msg, exc)
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({"type": _PREFIX + "list"})
@websocket_api.async_response
async def websocket_workflow_list(hass, connection, msg):
    async def operation():
        return await _list_rows(await _orchestrator(hass))

    await _handle(connection, msg, operation)


@websocket_api.websocket_command(
    {"type": _PREFIX + "detail", vol.Required("entity_id"): str}
)
@websocket_api.async_response
async def websocket_workflow_detail(hass, connection, msg):
    async def operation():
        orchestrator = await _orchestrator(hass)
        client = _client(orchestrator)
        detail = await client.async_get(msg["entity_id"])
        traces = await client.async_traces(msg["entity_id"], limit=10)
        return {**detail, "traces": [_public_trace(row) for row in traces]}

    await _handle(connection, msg, operation)


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "traces",
        vol.Required("entity_id"): str,
        vol.Optional("limit", default=10): vol.All(int, vol.Range(min=1, max=50)),
    }
)
@websocket_api.async_response
async def websocket_workflow_traces(hass, connection, msg):
    async def operation():
        client = _client(await _orchestrator(hass))
        rows = await client.async_traces(msg["entity_id"], limit=msg["limit"])
        return [_public_trace(row) for row in rows]

    await _handle(connection, msg, operation)


async def _direct_manage(hass, connection, msg, action: str):
    async def operation():
        client = _client(await _orchestrator(hass))
        entity_id = msg["entity_id"]
        if action == "enable":
            return await client.async_set_enabled(entity_id, True)
        if action == "disable":
            return await client.async_set_enabled(entity_id, False)
        if action == "run":
            return await client.async_run(entity_id)
        if msg.get("confirm") is not True:
            raise WorkflowCommandError(
                "confirmation_required", "delete requires explicit confirmation"
            )
        return await client.async_delete(entity_id, msg["config_hash"])

    await _handle(connection, msg, operation)


@websocket_api.websocket_command(
    {"type": _PREFIX + "enable", vol.Required("entity_id"): str}
)
@websocket_api.async_response
async def websocket_workflow_enable(hass, connection, msg):
    await _direct_manage(hass, connection, msg, "enable")


@websocket_api.websocket_command(
    {"type": _PREFIX + "disable", vol.Required("entity_id"): str}
)
@websocket_api.async_response
async def websocket_workflow_disable(hass, connection, msg):
    await _direct_manage(hass, connection, msg, "disable")


@websocket_api.websocket_command(
    {"type": _PREFIX + "run", vol.Required("entity_id"): str}
)
@websocket_api.async_response
async def websocket_workflow_run(hass, connection, msg):
    await _direct_manage(hass, connection, msg, "run")


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "delete",
        vol.Required("entity_id"): str,
        vol.Required("config_hash"): str,
        vol.Optional("confirm", default=False): bool,
    }
)
@websocket_api.async_response
async def websocket_workflow_delete(hass, connection, msg):
    await _direct_manage(hass, connection, msg, "delete")


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "plan",
        vol.Required("text"): str,
        vol.Optional("request_id"): str,
    }
)
@websocket_api.async_response
async def websocket_workflow_plan(hass, connection, msg):
    async def operation():
        orchestrator = await _orchestrator(hass)
        request_id = msg.get("request_id") or str(uuid4())
        started = await orchestrator.start_workflow_plan(
            msg["text"],
            endpoint_id=_endpoint_id(connection),
            request_id=request_id,
            source_turn_id=f"control-center:{request_id}",
        )
        return _started_payload(started)

    await _handle(connection, msg, operation)


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "revise",
        vol.Required("entity_id"): str,
        vol.Required("text"): str,
        vol.Optional("request_id"): str,
    }
)
@websocket_api.async_response
async def websocket_workflow_revise(hass, connection, msg):
    async def operation():
        orchestrator = await _orchestrator(hass)
        client = _client(orchestrator)
        detail = await client.async_get(msg["entity_id"])
        config = detail.get("config") if isinstance(detail.get("config"), dict) else {}
        request_id = msg.get("request_id") or str(uuid4())
        started = await orchestrator.start_workflow_plan(
            msg["text"],
            endpoint_id=_endpoint_id(connection),
            request_id=request_id,
            source_turn_id=f"control-center:{request_id}",
            target_entity_id=msg["entity_id"],
            entity_query=config.get("alias") or msg["entity_id"],
        )
        return _started_payload(started)

    await _handle(connection, msg, operation)


@websocket_api.websocket_command(
    {"type": _PREFIX + "draft", vol.Required("draft_id"): str}
)
@websocket_api.async_response
async def websocket_workflow_draft(hass, connection, msg):
    async def operation():
        orchestrator = await _orchestrator(hass)
        draft = await _drafts(orchestrator).async_get(msg["draft_id"])
        if draft is None:
            raise WorkflowCommandError("not_found", "draft not found")
        return _draft_payload(draft)

    await _handle(connection, msg, operation)


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "select",
        vol.Required("draft_id"): str,
        vol.Required("selection_id"): str,
        vol.Required("presentation_id"): str,
        vol.Optional("request_id"): str,
    }
)
@websocket_api.async_response
async def websocket_workflow_select(hass, connection, msg):
    async def operation():
        orchestrator = await _orchestrator(hass)
        request_id = msg.get("request_id") or str(uuid4())
        started = await orchestrator.start_native_selection(
            msg["draft_id"],
            msg["presentation_id"],
            selection_id=msg["selection_id"],
            endpoint_id=_endpoint_id(connection),
            request_id=request_id,
        )
        return _started_payload(started)

    await _handle(connection, msg, operation)


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "confirm",
        vol.Required("draft_id"): str,
        vol.Required("confirmation_id"): str,
    }
)
@websocket_api.async_response
async def websocket_workflow_confirm(hass, connection, msg):
    async def operation():
        orchestrator = await _orchestrator(hass)
        return await orchestrator.async_confirm_native(
            msg["draft_id"],
            msg["confirmation_id"],
            endpoint_id=_endpoint_id(connection),
        )

    await _handle(connection, msg, operation)


@websocket_api.websocket_command(
    {
        "type": _PREFIX + "cancel",
        vol.Required("draft_id"): str,
        vol.Optional("request_id"): str,
    }
)
@websocket_api.async_response
async def websocket_workflow_cancel(hass, connection, msg):
    async def operation():
        orchestrator = await _orchestrator(hass)
        endpoint_id = _endpoint_id(connection)
        current = await _drafts(orchestrator).async_foreground(endpoint_id)
        if current is None or current.draft_id != msg["draft_id"]:
            raise WorkflowCommandError("no_foreground", "draft is no longer foreground")
        request_id = msg.get("request_id") or str(uuid4())
        result = await orchestrator.async_handle_native_manage(
            "取消这个工作流",
            endpoint_id=endpoint_id,
            request_id=request_id,
            source_turn_id=f"control-center:{request_id}",
        )
        return result.data

    await _handle(connection, msg, operation)


@callback
def async_register_workflow_commands(hass: HomeAssistant) -> None:
    for handler in (
        websocket_workflow_list,
        websocket_workflow_detail,
        websocket_workflow_traces,
        websocket_workflow_enable,
        websocket_workflow_disable,
        websocket_workflow_run,
        websocket_workflow_delete,
        websocket_workflow_plan,
        websocket_workflow_revise,
        websocket_workflow_draft,
        websocket_workflow_select,
        websocket_workflow_confirm,
        websocket_workflow_cancel,
    ):
        websocket_api.async_register_command(hass, handler)
