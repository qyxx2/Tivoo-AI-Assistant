from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components import media_player
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

_SAFE_RECEIVER_MESSAGES = {
    "receiver_unavailable": "功放暂时无法连接",
    "receiver_power_on_timeout": "功放没有成功开机",
    "receiver_source_failed": "功放输入切换失败",
    "receiver_sound_mode_failed": "功放模式切换失败",
}
_GENERIC_PLAYBACK_FAILURE = "播放失败，请稍后再试"


@dataclass(frozen=True, slots=True)
class MusicQuickResult:
    """Structured result for the strict local music quick route."""

    handled: bool
    success: bool
    user_message: str = ""


_MPD_SERVER_PLATFORM = "mpd_server"
_TERMINAL_PUNCTUATION = "。！？!?"

_COMMANDS = {
    "下一首": "next",
    "下一曲": "next",
    "上一首": "previous",
    "上一曲": "previous",
    "暂停": "pause",
    "暂停播放": "pause",
    "继续播放": "play",
    "恢复播放": "play",
}

_SERVICES = {
    "next": media_player.SERVICE_MEDIA_NEXT_TRACK,
    "previous": media_player.SERVICE_MEDIA_PREVIOUS_TRACK,
    "pause": media_player.SERVICE_MEDIA_PAUSE,
    "play": media_player.SERVICE_MEDIA_PLAY,
}


def normalize_music_quick_text(text: str) -> str:
    """Normalize only whitespace and terminal sentence punctuation."""
    return text.strip().rstrip(_TERMINAL_PUNCTUATION)


def match_music_quick_command(text: str) -> str | None:
    """Return the exact V1 quick command, or None for semantic fallback."""
    return _COMMANDS.get(normalize_music_quick_text(text))


async def async_handle_music_quick_command(
    hass: HomeAssistant,
    text: str,
    *,
    context: Context,
) -> MusicQuickResult:
    """Route one unambiguous music command through standard media_player services."""
    command = match_music_quick_command(text)
    if command is None:
        return MusicQuickResult(False, False)

    registry = er.async_get(hass)
    entities = [
        entry.entity_id
        for entry in registry.entities.values()
        if entry.domain == media_player.DOMAIN
        and entry.platform == _MPD_SERVER_PLATFORM
        and hass.states.get(entry.entity_id) is not None
    ]
    if len(entities) != 1:
        return MusicQuickResult(False, False)

    entity_id = entities[0]
    state = hass.states.get(entity_id)
    if state is None or state.state == STATE_UNAVAILABLE:
        return MusicQuickResult(False, False)

    try:
        await hass.services.async_call(
            media_player.DOMAIN,
            _SERVICES[command],
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
            context=context,
        )
    except HomeAssistantError as err:
        code = getattr(err, "code", None)
        return MusicQuickResult(
            True,
            False,
            _SAFE_RECEIVER_MESSAGES.get(code, _GENERIC_PLAYBACK_FAILURE),
        )
    return MusicQuickResult(True, True)
