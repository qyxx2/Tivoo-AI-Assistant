"""Deterministic routing for user listening-volume commands."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from custom_components.mpd_server.receiver import DENON_ENTITY_ID
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import ATTR_VOLUME, DOMAIN, SERVICE_SET_VOLUME

VolumeTarget = Literal["auto", "receiver", "tivoo"]
VolumeDirection = Literal["up", "down"]


@dataclass(frozen=True, slots=True)
class VolumeCommand:
    """Parsed high-confidence local listening-volume command."""

    operation: Literal["relative_up", "relative_down", "absolute"]
    target: VolumeTarget
    value: int | None = None


_TERMINAL_PUNCTUATION = "。！？!?"
_RELATIVE_PHRASES = {
    "音量调小一点": "relative_down",
    "音量小一点": "relative_down",
    "声音小一点": "relative_down",
    "小声一点": "relative_down",
    "音量调大一点": "relative_up",
    "音量大一点": "relative_up",
    "声音大一点": "relative_up",
    "大声一点": "relative_up",
}
_TARGET_PREFIXES = (
    ("Tivoo本体", "tivoo"),
    ("tivoo本体", "tivoo"),
    ("TIVOO本体", "tivoo"),
    ("Tivoo", "tivoo"),
    ("tivoo", "tivoo"),
    ("TIVOO", "tivoo"),
    ("本体", "tivoo"),
    ("功放", "receiver"),
    ("天龙", "receiver"),
    ("音响", "receiver"),
)
_ABSOLUTE_RE = re.compile(r"^(音量|声音)调到(\d{1,3})%?$")


def _normalize_volume_quick_text(text: str) -> str:
    """Normalize only simple whitespace, terminal punctuation and percent width."""
    return "".join(text.strip().rstrip(_TERMINAL_PUNCTUATION).split()).replace(
        "％", "%"
    )


def match_listening_volume_command(text: str) -> VolumeCommand | None:
    """Return one strict local volume command or None for semantic fallback."""
    normalized = _normalize_volume_quick_text(text)
    if not normalized:
        return None

    target: VolumeTarget = "auto"
    phrase = normalized
    for prefix, candidate in _TARGET_PREFIXES:
        if phrase.startswith(prefix):
            target = candidate
            phrase = phrase[len(prefix) :]
            break

    operation = _RELATIVE_PHRASES.get(phrase)
    if operation is not None:
        return VolumeCommand(operation, target)

    match = _ABSOLUTE_RE.fullmatch(phrase)
    if match is None:
        return None
    value = int(match.group(2))
    if not 0 <= value <= 100:
        return None
    return VolumeCommand("absolute", target, value)


_MEDIA_PLAYER_DOMAIN = "media_player"
_ERROR_MESSAGES = {
    "receiver_unavailable": "功放暂时无法连接",
    "receiver_off": "功放现在是关闭的",
    "receiver_volume_unknown": "功放当前音量无法读取",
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
) -> tuple[Literal["receiver", "tivoo"], Any | None]:
    if target == "tivoo":
        return "tivoo", None

    state = hass.states.get(DENON_ENTITY_ID)
    if state is None or state.state not in {STATE_ON, STATE_OFF}:
        raise _failure("receiver_unavailable")

    if target == "receiver":
        if state.state == STATE_OFF:
            raise _failure("receiver_off")
        return "receiver", state

    if target == "auto":
        return ("receiver", state) if state.state == STATE_ON else ("tivoo", state)

    raise HomeAssistantError(f"Unsupported listening-volume target: {target}")


async def _async_adjust_receiver(
    hass: HomeAssistant,
    *,
    state: Any,
    direction: VolumeDirection,
    amount_percent: int,
    context: Context | None,
) -> None:
    if direction not in {"up", "down"}:
        raise HomeAssistantError(f"Unsupported volume direction: {direction}")

    current = state.attributes.get("volume_level")
    if (
        isinstance(current, bool)
        or not isinstance(current, (int, float))
        or not 0.0 <= float(current) <= 1.0
    ):
        raise _failure("receiver_volume_unknown")

    delta = amount_percent / 100.0
    if direction == "down":
        delta = -delta
    next_level = max(0.0, min(1.0, float(current) + delta))
    await hass.services.async_call(
        _MEDIA_PLAYER_DOMAIN,
        "volume_set",
        {ATTR_ENTITY_ID: DENON_ENTITY_ID, "volume_level": next_level},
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
    amount_percent: int = 5,
    context: Context | None = None,
) -> dict[str, Any]:
    """Adjust the selected listening device without cross-device fallback."""
    if type(amount_percent) is not int or not 1 <= amount_percent <= 100:
        raise HomeAssistantError("amount_percent must be an integer from 1 to 100")

    resolved, receiver_state = _resolve_target(hass, target)
    if resolved == "receiver":
        await _async_adjust_receiver(
            hass,
            state=receiver_state,
            direction=direction,
            amount_percent=amount_percent,
            context=context,
        )
        return {"status": "accepted", "target": "receiver"}

    current = runtime.get("last_tivoo_volume_percent")
    if current is None:
        raise _failure("tivoo_volume_unknown")
    delta = amount_percent if direction == "up" else -amount_percent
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
    resolved, _receiver_state = _resolve_target(hass, target)
    if resolved == "receiver":
        await _async_set_receiver(hass, volume=volume, context=context)
        return {"status": "accepted", "target": "receiver"}

    await _async_set_tivoo(hass, volume=volume, context=context)
    return {"status": "accepted", "target": "tivoo"}


async def async_handle_listening_volume_command(
    hass: HomeAssistant,
    runtime: dict,
    text: str,
    *,
    context: Context,
) -> dict[str, Any] | None:
    """Execute one strict local listening-volume command through the router."""
    command = match_listening_volume_command(text)
    if command is None:
        return None
    if command.operation == "absolute":
        assert command.value is not None
        return await async_set_listening_volume(
            hass,
            runtime,
            volume=command.value,
            target=command.target,
            context=context,
        )
    return await async_adjust_listening_volume(
        hass,
        runtime,
        direction="up" if command.operation == "relative_up" else "down",
        target=command.target,
        context=context,
    )
