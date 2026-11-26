"""Demand-only capability checks with per-dependency TTL and shared probes."""

import asyncio
from urllib.parse import urlsplit, urlunsplit

from homeassistant.components import stt
from homeassistant.components.assist_pipeline import async_get_pipeline
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util
from wyoming.client import AsyncTcpClient
from wyoming.info import Describe, Info

from ..const import DOMAIN
from ..local_pipeline import (
    LocalPipelineCapabilityError,
    validate_tivoo_local_pipeline,
)
from .models import HealthItem

_TTL = 15.0
_TIMEOUT = 3.0
_LABELS = {
    "ha": "HA Tivoo",
    "s3": "ESP32-S3",
    "spp": "Tivoo / SPP",
    "sherpa": "Sherpa STT",
    "qwen": "Qwen Gateway",
    "mcp": "Qwen→HA MCP",
}


class ControlCenterHealth:
    """Read local facts fresh; probe external dependencies only on requests."""

    def __init__(self, hass, entry_id: str | None, *, technical_log=None) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._clock = hass.loop.time
        self._cache: dict[str, tuple[float, dict[str, HealthItem]]] = {}
        self._inflight: dict[str, asyncio.Task] = {}
        self._closed = False
        self._technical_log = technical_log
        self._last_status: dict[str, str] = {}

    def _item(self, key, status, **details) -> HealthItem:
        return HealthItem(
            id=key,
            status=status,
            summary=f"{_LABELS[key]}: {status}",
            checked_at=dt_util.utcnow(),
            details=details,
        )

    def _record_transitions(self, items) -> None:
        if self._technical_log is None:
            return
        for key, item in items.items():
            previous = self._last_status.get(key)
            if previous == item.status:
                continue
            self._last_status[key] = item.status
            try:
                self._technical_log.append(
                    "health",
                    "WARNING" if item.status in {"offline", "degraded"} else "INFO",
                    f"{_LABELS[key]}: {previous or 'initial'} → {item.status}",
                )
            except Exception:  # noqa: BLE001, S110 — diagnostics must fail open
                pass

    def _runtime(self):
        return self._hass.data.get(DOMAIN, {}).get(self._entry_id)

    def _local(self):
        runtime = self._runtime()
        items = {"ha": self._item("ha", "ready" if runtime else "offline")}
        adapter = runtime.get("connection_adapter") if runtime else None
        if adapter is None:
            items.update({key: self._item(key, "unknown") for key in ("s3", "spp")})
            return items
        channel = adapter.states.get("diagnostic")
        writer = adapter._writers.get("diagnostic")
        live = channel == "connected" and writer is not None and not writer.is_closing()
        valid = (
            live
            and adapter._diagnostic_handshaken
            and adapter.device_status is not None
        )
        status = (
            "offline"
            if channel == "disconnected" or (writer is not None and writer.is_closing())
            else "ready"
            if valid
            else "degraded"
            if channel == "connected"
            else "unknown"
        )
        items["s3"] = self._item(
            "s3",
            status,
            channels=dict(adapter.states),
            device_status=adapter.device_status if valid else None,
        )
        spp = adapter.device_status.get("spp", {}).get("state") if valid else None
        items["spp"] = self._item(
            "spp",
            {
                "connected": "ready",
                "connecting": "degraded",
                "disconnected": "offline",
            }.get(spp, "unknown"),
        )
        return items

    async def async_snapshot(self) -> dict[str, HealthItem]:
        """Return independent items; no polling or work is scheduled at startup."""
        items = self._local()
        if self._closed:
            items.update(
                {key: self._item(key, "unknown") for key in ("qwen", "mcp", "sherpa")}
            )
            return items
        for result in await asyncio.gather(
            self._external("qwen"), self._external("sherpa")
        ):
            items.update(result)
        self._record_transitions(items)
        return items

    async def _external(self, key):
        # snapshot's gather children may first run after unload has completed.
        if self._closed:
            keys = ("qwen", "mcp") if key == "qwen" else ("sherpa",)
            return {name: self._item(name, "unknown") for name in keys}
        cached = self._cache.get(key)
        if cached is not None and self._clock() - cached[0] < _TTL:
            return cached[1]
        task = self._inflight.get(key)
        if task is None:
            task = self._inflight[key] = self._hass.async_create_task(
                self._probe(key),
                f"Tivoo Control Center {key} health",
                eager_start=False,
            )
        # A browser disconnect must not cancel the probe used by other callers.
        return await asyncio.shield(task)

    async def _probe(self, key):
        try:
            try:
                async with asyncio.timeout(_TIMEOUT):
                    result = await (
                        self._async_qwen() if key == "qwen" else self._async_sherpa()
                    )
            except Exception:  # noqa: BLE001 — observation must fail open
                keys = ("qwen", "mcp") if key == "qwen" else ("sherpa",)
                result = {name: self._item(name, "offline") for name in keys}
            self._cache[key] = (self._clock(), result)
            return result
        finally:
            self._inflight.pop(key, None)

    async def _async_qwen(self):
        runtime = self._runtime()
        bridge = runtime.get("qwen_bridge") if runtime else None
        if bridge is None or not bridge.gateway_url:
            return {key: self._item(key, "unknown") for key in ("qwen", "mcp")}
        parsed = urlsplit(bridge.gateway_url)
        scheme = {"ws": "http", "wss": "https", "http": "http", "https": "https"}.get(
            parsed.scheme
        )
        if scheme is None or not parsed.hostname:
            raise ValueError("Invalid gateway origin")
        url = urlunsplit((scheme, parsed.netloc, "/api/health", "", ""))
        headers = (
            {"Authorization": f"Bearer {bridge.gateway_token}"}
            if bridge.gateway_token
            else {}
        )
        async with async_get_clientsession(self._hass).get(
            url, headers=headers, allow_redirects=False
        ) as response:
            if response.status != 200:
                return {key: self._item(key, "offline") for key in ("qwen", "mcp")}
            payload = await response.json()
        if not isinstance(payload, dict):
            raise TypeError("Invalid health payload")
        gateway_ready = payload.get("status") == "ready"
        frontend = payload.get("frontendMcp")
        frontend = frontend if isinstance(frontend, dict) else {}
        servers = frontend.get("servers")
        servers = servers if isinstance(servers, list) else []
        mcp_ready = (
            frontend.get("ok") is True
            and frontend.get("initialized") is True
            and any(
                isinstance(server, dict)
                and server.get("key") == "homeassistant"
                and server.get("status") == "ready"
                for server in servers
            )
        )
        tools = frontend.get("tools")
        return {
            "qwen": self._item("qwen", "ready" if gateway_ready else "degraded"),
            "mcp": self._item(
                "mcp",
                "ready" if mcp_ready else "degraded",
                tools=tools if type(tools) is int and tools >= 0 else None,
            ),
        }

    async def _async_sherpa(self):
        try:
            _, pipeline_id = validate_tivoo_local_pipeline(self._hass, self._entry_id)
        except LocalPipelineCapabilityError:
            return {"sherpa": self._item("sherpa", "degraded")}
        except ValueError:
            return {"sherpa": self._item("sherpa", "unknown")}
        pipeline = async_get_pipeline(self._hass, pipeline_id)
        provider = stt.async_get_speech_to_text_entity(self._hass, pipeline.stt_engine)
        service = provider.service
        async with AsyncTcpClient(service.host, service.port) as client:
            await client.write_event(Describe().event())
            event = await client.read_event()
            if event is None or not Info.is_type(event.type):
                raise ValueError("Wyoming Describe did not return Info")
            info = Info.from_event(event)
        valid = (
            len(info.asr) == 1
            and not (
                info.wake or info.tts or info.intent or info.handle or info.satellite
            )
            and info.asr[0].name == "Sherpa ONNX Paraformer Device Endpoint"
            and info.asr[0].installed
            and any(model.installed for model in info.asr[0].models)
            and not info.asr[0].requires_external_vad
            and not info.asr[0].supports_transcript_streaming
        )
        return {"sherpa": self._item("sherpa", "ready" if valid else "degraded")}

    async def async_close(self) -> None:
        """Cancel owned in-flight requests when the integration unloads."""
        self._closed = True
        tasks = tuple(self._inflight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # A task cancelled before its first step never enters _probe's finally.
        self._inflight.clear()
