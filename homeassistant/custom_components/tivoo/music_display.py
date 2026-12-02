"""Passive projection of global MPD and Denon state onto the Tivoo display."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from numbers import Real

from custom_components.mpd_server.receiver import DENON_ENTITY_ID, DENON_MUSIC_SOURCE
from homeassistant.components import media_player
from homeassistant.components.media_player import (
    ATTR_INPUT_SOURCE,
    ATTR_MEDIA_ALBUM_NAME,
    ATTR_MEDIA_ARTIST,
    ATTR_MEDIA_DURATION,
    ATTR_MEDIA_POSITION,
    ATTR_MEDIA_POSITION_UPDATED_AT,
    ATTR_MEDIA_TITLE,
)
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_track_state_added_domain,
    async_track_state_change_event,
    async_track_state_removed_domain,
)
from homeassistant.util import dt as dt_util

from .display_state import DisplayState, ExpressionCoordinator
from .music_display_rendering import (
    build_music_paused_command,
    build_music_playing_command,
    build_receiver_volume_command,
    build_track_announcement_command,
)

_LOGGER = logging.getLogger(__name__)
_MPD_SERVER_PLATFORM = "mpd_server"
RECEIVER_VOLUME_TTL_SECONDS = 1.5


@dataclass(frozen=True, slots=True)
class _ProgressSnapshot:
    duration: float
    position: float
    updated_at: datetime


def _progress_segment(position: float, duration: float) -> int:
    """Map one valid playback position to the fixed 0..16 display scale."""
    return max(0, min(16, math.floor(position / duration * 16)))


def _track_identity(
    state: State,
) -> tuple[str | None, str | None, str | None] | None:
    """Return the stable visible metadata used only for announcement dedupe."""
    title = state.attributes.get(ATTR_MEDIA_TITLE)
    if not isinstance(title, str) or not title.strip():
        return None

    def _optional_text(value: object) -> str | None:
        return value if isinstance(value, str) and value else None

    return (
        title,
        _optional_text(state.attributes.get(ATTR_MEDIA_ARTIST)),
        _optional_text(state.attributes.get(ATTR_MEDIA_ALBUM_NAME)),
    )


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _receiver_volume_level(state: State | None) -> float | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    level = _finite_number(state.attributes.get("volume_level"))
    if level is None or not 0.0 <= level <= 1.0:
        return None
    return level


def _progress_snapshot(state: State) -> _ProgressSnapshot | None:
    duration = _finite_number(state.attributes.get(ATTR_MEDIA_DURATION))
    position = _finite_number(state.attributes.get(ATTR_MEDIA_POSITION))
    updated_at = state.attributes.get(ATTR_MEDIA_POSITION_UPDATED_AT)
    if (
        duration is None
        or duration <= 0
        or position is None
        or not isinstance(updated_at, datetime)
        or updated_at.tzinfo is None
        or updated_at.utcoffset() is None
    ):
        return None
    return _ProgressSnapshot(duration=duration, position=position, updated_at=updated_at)


def _interpolated_position(snapshot: _ProgressSnapshot) -> float:
    elapsed = max(0.0, (dt_util.utcnow() - snapshot.updated_at).total_seconds())
    return max(0.0, min(snapshot.duration, snapshot.position + elapsed))


class MusicDisplayObserver:
    """Observe HA state only and maintain global music display intents."""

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

        self._progress_timer: asyncio.TimerHandle | None = None
        self._progress_snapshot: _ProgressSnapshot | None = None
        self._progress_revision = 0
        self._receiver_volume_baseline: float | None = None

        self._track_identity_value: tuple[str | None, str | None, str | None] | None = None
        self._track_baseline_required = True
        self._pending_track_announcement: (
            tuple[tuple[str | None, str | None, str | None], str] | None
        ) = None

    async def async_start(self) -> None:
        """Start event-driven observation and establish the current baseline."""
        if self._started:
            return
        self._started = True
        # Keep each unsubscribe as soon as registration succeeds, so a
        # later startup error can still be rolled back by async_close().
        self._unsubscribes.append(
            async_track_state_change_event(
                self._hass, self._denon_entity_id, self._async_denon_changed
            )
        )
        self._unsubscribes.append(
            async_track_state_added_domain(
                self._hass, media_player.DOMAIN, self._async_mpd_lifecycle_changed
            )
        )
        self._unsubscribes.append(
            async_track_state_removed_domain(
                self._hass, media_player.DOMAIN, self._async_mpd_lifecycle_changed
            )
        )
        self._unsubscribes.append(
            self._hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED,
                self._async_registry_changed,
            )
        )
        self._receiver_volume_baseline = _receiver_volume_level(
            self._hass.states.get(self._denon_entity_id)
        )
        await self._async_rediscover_and_reconcile()

    async def async_close(self) -> None:
        """Stop observation, local progress work, and all observer-owned intents."""
        self._cancel_progress_timer()
        self._require_track_baseline()
        self._receiver_volume_baseline = None
        if not self._started:
            await self._display.async_clear_intent(DisplayState.RECEIVER_VOLUME)
            await self._display.async_clear_intent(DisplayState.TRACK_ANNOUNCEMENT)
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
        await self._display.async_clear_intent(DisplayState.RECEIVER_VOLUME)
        await self._display.async_clear_intent(DisplayState.TRACK_ANNOUNCEMENT)
        await self._display.async_clear_intent(DisplayState.MUSIC_PLAYBACK)

    async def _async_denon_changed(self, _event: Event) -> None:
        await self._async_guarded_receiver_volume("Denon state event")
        await self._async_guarded_reconcile("Denon state event")

    async def _async_mpd_changed(self, _event: Event) -> None:
        await self._async_guarded_reconcile("MPD state event")

    async def _async_mpd_lifecycle_changed(self, _event: Event) -> None:
        await self._async_guarded_rediscover("media_player lifecycle event")

    async def _async_registry_changed(self, _event: Event) -> None:
        await self._async_guarded_rediscover("entity registry event")

    async def _async_guarded_receiver_volume(self, reason: str) -> None:
        if not self._started:
            return
        try:
            await self._async_update_receiver_volume(
                self._hass.states.get(self._denon_entity_id)
            )
        except Exception:
            _LOGGER.warning(
                "Receiver volume display update failed after %s", reason, exc_info=True
            )

    async def _async_update_receiver_volume(self, state: State | None) -> None:
        level = _receiver_volume_level(state)
        previous = self._receiver_volume_baseline
        self._receiver_volume_baseline = level
        if level is None or previous is None or level == previous:
            return
        percent = max(0, min(100, round(level * 100)))
        await self._display.async_set_intent(
            DisplayState.RECEIVER_VOLUME,
            build_receiver_volume_command(percent),
            ttl=RECEIVER_VOLUME_TTL_SECONDS,
        )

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
            self._cancel_progress_timer()
            self._require_track_baseline()
            if self._mpd_unsubscribe is not None:
                self._mpd_unsubscribe()
                self._mpd_unsubscribe = None
            self._mpd_entity_id = candidate
            if candidate is not None:
                self._mpd_unsubscribe = async_track_state_change_event(
                    self._hass, candidate, self._async_mpd_changed
                )
        await self._async_reconcile()

    def _cancel_progress_timer(self) -> None:
        self._progress_revision += 1
        if self._progress_timer is not None:
            self._progress_timer.cancel()
            self._progress_timer = None
        self._progress_snapshot = None

    def _require_track_baseline(self) -> None:
        self._track_identity_value = None
        self._track_baseline_required = True
        self._pending_track_announcement = None

    def _schedule_progress_timer(
        self,
        snapshot: _ProgressSnapshot,
        current_position: float,
        segment: int,
    ) -> None:
        self._progress_snapshot = snapshot
        if segment >= 16:
            return
        next_position = snapshot.duration * (segment + 1) / 16
        delay = max(0.001, next_position - current_position)
        revision = self._progress_revision
        self._progress_timer = asyncio.get_running_loop().call_later(
            delay,
            lambda: self._hass.async_create_task(
                self._async_progress_timer_fired(revision)
            ),
        )

    async def _async_progress_timer_fired(self, revision: int) -> None:
        """Advance only from the cached MPD snapshot; never read HA/network state."""
        if not self._started or revision != self._progress_revision:
            return
        snapshot = self._progress_snapshot
        if snapshot is None:
            return
        self._progress_timer = None
        current_position = _interpolated_position(snapshot)
        segment = _progress_segment(current_position, snapshot.duration)
        try:
            await self._display.async_set_intent(
                DisplayState.MUSIC_PLAYBACK,
                build_music_playing_command(segment),
            )
        except Exception:
            _LOGGER.warning("Music progress display update failed", exc_info=True)
            return
        if self._started and revision == self._progress_revision:
            self._schedule_progress_timer(snapshot, current_position, segment)

    async def _async_show_track_announcement(
        self, identity: tuple[str | None, str | None, str | None]
    ) -> None:
        title = identity[0]
        if title is None:
            return
        command, ttl = build_track_announcement_command(title)
        await self._display.async_set_intent(
            DisplayState.TRACK_ANNOUNCEMENT,
            command,
            ttl=ttl,
        )

    async def _async_update_track_state(
        self,
        mpd_state: State,
        *,
        receiver_path_active: bool,
    ) -> None:
        if mpd_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            self._require_track_baseline()
            await self._display.async_clear_intent(DisplayState.TRACK_ANNOUNCEMENT)
            return

        identity = _track_identity(mpd_state)
        if self._track_baseline_required:
            self._track_identity_value = identity
            self._track_baseline_required = identity is None
            self._pending_track_announcement = None
            return

        if identity is None:
            self._require_track_baseline()
            await self._display.async_clear_intent(DisplayState.TRACK_ANNOUNCEMENT)
            return

        if identity != self._track_identity_value:
            self._track_identity_value = identity
            self._pending_track_announcement = None
            await self._display.async_clear_intent(DisplayState.TRACK_ANNOUNCEMENT)
            if not receiver_path_active or self._display.active_generation is not None:
                return
            if mpd_state.state == "playing":
                await self._async_show_track_announcement(identity)
            elif mpd_state.state == "paused":
                self._pending_track_announcement = (identity, identity[0])
            return

        if not receiver_path_active:
            self._pending_track_announcement = None
            await self._display.async_clear_intent(DisplayState.TRACK_ANNOUNCEMENT)
            return

        pending = self._pending_track_announcement
        if (
            pending is not None
            and pending[0] == identity
            and mpd_state.state == "playing"
        ):
            self._pending_track_announcement = None
            if self._display.active_generation is None:
                await self._async_show_track_announcement(identity)

    async def _async_reconcile(self) -> None:
        self._cancel_progress_timer()

        receiver = self._hass.states.get(self._denon_entity_id)
        receiver_path_active = (
            receiver is not None
            and receiver.state == STATE_ON
            and receiver.attributes.get(ATTR_INPUT_SOURCE) == DENON_MUSIC_SOURCE
        )

        mpd_state = (
            self._hass.states.get(self._mpd_entity_id)
            if self._mpd_entity_id is not None
            else None
        )
        if mpd_state is not None:
            await self._async_update_track_state(
                mpd_state,
                receiver_path_active=receiver_path_active,
            )
        elif self._mpd_entity_id is None:
            self._require_track_baseline()
            await self._display.async_clear_intent(DisplayState.TRACK_ANNOUNCEMENT)

        if not receiver_path_active or mpd_state is None:
            await self._display.async_clear_intent(DisplayState.MUSIC_PLAYBACK)
            return

        if mpd_state.state == "playing":
            snapshot = _progress_snapshot(mpd_state)
            segment = None
            current_position = None
            if snapshot is not None:
                current_position = _interpolated_position(snapshot)
                segment = _progress_segment(current_position, snapshot.duration)
            await self._display.async_set_intent(
                DisplayState.MUSIC_PLAYBACK,
                build_music_playing_command(segment),
            )
            if snapshot is not None and current_position is not None:
                self._schedule_progress_timer(snapshot, current_position, segment)
            return

        if mpd_state.state == "paused":
            snapshot = _progress_snapshot(mpd_state)
            segment = (
                None
                if snapshot is None
                else _progress_segment(snapshot.position, snapshot.duration)
            )
            await self._display.async_set_intent(
                DisplayState.MUSIC_PLAYBACK,
                build_music_paused_command(segment),
            )
            return

        await self._display.async_clear_intent(DisplayState.MUSIC_PLAYBACK)
        if mpd_state.state not in ("playing", "paused"):
            await self._display.async_clear_intent(DisplayState.TRACK_ANNOUNCEMENT)
