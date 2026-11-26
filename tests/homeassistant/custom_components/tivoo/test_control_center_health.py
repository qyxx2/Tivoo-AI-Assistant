"""B6 capability health, demand-only probing and cache contracts."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp import web
from custom_components.tivoo.const import DOMAIN
from custom_components.tivoo.control_center import ControlCenterRuntime
from custom_components.tivoo.control_center.health import ControlCenterHealth
from custom_components.tivoo.transport import Esp32ConnectionAdapter
from wyoming.event import async_read_event, async_write_event
from wyoming.info import AsrModel, AsrProgram, Attribution, Info


def device_info():
    attribution = Attribution(name="test", url="https://example.invalid")
    return Info(
        asr=[
            AsrProgram(
                name="Sherpa ONNX Paraformer Device Endpoint",
                installed=True,
                attribution=attribution,
                description=None,
                version=None,
                models=[
                    AsrModel(
                        name="paraformer",
                        installed=True,
                        attribution=attribution,
                        description=None,
                        version=None,
                        languages=["zh"],
                    )
                ],
                requires_external_vad=False,
                supports_transcript_streaming=False,
            )
        ]
    )


def coordinator(hass, bridge=None):
    adapter = Esp32ConnectionAdapter(None)
    runtime = {"connection_adapter": adapter, "qwen_bridge": bridge}
    hass.data.setdefault(DOMAIN, {})["entry"] = runtime
    return ControlCenterHealth(hass, "entry"), adapter


async def test_demand_only_and_runtime_binding(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    before = asyncio.all_tasks()
    timers = set(hass.loop._scheduled)
    runtime = ControlCenterRuntime(hass, entry_id="entry")
    await runtime.async_start()
    assert isinstance(runtime.health, ControlCenterHealth)
    assert asyncio.all_tasks() == before
    assert set(hass.loop._scheduled) == timers
    await runtime.async_close()


@pytest.mark.parametrize(
    "channel,handshake,writer_closed,has_status,want",
    [
        ("disconnected", True, False, True, "offline"),
        ("connected", False, False, True, "degraded"),
        ("connected", True, True, True, "offline"),
        ("connected", True, False, False, "degraded"),
        ("connected", True, False, True, "ready"),
    ],
)
async def test_s3_uses_current_diagnostic_facts(
    hass, channel, handshake, writer_closed, has_status, want
):
    health, adapter = coordinator(hass)
    adapter.states["diagnostic"] = channel
    adapter._diagnostic_handshaken = handshake
    adapter._writers["diagnostic"] = SimpleNamespace(is_closing=lambda: writer_closed)
    adapter.device_status = (
        {"spp": {"state": "connected"}, "uptime_ms": 123} if has_status else None
    )
    snapshot = await health.async_snapshot()
    assert snapshot["s3"].status == want
    assert snapshot["ha"].status == "ready"
    hass.data[DOMAIN].pop("entry")
    assert (await health.async_snapshot())["ha"].status == "offline"


@pytest.mark.parametrize(
    "state,want",
    [
        ("connected", "ready"),
        ("connecting", "degraded"),
        ("disconnected", "offline"),
        (None, "unknown"),
    ],
)
async def test_spp_reports_capability_without_classic_heartbeat(hass, state, want):
    health, adapter = coordinator(hass)
    adapter.states["diagnostic"] = "connected"
    adapter._diagnostic_handshaken = True
    adapter._writers["diagnostic"] = SimpleNamespace(is_closing=lambda: False)
    adapter.device_status = {"spp": {"state": state}}
    item = (await health.async_snapshot())["spp"]
    assert item.status == want
    assert "Tivoo / SPP" in item.summary
    assert "Classic" not in item.summary
    adapter.states["diagnostic"] = "disconnected"
    assert (await health.async_snapshot())["spp"].status == "unknown"


@pytest.mark.enable_socket
@pytest.mark.parametrize(
    "status,body,qwen,mcp",
    [
        (
            200,
            {
                "status": "ready",
                "frontendMcp": {
                    "ok": True,
                    "initialized": True,
                    "tools": 0,
                    "servers": [{"key": "homeassistant", "status": "ready"}],
                },
            },
            "ready",
            "ready",
        ),
        (
            200,
            {
                "status": "ready",
                "frontendMcp": {
                    "ok": True,
                    "initialized": True,
                    "tools": 46,
                    "servers": [{"key": "homeassistant", "status": "error"}],
                },
            },
            "ready",
            "degraded",
        ),
        (
            200,
            {
                "status": "ready",
                "frontendMcp": {
                    "ok": False,
                    "initialized": True,
                    "servers": [{"key": "homeassistant", "status": "ready"}],
                },
            },
            "ready",
            "degraded",
        ),
        (
            200,
            {
                "status": "ready",
                "frontendMcp": {
                    "ok": True,
                    "initialized": False,
                    "servers": [{"key": "homeassistant", "status": "ready"}],
                },
            },
            "ready",
            "degraded",
        ),
        (200, {"status": "starting"}, "degraded", "degraded"),
        (200, {"status": "ready", "frontendMcp": None}, "ready", "degraded"),
        (503, {}, "offline", "offline"),
        (200, [], "offline", "offline"),
    ],
)
async def test_qwen_origin_token_and_independent_mcp(
    hass, aiohttp_client, status, body, qwen, mcp
):
    requests = []

    async def handler(request):
        requests.append((request.path, request.headers.get("Authorization")))
        return web.json_response(body, status=status)

    app = web.Application()
    app.router.add_get("/api/health", handler)
    client = await aiohttp_client(app)
    bridge = SimpleNamespace(
        gateway_url=str(client.make_url("/nested/realtime?ignored=yes")).replace(
            "http:", "ws:"
        ),
        gateway_token="test-token",
    )
    health, _ = coordinator(hass, bridge)
    snapshot = await health.async_snapshot()
    assert snapshot["qwen"].status == qwen
    assert snapshot["mcp"].status == mcp
    assert requests == [("/api/health", "Bearer test-token")]
    serialized = str({key: item.to_dict() for key, item in snapshot.items()})
    assert "test-token" not in serialized
    assert "checked_at" in snapshot["qwen"].to_dict()


@pytest.mark.parametrize("fails", [False, True])
async def test_success_failure_ttl_and_expiry_coalesce(hass, fails):
    health, adapter = coordinator(hass)
    now = [0.0]
    health._clock = lambda: now[0]
    calls = {"qwen": 0, "sherpa": 0}
    entered = {key: asyncio.Event() for key in calls}
    release = asyncio.Event()

    async def probe(key):
        calls[key] += 1
        entered[key].set()
        await release.wait()
        if fails:
            raise OSError("secret endpoint must not leak")
        return await originals[key]()

    originals = {"qwen": health._async_qwen, "sherpa": health._async_sherpa}
    with (
        patch.object(health, "_async_qwen", lambda: probe("qwen")),
        patch.object(health, "_async_sherpa", lambda: probe("sherpa")),
    ):
        requests = [asyncio.create_task(health.async_snapshot()) for _ in range(8)]
        await asyncio.gather(*(event.wait() for event in entered.values()))
        assert calls == {"qwen": 1, "sherpa": 1}
        requests.pop().cancel()  # One UI disconnect must not cancel shared probes.
        release.set()
        results = await asyncio.gather(*requests)
        assert all(
            r["qwen"].status == ("offline" if fails else "unknown") for r in results
        )
        now[0] = 14.999
        adapter.states["diagnostic"] = "disconnected"
        assert (await health.async_snapshot())["s3"].status == "offline"
        assert calls == {"qwen": 1, "sherpa": 1}
        now[0] = 15.0
        await asyncio.gather(*(health.async_snapshot() for _ in range(8)))
        assert calls == {"qwen": 2, "sherpa": 2}
        assert not health._inflight


@asynccontextmanager
async def wyoming_peer(info, *, silent=False):
    requests = []
    closed = asyncio.Event()

    async def handle(reader, writer):
        try:
            event = await async_read_event(reader)
            requests.append(event.type)
            if not silent:
                await async_write_event(info.event(), writer)
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
            closed.set()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1], requests, closed
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.enable_socket
@pytest.mark.parametrize(
    "fault,want",
    [
        (None, "ready"),
        ("name", "degraded"),
        ("model", "degraded"),
        ("vad", "degraded"),
        ("tcp_only", "offline"),
    ],
)
async def test_sherpa_probes_selected_device_asr(hass, fault, want):
    from custom_components.tivoo.control_center import health as module
    from homeassistant.components.wyoming.data import WyomingService
    from homeassistant.components.wyoming.stt import WyomingSttProvider
    from pytest_homeassistant.common import MockConfigEntry

    info = device_info()
    if fault == "name":
        info.asr[0].name = "generic ASR"
    elif fault == "model":
        info.asr[0].models[0].installed = False
    elif fault == "vad":
        info.asr[0].requires_external_vad = True
    async with wyoming_peer(info, silent=fault == "tcp_only") as (
        port,
        requests,
        closed,
    ):
        provider = WyomingSttProvider(
            MockConfigEntry(domain="wyoming"),
            WyomingService("127.0.0.1", port, device_info()),
        )
        pipeline = SimpleNamespace(stt_engine="stt.device")
        health, _ = coordinator(hass)
        with (
            patch.object(
                module,
                "validate_tivoo_local_pipeline",
                return_value=("select.local", "local"),
            ),
            patch.object(module, "async_get_pipeline", return_value=pipeline),
            patch.object(
                module.stt, "async_get_speech_to_text_entity", return_value=provider
            ),
        ):
            snapshot = await health.async_snapshot()
        assert snapshot["sherpa"].status == want
        assert requests == ["describe"]
        await asyncio.wait_for(closed.wait(), 1)


async def test_unconfigured_dependencies_are_unknown(hass):
    health, _ = coordinator(hass)
    snapshot = await health.async_snapshot()
    assert snapshot["qwen"].status == "unknown"
    assert snapshot["mcp"].status == "unknown"
    assert snapshot["sherpa"].status == "unknown"


@pytest.mark.enable_socket
async def test_qwen_timeout_is_bounded_and_failure_cached(hass, aiohttp_client):
    requests = []
    release = asyncio.Event()

    async def handler(request):
        requests.append(request.headers.get("Authorization"))
        await release.wait()
        return web.json_response({"status": "ready"})

    app = web.Application()
    app.router.add_get("/api/health", handler)
    client = await aiohttp_client(app)
    health, _ = coordinator(
        hass,
        SimpleNamespace(
            gateway_url=str(client.make_url("/realtime")), gateway_token=""
        ),
    )
    started = hass.loop.time()
    try:
        snapshot = await health.async_snapshot()
        elapsed = hass.loop.time() - started
        assert 2.8 <= elapsed < 4.0
        assert snapshot["qwen"].status == "offline"
        assert snapshot["mcp"].status == "offline"
        assert (await health.async_snapshot())["qwen"].checked_at == snapshot[
            "qwen"
        ].checked_at
        assert requests == [None]
    finally:
        release.set()


async def test_unload_cancels_probe_and_stops_future_requests(hass):
    health, _ = coordinator(hass)
    entered = asyncio.Event()
    stopped = asyncio.Event()

    async def held():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    with patch.object(health, "_async_qwen", held):
        request = asyncio.create_task(health.async_snapshot())
        await entered.wait()
        await health.async_close()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert stopped.is_set()
        assert not health._inflight
        snapshot = await health.async_snapshot()
        assert snapshot["qwen"].status == "unknown"
        assert snapshot["sherpa"].status == "unknown"


async def test_health_record_detaches_nested_details(hass):
    from custom_components.tivoo.control_center.models import HealthItem
    from homeassistant.util import dt as dt_util

    details = {"channels": {"diagnostic": "connected"}}
    item = HealthItem(
        id="s3",
        status="ready",
        summary="S3",
        checked_at=dt_util.utcnow(),
        details=details,
    )
    details["channels"]["diagnostic"] = "disconnected"
    encoded = item.to_dict()
    assert encoded["details"]["channels"]["diagnostic"] == "connected"
    encoded["details"]["channels"]["diagnostic"] = "disconnected"
    assert item.to_dict()["details"]["channels"]["diagnostic"] == "connected"


async def test_snapshot_queued_with_unload_does_not_start_late_probes(hass):
    health, _ = coordinator(hass)
    started = []

    async def probe():
        started.append(True)
        return {"qwen": health._item("qwen", "ready")}

    with patch.object(health, "_async_qwen", probe):
        request = asyncio.create_task(health.async_snapshot())
        close = asyncio.create_task(health.async_close())
        snapshot, _ = await asyncio.gather(request, close)
    assert started == []
    assert snapshot["qwen"].status == "unknown"
    assert not health._inflight


async def test_unload_clears_probes_cancelled_before_first_step(hass):
    health, _ = coordinator(hass)
    request = asyncio.create_task(health._external("qwen"))
    await asyncio.sleep(0)  # Register the owned task, before its first step.
    await health.async_close()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert not health._inflight


@pytest.mark.parametrize("fault", ["name", "vad"])
async def test_known_selected_provider_capability_mismatch_is_degraded(
    hass, monkeypatch, fault
):
    from custom_components.tivoo import local_pipeline
    from homeassistant.components.wyoming.data import WyomingService
    from homeassistant.components.wyoming.stt import WyomingSttProvider
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant.common import MockConfigEntry

    info = device_info()
    if fault == "name":
        info.asr[0].name = "Generic ASR"
    else:
        info.asr[0].requires_external_vad = True
    provider = WyomingSttProvider(
        MockConfigEntry(domain="wyoming"), WyomingService("127.0.0.1", 10400, info)
    )
    pipeline = SimpleNamespace(
        name="Tivoo local", id="local", stt_engine="stt.device", wake_word_entity=None
    )
    select = er.async_get(hass).async_get_or_create("select", DOMAIN, "entry-pipeline")
    hass.states.async_set(select.entity_id, "Tivoo local")
    monkeypatch.setattr(local_pipeline, "async_get_pipelines", lambda _: [pipeline])
    monkeypatch.setattr(
        local_pipeline.stt, "async_get_speech_to_text_entity", lambda *_: provider
    )
    health, _ = coordinator(hass)
    assert (await health.async_snapshot())["sherpa"].status == "degraded"
    # Satellite callers retain the same ValueError contract for invalid pipelines.
    with pytest.raises(ValueError, match="device-endpoint ASR"):
        local_pipeline.validate_tivoo_local_pipeline(hass, "entry")
