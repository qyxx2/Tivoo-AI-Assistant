"""Tests for the Tivoo ESP32 connection lifecycle."""

import asyncio

import pytest
from custom_components.tivoo import transport
from custom_components.tivoo.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry


async def _wait_for_state(adapter, channel, expected):
    for _ in range(300):
        if adapter.states[channel] == expected:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(
        f"{channel} stayed {adapter.states[channel]!r}, expected {expected!r}"
    )


async def _close_clients(clients):
    for writer in clients:
        writer.close()
    if clients:
        await asyncio.gather(
            *(writer.wait_closed() for writer in clients),
            return_exceptions=True,
        )


async def test_connections_are_independent_and_reconnect_separately(
    monkeypatch, socket_enabled
):
    control_clients = []
    diagnostic_clients = []

    async def control_handler(reader, writer):
        control_clients.append(writer)
        await reader.read()

    async def diagnostic_handler(reader, writer):
        diagnostic_clients.append(writer)
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=0.05
    )
    await adapter.async_start()
    try:
        await _wait_for_state(adapter, "control", "connected")
        await _wait_for_state(adapter, "diagnostic", "connected")

        diagnostic_server.close()
        await _close_clients(diagnostic_clients)
        await diagnostic_server.wait_closed()
        await _wait_for_state(adapter, "diagnostic", "disconnected")
        assert adapter.states["control"] == "connected"

        diagnostic_clients.clear()
        diagnostic_server = await asyncio.start_server(
            diagnostic_handler,
            "127.0.0.1",
            transport.DIAGNOSTIC_PORT,
        )
        await _wait_for_state(adapter, "diagnostic", "connected")
        assert adapter.states["control"] == "connected"
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await _close_clients(control_clients + diagnostic_clients)
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_missing_host_keeps_both_channels_unavailable():
    adapter = transport.Esp32ConnectionAdapter(None)
    await adapter.async_start()

    assert adapter.states == {
        "control": "unavailable",
        "diagnostic": "unavailable",
    }

    await adapter.async_stop()


async def test_command_execution_requires_a_connected_control_channel():
    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98")

    with pytest.raises(HomeAssistantError, match="control channel"):
        await adapter.async_execute(
            transport.TivooCommand(name="set_brightness", data={"value": 50})
        )


async def test_config_entry_starts_and_stops_both_connections(
    hass, socket_enabled, monkeypatch
):
    control_clients = []
    diagnostic_clients = []
    control_macs = []
    control_mac_received = asyncio.Event()

    async def control_handler(reader, writer):
        control_clients.append(writer)
        control_macs.append(await reader.readexactly(7))
        control_mac_received.set()
        await reader.read()

    async def diagnostic_handler(reader, writer):
        diagnostic_clients.append(writer)
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Tivoo",
        data={
            "media_directory": "pixelart",
            "esp32_host": "127.0.0.1",
            "tivoo_bluetooth_mac": "11:75:58:97:49:98",
        },
        version=2,
        unique_id=DOMAIN,
    )
    entry.add_to_hass(hass)
    adapter = None

    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        runtime = hass.data[DOMAIN][entry.entry_id]
        adapter = runtime["connection_adapter"]
        assert callable(runtime["pipeline_event_callback_factory"])
        await hass.async_block_till_done()
        assert hass.states.get("assist_satellite.tivoo") is not None
        await _wait_for_state(adapter, "control", "connected")
        await _wait_for_state(adapter, "diagnostic", "connected")
        await asyncio.wait_for(control_mac_received.wait(), 1)
        assert control_macs == [bytes.fromhex("69 11 75 58 97 49 98")]

        assert await hass.config_entries.async_unload(entry.entry_id)
        assert adapter.states == {"control": "stopped", "diagnostic": "stopped"}
    finally:
        if adapter is not None:
            await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await _close_clients(control_clients + diagnostic_clients)
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


def _tvio_message(message_type, sequence, payload):
    """Build a test frame independently from the production codec."""
    import struct

    return (
        struct.pack("<4sBBHII", b"TVIO", 1, message_type, 0, len(payload), sequence)
        + payload
    )


async def _read_tvio_message(reader):
    import json
    import struct

    header = await reader.readexactly(16)
    magic, version, message_type, flags, payload_length, sequence = struct.unpack(
        "<4sBBHII", header
    )
    assert (magic, version, flags) == (b"TVIO", 1, 0)
    payload = await reader.readexactly(payload_length)
    return message_type, sequence, json.loads(payload)


async def _read_tvio_frame(reader):
    import struct

    header = await reader.readexactly(16)
    magic, version, message_type, flags, payload_length, sequence = struct.unpack(
        "<4sBBHII", header
    )
    assert (magic, version, flags) == (b"TVIO", 1, 0)
    return message_type, sequence, await reader.readexactly(payload_length)


async def _wait_for_log(caplog, expected):
    for _ in range(300):
        if expected in caplog.text:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"log {expected!r} was not emitted: {caplog.text}")


async def test_diagnostic_handshake_and_device_messages_use_standard_logger(
    monkeypatch, socket_enabled, caplog
):
    import json
    import logging

    caplog.set_level(logging.DEBUG)
    control_clients = []
    acknowledgements = []

    async def control_handler(reader, writer):
        control_clients.append(writer)
        await reader.read()

    async def diagnostic_handler(reader, writer):
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        acknowledgements.append(await _read_tvio_message(reader))
        status_request = await _read_tvio_message(reader)
        assert status_request[0:2] == (0x10, 1)
        assert status_request[2]["request_id"]
        events = [
            {
                "level": "WARNING",
                "module": "wifi_station",
                "message": "station_connected",
                "uptime_ms": 12345,
                "dropped_count": 2,
            },
            {
                "error_code": "spp_connect_failed",
                "module": "tivoo_spp",
                "message": "Classic SPP connection failed",
                "uptime_ms": 45678,
            },
            {
                "level": "DEBUG",
                "module": "wifi_station",
                "message": "verbose_internal_event",
                "uptime_ms": 45679,
            },
        ]
        writer.write(
            _tvio_message(0x42, 1, json.dumps(events[0]).encode())
            + _tvio_message(0x41, 2, json.dumps(events[1]).encode())
            + _tvio_message(0x42, 3, json.dumps(events[2]).encode())
        )
        await writer.drain()
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
    )
    await adapter.async_start()
    try:
        await _wait_for_state(adapter, "control", "connected")
        await _wait_for_state(adapter, "diagnostic", "connected")
        await _wait_for_log(caplog, "station_connected")
        await _wait_for_log(caplog, "Classic SPP connection failed")
        await _wait_for_log(caplog, "verbose_internal_event")

        assert acknowledgements == [(0x02, 0, {"accepted": True})]
        assert any(
            record.levelno == logging.WARNING
            and "station_connected" in record.message
            and "dropped_count=2" in record.message
            for record in caplog.records
        )
        assert any(
            record.levelno == logging.ERROR and "spp_connect_failed" in record.message
            for record in caplog.records
        )
        assert any(
            record.levelno == logging.DEBUG
            and "verbose_internal_event" in record.message
            for record in caplog.records
        )
        assert adapter.states["control"] == "connected"
        assert len(control_clients) == 1
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await _close_clients(control_clients)
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_unsupported_hello_protocol_is_rejected_and_closes_only_diagnostic(
    monkeypatch, socket_enabled
):
    import json

    acknowledgements = []
    control_clients = []

    async def control_handler(reader, writer):
        control_clients.append(writer)
        await reader.read()

    async def diagnostic_handler(reader, writer):
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 2,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        acknowledgements.append(await _read_tvio_message(reader))
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=10
    )
    await adapter.async_start()
    try:
        await _wait_for_state(adapter, "control", "connected")
        await _wait_for_state(adapter, "diagnostic", "disconnected")
        assert acknowledgements == [
            (
                0x02,
                0,
                {"accepted": False, "reason": "unsupported_protocol_version"},
            )
        ]
        assert adapter.states["control"] == "connected"
        assert len(control_clients) == 1
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await _close_clients(control_clients)
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_invalid_diagnostic_json_is_ignored_without_losing_connection(
    monkeypatch, socket_enabled, caplog
):
    import json

    acknowledgements = []

    async def control_handler(reader, writer):
        await reader.read()

    async def diagnostic_handler(reader, writer):
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        acknowledgements.append(await _read_tvio_message(reader))
        status_request = await _read_tvio_message(reader)
        assert status_request[0:2] == (0x10, 1)
        valid = {
            "level": "INFO",
            "module": "wifi_station",
            "message": "still_connected",
            "uptime_ms": 987,
        }
        writer.write(
            _tvio_message(0x42, 1, b"{invalid-json")
            + _tvio_message(0x42, 2, json.dumps(valid).encode())
        )
        await writer.drain()
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
    )
    await adapter.async_start()
    try:
        await _wait_for_log(caplog, "still_connected")
        assert acknowledgements == [(0x02, 0, {"accepted": True})]
        assert "invalid JSON" in caplog.text
        assert adapter.states["diagnostic"] == "connected"
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_control_connection_sends_authoritative_mac_and_encoded_commands(
    monkeypatch, socket_enabled
):
    from custom_components.tivoo.protocol import encode_command

    received = []

    async def control_handler(reader, writer):
        received.append(await reader.readexactly(7))
        received.append(await reader.readexactly(8))
        await reader.read()
        writer.close()
        await writer.wait_closed()

    async def diagnostic_handler(reader, writer):
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )
    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
    )
    try:
        await adapter.async_start()
        await _wait_for_state(adapter, "control", "connected")
        command = transport.TivooCommand("set_brightness", {"value": 100})
        await adapter.async_execute(command)
        for _ in range(100):
            if len(received) == 2:
                break
            await asyncio.sleep(0.01)
        assert received[0] == bytes.fromhex("69 11 75 58 97 49 98")
        assert received[1] == encode_command(command)[0]
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_new_config_entry_mac_is_sent_after_adapter_replacement(
    monkeypatch, socket_enabled
):
    received = []

    async def control_handler(reader, writer):
        received.append(await reader.readexactly(7))
        await reader.read()
        writer.close()
        await writer.wait_closed()

    async def diagnostic_handler(reader, writer):
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )
    adapters = [
        transport.Esp32ConnectionAdapter(
            "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
        ),
        transport.Esp32ConnectionAdapter(
            "127.0.0.1", "AA:BB:CC:DD:EE:FF", retry_interval=5
        ),
    ]
    try:
        for adapter in adapters:
            await adapter.async_start()
            await _wait_for_state(adapter, "control", "connected")
            await asyncio.sleep(0.03)
            await adapter.async_stop()
        assert received[:2] == [
            bytes.fromhex("69 11 75 58 97 49 98"),
            bytes.fromhex("69 AA BB CC DD EE FF"),
        ]
    finally:
        for adapter in adapters:
            await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_config_entry_mac_change_reload_connects_the_new_peer(
    hass, socket_enabled, monkeypatch
):
    control_clients = []
    diagnostic_clients = []
    control_macs = []

    async def control_handler(reader, writer):
        control_clients.append(writer)
        control_macs.append(await reader.readexactly(7))
        await reader.read()
        writer.close()
        await writer.wait_closed()

    async def diagnostic_handler(reader, writer):
        diagnostic_clients.append(writer)
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Tivoo",
        data={
            "media_directory": "pixelart",
            "esp32_host": "127.0.0.1",
            "tivoo_bluetooth_mac": "11:75:58:97:49:98",
        },
        version=2,
        unique_id=DOMAIN,
    )
    entry.add_to_hass(hass)
    adapter = None

    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        runtime = hass.data[DOMAIN][entry.entry_id]
        adapter = runtime["connection_adapter"]
        assert callable(runtime["pipeline_event_callback_factory"])
        await _wait_for_state(adapter, "control", "connected")
        await _wait_for_state(adapter, "diagnostic", "connected")
        for _ in range(100):
            if len(control_macs) == 1:
                break
            await asyncio.sleep(0.01)
        assert control_macs == [bytes.fromhex("69 11 75 58 97 49 98")]

        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                "tivoo_bluetooth_mac": "AA:BB:CC:DD:EE:FF",
            },
        )
        assert await hass.config_entries.async_reload(entry.entry_id)

        reloaded_adapter = hass.data[DOMAIN][entry.entry_id]["connection_adapter"]
        assert reloaded_adapter is not adapter
        await _wait_for_state(reloaded_adapter, "control", "connected")
        await _wait_for_state(reloaded_adapter, "diagnostic", "connected")
        for _ in range(100):
            if len(control_macs) == 2:
                break
            await asyncio.sleep(0.01)
        assert control_macs == [
            bytes.fromhex("69 11 75 58 97 49 98"),
            bytes.fromhex("69 AA BB CC DD EE FF"),
        ]
        adapter = reloaded_adapter
    finally:
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)
        if adapter is not None:
            await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await _close_clients(control_clients + diagnostic_clients)
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_bidirectional_message_handler_and_outbound_sequence(
    monkeypatch, socket_enabled
):
    import json

    from custom_components.tivoo.diagnostics import (
        TYPE_DEVICE_STATUS,
        TYPE_GET_STATUS,
        TYPE_MIC_CAPTURE_STOP,
        TYPE_TTS_PLAY,
        DiagnosticMessage,
    )

    handled = asyncio.Event()
    received = []
    sent = []
    status_requests = []

    async def handler(message: DiagnosticMessage):
        received.append(message)
        handled.set()

    async def diagnostic_handler(reader, writer):
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        assert await _read_tvio_message(reader) == (0x02, 0, {"accepted": True})
        status_request = await _read_tvio_message(reader)
        assert status_request[0:2] == (TYPE_GET_STATUS, 1)
        status_requests.append(status_request)
        status_payload = {
            "request_id": status_request[2]["request_id"],
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "uptime_ms": 10,
            "wifi": {"state": "disconnected"},
            "tcp": {"7777": "connected", "7778": "connected"},
            "spp": {"state": "disconnected"},
            "audio_resource": {"state": "idle", "playback_id": None},
        }
        writer.write(
            _tvio_message(TYPE_DEVICE_STATUS, 1, json.dumps(status_payload).encode())
        )
        await writer.drain()
        sent.append(await _read_tvio_message(reader))
        sent.append(await _read_tvio_message(reader))
        sent.append(await _read_tvio_message(reader))
        await reader.read()

    async def control_handler(reader, writer):
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
    )
    adapter.register_message_handler(TYPE_DEVICE_STATUS, handler)
    with pytest.raises(HomeAssistantError, match="handshake"):
        await adapter.async_send_message(TYPE_MIC_CAPTURE_STOP, b"{}")
    with pytest.raises(HomeAssistantError, match="handshake"):
        await adapter.async_send_tts_play(
            "55555555-5555-4555-8555-555555555555",
            "http://ha-internal.local:8123/api/tts_proxy/opaque-fake-token",
            "audio/mpeg",
        )

    await adapter.async_start()
    try:
        await asyncio.wait_for(handled.wait(), timeout=2)
        await adapter.async_send_message(TYPE_MIC_CAPTURE_STOP, b'{"session_id":"s1"}')
        await adapter.async_send_tts_play(
            "55555555-5555-4555-8555-555555555555",
            "http://ha-internal.local:8123/api/tts_proxy/opaque-fake-token",
            "audio/mpeg",
        )
        await adapter.async_send_tts_play(
            "66666666-6666-4666-8666-666666666666",
            "http://ha-internal.local:8123/local/tivoo/prompts/ready_01.mp3",
            "audio/mpeg",
            suppress_vad=True,
        )
        for _ in range(100):
            if len(sent) == 3:
                break
            await asyncio.sleep(0.01)

        assert len(received) == 1
        assert received[0].message_type == TYPE_DEVICE_STATUS
        assert received[0].sequence == 1
        assert (
            json.loads(received[0].payload)["request_id"]
            == status_requests[0][2]["request_id"]
        )
        assert sent == [
            (TYPE_MIC_CAPTURE_STOP, 2, {"session_id": "s1"}),
            (
                TYPE_TTS_PLAY,
                3,
                {
                    "playback_id": "55555555-5555-4555-8555-555555555555",
                    "url": "http://ha-internal.local:8123/api/tts_proxy/opaque-fake-token",
                    "mime_type": "audio/mpeg",
                },
            ),
            (
                TYPE_TTS_PLAY,
                4,
                {
                    "playback_id": "66666666-6666-4666-8666-666666666666",
                    "url": "http://ha-internal.local:8123/local/tivoo/prompts/ready_01.mp3",
                    "mime_type": "audio/mpeg",
                    "suppress_vad": True,
                },
            ),
        ]
        assert adapter.states["diagnostic"] == "connected"
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_unknown_message_is_reported_once_and_next_frame_is_processed(
    monkeypatch, socket_enabled, caplog
):
    import json
    import logging

    caplog.set_level(logging.INFO)

    async def control_handler(reader, writer):
        await reader.read()

    async def diagnostic_handler(reader, writer):
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        await _read_tvio_message(reader)
        valid = {
            "level": "INFO",
            "module": "wifi_station",
            "message": "after_unknown_type",
            "uptime_ms": 99,
        }
        writer.write(
            _tvio_message(0x7F, 1, b"future-message")
            + _tvio_message(0x42, 2, json.dumps(valid).encode())
        )
        await writer.drain()
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )
    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
    )
    await adapter.async_start()
    try:
        await _wait_for_log(caplog, "after_unknown_type")
        assert caplog.text.count("protocol_unsupported_message") == 1
        assert adapter.states["diagnostic"] == "connected"
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_control_reverse_consumer_receives_raw_bytes_unchanged():
    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98")
    received = asyncio.Queue()
    adapter.register_spp_reverse_handler(received.put)
    adapter.spp_hint = "unknown"

    await adapter._handle_control_data(b"\x01\x69\x96\x02")

    assert await received.get() == b"\x01\x69\x96\x02"
    assert adapter.spp_hint == "unknown"


async def test_control_single_byte_status_hints_are_not_raw_payloads():
    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98")
    received = asyncio.Queue()
    adapter.register_spp_reverse_handler(received.put)
    adapter.spp_hint = "unknown"

    await adapter._handle_control_data(b"\x69")
    assert adapter.spp_hint == "connecting"
    await adapter._handle_control_data(b"\x96")
    assert adapter.spp_hint == "disconnected"
    assert received.empty()

    await adapter._handle_control_data(b"\x69\x96")
    assert await received.get() == b"\x69\x96"
    assert adapter.spp_hint == "disconnected"


async def test_reverse_queue_full_error_code_is_accepted(caplog):
    import logging

    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98")
    caplog.set_level(logging.ERROR)
    adapter._log_error(
        {
            "error_code": "reverse_queue_full",
            "module": "control_bridge",
            "message": "SPP reverse queue full",
            "uptime_ms": 123,
        }
    )

    assert "reverse_queue_full" in caplog.text


async def test_control_tcp_reader_forwards_raw_spp_data_to_registered_consumer(
    monkeypatch, socket_enabled
):
    received = asyncio.Queue()

    async def control_handler(reader, writer):
        await reader.readexactly(7)
        writer.write(bytes.fromhex("10 69 96 00 FE"))
        await writer.drain()
        await reader.read()

    async def diagnostic_handler(reader, writer):
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )
    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
    )
    adapter.register_spp_reverse_handler(received.put)
    try:
        await adapter.async_start()
        await _wait_for_state(adapter, "control", "connected")
        assert await asyncio.wait_for(received.get(), 1) == bytes.fromhex(
            "10 69 96 00 FE"
        )
        assert adapter.spp_hint == "unknown"
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


class _FakeHeartbeatClock:
    def __init__(self):
        self.now = 0.0
        self.waiters = []

    def time(self):
        return self.now

    async def sleep(self, delay):
        if delay <= 0:
            await asyncio.sleep(0)
            return
        future = asyncio.get_running_loop().create_future()
        self.waiters.append((self.now + delay, future))
        await future

    def advance(self, seconds):
        self.now += seconds
        remaining = []
        for deadline, future in self.waiters:
            if deadline <= self.now and not future.done():
                future.set_result(None)
            else:
                remaining.append((deadline, future))
        self.waiters = remaining


async def _flush_asyncio():
    for _ in range(8):
        await asyncio.sleep(0)


async def test_diagnostic_heartbeat_sends_get_status_and_reconnects_only_7778(
    monkeypatch, socket_enabled
):
    import json

    from custom_components.tivoo.diagnostics import TYPE_GET_STATUS, TYPE_PING

    clock = _FakeHeartbeatClock()
    control_clients = []
    diagnostic_clients = []
    pings = asyncio.Queue()
    status_requests = []
    diagnostic_disconnected = asyncio.Event()

    async def control_handler(reader, writer):
        control_clients.append(writer)
        await reader.read()

    async def diagnostic_handler(reader, writer):
        diagnostic_clients.append(writer)
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        assert await _read_tvio_message(reader) == (0x02, 0, {"accepted": True})
        status_requests.append(await _read_tvio_message(reader))
        try:
            while True:
                message = await _read_tvio_frame(reader)
                if message[0] == TYPE_PING:
                    await pings.put(message)
        except (asyncio.IncompleteReadError, ConnectionError):
            diagnostic_disconnected.set()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1",
        "11:75:58:97:49:98",
        retry_interval=5,
        clock=clock.time,
        heartbeat_sleep=clock.sleep,
    )
    await adapter.async_start()
    try:
        await _wait_for_state(adapter, "control", "connected")
        await _wait_for_state(adapter, "diagnostic", "connected")
        for _ in range(100):
            if status_requests:
                break
            await asyncio.sleep(0.01)
        assert len(status_requests) == 1
        status_type, status_sequence, request = status_requests[0]
        assert status_type == TYPE_GET_STATUS
        assert status_sequence == 1
        assert isinstance(request["request_id"], str) and request["request_id"]

        clock.advance(15)
        await _flush_asyncio()
        assert await asyncio.wait_for(pings.get(), 1) == (TYPE_PING, 2, b"")
        diagnostic_clients[0].write(_tvio_message(0x04, 1, b""))
        await diagnostic_clients[0].drain()
        await _flush_asyncio()
        assert adapter._diagnostic_last_pong_at == 15.0

        clock.advance(14)
        await _flush_asyncio()
        assert pings.empty()
        clock.advance(1)
        await _flush_asyncio()
        assert await asyncio.wait_for(pings.get(), 1) == (TYPE_PING, 3, b"")

        clock.advance(29)  # 44 seconds since the valid PONG.
        await _flush_asyncio()
        assert adapter.states["diagnostic"] == "connected"
        clock.advance(1)  # 45 seconds since the valid PONG.
        await asyncio.wait_for(diagnostic_disconnected.wait(), 1)
        await _wait_for_state(adapter, "diagnostic", "disconnected")
        assert adapter.states["control"] == "connected"
        assert len(control_clients) == 1
        for _ in range(700):
            if len(status_requests) >= 2:
                break
            await asyncio.sleep(0.01)
        assert (
            len(status_requests) == 2
        )  # 7778 reconnected and requested a fresh snapshot.
        assert len(control_clients) == 1
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await _close_clients(control_clients + diagnostic_clients)
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_device_status_recycles_stale_control_socket_after_esp32_reboot(
    monkeypatch, socket_enabled
):
    """ESP32 truth wins when HA still holds a stale pre-reboot 7777 socket."""
    import json

    from custom_components.tivoo.diagnostics import TYPE_DEVICE_STATUS

    control_clients = []
    control_macs = []
    diagnostic_clients = []
    control_ready = asyncio.Event()
    first_status_sent = asyncio.Event()
    release_first_diagnostic = asyncio.Event()
    second_status_sent = asyncio.Event()

    async def control_handler(reader, writer):
        control_clients.append(writer)
        try:
            control_macs.append(await reader.readexactly(7))
            control_ready.set()
            await reader.read()
        except asyncio.IncompleteReadError:
            pass

    async def diagnostic_handler(reader, writer):
        session_index = len(diagnostic_clients)
        diagnostic_clients.append(writer)
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        assert await _read_tvio_message(reader) == (0x02, 0, {"accepted": True})
        status_request = await _read_tvio_message(reader)
        await asyncio.wait_for(control_ready.wait(), 1)

        after_reboot = session_index > 0
        status = {
            "request_id": status_request[2]["request_id"],
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "uptime_ms": 10 if after_reboot else 100_000,
            "wifi": {"state": "connected", "ip": "127.0.0.1"},
            "tcp": {
                "7777": "disconnected" if after_reboot else "connected",
                "7778": "connected",
            },
            "spp": {"state": "disconnected" if after_reboot else "connected"},
            "audio_resource": {"state": "idle", "playback_id": None},
        }
        writer.write(_tvio_message(TYPE_DEVICE_STATUS, 1, json.dumps(status).encode()))
        await writer.drain()

        if not after_reboot:
            first_status_sent.set()
            await release_first_diagnostic.wait()
            writer.close()
            await writer.wait_closed()
            return

        second_status_sent.set()
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=0.05
    )
    await adapter.async_start()
    try:
        await asyncio.wait_for(first_status_sent.wait(), 1)
        for _ in range(100):
            if adapter.device_status is not None:
                break
            await asyncio.sleep(0.01)
        assert adapter.device_status["tcp"]["7777"] == "connected"
        assert control_macs == [bytes.fromhex("69 11 75 58 97 49 98")]

        release_first_diagnostic.set()
        await asyncio.wait_for(second_status_sent.wait(), 2)
        for _ in range(200):
            if len(control_macs) >= 2 and adapter.states["control"] == "connected":
                break
            await asyncio.sleep(0.01)

        assert control_macs == [
            bytes.fromhex("69 11 75 58 97 49 98"),
            bytes.fromhex("69 11 75 58 97 49 98"),
        ]
        assert adapter.states["control"] == "connected"
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await _close_clients(control_clients + diagnostic_clients)
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_invalid_pong_does_not_refresh_diagnostic_liveness(
    monkeypatch, socket_enabled
):
    import json

    from custom_components.tivoo.diagnostics import TYPE_PING

    clock = _FakeHeartbeatClock()
    diagnostic_clients = []
    pings = asyncio.Queue()
    closed = asyncio.Event()
    initial_status_received = asyncio.Event()

    async def control_handler(reader, writer):
        await reader.read()

    async def diagnostic_handler(reader, writer):
        diagnostic_clients.append(writer)
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        await _read_tvio_message(reader)
        await _read_tvio_message(reader)  # Initial GET_STATUS.
        initial_status_received.set()
        try:
            while True:
                message = await _read_tvio_frame(reader)
                if message[0] == TYPE_PING:
                    await pings.put(message)
        except (asyncio.IncompleteReadError, ConnectionError):
            closed.set()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )
    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1",
        "11:75:58:97:49:98",
        retry_interval=5,
        clock=clock.time,
        heartbeat_sleep=clock.sleep,
    )
    await adapter.async_start()
    try:
        await _wait_for_state(adapter, "diagnostic", "connected")
        await asyncio.wait_for(initial_status_received.wait(), 1)
        clock.advance(15)
        await _flush_asyncio()
        assert await asyncio.wait_for(pings.get(), 1) == (TYPE_PING, 2, b"")
        diagnostic_clients[0].write(_tvio_message(0x04, 1, b"not-empty"))
        await diagnostic_clients[0].drain()
        clock.advance(30)
        await _flush_asyncio()
        await asyncio.wait_for(closed.wait(), 1)
        await _wait_for_state(adapter, "diagnostic", "disconnected")
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await _close_clients(diagnostic_clients)
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_device_status_and_event_validation_updates_only_known_state(
    monkeypatch, socket_enabled
):
    import json

    from custom_components.tivoo.diagnostics import (
        TYPE_DEVICE_EVENT,
        TYPE_DEVICE_STATUS,
    )

    handled = []
    status_requests = []
    spp_states = []

    async def handler(message):
        handled.append(message)

    async def control_handler(reader, writer):
        await reader.read()

    async def diagnostic_handler(reader, writer):
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        await _read_tvio_message(reader)
        status_request = await _read_tvio_message(reader)  # Initial GET_STATUS.
        status_requests.append(status_request)
        request_id = status_request[2]["request_id"]
        messages = [
            (TYPE_DEVICE_STATUS, {"request_id": "bad", "uptime_ms": True}),
            (
                TYPE_DEVICE_STATUS,
                {
                    "request_id": request_id,
                    "device_id": "tivoo-esp32",
                    "firmware_version": "0.1.0+abcdef0",
                    "uptime_ms": 10,
                    "wifi": {
                        "state": "connected",
                        "ip": "192.168.3.28",
                        "unknown": "drop",
                    },
                    "tcp": {"7777": "connected", "7778": "connected"},
                    "spp": {"state": "connected", "mac": "11:75:58:97:49:98"},
                    "audio_resource": {"state": "idle", "playback_id": None},
                    "unknown": "drop",
                },
            ),
            (
                TYPE_DEVICE_EVENT,
                {"event": "not_a_contract_event", "uptime_ms": 11, "data": {}},
            ),
            (TYPE_DEVICE_EVENT, {"event": "spp_connected", "uptime_ms": 11}),
            (
                TYPE_DEVICE_EVENT,
                {"event": "spp_connected", "uptime_ms": 12, "data": {}},
            ),
            (
                TYPE_DEVICE_EVENT,
                {"event": "spp_connected", "uptime_ms": 13,
                 "data": {"mac": "00:11:22:33:44:55"}},
            ),
            (
                TYPE_DEVICE_EVENT,
                {"event": "spp_connected", "uptime_ms": 14,
                 "data": {"mac": "11:75:58:97:49:98"}},
            ),
            (
                TYPE_DEVICE_EVENT,
                {"event": "spp_disconnected", "uptime_ms": 15, "data": {}},
            ),
        ]
        for sequence, (message_type, payload) in enumerate(messages, start=1):
            writer.write(
                _tvio_message(message_type, sequence, json.dumps(payload).encode())
            )
        await writer.drain()
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )
    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
    )
    adapter.register_message_handler(TYPE_DEVICE_STATUS, handler)
    adapter.register_message_handler(TYPE_DEVICE_EVENT, handler)

    async def on_spp_state(state):
        spp_states.append(state)

    adapter.register_spp_state_handler(on_spp_state)
    await adapter._handle_control_data(b"\x69")
    await adapter._handle_control_data(b"\x96")
    assert spp_states == []  # Raw control hints are not connection confirmation.
    await adapter.async_start()
    try:
        for _ in range(100):
            if len(handled) == 5:
                break
            await asyncio.sleep(0.01)
        assert [message.message_type for message in handled] == [
            TYPE_DEVICE_STATUS,
            TYPE_DEVICE_EVENT,
            TYPE_DEVICE_EVENT,
            TYPE_DEVICE_EVENT,
            TYPE_DEVICE_EVENT,
        ]
        assert spp_states == [
            "spp_connected",  # Validated initial DEVICE_STATUS snapshot.
            "spp_unavailable",  # Missing/mismatched peer revokes eligibility.
            "spp_connected",  # Validated DEVICE_EVENT transition.
            "spp_disconnected",
        ]
        assert (
            adapter.device_status["request_id"] == status_requests[0][2]["request_id"]
        )
        assert "unknown" not in adapter.device_status
        assert "unknown" not in adapter.device_status["wifi"]
        assert adapter.device_status["spp"]["state"] == "disconnected"
        assert adapter.last_device_event["event"] == "spp_disconnected"
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_p6_error_codes_are_accepted_and_sensitive_diagnostic_text_is_redacted(
    caplog,
):
    import logging

    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98")
    caplog.set_level(logging.DEBUG)
    for code in (
        "protocol_invalid_header",
        "protocol_invalid_payload",
        "audio_busy",
        "audio_http_failed",
        "audio_http_status",
        "audio_content_type_mismatch",
        "operation_cancelled",
    ):
        adapter._log_error(
            {
                "error_code": code,
                "module": "audio_resource",
                "message": "request failed",
                "uptime_ms": 1,
            }
        )
    adapter._log_error(
        {
            "error_code": "audio_http_failed",
            "module": "audio_resource",
            "message": (
                "GET https://nas.local/audio?token=url-secret "
                "Bearer bearer-secret password=wifi-secret pcm=01020304"
            ),
            "uptime_ms": 2,
        }
    )
    adapter._log_diagnostic(
        {
            "level": "INFO",
            "module": "audio_resource",
            "message": "resource https://nas.local/audio?token=log-secret",
            "uptime_ms": 3,
        }
    )

    for secret in (
        "url-secret",
        "bearer-secret",
        "wifi-secret",
        "01020304",
        "log-secret",
    ):
        assert secret not in caplog.text
    assert caplog.text.count("audio_http_failed") >= 2


@pytest.mark.parametrize("activity_capable", [False, True])
async def test_audio_session_messages_dispatch_binary_pcm_and_interruption(
    monkeypatch, socket_enabled, activity_capable
):
    import json

    from custom_components.tivoo.audio_session import AudioSessionManager
    from custom_components.tivoo.diagnostics import (
        TYPE_AUDIO_INTERRUPTED,
        TYPE_AUDIO_STATE,
        TYPE_GET_STATUS,
        TYPE_MIC_ACTIVITY,
        TYPE_MIC_PCM,
        TYPE_MIC_SESSION_END,
        TYPE_MIC_SESSION_START,
    )

    session_id = "11111111-1111-4111-8111-111111111111"
    interrupt_id = "33333333-3333-4333-8333-333333333333"
    audio_id = "44444444-4444-4444-8444-444444444444"
    pcm = bytes(range(256)) * 2 + bytes(range(128))
    iterator_ready = asyncio.Event()
    handled_interrupts = []
    activities = []
    playback_states = []

    async def control_handler(reader, writer):
        await reader.read()

    async def diagnostic_handler(reader, writer):
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                "spp_control",
                "spp_reverse",
                "remote_diagnostics",
                "device_status",
                "device_events",
                "audio_resource_http",
                "audio_control",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        if activity_capable:
            hello["capabilities"].append("mic_activity_events")
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        assert (await _read_tvio_message(reader))[0:2] == (0x02, 0)
        status_request = await _read_tvio_message(reader)
        assert status_request[0:2] == (TYPE_GET_STATUS, 1)

        invalid_start = {
            "session_id": session_id,
            "sample_rate": 8000,
            "channels": 1,
            "sample_format": "s16le",
            "frame_duration_ms": 20,
            "preroll_ms": 500,
            "trigger_source": "idle_vad",
        }
        invalid_frame = _tvio_message(
            TYPE_MIC_SESSION_START, 1, json.dumps(invalid_start).encode()
        )
        writer.write(invalid_frame[:7])
        await writer.drain()

        valid_start = dict(invalid_start, sample_rate=16000)
        valid_frame = _tvio_message(
            TYPE_MIC_SESSION_START, 2, json.dumps(valid_start).encode()
        )
        writer.write(invalid_frame[7:] + valid_frame)
        await writer.drain()
        await iterator_ready.wait()

        stale_end = _tvio_message(
            TYPE_MIC_SESSION_END,
            3,
            json.dumps(
                {"session_id": "22222222-2222-4222-8222-222222222222", "reason": "late"}
            ).encode(),
        )
        writer.write(
            stale_end
            + _tvio_message(
                TYPE_MIC_ACTIVITY,
                4,
                json.dumps(
                    {
                        "session_id": session_id,
                        "state": "speech_start",
                        "uptime_ms": True,
                    }
                ).encode(),
            )
            + _tvio_message(
                TYPE_MIC_ACTIVITY,
                5,
                json.dumps(
                    {"session_id": session_id, "state": "speech_start", "uptime_ms": 1}
                ).encode(),
            )
            + _tvio_message(TYPE_MIC_PCM, 6, pcm)
            + _tvio_message(
                TYPE_MIC_SESSION_END,
                7,
                json.dumps({"session_id": session_id, "reason": "completed"}).encode(),
            )
            + _tvio_message(
                TYPE_AUDIO_INTERRUPTED,
                8,
                json.dumps(
                    {
                        "interrupt_id": interrupt_id,
                        "audio_id": audio_id,
                        "source": "tts_http",
                        "reason": "near_end_vad",
                    }
                ).encode(),
            )
            + _tvio_message(
                TYPE_AUDIO_STATE,
                9,
                json.dumps(
                    {"audio_id": audio_id, "source": "tts_http", "state": "completed"}
                ).encode(),
            )
        )
        await writer.drain()
        await reader.read()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    manager = AudioSessionManager()
    manager.on_activity = lambda sid, state: activities.append(
        (sid, state, manager.queue_size)
    )

    async def on_interrupted(payload):
        handled_interrupts.append(payload)

    manager.register_audio_interrupted_handler(on_interrupted)
    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
    )
    adapter.register_audio_session_manager(manager)
    adapter.register_playback_handler(
        lambda audio_id, state: playback_states.append((audio_id, state))
    )
    await adapter.async_start()
    try:
        for _ in range(200):
            if manager.active_session_id == session_id:
                break
            await asyncio.sleep(0.01)
        assert manager.active_session_id == session_id
        if activity_capable:
            async with manager.audio_subscription(session_id) as iterator:
                iterator_ready.set()
                received = await asyncio.wait_for(_collect_audio(iterator), timeout=2)
        else:
            iterator = manager.async_audio_iterator(session_id)
            iterator_ready.set()
            received = await asyncio.wait_for(_collect_audio(iterator), timeout=2)
        assert activities == (
            [(session_id, "speech_start", 0)] if activity_capable else []
        )
        for _ in range(200):
            if playback_states:
                break
            await asyncio.sleep(0.01)
        assert received == [pcm]
        assert playback_states == [(audio_id, "completed")]
        assert handled_interrupts == [
            {
                "interrupt_id": interrupt_id,
                "audio_id": audio_id,
                "source": "tts_http",
                "reason": "near_end_vad",
            }
        ]
        assert adapter.states["diagnostic"] == "connected"
    finally:
        await manager.async_shutdown()
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def _collect_audio(iterator):
    return [chunk async for chunk in iterator]


async def test_cancelled_tts_play_drain_consumes_written_sequence():
    from custom_components.tivoo.diagnostics import TYPE_MIC_CAPTURE_STOP

    written = asyncio.Event()
    frames = []

    class Writer:
        def is_closing(self):
            return False

        def write(self, frame):
            frames.append(frame)
            written.set()

        async def drain(self):
            if len(frames) == 1:
                await asyncio.Future()

    adapter = transport.Esp32ConnectionAdapter(None)
    adapter._diagnostic_handshaken = True
    adapter._writers["diagnostic"] = Writer()

    send = asyncio.create_task(
        adapter.async_send_tts_play("id", "http://ha", "audio/mpeg")
    )
    await written.wait()
    send.cancel()
    with pytest.raises(asyncio.CancelledError):
        await send
    await adapter.async_send_message(TYPE_MIC_CAPTURE_STOP, b"{}")

    assert [int.from_bytes(frame[12:16], "little") for frame in frames] == [0, 1]


async def test_persistent_upload_is_stopped_when_satellite_is_unavailable():
    import json
    from unittest.mock import AsyncMock

    from custom_components.tivoo.audio_session import AudioSessionManager
    from custom_components.tivoo.diagnostics import (
        TYPE_MIC_SESSION_START,
        DiagnosticMessage,
    )

    session_id = "11111111-1111-4111-8111-111111111111"
    stop = AsyncMock()
    manager = AudioSessionManager(stop)
    adapter = transport.Esp32ConnectionAdapter(None)
    adapter.register_audio_session_manager(manager)
    adapter._mic_activity_capable = True
    payload = {
        "session_id": session_id,
        "sample_rate": 16000,
        "channels": 1,
        "sample_format": "s16le",
        "frame_duration_ms": 20,
        "preroll_ms": 500,
        "trigger_source": "idle_vad",
    }

    await adapter._message_handlers[TYPE_MIC_SESSION_START](
        DiagnosticMessage(TYPE_MIC_SESSION_START, 0, 1, json.dumps(payload).encode())
    )

    assert manager.active_session_id is None
    stop.assert_awaited_once_with(session_id, "satellite_unavailable")


def test_p68_control_only_hello_requires_control_and_diagnostics():
    payload = {
        "device_id": "tivoo-esp32",
        "firmware_version": "0.1.0+abcdef0",
        "protocol_version": 1,
        "capabilities": [
            "spp_control", "spp_reverse", "remote_diagnostics",
            "device_status", "device_events",
        ],
        "reset_reason": "ESP_RST_POWERON",
    }
    transport.Esp32ConnectionAdapter._validate_hello(payload)
    payload["capabilities"].remove("spp_reverse")
    with pytest.raises(ValueError):
        transport.Esp32ConnectionAdapter._validate_hello(payload)


async def test_p68_local_capability_and_session_bound_tts(monkeypatch, socket_enabled):
    import json
    from custom_components.tivoo.audio_session import AudioSessionManager
    from test_p68_local_session import local_start, gate, activity
    from test_audio_session import SESSION_1, SESSION_2
    manager = AudioSessionManager()
    starts = []
    manager.on_local_start = lambda *args: starts.append(args)
    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98", retry_interval=5)
    adapter.register_audio_session_manager(manager)
    states = []
    adapter.register_playback_handler(lambda *args: states.append(args))
    done = asyncio.Event()
    stopped = asyncio.Event()
    session3 = "33333333-3333-4333-8333-333333333333"
    async def control(reader, writer):
        await reader.read()
    async def peer(reader, writer):
        hello = dict(device_id="tivoo-esp32", firmware_version="0.1.0+abcdef0", protocol_version=1,
                     capabilities=[*transport._BASE_CAPABILITIES, "audio_resource_http", "audio_control", "local_wake_stt_v1"],
                     reset_reason="ESP_RST_POWERON")
        def frame(kind, seq, data):
            return _tvio_message(kind, seq, json.dumps(data).encode())
        writer.write(frame(1,0,hello))
        await writer.drain()
        ack = await _read_tvio_message(reader)
        assert ack[2] == {"accepted":True,"capabilities":["local_wake_stt_v1"]}
        await _read_tvio_message(reader)
        writer.write(frame(0x20,1,local_start())+frame(0x26,2,gate()))
        await writer.drain()
        ready = await _read_tvio_message(reader)
        assert ready[0] == 0x25 and ready[2] == {"session_id":SESSION_1}
        writer.write(frame(0x24,3,activity("speech_start"))+_tvio_message(0x21,4,b"x"*640)+frame(0x24,5,activity("speech_end",pcm_samples=320)))
        await writer.drain()
        tts = await _read_tvio_message(reader)
        assert tts[0] == 0x30 and tts[2]["session_id"] == SESSION_1
        state = dict(audio_id="44444444-4444-4444-8444-444444444444",source="tts_http",state="completed")
        writer.write(frame(0x32,6,dict(state,session_id=SESSION_2))+frame(0x32,7,dict(state,session_id=SESSION_1)))
        await writer.drain()
        done.set()
        stop = await _read_tvio_message(reader)
        assert stop[0] == 0x31 and stop[2]["session_id"] == SESSION_1
        assert stop[2]["expected_audio_id"] == state["audio_id"]
        stopped.set()
        ready2 = await _read_tvio_message(reader)
        assert ready2[0] == 0x25 and ready2[2]["session_id"] == SESSION_2
        writer.write(frame(0x26,8,gate(SESSION_2))+frame(0x24,9,activity("speech_start",SESSION_2))
                     +_tvio_message(0x21,10,b"y"*640)+frame(0x24,11,activity("speech_end",SESSION_2,pcm_samples=320))
                     +frame(0x20,12,local_start(session3, 102)))
        await writer.drain()
        await reader.read()
    control_server = await asyncio.start_server(control,"127.0.0.1",0)
    diagnostic_server = await asyncio.start_server(peer,"127.0.0.1",0)
    monkeypatch.setattr(transport,"CONTROL_PORT",control_server.sockets[0].getsockname()[1])
    monkeypatch.setattr(transport,"DIAGNOSTIC_PORT",diagnostic_server.sockets[0].getsockname()[1])
    await adapter.async_start()
    try:
        async with asyncio.timeout(2):
            while not starts:
                await asyncio.sleep(.01)
            async def ready():
                await adapter.async_send_message(0x25,json.dumps({"session_id":SESSION_1}).encode())
            async with manager.audio_subscription(SESSION_1,start=0,on_pull=ready) as it:
                assert await _collect_audio(it) == [b"x"*640]
            await adapter.async_send_tts_play("44444444-4444-4444-8444-444444444444","http://ha/a","audio/mpeg",session_id=SESSION_1)
            await done.wait()
            while not states:
                await asyncio.sleep(.01)
            await manager.async_start_session(local_start(SESSION_2, 101), persistent=True, local_mode=True)
            await adapter.async_send_message(0x31, json.dumps({
                "session_id": SESSION_1,
                "expected_audio_id": "44444444-4444-4444-8444-444444444444",
                "reason": "superseded",
            }).encode())
            await stopped.wait()
            async def ready2():
                await adapter.async_send_message(0x25,json.dumps({"session_id":SESSION_2}).encode())
            async with manager.audio_subscription(SESSION_2,start=0,on_pull=ready2) as it:
                with pytest.raises(RuntimeError, match="aborted"):
                    await _collect_audio(it)
            assert manager.active_session_id == session3
        assert len(states)==1
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


@pytest.mark.parametrize("off", [False, True])
@pytest.mark.parametrize("initial_state, initial_mac", [
    ("connecting", "11:75:58:97:49:98"),
    ("connected", "00:11:22:33:44:55"),
])
async def test_p68_spp_status_reconnect_revokes_display_eligibility(
    monkeypatch, socket_enabled, off, initial_state, initial_mac
):
    import json
    from custom_components.tivoo.commands import TivooCommand
    from custom_components.tivoo.display_state import ExpressionCoordinator, build_expression_command
    from custom_components.tivoo.protocol import encode_command

    control_peers = asyncio.Queue()
    diagnostic_peers = asyncio.Queue()
    writers = []

    async def control_handler(reader, writer):
        writers.append(writer)
        assert await reader.readexactly(7) == bytes.fromhex("69 11 75 58 97 49 98")
        await control_peers.put((reader, writer))
        await writer.wait_closed()

    async def diagnostic_handler(reader, writer):
        writers.append(writer)
        writer.write(_tvio_message(0x01, 0, json.dumps({
            "device_id": "tivoo-esp32", "firmware_version": "test",
            "protocol_version": 1, "reset_reason": "ESP_RST_POWERON",
            "capabilities": ["spp_control", "spp_reverse", "remote_diagnostics",
                             "device_status", "device_events", "audio_resource_http", "audio_control"]
        }).encode()))
        await writer.drain()
        assert (await _read_tvio_message(reader))[2]["accepted"]
        request = await _read_tvio_message(reader)
        await diagnostic_peers.put((writer, request[2]["request_id"]))
        await writer.wait_closed()

    control_server = await asyncio.start_server(control_handler, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(diagnostic_handler, "127.0.0.1", 0)
    monkeypatch.setattr(transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1])
    monkeypatch.setattr(transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1])
    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98", retry_interval=0.05)
    display = ExpressionCoordinator(adapter, spp_connected=False)
    adapter.register_spp_state_handler(display.async_on_spp_state)
    observed = asyncio.Queue()

    async def received(message):
        await observed.put(message)

    adapter.register_message_handler(transport.TYPE_DEVICE_STATUS, received)
    adapter.register_message_handler(transport.TYPE_DEVICE_EVENT, received)

    async def status(peer, state, mac, uptime, *, seq=1, request_id=None):
        writer, rid = peer
        writer.write(_tvio_message(transport.TYPE_DEVICE_STATUS, seq, json.dumps({
            "request_id": request_id or rid, "device_id": "tivoo-esp32", "firmware_version": "test",
            "uptime_ms": uptime, "wifi": {"state": "connected"},
            "tcp": {"7777": "connected", "7778": "connected"},
            "spp": {"state": state, "mac": mac}, "audio_resource": {"state": "idle"},
        }).encode()))
        await writer.drain()
        await asyncio.wait_for(observed.get(), 1)
        await asyncio.gather(*adapter._spp_state_tasks)

    def command(value):
        return build_expression_command(value)

    async def assert_wire(cmd):
        expected = b"".join(encode_command(cmd))
        assert await asyncio.wait_for(control_reader.readexactly(len(expected)), 1) == expected

    try:
        await display.async_start()
        await display.async_set_explicit(command("fish"))
        await adapter.async_start()
        control_reader, control_writer = await asyncio.wait_for(control_peers.get(), 2)
        first = await asyncio.wait_for(diagnostic_peers.get(), 2)
        await status(first, "connected", "11:75:58:97:49:98", 10)
        await assert_wire(command("fish"))
        first[0].close()
        second = await asyncio.wait_for(diagnostic_peers.get(), 2)
        assert adapter.states["control"] == "connected"
        assert not control_writer.is_closing()
        # Diagnostic EOF alone is not a physical disconnect.
        await display.async_set_explicit(command("happy"))
        await assert_wire(command("happy"))
        await status(second, initial_state, initial_mac, 20)
        await display.async_set_explicit(command("thinking"))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(control_reader.read(1), 0.05)
        await status(second, "connected", "00:11:22:33:44:55", 21, seq=2)
        await display.async_set_explicit(command("music"))
        if off:
            await display.async_acquire_screen_off("night")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(control_reader.read(1), 0.05)
        second[0].write(_tvio_message(transport.TYPE_DEVICE_EVENT, 3, json.dumps({
            "event":"spp_connected", "uptime_ms":22, "data":{"mac":"11:75:58:97:49:98"}
        }).encode()))
        await second[0].drain()
        await asyncio.wait_for(observed.get(), 1)
        await asyncio.gather(*adapter._spp_state_tasks)
        await assert_wire(TivooCommand("set_screen_power", {"value": False}) if off else command("music"))
        await status(second, "connecting", "11:75:58:97:49:98", 20, seq=4)
        await display.async_set_explicit(command("fish"))
        if not off:
            await assert_wire(command("fish"))
        # Duplicate of the already-consumed snapshot/event must not force another write.
        second[0].write(_tvio_message(transport.TYPE_DEVICE_EVENT, 5, json.dumps({
            "event":"spp_connected", "uptime_ms":22, "data":{"mac":"11:75:58:97:49:98"}
        }).encode()))
        await second[0].drain()
        await asyncio.wait_for(observed.get(), 1)
        await asyncio.gather(*adapter._spp_state_tasks)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(control_reader.read(1), 0.05)
        assert control_peers.empty()
        # A matching bridge ERROR closes only 7777 (as exercised by the
        # firmware adapter host). The existing HA loop resends the current MAC
        # and reasserts the latest state, with this diagnostic session intact.
        control_writer.close()
        control_reader, control_writer = await asyncio.wait_for(control_peers.get(), 2)
        await assert_wire(TivooCommand("set_screen_power", {"value": False}) if off else command("fish"))
        assert not second[0].is_closing()
        assert diagnostic_peers.empty()
    finally:
        await display.async_shutdown()
        await adapter.async_stop()
        await _close_clients(writers)
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_p68_afe_capability_reconnect_retires_old_turn_only(monkeypatch, socket_enabled):
    """Actual HA transport/manager: capability changes are connection scoped."""
    import json
    from custom_components.tivoo.audio_session import AudioSessionManager
    from test_p68_local_session import local_start
    from test_audio_session import SESSION_1, SESSION_2

    manager = AudioSessionManager()
    starts = []
    manager.on_local_start = lambda *args: starts.append(args)
    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=.05
    )
    adapter.register_audio_session_manager(manager)
    controls, diagnostics = [], []
    negotiated = asyncio.Queue()

    async def control(reader, writer):
        controls.append(writer)
        await reader.read()

    async def peer(reader, writer):
        epoch = len(diagnostics)
        diagnostics.append(writer)
        caps = [*transport._BASE_CAPABILITIES, "audio_resource_http", "audio_control"]
        if epoch != 1:
            caps.append("local_wake_stt_v1")
        hello = dict(device_id="tivoo-esp32", firmware_version="0.1.0+abcdef0",
                     protocol_version=1, capabilities=caps, reset_reason="ESP_RST_POWERON")
        writer.write(_tvio_message(1, 0, json.dumps(hello).encode()))
        await writer.drain()
        ack = await _read_tvio_message(reader)
        status = await _read_tvio_message(reader)
        await negotiated.put((epoch, ack, status))
        if epoch in (0, 2):
            session = SESSION_1 if epoch == 0 else SESSION_2
            writer.write(_tvio_message(0x20, 1, json.dumps(local_start(session, 100)).encode()))
            await writer.drain()
        await reader.read()

    control_server = await asyncio.start_server(control, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(peer, "127.0.0.1", 0)
    monkeypatch.setattr(transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1])
    monkeypatch.setattr(transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1])
    await adapter.async_start()
    try:
        async with asyncio.timeout(3):
            epoch, ack, status = await negotiated.get()
            assert (epoch, ack[2]) == (0, {"accepted": True, "capabilities": ["local_wake_stt_v1"]})
            assert status[0] == 0x10
            while manager.active_session_id != SESSION_1 or not controls:
                await asyncio.sleep(.01)
            diagnostics[0].close()
            epoch, ack, status = await negotiated.get()
            assert (epoch, ack[2]) == (1, {"accepted": True})
            assert status[0] == 0x10
            assert not adapter.local_wake_capable and manager.active_session_id is None
            with pytest.raises(HomeAssistantError, match="local wake capability"):
                await adapter.async_send_message(0x25, json.dumps({"session_id": SESSION_1}).encode())
            assert adapter.states["control"] == "connected" and len(controls) == 1
            diagnostics[1].close()
            epoch, ack, status = await negotiated.get()
            assert (epoch, ack[2]) == (2, {"accepted": True, "capabilities": ["local_wake_stt_v1"]})
            while manager.active_session_id != SESSION_2:
                await asyncio.sleep(.01)
            assert adapter.local_wake_capable and len(starts) == 2
            assert adapter.states["control"] == "connected" and len(controls) == 1
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await _close_clients(controls + diagnostics)
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


@pytest.mark.parametrize('fault', ['error', 'lock', 'drain'])
async def test_p68_rejected_followup_preserves_rx_and_reconnect(monkeypatch, socket_enabled, fault):
    import json
    from custom_components.tivoo.audio_session import AudioSessionManager
    from custom_components.tivoo import audio_session
    from test_p68_local_session import local_start, gate
    from test_p68_lifecycle import followup
    from test_audio_session import SESSION_1, SESSION_2

    third = '33333333-3333-4333-8333-333333333333'
    adapter = transport.Esp32ConnectionAdapter('127.0.0.1', '11:75:58:97:49:98', retry_interval=.05)
    rejected, settled = asyncio.Event(), asyncio.Event()
    async def stop(sid, reason):
        assert (sid, reason) == (SESSION_2, 'invalid_followup')
        rejected.set()
        try:
            if fault == 'error':
                raise HomeAssistantError('send failed')
            await adapter.async_send_message(0x23, json.dumps(dict(session_id=sid, reason=reason)).encode())
        finally:
            settled.set()
    monkeypatch.setattr(audio_session, 'STOP_SEND_TIMEOUT', .75)
    manager = AudioSessionManager(stop)
    manager.on_local_start = lambda *args: None
    gated = asyncio.Queue()
    manager.on_gate = gated.put_nowait
    adapter.register_audio_session_manager(manager)
    controls, peers = [], []
    negotiated = asyncio.Queue()
    async def control(reader, writer):
        controls.append(writer)
        await reader.read()
    def frame(kind, seq, payload):
        return _tvio_message(kind, seq, json.dumps(payload).encode())
    async def peer(reader, writer):
        peers.append(writer)
        hello = dict(device_id='tivoo-esp32', firmware_version='0.1.0+abcdef0', protocol_version=1,
                     capabilities=[*transport._BASE_CAPABILITIES, 'audio_resource_http', 'audio_control', 'local_wake_stt_v1'], reset_reason='ESP_RST_POWERON')
        writer.write(frame(1,0,hello))
        await writer.drain()
        assert (await _read_tvio_message(reader))[2]['accepted']
        assert (await _read_tvio_message(reader))[0] == 0x10
        await negotiated.put(writer)
        await reader.read()
    cs = await asyncio.start_server(control,'127.0.0.1',0)
    ds = await asyncio.start_server(peer,'127.0.0.1',0)
    monkeypatch.setattr(transport,'CONTROL_PORT',cs.sockets[0].getsockname()[1])
    monkeypatch.setattr(transport,'DIAGNOSTIC_PORT',ds.sockets[0].getsockname()[1])
    await adapter.async_start()
    try:
        async with asyncio.timeout(3):
            writer = await negotiated.get()
            ha_writer = adapter._writers['diagnostic']
            if fault == 'lock':
                await adapter._diagnostic_write_lock.acquire()
            elif fault == 'drain':
                async def hung():
                    await asyncio.Future()
                monkeypatch.setattr(ha_writer, 'drain', hung)
            try:
                writer.write(frame(0x20,1,local_start()) + frame(0x20,2,followup())
                             + frame(0x20,3,local_start(third,300))
                             + frame(0x24,4,dict(session_id=SESSION_1,state='invalid',uptime_ms=-1))
                             + frame(0x26,5,gate(third)))
                await writer.drain()
                await rejected.wait()
                assert await asyncio.wait_for(gated.get(), .5) == third
                assert manager.active_session_id == third
                if fault != 'error':
                    assert not settled.is_set()  # RX advances while stop is still blocked.
                await settled.wait()
                assert manager.active_session_id == third
            finally:
                if fault == 'lock':
                    adapter._diagnostic_write_lock.release()
            if fault == 'drain':
                assert adapter._diagnostic_tx_sequence == 3  # HELLO/status/committed 0x23
            writer.close()
            new_writer = await negotiated.get()
            new_writer.write(frame(0x20,1,local_start(SESSION_2,1)) + frame(0x26,2,gate(SESSION_2)))
            await new_writer.drain()
            assert await gated.get() == SESSION_2
            assert manager.active_session_id == SESSION_2
            assert adapter.states['control'] == 'connected' and len(controls) == 1
    finally:
        await adapter.async_stop()
        cs.close(); ds.close()
        await _close_clients(controls + peers)
        await cs.wait_closed(); await ds.wait_closed()


async def test_old_diagnostic_write_waiter_cannot_commit_on_new_socket():
    from unittest.mock import AsyncMock, Mock
    adapter = transport.Esp32ConnectionAdapter(None)
    old, new = Mock(), Mock()
    for writer in (old,new):
        writer.is_closing.return_value = False
        writer.drain = AsyncMock()
    adapter._diagnostic_handshaken = True
    adapter._writers['diagnostic'] = old
    async with adapter._diagnostic_write_lock:
        queued = asyncio.create_task(adapter.async_send_message(0x23,b'{}'))
        await asyncio.sleep(0)
        adapter._writers['diagnostic'] = new
    with pytest.raises(HomeAssistantError):
        await queued
    old.write.assert_not_called()
    new.write.assert_not_called()

async def test_local_ack_transport_uses_dedicated_wire_contract(monkeypatch):
    import json

    from custom_components.tivoo.diagnostics import TYPE_LOCAL_ACK_PLAY

    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98")
    sent = []

    async def send(message_type, payload):
        sent.append((message_type, json.loads(payload)))

    monkeypatch.setattr(adapter, "async_send_message", send)
    playback_id = "55555555-5555-4555-8555-555555555555"
    session_id = "66666666-6666-4666-8666-666666666666"

    await adapter.async_send_local_ack(playback_id, session_id, "success")

    assert sent == [(
        TYPE_LOCAL_ACK_PLAY,
        {"session_id": session_id, "playback_id": playback_id, "result": "success"},
    )]


@pytest.mark.parametrize(
    ("playback_id", "session_id", "result"),
    [
        ("bad", "66666666-6666-4666-8666-666666666666", "success"),
        ("55555555-5555-4555-8555-555555555555", "bad", "success"),
        ("55555555-5555-4555-8555-555555555555", "66666666-6666-4666-8666-666666666666", "other"),
    ],
)
async def test_local_ack_transport_rejects_invalid_contract(
    playback_id, session_id, result
):
    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98")
    with pytest.raises(ValueError):
        await adapter.async_send_local_ack(playback_id, session_id, result)

async def test_local_ack_audio_state_dispatches_on_active_local_session():
    import json

    from custom_components.tivoo.audio_session import AudioSessionManager
    from custom_components.tivoo.diagnostics import TYPE_AUDIO_STATE, DiagnosticMessage
    from test_audio_session import SESSION_1
    from test_p68_local_session import local_start

    manager = AudioSessionManager()
    adapter = transport.Esp32ConnectionAdapter("127.0.0.1", "11:75:58:97:49:98")
    adapter._diagnostic_capabilities = (transport.LOCAL_WAKE_CAPABILITY,)
    adapter.register_audio_session_manager(manager)
    states = []
    adapter.register_playback_handler(lambda *args: states.append(args))
    await manager.async_start_session(local_start(), persistent=True, local_mode=True)
    audio_id = "44444444-4444-4444-8444-444444444444"

    await adapter._message_handlers[TYPE_AUDIO_STATE](
        DiagnosticMessage(
            TYPE_AUDIO_STATE,
            0,
            1,
            json.dumps(
                {
                    "session_id": SESSION_1,
                    "audio_id": audio_id,
                    "source": "local_ack",
                    "state": "completed",
                }
            ).encode(),
        )
    )

    assert states == [(audio_id, "completed")]
    await manager.async_shutdown()


async def test_server_sealed_local_session_ignores_late_transport_session_end():
    import json
    from unittest.mock import AsyncMock

    from custom_components.tivoo.audio_session import AudioSessionManager
    from custom_components.tivoo.diagnostics import (
        TYPE_MIC_SESSION_END,
        DiagnosticMessage,
    )
    from test_audio_session import SESSION_1
    from test_p68_local_session import activity, gate, local_start

    manager = AudioSessionManager()
    adapter = transport.Esp32ConnectionAdapter(None)
    adapter.register_audio_session_manager(manager)
    await manager.async_start_session(local_start(), persistent=True, local_mode=True)
    await manager.async_handle_gate(gate())

    async with manager.audio_subscription(
        SESSION_1, start=0, on_pull=AsyncMock()
    ) as audio:
        pending = asyncio.create_task(anext(audio))
        await asyncio.sleep(0)
        await manager.async_handle_activity(activity("speech_start"))
        frame = bytes(640)
        await manager.async_push_pcm(SESSION_1, frame)
        assert await pending == frame
        assert await manager.async_server_target_endpoint(SESSION_1, 640)

        payload = json.dumps(
            {"session_id": SESSION_1, "reason": "ha_stop"}
        ).encode()
        await adapter._message_handlers[TYPE_MIC_SESSION_END](
            DiagnosticMessage(TYPE_MIC_SESSION_END, 0, 1, payload)
        )

        assert manager.active_session_id == SESSION_1
        assert manager.local_endpoint_source(SESSION_1) == "server_target"
        assert [part async for part in audio] == []
        assert manager.local_input_drained(SESSION_1)


def test_b6_wake_reference_wire_direction_and_payload_limit():
    from custom_components.tivoo import diagnostics as codec

    assert codec.TYPE_WAKE_REFERENCE == 0x29
    assert codec.TYPE_WAKE_REFERENCE in codec.ESP32_TO_HA_MESSAGE_TYPES
    assert codec.TYPE_WAKE_REFERENCE not in codec.HA_TO_ESP32_MESSAGE_TYPES
    assert len(codec.encode_message(codec.TYPE_WAKE_REFERENCE, b"x" * 4096, 0)) == 4112
    with pytest.raises(ValueError, match="4 KiB"):
        codec.encode_message(codec.TYPE_WAKE_REFERENCE, b"x" * 4097, 0)


async def test_b6_wake_reference_negotiates_reassembles_and_fails_without_touching_mic(
    monkeypatch, socket_enabled
):
    import json
    import struct
    from unittest.mock import AsyncMock

    from custom_components.tivoo.audio_session import AudioSessionManager
    from custom_components.tivoo.target_speaker.reference import (
        WakeReference,
        WakeReferenceFailure,
    )
    from test_p68_local_session import local_start

    manager = AudioSessionManager()
    manager.on_local_start = lambda *args: None
    push_pcm = AsyncMock()
    monkeypatch.setattr(manager, "async_push_pcm", push_pcm)

    adapter = transport.Esp32ConnectionAdapter(
        "127.0.0.1", "11:75:58:97:49:98", retry_interval=5
    )
    adapter.register_audio_session_manager(manager)
    reference_events = []
    event_ready = asyncio.Event()

    def on_reference(event):
        reference_events.append(event)
        if len(reference_events) >= 2:
            event_ready.set()

    adapter.register_wake_reference_handler(on_reference)

    session_id = "11111111-1111-4111-8111-111111111111"
    header = struct.Struct("<36sIIIIQ")

    def reference(offset, pcm):
        return header.pack(
            session_id.encode("ascii"),
            8,
            offset,
            2,
            2,
            1234,
        ) + pcm

    async def control(reader, writer):
        await reader.read()

    async def peer(reader, writer):
        hello = {
            "device_id": "tivoo-esp32",
            "firmware_version": "0.1.0+abcdef0",
            "protocol_version": 1,
            "capabilities": [
                *transport._BASE_CAPABILITIES,
                "audio_resource_http",
                "audio_control",
                "local_wake_stt_v1",
                "wake_reference_v1",
            ],
            "reset_reason": "ESP_RST_POWERON",
        }
        writer.write(_tvio_message(0x01, 0, json.dumps(hello).encode()))
        await writer.drain()
        assert await _read_tvio_message(reader) == (
            0x02,
            0,
            {
                "accepted": True,
                "capabilities": ["local_wake_stt_v1", "wake_reference_v1"],
            },
        )
        status = await _read_tvio_message(reader)
        assert status[0] == 0x10

        start = json.dumps(local_start()).encode()
        writer.write(
            _tvio_message(0x20, 1, start)
            + _tvio_message(0x29, 2, reference(0, b"\x01\x00\x02\x00"))
            + _tvio_message(0x29, 3, reference(4, b"\x03\x00\x04\x00"))
            + _tvio_message(0x29, 4, reference(4, b"\x03\x00\x04\x00"))
            + _tvio_message(0x04, 5, b"")
        )
        await writer.drain()
        await reader.read()

    control_server = await asyncio.start_server(control, "127.0.0.1", 0)
    diagnostic_server = await asyncio.start_server(peer, "127.0.0.1", 0)
    monkeypatch.setattr(
        transport, "CONTROL_PORT", control_server.sockets[0].getsockname()[1]
    )
    monkeypatch.setattr(
        transport, "DIAGNOSTIC_PORT", diagnostic_server.sockets[0].getsockname()[1]
    )

    await adapter.async_start()
    try:
        await asyncio.wait_for(event_ready.wait(), 2)
        assert adapter.local_wake_capable
        assert adapter.wake_reference_capable
        assert manager.active_session_id == session_id
        push_pcm.assert_not_awaited()

        assert len(reference_events) == 2
        assert isinstance(reference_events[0], WakeReference)
        assert reference_events[0].session_id == session_id
        assert reference_events[0].pcm == b"\x01\x00\x02\x00\x03\x00\x04\x00"
        assert isinstance(reference_events[1], WakeReferenceFailure)
        assert reference_events[1].session_id == session_id
        assert adapter.states["diagnostic"] == "connected"
    finally:
        await adapter.async_stop()
        control_server.close()
        diagnostic_server.close()
        await control_server.wait_closed()
        await diagnostic_server.wait_closed()


async def test_b6_wake_reference_capability_is_not_usable_without_ha_echo():
    adapter = transport.Esp32ConnectionAdapter(None)
    adapter._diagnostic_capabilities = {
        transport.LOCAL_WAKE_CAPABILITY,
        transport.WAKE_REFERENCE_CAPABILITY,
    }
    adapter._wake_reference_capable = False

    assert adapter.local_wake_capable
    assert not adapter.wake_reference_capable
