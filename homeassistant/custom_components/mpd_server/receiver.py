"""Denon receiver preparation for explicit MPD playback actions."""

from __future__ import annotations

import asyncio

from homeassistant.components.media_player import ATTR_INPUT_SOURCE, ATTR_SOUND_MODE
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event

DENON_ENTITY_ID = "media_player.ke_ting_denon_avr_x1200w"
DENON_MUSIC_SOURCE = "CBL/SAT"
DENON_MUSIC_SOUND_MODE = "DIRECT"
DENON_POWER_ON_TIMEOUT_SECONDS = 1.5

_ERROR_MESSAGES = {
    "receiver_unavailable": "功放暂时无法连接",
    "receiver_power_on_timeout": "功放没有成功开机",
    "receiver_source_failed": "功放输入切换失败",
    "receiver_sound_mode_failed": "功放模式切换失败",
}


class ReceiverFailure(HomeAssistantError):
    """Stable, user-safe Denon preparation failure."""

    def __init__(self, code: str, user_message: str) -> None:
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message


class DenonPlaybackGuard:
    """Prepare the Denon receiver before an explicit playback mutation."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        entity_id: str = DENON_ENTITY_ID,
        power_on_timeout: float,
    ) -> None:
        self._hass = hass
        self.entity_id = entity_id
        self.power_on_timeout = power_on_timeout
        self._lock = asyncio.Lock()

    async def async_prepare(self, *, context: Context | None = None) -> None:
        """Prepare the receiver with one normal-path state read."""
        async with self._lock:
            await self._async_prepare_locked(context=context)

    async def _async_prepare_locked(self, *, context: Context | None) -> None:
        state = self._hass.states.get(self.entity_id)
        if state is None or state.state not in {STATE_ON, STATE_OFF}:
            raise self._failure("receiver_unavailable")

        if state.state == STATE_OFF:
            await self._async_power_on(context=context)
            await self._async_select_source(context=context)
            await self._async_select_sound_mode(context=context)
            return

        source = state.attributes.get(ATTR_INPUT_SOURCE)
        sound_mode = state.attributes.get(ATTR_SOUND_MODE)

        if source == DENON_MUSIC_SOURCE:
            if sound_mode != DENON_MUSIC_SOUND_MODE:
                await self._async_select_sound_mode(context=context)
            return

        await self._async_select_source(context=context)
        await self._async_select_sound_mode(context=context)

    async def _async_power_on(self, *, context: Context | None) -> None:
        loop = asyncio.get_running_loop()
        powered_on = loop.create_future()

        def _state_changed(event) -> None:
            new_state = event.data.get("new_state")
            if (
                new_state is not None
                and new_state.state == STATE_ON
                and not powered_on.done()
            ):
                powered_on.set_result(None)

        unsubscribe = async_track_state_change_event(
            self._hass,
            self.entity_id,
            _state_changed,
        )
        try:
            try:
                await self._hass.services.async_call(
                    "media_player",
                    "turn_on",
                    {ATTR_ENTITY_ID: self.entity_id},
                    blocking=True,
                    context=context,
                )
            except asyncio.CancelledError:
                raise
            except Exception as err:
                self._diagnostic_readback()
                raise self._failure("receiver_power_on_timeout") from err

            try:
                await asyncio.wait_for(powered_on, timeout=self.power_on_timeout)
            except asyncio.TimeoutError as err:
                self._diagnostic_readback()
                raise self._failure("receiver_power_on_timeout") from err
        finally:
            unsubscribe()

    async def _async_select_source(self, *, context: Context | None) -> None:
        try:
            await self._hass.services.async_call(
                "media_player",
                "select_source",
                {
                    ATTR_ENTITY_ID: self.entity_id,
                    ATTR_INPUT_SOURCE: DENON_MUSIC_SOURCE,
                },
                blocking=True,
                context=context,
            )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            self._diagnostic_readback()
            raise self._failure("receiver_source_failed") from err

    async def _async_select_sound_mode(self, *, context: Context | None) -> None:
        try:
            await self._hass.services.async_call(
                "media_player",
                "select_sound_mode",
                {
                    ATTR_ENTITY_ID: self.entity_id,
                    ATTR_SOUND_MODE: DENON_MUSIC_SOUND_MODE,
                },
                blocking=True,
                context=context,
            )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            self._diagnostic_readback()
            raise self._failure("receiver_sound_mode_failed") from err

    def _diagnostic_readback(self) -> None:
        self._hass.states.get(self.entity_id)

    @staticmethod
    def _failure(code: str) -> ReceiverFailure:
        return ReceiverFailure(code, _ERROR_MESSAGES[code])
