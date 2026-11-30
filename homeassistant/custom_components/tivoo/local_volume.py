"""Deterministic routing for user listening-volume commands."""

from __future__ import annotations

from typing import Any, Literal

from custom_components.mpd_server.receiver import DENON_ENTITY_ID
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import ATTR_VOLUME, DOMAIN, SERVICE_SET_VOLUME

VolumeTarget = Literal["auto", "receiver", "tivoo"]
VolumeDirection = Literal["up", "down"]

_MEDIA_PLAYER_DOMAIN = "media_player"
_TIVOO_RELATIVE_STEP_PERCENT = 5

_ERROR_MESSAGES = {
    "receiver_unavailable": "功放暂时无法连接",
    "receiver_off": "功放现在是关闭的",
    "tivoo_volume_unknown": "我不知道当前本体音量，请直接说调到多少",
}


class ListeningVolumeFailure(HomeAssistantError):
    """Stable, user-safe listening-volume failure."""

    def __init__(self, code: str, user_message: str) -> None:
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message


def _failure(code: str) -> ListeningVolumeFailure:
    return ListeningVolumeFailure(code, _ERROR_MESSAGES[code])


def _resolve_target(
    hass: HomeAssistant, target: VolumeTarget
) -> Literal["receiver", "tivoo"]:
    if target == "tivoo":
        return "tivoo"

    state = hass.states.get(DENON_ENTITY_ID)
    if state is None or state.state not in {STATE_ON, STATE_OFF}:
        raise _failure("receiver_unavailable")

    if target == "receiver":
        if state.state == STATE_OFF:
            raise _failure("receiver_off")
        return "receiver"

    if target == "auto":
        return "receiver" if state.state == STATE_ON else "tivoo"

    raise HomeAssistantError(f"Unsupported listening-volume target: {target}")


async def _async_adjust_receiver(
    hass: HomeAssistant,
    *,
    direction: VolumeDirection,
    context: Context | None,
) -> None:
    if direction not in {"up", "down"}:
        raise HomeAssistantError(f"Unsupported volume direction: {direction}")
    await hass.services.async_call(
        _MEDIA_PLAYER_DOMAIN,
        f"volume_{direction}",
        {ATTR_ENTITY_ID: DENON_ENTITY_ID},
        blocking=True,
        context=context,
    )


async def _async_set_receiver(
    hass: HomeAssistant,
    *,
    volume: int,
    context: Context | None,
) -> None:
    await hass.services.async_call(
        _MEDIA_PLAYER_DOMAIN,
        "volume_set",
        {ATTR_ENTITY_ID: DENON_ENTITY_ID, "volume_level": volume / 100.0},
        blocking=True,
        context=context,
    )


async def _async_set_tivoo(
    hass: HomeAssistant,
    *,
    volume: int,
    context: Context | None,
) -> None:
    await hass.services.async_call(
        DOMAIN,
        SERVICE_SET_VOLUME,
        {ATTR_VOLUME: volume},
        blocking=True,
        context=context,
    )


async def async_adjust_listening_volume(
    hass: HomeAssistant,
    runtime: dict,
    *,
    direction: VolumeDirection,
    target: VolumeTarget,
    context: Context | None = None,
) -> dict[str, Any]:
    """Adjust the selected listening device without cross-device fallback."""
    resolved = _resolve_target(hass, target)
    if resolved == "receiver":
        await _async_adjust_receiver(hass, direction=direction, context=context)
        return {"status": "accepted", "target": "receiver"}

    current = runtime.get("last_tivoo_volume_percent")
    if current is None:
        raise _failure("tivoo_volume_unknown")
    delta = (
        _TIVOO_RELATIVE_STEP_PERCENT
        if direction == "up"
        else -_TIVOO_RELATIVE_STEP_PERCENT
    )
    next_volume = max(0, min(100, current + delta))
    await _async_set_tivoo(hass, volume=next_volume, context=context)
    return {"status": "accepted", "target": "tivoo"}


async def async_set_listening_volume(
    hass: HomeAssistant,
    runtime: dict,
    *,
    volume: int,
    target: VolumeTarget,
    context: Context | None = None,
) -> dict[str, Any]:
    """Set an absolute listening volume on the selected device."""
    resolved = _resolve_target(hass, target)
    if resolved == "receiver":
        await _async_set_receiver(hass, volume=volume, context=context)
        return {"status": "accepted", "target": "receiver"}

    await _async_set_tivoo(hass, volume=volume, context=context)
    return {"status": "accepted", "target": "tivoo"}
