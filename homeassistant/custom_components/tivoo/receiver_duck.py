"""Independent Denon receiver-volume duck ownership."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from numbers import Real

from custom_components.mpd_server.receiver import DENON_ENTITY_ID
from homeassistant.components import media_player
from homeassistant.const import ATTR_ENTITY_ID, STATE_ON
from homeassistant.core import Context, HomeAssistant, State, callback
from homeassistant.helpers.event import async_track_state_change_event

_LOGGER = logging.getLogger(__name__)

RECEIVER_DUCK_VOLUME = 0.38
DUCK_VOLUME_EPSILON = 1e-4


@dataclass(frozen=True, slots=True)
class _PendingVolumeWrite:
    """One bounded own-write marker reserved for state reconciliation."""

    context_id: str
    target_volume: float


def _receiver_volume(state: State | None) -> float | None:
    """Return a trustworthy on-state receiver volume, otherwise None."""
    if state is None or state.state != STATE_ON:
        return None
    value = state.attributes.get("volume_level")
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    volume = float(value)
    if not math.isfinite(volume) or not 0.0 <= volume <= 1.0:
        return None
    return volume


class ReceiverVolumeDuck:
    """Own one voice-session volume cap without controlling receiver power."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        entity_id: str = DENON_ENTITY_ID,
        duck_volume: float = RECEIVER_DUCK_VOLUME,
    ) -> None:
        self._hass = hass
        self._entity_id = entity_id
        self._duck_volume = duck_volume
        self._lock = asyncio.Lock()
        self._unsubscribe: Callable[[], None] | None = None
        self._started = False

        self._owner_id: str | None = None
        self._restore_volume: float | None = None
        self._ducked = False
        self._pending_write: _PendingVolumeWrite | None = None

    async def async_start(self) -> None:
        """Start the single Denon state listener used for delayed first duck."""
        async with self._lock:
            if self._started:
                return
            self._unsubscribe = async_track_state_change_event(
                self._hass, self._entity_id, self._state_changed
            )
            self._started = True

    async def async_begin(self, owner_id: str) -> None:
        """Acquire or transfer session ownership and apply the first cap."""
        async with self._lock:
            if self._owner_id is not None:
                self._owner_id = owner_id
                return

            self._owner_id = owner_id
            self._restore_volume = None
            self._ducked = False
            self._pending_write = None

            volume = _receiver_volume(self._hass.states.get(self._entity_id))
            if volume is None:
                return
            self._restore_volume = volume
            if volume > self._duck_volume:
                self._ducked = await self._async_set_volume_locked(self._duck_volume)

    async def async_finish(self, owner_id: str) -> None:
        """Release only the matching owner and perform at most one restore."""
        async with self._lock:
            if self._owner_id != owner_id:
                return
            await self._async_release_locked()

    async def async_close(self) -> None:
        """Release owned duck state and stop observing receiver state."""
        async with self._lock:
            if self._owner_id is not None:
                await self._async_release_locked()
            if self._unsubscribe is not None:
                self._unsubscribe()
                self._unsubscribe = None
            self._started = False
            self._pending_write = None

    @callback
    def _state_changed(self, _event) -> None:
        """Schedule bounded async state handling without blocking the callback."""
        self._hass.async_create_task(self._async_handle_state_change())

    async def _async_handle_state_change(self) -> None:
        async with self._lock:
            if self._owner_id is None or self._restore_volume is not None:
                return

            volume = _receiver_volume(self._hass.states.get(self._entity_id))
            if volume is None:
                return
            self._restore_volume = volume
            if volume > self._duck_volume:
                self._ducked = await self._async_set_volume_locked(self._duck_volume)

    async def _async_release_locked(self) -> None:
        restore_volume = self._restore_volume
        should_restore = (
            self._ducked
            and restore_volume is not None
            and _receiver_volume(self._hass.states.get(self._entity_id)) is not None
        )
        if should_restore:
            await self._async_set_volume_locked(restore_volume)

        self._owner_id = None
        self._restore_volume = None
        self._ducked = False
        self._pending_write = None

    async def _async_set_volume_locked(self, target_volume: float) -> bool:
        context = Context()
        self._pending_write = _PendingVolumeWrite(context.id, target_volume)
        try:
            await self._hass.services.async_call(
                media_player.DOMAIN,
                "volume_set",
                {
                    ATTR_ENTITY_ID: self._entity_id,
                    "volume_level": target_volume,
                },
                blocking=True,
                context=context,
            )
        except Exception:
            self._pending_write = None
            _LOGGER.warning(
                "Receiver volume duck write failed for %s",
                self._entity_id,
                exc_info=True,
            )
            return False
        return True
