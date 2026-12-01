"""Independent Denon receiver-volume duck ownership."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from numbers import Real
from typing import Literal

from custom_components.mpd_server.receiver import DENON_ENTITY_ID
from homeassistant.components import media_player
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Context, HomeAssistant, State, callback
from homeassistant.helpers.event import async_track_state_change_event

_LOGGER = logging.getLogger(__name__)

RECEIVER_DUCK_VOLUME = 0.38
DUCK_VOLUME_EPSILON = 1e-4

_WritePurpose = Literal["duck", "restore"]


@dataclass(frozen=True, slots=True)
class _PendingVolumeWrite:
    """One bounded own-write marker reserved for state reconciliation."""

    context_id: str
    target_volume: float
    purpose: _WritePurpose


@dataclass(frozen=True, slots=True)
class _PendingRestore:
    """One-shot restore intent retained only while this integration is loaded."""

    restore_volume: float
    duck_observed_volume: float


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


def _volume_changed(old_state: State | None, new_state: State | None) -> bool:
    """Return whether a usable receiver volume appeared or changed."""
    new_volume = _receiver_volume(new_state)
    if new_volume is None:
        return False
    old_volume = _receiver_volume(old_state)
    return old_volume is None or old_volume != new_volume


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
        self._duck_observed_volume: float | None = None
        self._pending_write: _PendingVolumeWrite | None = None
        self._pending_restore: _PendingRestore | None = None

    async def async_start(self) -> None:
        """Start the single Denon state listener used by Duck reconciliation."""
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

            self._pending_restore = None
            self._owner_id = owner_id
            self._restore_volume = None
            self._ducked = False
            self._duck_observed_volume = None
            self._pending_write = None

            volume = _receiver_volume(self._hass.states.get(self._entity_id))
            if volume is None:
                return
            self._restore_volume = volume
            if volume > self._duck_volume:
                self._ducked = await self._async_set_volume_locked(
                    self._duck_volume, purpose="duck"
                )

    async def async_finish(self, owner_id: str) -> None:
        """Release only the matching owner and perform at most one restore."""
        async with self._lock:
            if self._owner_id != owner_id:
                return
            await self._async_release_locked(allow_pending=True)

    async def async_close(self) -> None:
        """Restore once when safe, then discard all transient Duck ownership."""
        async with self._lock:
            if self._owner_id is not None:
                await self._async_release_locked(allow_pending=False)

            self._pending_restore = None
            if self._unsubscribe is not None:
                self._unsubscribe()
                self._unsubscribe = None
            self._started = False
            self._owner_id = None
            self._restore_volume = None
            self._ducked = False
            self._duck_observed_volume = None
            self._pending_write = None

    @callback
    def _state_changed(self, event) -> None:
        """Schedule bounded async state handling without blocking the callback."""
        self._hass.async_create_task(
            self._async_handle_state_change(
                event.data.get("old_state"),
                event.data.get("new_state"),
            )
        )

    async def _async_handle_state_change(
        self, old_state: State | None, new_state: State | None
    ) -> None:
        async with self._lock:
            if self._is_matching_own_write(new_state):
                return

            if self._owner_id is None:
                await self._async_handle_pending_restore_locked(new_state)
                return

            volume = _receiver_volume(new_state)
            if self._restore_volume is None:
                if volume is None:
                    return
                self._restore_volume = volume
                if volume > self._duck_volume:
                    self._ducked = await self._async_set_volume_locked(
                        self._duck_volume, purpose="duck"
                    )
                return

            if not _volume_changed(old_state, new_state):
                return

            if (
                self._ducked
                and self._duck_observed_volume is not None
                and _receiver_volume(old_state) is None
                and volume is not None
                and math.isclose(
                    volume,
                    self._duck_observed_volume,
                    abs_tol=DUCK_VOLUME_EPSILON,
                    rel_tol=0.0,
                )
            ):
                return

            if volume is None:
                return

            self._restore_volume = volume
            self._ducked = False
            self._duck_observed_volume = None
            self._pending_write = None
            if volume > self._duck_volume:
                self._ducked = await self._async_set_volume_locked(
                    self._duck_volume, purpose="duck"
                )

    def _is_matching_own_write(self, new_state: State | None) -> bool:
        pending = self._pending_write
        if pending is None or new_state is None:
            return False
        if new_state.context.id != pending.context_id:
            return False

        self._pending_write = None
        if pending.purpose == "duck":
            volume = _receiver_volume(new_state)
            if volume is not None:
                self._duck_observed_volume = volume
        return True

    async def _async_handle_pending_restore_locked(
        self, new_state: State | None
    ) -> None:
        pending = self._pending_restore
        if pending is None or new_state is None:
            return

        if new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        if new_state.state == STATE_OFF:
            self._pending_restore = None
            return
        if new_state.state != STATE_ON:
            self._pending_restore = None
            return

        current_volume = _receiver_volume(new_state)
        if current_volume is None:
            return

        self._pending_restore = None
        if not math.isclose(
            current_volume,
            pending.duck_observed_volume,
            abs_tol=DUCK_VOLUME_EPSILON,
            rel_tol=0.0,
        ):
            return
        if math.isclose(
            current_volume,
            pending.restore_volume,
            abs_tol=DUCK_VOLUME_EPSILON,
            rel_tol=0.0,
        ):
            return

        await self._async_set_volume_locked(
            pending.restore_volume, purpose="restore"
        )

    async def _async_release_locked(self, *, allow_pending: bool) -> None:
        restore_volume = self._restore_volume
        current_state = self._hass.states.get(self._entity_id)
        current_volume = _receiver_volume(current_state)
        attempted_restore = False

        if self._ducked and restore_volume is not None:
            if current_volume is not None:
                if not math.isclose(
                    current_volume,
                    restore_volume,
                    abs_tol=DUCK_VOLUME_EPSILON,
                    rel_tol=0.0,
                ):
                    attempted_restore = await self._async_set_volume_locked(
                        restore_volume, purpose="restore"
                    )
            elif (
                allow_pending
                and self._duck_observed_volume is not None
                and (
                    current_state is None
                    or current_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
                )
            ):
                self._pending_restore = _PendingRestore(
                    restore_volume=restore_volume,
                    duck_observed_volume=self._duck_observed_volume,
                )

        keep_pending_write = (
            attempted_restore
            and self._pending_write is not None
            and self._pending_write.purpose == "restore"
        )
        self._owner_id = None
        self._restore_volume = None
        self._ducked = False
        self._duck_observed_volume = None
        if not keep_pending_write:
            self._pending_write = None

    async def _async_set_volume_locked(
        self, target_volume: float, *, purpose: _WritePurpose
    ) -> bool:
        context = Context()
        pending = _PendingVolumeWrite(context.id, target_volume, purpose)
        self._pending_write = pending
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
            if self._pending_write == pending:
                self._pending_write = None
            _LOGGER.warning(
                "Receiver volume duck write failed for %s",
                self._entity_id,
                exc_info=True,
            )
            return False
        return True
