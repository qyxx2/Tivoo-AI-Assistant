"""Passive projection of global MPD and Denon state onto the Tivoo display."""

from __future__ import annotations

import logging
from collections.abc import Callable

from custom_components.mpd_server.receiver import DENON_ENTITY_ID, DENON_MUSIC_SOURCE
from homeassistant.components import media_player
from homeassistant.components.media_player import ATTR_INPUT_SOURCE
from homeassistant.const import STATE_ON
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_track_state_added_domain,
    async_track_state_change_event,
    async_track_state_removed_domain,
)

from .display_state import DisplayState, ExpressionCoordinator
from .music_display_rendering import (
    build_music_paused_command,
    build_music_playing_command,
)

_LOGGER = logging.getLogger(__name__)
_MPD_SERVER_PLATFORM = "mpd_server"


class MusicDisplayObserver:
    """Observe HA state only and maintain the persistent music display intent."""

    def __init__(
        self,
        hass: HomeAssistant,
        display: ExpressionCoordinator,
        *,
        denon_entity_id: str = DENON_ENTITY_ID,
    ) -> None:
        self._hass = hass
        self._display = display
        self._denon_entity_id = denon_entity_id
        self._mpd_entity_id: str | None = None
        self._mpd_unsubscribe: Callable[[], None] | None = None
        self._unsubscribes: list[Callable[[], None]] = []
        self._started = False

    async def async_start(self) -> None:
        """Start event-driven observation and establish the current baseline."""
        if self._started:
            return
        self._started = True
        self._unsubscribes = [
            async_track_state_change_event(
                self._hass, self._denon_entity_id, self._async_denon_changed
            ),
            async_track_state_added_domain(
                self._hass, media_player.DOMAIN, self._async_mpd_lifecycle_changed
            ),
            async_track_state_removed_domain(
                self._hass, media_player.DOMAIN, self._async_mpd_lifecycle_changed
            ),
            self._hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED,
                self._async_registry_changed,
            ),
        ]
        await self._async_rediscover_and_reconcile()

    async def async_close(self) -> None:
        """Stop all observation and remove the persistent music intent."""
        if not self._started:
            await self._display.async_clear_intent(DisplayState.MUSIC_PLAYBACK)
            return
        self._started = False
        if self._mpd_unsubscribe is not None:
            self._mpd_unsubscribe()
            self._mpd_unsubscribe = None
        self._mpd_entity_id = None
        for unsubscribe in self._unsubscribes:
            unsubscribe()
        self._unsubscribes.clear()
        await self._display.async_clear_intent(DisplayState.MUSIC_PLAYBACK)

    async def _async_denon_changed(self, _event: Event) -> None:
        await self._async_guarded_reconcile("Denon state event")

    async def _async_mpd_changed(self, _event: Event) -> None:
        await self._async_guarded_reconcile("MPD state event")

    async def _async_mpd_lifecycle_changed(self, _event: Event) -> None:
        await self._async_guarded_rediscover("media_player lifecycle event")

    async def _async_registry_changed(self, _event: Event) -> None:
        await self._async_guarded_rediscover("entity registry event")

    async def _async_guarded_reconcile(self, reason: str) -> None:
        if not self._started:
            return
        try:
            await self._async_reconcile()
        except Exception:
            _LOGGER.warning("Music display reconcile failed after %s", reason, exc_info=True)

    async def _async_guarded_rediscover(self, reason: str) -> None:
        if not self._started:
            return
        try:
            await self._async_rediscover_and_reconcile()
        except Exception:
            _LOGGER.warning("Music display discovery failed after %s", reason, exc_info=True)

    def _discover_unique_mpd_entity(self) -> str | None:
        registry = er.async_get(self._hass)
        candidates = [
            entry.entity_id
            for entry in registry.entities.values()
            if entry.domain == media_player.DOMAIN
            and entry.platform == _MPD_SERVER_PLATFORM
            and self._hass.states.get(entry.entity_id) is not None
        ]
        return candidates[0] if len(candidates) == 1 else None

    async def _async_rediscover_and_reconcile(self) -> None:
        candidate = self._discover_unique_mpd_entity()
        if candidate != self._mpd_entity_id:
            if self._mpd_unsubscribe is not None:
                self._mpd_unsubscribe()
                self._mpd_unsubscribe = None
            self._mpd_entity_id = candidate
            if candidate is not None:
                self._mpd_unsubscribe = async_track_state_change_event(
                    self._hass, candidate, self._async_mpd_changed
                )
        await self._async_reconcile()

    async def _async_reconcile(self) -> None:
        command = None
        receiver = self._hass.states.get(self._denon_entity_id)
        if (
            receiver is not None
            and receiver.state == STATE_ON
            and receiver.attributes.get(ATTR_INPUT_SOURCE) == DENON_MUSIC_SOURCE
            and self._mpd_entity_id is not None
        ):
            mpd_state = self._hass.states.get(self._mpd_entity_id)
            if mpd_state is not None:
                if mpd_state.state == "playing":
                    command = build_music_playing_command(segment=None)
                elif mpd_state.state == "paused":
                    command = build_music_paused_command(segment=None)

        if command is None:
            await self._display.async_clear_intent(DisplayState.MUSIC_PLAYBACK)
        else:
            await self._display.async_set_intent(DisplayState.MUSIC_PLAYBACK, command)
