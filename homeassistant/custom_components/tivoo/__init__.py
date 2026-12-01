"""Tivoo Home Assistant integration."""

import json
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_CALL_SERVICE, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .audio_resource import create_pipeline_event_callback
from .audio_session import AudioSessionManager
from .const import (
    CONF_ESP32_HOST,
    CONF_MEDIA_DIRECTORY,
    CONF_TIVOO_BLUETOOTH_MAC,
    DEFAULT_MEDIA_DIRECTORY,
    DEFAULT_TIVOO_BLUETOOTH_MAC,
    DOMAIN,
)
from .control_center import ControlCenterRuntime
from .control_center.panel import async_setup_panel, async_unload_panel
from .control_center.websocket import async_register_commands
from .diagnostics import TYPE_MIC_CAPTURE_STOP
from .display_state import ExpressionCoordinator
from .music_display import MusicDisplayObserver
from .qwen_realtime import QwenRealtimeBridge, TivooQwenPcmView
from .receiver_duck import ReceiverVolumeDuck
from .services import register_services, unregister_services
from .target_speaker.runtime import TargetSpeakerGuardRuntime
from .transport import Esp32ConnectionAdapter

_LOGGER = logging.getLogger(__name__)


class _RuntimeDisplayAdapter:
    """Use the current semantic adapter, including HA test adapter substitutions."""

    def __init__(self, runtime: dict) -> None:
        self._runtime = runtime

    async def async_execute(self, command) -> None:
        await self._runtime["command_adapter"].async_execute(command)


async def _async_close_music_runtime(runtime: dict) -> None:
    """Close optional components independently, before display shutdown."""
    for key in ("receiver_volume_duck", "music_display_observer"):
        component = runtime.get(key)
        if component is not None:
            try:
                await component.async_close()
            except Exception:
                _LOGGER.exception("Tivoo %s cleanup failed", key)
            finally:
                runtime[key] = None


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Tivoo services and the shared runtime for one config entry."""
    media_directory = entry.data.get(CONF_MEDIA_DIRECTORY, DEFAULT_MEDIA_DIRECTORY)
    adapter = Esp32ConnectionAdapter(
        entry.data.get(CONF_ESP32_HOST),
        entry.data.get(CONF_TIVOO_BLUETOOTH_MAC, DEFAULT_TIVOO_BLUETOOTH_MAC),
    )

    async def send_mic_capture_stop(session_id: str, reason: str) -> None:
        payload = json.dumps(
            {"session_id": session_id, "reason": reason}, separators=(",", ":")
        ).encode("utf-8")
        await adapter.async_send_message(TYPE_MIC_CAPTURE_STOP, payload)

    audio_session_manager = AudioSessionManager(send_mic_capture_stop)
    adapter.register_audio_session_manager(audio_session_manager)
    target_speaker_guard = TargetSpeakerGuardRuntime(
        hass, entry.entry_id, no_target_enabled=True
    )
    adapter.register_wake_reference_handler(target_speaker_guard.on_reference)
    audio_session_manager.set_local_pcm_observer(target_speaker_guard.on_pcm)

    streams = hass.data.get("tivoo_qwen_streams")
    if streams is None:
        streams = hass.data["tivoo_qwen_streams"] = {}
        hass.http.register_view(TivooQwenPcmView(streams))
    qwen_bridge = QwenRealtimeBridge(hass, adapter, streams, entry.entry_id)

    control_center = ControlCenterRuntime(hass, entry_id=entry.entry_id)
    adapter.register_technical_log_handler(control_center.record_esp32_log)
    await control_center.async_start()

    runtime = {
        "command_adapter": adapter,
        "last_tivoo_volume_percent": None,
        "connection_adapter": adapter,
        "audio_session_manager": audio_session_manager,
        "target_speaker_guard": target_speaker_guard,
        "qwen_bridge": qwen_bridge,
        "control_center": control_center,
        "pipeline_event_callback_factory": lambda: create_pipeline_event_callback(
            hass, adapter
        ),
        "media_directory": hass.config.path(media_directory),
        "tivoo_bluetooth_mac": entry.data.get(
            CONF_TIVOO_BLUETOOTH_MAC, DEFAULT_TIVOO_BLUETOOTH_MAC
        ),
    }

    @callback
    def observe_service_call(event) -> None:
        observer = runtime["control_center"]
        try:
            if observer.active(event.context.id):
                observer.record_service_call(
                    event.context.id,
                    event.data["domain"],
                    event.data["service"],
                    event.data["service_data"],
                    mono=hass.loop.time(),
                )
        except Exception:
            _LOGGER.exception("Tivoo Control Center service observation failed")

    entry.async_on_unload(
        hass.bus.async_listen(EVENT_CALL_SERVICE, observe_service_call)
    )
    display = ExpressionCoordinator(
        _RuntimeDisplayAdapter(runtime), spp_connected=not bool(adapter.host)
    )
    runtime["display_coordinator"] = display
    adapter.register_spp_state_handler(display.async_on_spp_state)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = runtime
    try:
        await display.async_start()
    except HomeAssistantError as err:
        # The runtime may load before 7777 becomes available. Keep desired
        # and retry it on a validated SPP reconnect or a later command.
        _LOGGER.debug("Tivoo initial idle is pending transport: %s", err)
    # Start optional components before forwarding Assist so it receives only
    # the shared, successfully initialized Duck (or None on failure).
    runtime["music_display_observer"] = None
    runtime["receiver_volume_duck"] = None
    try:
        runtime["music_display_observer"] = MusicDisplayObserver(hass, display)
        runtime["receiver_volume_duck"] = ReceiverVolumeDuck(hass)
        await runtime["music_display_observer"].async_start()
        await runtime["receiver_volume_duck"].async_start()
    except Exception:
        _LOGGER.exception("Tivoo music display/receiver duck startup failure")
        await _async_close_music_runtime(runtime)
    await hass.config_entries.async_forward_entry_setups(
        entry, [Platform.ASSIST_SATELLITE, Platform.SELECT]
    )
    await adapter.async_start()
    async_register_commands(hass)
    await async_setup_panel(hass)
    register_services(hass, runtime)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Stop TCP connections and remove services/runtime state."""
    if not await hass.config_entries.async_unload_platforms(
        entry, [Platform.ASSIST_SATELLITE, Platform.SELECT]
    ):
        return False
    domain_data = hass.data.get(DOMAIN)
    if domain_data is not None:
        runtime = domain_data.get(entry.entry_id)
        if runtime is not None:
            await _async_close_music_runtime(runtime)
            await runtime["display_coordinator"].async_shutdown()
            runtime["audio_session_manager"].set_local_pcm_observer(None)
            await runtime["audio_session_manager"].async_shutdown()
            await runtime["target_speaker_guard"].async_close()
            await runtime["qwen_bridge"].async_close()
            await runtime["connection_adapter"].async_stop()
            await runtime["control_center"].async_close()

    async_unload_panel(hass)
    unregister_services(hass)
    if domain_data is not None:
        domain_data.pop(entry.entry_id, None)
        if not domain_data:
            hass.data.pop(DOMAIN)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate the P4 entry while requiring the user to configure ESP32 IPv4."""
    if entry.version == 1:
        data = dict(entry.data)
        data.setdefault(CONF_TIVOO_BLUETOOTH_MAC, DEFAULT_TIVOO_BLUETOOTH_MAC)
        hass.config_entries.async_update_entry(
            entry,
            data=data,
            version=2,
        )
        return True

    return entry.version == 2
