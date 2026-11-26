"""B7 bounded, memory-only technical facts and fail-open lifecycle hooks."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from custom_components.tivoo.control_center import ControlCenterRuntime
from custom_components.tivoo.control_center.technical_log import TechnicalLogBuffer
from custom_components.tivoo.transport import Esp32ConnectionAdapter
from test_control_center_satellite import local_response, observed  # noqa: F401
from test_qwen_satellite import qwen_satellite  # noqa: F401


def test_ring_overwrites_oldest_and_bounds_input():
    ring = TechnicalLogBuffer(maxlen=1000)
    for i in range(505):
        ring.append("tivoo", "INFO", str(i))
    entries = ring.query(limit=1000)
    assert len(entries) == 500
    assert {e.message for e in entries} == {str(i) for i in range(5, 505)}
    ring.append("audio", "ERROR", "大" * 10000, turn_id="turn")
    assert len(ring.query(source="audio")[0].message) <= 512
    ring.append("other", "INFO", "unsupported")
    ring.append("audio", "DEBUG", "unsupported")
    assert not ring.query(search="unsupported")


def test_filters_timestamp_serialization_and_optional_turn():
    ring = TechnicalLogBuffer()
    at = datetime(2026, 11, 26, tzinfo=UTC)
    ring.append("qwen", "ERROR", "Connection ended", turn_id="t1", at=at)
    ring.append(
        "audio",
        "WARNING",
        "Playback failed",
        turn_id="t2",
        at=at + timedelta(seconds=1),
    )
    ring.append("qwen", "INFO", "Ready", at=at + timedelta(seconds=2))
    assert len(ring.query(source="qwen")) == 2
    assert ring.query(level="ERROR")[0].turn_id == "t1"
    assert ring.query(turn_id="t2")[0].source == "audio"
    assert len(ring.query(since=at + timedelta(seconds=1))) == 2
    assert ring.query(search="CONNECTION")[0].message == "Connection ended"
    assert ring.query(source="qwen", level="ERROR", turn_id="t2") == []
    assert len(ring.query(limit=1)) == 1
    assert ring.query(limit=0) == []
    assert ring.query(search="ready")[0].to_dict() == {
        "timestamp": (at + timedelta(seconds=2)).isoformat(),
        "source": "qwen",
        "level": "INFO",
        "message": "Ready",
        "turn_id": None,
    }


async def test_runtime_memory_only_reload_and_no_logger_handler(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    handlers = tuple(logging.getLogger().handlers)
    runtime = ControlCenterRuntime(hass, entry_id="entry")
    await runtime.async_start()
    runtime.technical_log.append("tivoo", "INFO", "ephemeral")
    await runtime.async_close()
    reloaded = ControlCenterRuntime(hass, entry_id="entry")
    await reloaded.async_start()
    assert not reloaded.technical_log.query()
    assert tuple(logging.getLogger().handlers) == handlers
    assert not list(tmp_path.rglob("*.jsonl"))
    await reloaded.async_close()


async def test_health_transitions_only_and_callback_failure_is_open(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    runtime = ControlCenterRuntime(hass, entry_id="entry")
    health = runtime.health
    await health.async_snapshot()
    count = len(runtime.technical_log.query())
    assert count == 6
    await health.async_snapshot()
    assert len(runtime.technical_log.query()) == count
    from custom_components.tivoo.const import DOMAIN

    hass.data.setdefault(DOMAIN, {})["entry"] = {
        "connection_adapter": Esp32ConnectionAdapter(None)
    }
    await health.async_snapshot()
    assert len(runtime.technical_log.query()) == count + 1
    assert "offline → ready" in runtime.technical_log.query(source="health")[0].message
    await health.async_close()


async def test_validated_redacted_transport_forwarding(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    runtime = ControlCenterRuntime(hass)
    adapter = Esp32ConnectionAdapter(None)
    adapter.register_technical_log_handler(runtime.record_esp32_log)
    payload = {
        "level": "WARNING",
        "module": "audio",
        "message": "GET https://nas.local/?token=private Bearer bearer-secret password=wifi-secret pcm=01020304",
        "uptime_ms": 1,
    }
    adapter._log_diagnostic(payload)
    adapter._log_error({**payload, "error_code": "audio_http_failed"})
    adapter._log_diagnostic({**payload, "level": "DEBUG"})
    with pytest.raises(ValueError):
        adapter._log_diagnostic({**payload, "dropped_count": -1})
    records = runtime.technical_log.query()
    assert len(records) == 2
    assert {e.level for e in records} == {"WARNING", "ERROR"}
    encoded = str([e.to_dict() for e in records])
    for secret in ("nas.local", "private", "bearer-secret", "wifi-secret", "01020304"):
        assert secret not in encoded
    # Module is untrusted too, and may itself contain a credential/URL.
    adapter._log_diagnostic(
        {**payload, "module": "https://nas.local/?token=module-secret"}
    )
    assert "module-secret" not in str(runtime.technical_log.query())

    def broken(*args):
        raise RuntimeError("observer failed")

    adapter.register_technical_log_handler(broken)
    adapter._log_diagnostic(payload)  # must not become a protocol failure


async def test_satellite_terminal_logs_have_current_turn_and_no_stale_playback(
    observed,  # noqa: F811
):
    entity, _, _, _, observer = observed
    observer.technical_log = TechnicalLogBuffer()
    turn, _ = await local_response(observed)
    assert (
        len(observer.technical_log.query(source="sherpa", turn_id=turn.context.id)) == 1
    )
    playback = entity.coordinator._response_playback_id(turn)
    entity.coordinator.on_playback("stale", "failed")
    entity.coordinator.on_playback(playback, "playing")
    entity.coordinator.on_playback(playback, "completed")
    entity.coordinator.on_playback(playback, "completed")
    await entity.hass.async_block_till_done()
    logs = observer.technical_log.query(source="audio")
    assert len(logs) == 1 and logs[0].turn_id == turn.context.id
    assert logs[0].message == "Playback completed"


async def test_qwen_failure_logged_without_raw_exception_and_turn_still_retires(
    observed,  # noqa: F811
):
    from test_qwen_satellite import begin_turn, finish_turn

    entity, manager, _, bridge, observer = observed
    observer.technical_log = TechnicalLogBuffer()

    async def fail(*args, **kwargs):
        raise OSError("https://private.invalid/?token=secret")

    bridge.async_run_text = fail
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    await entity.hass.async_block_till_done()
    assert not observer.active(turn.context.id)
    errors = observer.technical_log.query(source="qwen", level="ERROR")
    assert len(errors) == 1 and errors[0].turn_id == turn.context.id
    assert "private.invalid" not in str(errors)


async def test_stt_error_and_broken_log_sink_do_not_break_lifecycle(observed):  # noqa: F811
    from test_qwen_satellite import begin_turn, finish_turn

    entity, manager, _, bridge, observer = observed
    observer.technical_log = TechnicalLogBuffer()
    bridge.provider_error = True
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    await entity.hass.async_block_till_done()
    errors = observer.technical_log.query(source="sherpa", level="ERROR")
    assert len(errors) == 1 and errors[0].turn_id == turn.context.id

    class BrokenLog:
        def append(self, *args, **kwargs):
            raise RuntimeError("broken sink")

    observer.technical_log = BrokenLog()
    entity.coordinator._technical("audio", "ERROR", "Playback failed", turn)


async def test_health_sink_failure_keeps_snapshot_available(hass):
    from custom_components.tivoo.control_center.health import ControlCenterHealth

    class BrokenLog:
        def append(self, *args, **kwargs):
            raise RuntimeError("broken sink")

    health = ControlCenterHealth(hass, None, technical_log=BrokenLog())
    assert (await health.async_snapshot())["ha"].status == "offline"
    await health.async_close()


async def test_real_transport_ready_disconnect_events(monkeypatch, socket_enabled):
    import asyncio
    import json

    from custom_components.tivoo import transport
    from test_transport import _read_tvio_message, _tvio_message, _wait_for_state

    ring = TechnicalLogBuffer()
    adapter = Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98", retry_interval=5)
    adapter.register_technical_log_handler(
        lambda level, module, message: ring.append("esp32", level, message)
    )
    sent = asyncio.Event()
    disconnect = asyncio.Event()
    closed = asyncio.Event()

    async def control(reader, writer):
        try:
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()

    async def diagnostic(reader, writer):
        try:
            hello = {
                "device_id": "tivoo-esp32",
                "firmware_version": "0.1.0+abcdef0",
                "protocol_version": 1,
                "reset_reason": "ESP_RST_POWERON",
                "capabilities": [
                    "spp_control",
                    "spp_reverse",
                    "remote_diagnostics",
                    "device_status",
                    "device_events",
                    "audio_resource_http",
                    "audio_control",
                ],
            }
            writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
            await writer.drain()
            await _read_tvio_message(reader)  # HELLO acknowledgement
            await _read_tvio_message(reader)  # GET_STATUS
            log = {
                "level": "INFO",
                "module": "wifi_station",
                "message": "station_connected",
                "uptime_ms": 1,
            }
            writer.write(_tvio_message(0x42, 1, json.dumps(log).encode()))
            await writer.drain()
            sent.set()
            await disconnect.wait()
        finally:
            writer.close()
            await writer.wait_closed()
            closed.set()

    control_server = await asyncio.start_server(control, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )
    try:
        await adapter.async_start()
        await asyncio.wait_for(sent.wait(), 2)
        await _wait_for_state(adapter, "control", "connected")
        for _ in range(100):
            if ring.query(search="station_connected"):
                break
            await asyncio.sleep(0.01)
        assert len(ring.query(search="station_connected")) == 1
        assert len(ring.query(search="diagnostic channel ready")) == 1
        assert len(ring.query(search="control channel ready")) == 1
        disconnect.set()
        await _wait_for_state(adapter, "diagnostic", "disconnected")
        assert len(ring.query(search="diagnostic channel disconnected")) == 1
    finally:
        disconnect.set()
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()
        await asyncio.wait_for(closed.wait(), 2)
