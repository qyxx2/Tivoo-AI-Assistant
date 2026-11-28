"""B8 authenticated reads and frozen-turn subscriptions through HA's real socket."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiohttp import web
from custom_components.tivoo.control_center import ControlCenterRuntime
from custom_components.tivoo.control_center.models import (
    HealthItem,
    ToolRecord,
    TurnSummary,
)
from custom_components.tivoo.control_center.observer import ControlCenterObserver
from custom_components.tivoo.control_center.websocket import async_register_commands
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

PREFIX = "tivoo/control_center/"


def record(index=0, **changes):
    observer = ControlCenterObserver()
    observer.begin_turn(str(index), "session", parent_turn_id=None, is_followup=False)
    observer.speech_started(
        str(index), mono=1, started_at=dt_util.utcnow() - timedelta(seconds=index)
    )
    return replace(observer.terminate(str(index), "cancelled", mono=2), **changes)


@pytest.fixture
async def runtime(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    runtime = ControlCenterRuntime(hass, entry_id="entry")
    hass.data["tivoo"] = {"entry": {"control_center": runtime}}
    await runtime.async_start()
    async_register_commands(hass)
    yield runtime
    await runtime.async_close()


async def request(client, command, **fields):
    await client.send_json_auto_id({"type": PREFIX + command, **fields})
    return await client.receive_json()


@pytest.mark.parametrize(
    "command", ["status", "turns", "turn", "technical_logs", "subscribe"]
)
async def test_auth_required(hass, runtime, hass_client_no_auth, command):
    assert await async_setup_component(hass, "websocket_api", {})
    # aiohttp 3.14 can reschedule a server heartbeat on the close reply after
    # rejected authentication. Disable that unrelated timer for this auth test.
    response_class = web.WebSocketResponse
    with patch(
        "homeassistant.components.websocket_api.http.web.WebSocketResponse",
        side_effect=lambda **kwargs: response_class(**{**kwargs, "heartbeat": None}),
    ):
        client = await hass_client_no_auth()
        ws = await client.ws_connect("/api/websocket")
        assert (await ws.receive_json())["type"] == "auth_required"
        await ws.send_json({"id": 1, "type": PREFIX + command})
        assert (await ws.receive_json())["type"] == "auth_invalid"
        assert (await ws.receive()).type.name == "CLOSE"
        await ws.close()
        await client.close()
        await hass.async_block_till_done()


async def test_status_recent_summary(hass, runtime, hass_ws_client):
    item = HealthItem(
        id="s3", status="ready", summary="在线", checked_at=dt_util.utcnow(), details={}
    )
    runtime.health.async_snapshot = AsyncMock(return_value={"s3": item})
    failure = record(
        1,
        status="failed",
        user_text="旧问题",
        failure={"category": "stt", "summary": "识别失败"},
    )
    latest = record(0, status="success", user_text="开灯", route="local")
    await runtime.history.async_append(failure)
    await runtime.history.async_append(latest)
    client = await hass_ws_client(hass)
    response = await request(client, "status")
    assert response["success"]
    assert response["result"]["health"]["s3"] == item.to_dict()
    assert response["result"]["recent_turn"]["user_text"] == "开灯"
    assert response["result"]["recent_error"]["failure"]["summary"] == "识别失败"


async def test_history_limits_cursor_filters_and_detail(hass, runtime, hass_ws_client):
    for i in range(105):
        await runtime.history.async_append(
            record(i, route="local", status="success", user_text=f"灯 {i}")
        )
    tool = ToolRecord(
        tool_call_id="call",
        source="qwen",
        internal_name="TurnOn",
        display_text="开启客厅灯",
        result="success",
    )
    special = record(
        106, route="qwen", status="interrupted", user_text="特殊问题", tools=(tool,)
    )
    await runtime.history.async_append(special)
    client = await hass_ws_client(hass)
    assert len((await request(client, "turns"))["result"]) == 50
    assert len((await request(client, "turns", limit=100))["result"]) == 100
    assert not (await request(client, "turns", limit=101))["success"]
    page = (await request(client, "turns", before="99", limit=100))["result"]
    assert [r["turn_id"] for r in page] == ["100", "101", "102", "103", "104", "106"]
    filtered = await request(
        client,
        "turns",
        route="qwen",
        result="failed",
        source="qwen",
        search="客厅",
        kind="tool",
        since=(dt_util.utcnow() - timedelta(hours=1)).isoformat(),
    )
    assert [r["turn_id"] for r in filtered["result"]] == ["106"]
    assert (await request(client, "turn", turn_id="106"))["result"] == special.to_dict()
    assert (await request(client, "turn", turn_id="missing"))["error"][
        "code"
    ] == "not_found"
    for i in range(107, 312):
        await runtime.history.async_append(record(i, started_at=dt_util.utcnow()))
    assert special.turn_id not in {row.turn_id for row in runtime.history.recent()}
    assert (await request(client, "turn", turn_id="106"))["result"] == special.to_dict()
    errors = (await request(client, "turns", kind="error", limit=100))["result"]
    assert errors and all(row["status"] != "success" for row in errors)
    assert not (await request(client, "turns", since="not-a-date"))["success"]
    assert not (await request(client, "turns", since="2026-11-26T12:00:00"))["success"]


async def test_technical_log_filters(hass, runtime, hass_ws_client):
    runtime.technical_log.append("qwen", "ERROR", "Gateway unavailable", turn_id="turn")
    runtime.technical_log.append("audio", "INFO", "Playback completed")
    client = await hass_ws_client(hass)
    result = await request(
        client,
        "technical_logs",
        source="qwen",
        level="ERROR",
        turn_id="turn",
        search="UNAVAILABLE",
        since=(dt_util.utcnow() - timedelta(hours=1)).isoformat(),
        limit=1,
    )
    assert len(result["result"]) == 1
    assert result["result"][0]["turn_id"] == "turn"


async def test_freeze_once_unsubscribe_disconnect_and_reload(
    hass, runtime, hass_ws_client
):
    client = await hass_ws_client(hass)
    subscription = await request(client, "subscribe")
    assert subscription["success"]
    runtime.begin_turn("live", "session", parent_turn_id=None, is_followup=False)
    runtime.stt_final("live", "你好", mono=1)
    summary = runtime.terminate("live", "cancelled", mono=2)
    assert runtime.terminate("live", "cancelled", mono=3) is None
    event = await client.receive_json()
    assert event == {
        "id": subscription["id"],
        "type": "event",
        "event": {"turn_id": summary.turn_id},
    }
    await client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": subscription["id"]}
    )
    assert (await client.receive_json())[
        "success"
    ]  # also proves no duplicate event queued
    assert not runtime._subscribers
    await request(client, "subscribe")
    await client.close()
    await hass.async_block_till_done()
    assert not runtime._subscribers
    other = await hass_ws_client(hass)
    await request(other, "subscribe")
    await runtime.async_close()
    assert not runtime._subscribers
    hass.data.pop("tivoo")
    assert (await request(other, "turns"))["error"]["code"] == "not_loaded"
    async_register_commands(hass)
    replacement = ControlCenterRuntime(hass)
    hass.data["tivoo"] = {"new": {"control_center": replacement}}
    assert (await request(other, "turns"))["success"]
    await replacement.async_close()


async def test_no_subscriber_serialization_and_broken_client_isolation(hass, runtime):
    # Isolate frontend serialization from the necessary history serialization.
    with (
        patch.object(
            TurnSummary, "to_dict", side_effect=AssertionError("UI serialization")
        ),
        patch.object(runtime.history, "async_append", new=AsyncMock()),
    ):
        runtime._on_frozen(record())
        await hass.async_block_till_done()
    broken = Mock(side_effect=RuntimeError("closed client"))
    healthy = Mock()
    runtime.subscribe(broken)
    unsubscribe = runtime.subscribe(healthy)
    runtime._on_frozen(record(1))
    await hass.async_block_till_done()
    healthy.assert_called_once_with({"turn_id": "1"})
    unsubscribe()
    await runtime.async_close()


async def test_notified_turn_is_queryable_when_history_is_busy(hass, runtime):
    fetched = []

    def notify(payload):
        fetched.append(
            hass.async_create_task(
                runtime.history.async_get(payload["turn_id"]), "fetch notified turn"
            )
        )

    runtime.subscribe(notify)
    summary = record()
    async with runtime.history._lock:
        runtime._on_frozen(summary)
        # Both append and the client's immediate refetch queue behind existing IO.
        await asyncio.sleep(0)
    await hass.async_block_till_done()
    assert len(fetched) == 1
    assert fetched[0].result() == summary


async def test_guard_milestones_round_trip_as_existing_turn_data(
    hass, runtime, hass_ws_client
):
    guard_milestones = {
        "endpoint_source": "server_target",
        "guard": {
            "anchor": {
                "status": "ready",
                "root_session_id": "root",
                "generation": 3,
                "ready_ms": 120,
            },
            "first_target_offset": 16000,
            "last_target_offset": 32000,
            "backend": {
                "decisions": {"target": 2, "non_target": 3},
                "score": {"last": 0.2, "min": 0.2, "max": 0.9},
                "inference_ms": {"last": 42, "p50": 39, "p95": 55},
            },
            "fallback_reason": "device_endpoint",
        },
        "breakdown_partial": True,
    }
    turn = record(500, milestones=guard_milestones)
    await runtime.history.async_append(turn)
    client = await hass_ws_client(hass)

    result = await request(client, "turn", turn_id="500")

    assert result["success"]
    assert result["result"]["milestones"] == guard_milestones
