"""Standard Home Assistant media player for the authoritative MPD-Server."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .client import MPDServerClient, MPDServerError
from .const import DOMAIN
from .coordinator import MPDServerCoordinator
from .receiver import DenonPlaybackGuard

_BASE_FEATURES = (
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.SEEK
)
_TARGET_CONFLICT = "PLAYBACK_TARGET_CONFLICT"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the MPD-Server media player for one config entry."""
    runtime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            MPDServerMediaPlayer(
                runtime["coordinator"],
                runtime["client"],
                runtime["receiver_guard"],
                entry_id=entry.entry_id,
                name=runtime["name"],
            )
        ]
    )


class MPDServerMediaPlayer(
    CoordinatorEntity[MPDServerCoordinator],
    MediaPlayerEntity,
):
    """Expose MPD-Server authoritative playback through standard HA controls."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: MPDServerCoordinator,
        client: MPDServerClient,
        receiver_guard: DenonPlaybackGuard,
        *,
        entry_id: str,
        name: str,
    ) -> None:
        super().__init__(coordinator)
        self._client = client
        self._receiver_guard = receiver_guard
        self._attr_unique_id = entry_id
        self._attr_name = name

    @property
    def state(self) -> MediaPlayerState | None:
        """Map authoritative MPD-Server playback state to HA."""
        state = self._playback_state()
        if state == "PLAYING":
            return MediaPlayerState.PLAYING
        if state == "PAUSED":
            return MediaPlayerState.PAUSED
        if state == "STOPPED":
            return MediaPlayerState.IDLE
        return None

    @property
    def media_title(self) -> str | None:
        song = self._current_song()
        title = song.get("title") if song is not None else None
        return title if isinstance(title, str) else None

    @property
    def media_artist(self) -> str | None:
        song = self._current_song()
        artists = song.get("artists") if song is not None else None
        if not isinstance(artists, list):
            return None
        values = [artist for artist in artists if isinstance(artist, str) and artist]
        return ", ".join(values) if values else None

    @property
    def media_album_name(self) -> str | None:
        song = self._current_song()
        album = song.get("album") if song is not None else None
        return album if isinstance(album, str) else None

    @property
    def media_duration(self) -> float | None:
        observation = self._playback_observation()
        if observation is not None:
            duration = _number(observation.get("duration_seconds"))
            if duration is not None:
                return duration
        song = self._current_song()
        return _number(song.get("duration")) if song is not None else None

    @property
    def media_position(self) -> float | None:
        observation = self._playback_observation()
        return (
            _number(observation.get("position_seconds"))
            if observation is not None
            else None
        )

    @property
    def media_position_updated_at(self) -> datetime | None:
        observation = self._playback_observation()
        if observation is None:
            return None
        observed_at = observation.get("observed_at")
        if not isinstance(observed_at, str) or not observed_at:
            return None
        return dt_util.parse_datetime(observed_at)

    @property
    def volume_level(self) -> float | None:
        percent = self._hardware_volume_percent()
        return percent / 100 if percent is not None else None

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        features = _BASE_FEATURES
        if self._hardware_volume_percent() is not None:
            features |= MediaPlayerEntityFeature.VOLUME_SET
        return features

    async def async_media_play(self) -> None:
        """Resume the latest authoritative occurrence without guessing media."""
        await self._receiver_guard.async_prepare(context=self._context)
        if self._playback_state() == "PLAYING":
            return

        target = self._control_target()
        if target is None:
            await self.coordinator.async_refresh_authoritative()
            target = self._control_target()
            if target is None:
                raise HomeAssistantError(
                    "MPD-Server has no valid playback target to resume"
                )

        try:
            await self._client.async_resume(target)
            return
        except MPDServerError as err:
            if not _is_target_conflict(err):
                raise _as_home_assistant_error(err) from err

        await self.coordinator.async_refresh_authoritative()
        refreshed_state = self._playback_state()
        if refreshed_state == "PLAYING":
            return
        if refreshed_state != "PAUSED":
            raise HomeAssistantError(
                "MPD-Server playback target changed and can no longer be resumed"
            )

        refreshed_target = self._control_target()
        if refreshed_target is None:
            raise HomeAssistantError(
                "MPD-Server has no valid playback target after refresh"
            )
        try:
            await self._client.async_resume(refreshed_target)
        except MPDServerError as err:
            raise _as_home_assistant_error(err) from err

    async def async_media_pause(self) -> None:
        """Pause through MPD-Server."""
        try:
            await self._client.async_pause()
        except MPDServerError as err:
            raise _as_home_assistant_error(err) from err

    async def async_media_next_track(self) -> None:
        """Advance through MPD-Server."""
        await self._receiver_guard.async_prepare(context=self._context)
        try:
            await self._client.async_next()
        except MPDServerError as err:
            raise _as_home_assistant_error(err) from err

    async def async_media_previous_track(self) -> None:
        """Go back through MPD-Server."""
        await self._receiver_guard.async_prepare(context=self._context)
        try:
            await self._client.async_previous()
        except MPDServerError as err:
            raise _as_home_assistant_error(err) from err

    async def async_media_seek(self, position: float) -> None:
        """Seek only while the same authoritative queue occurrence is current."""
        target = self._control_target()
        if target is None:
            await self.coordinator.async_refresh_authoritative()
            target = self._control_target()
            if target is None:
                raise HomeAssistantError(
                    "MPD-Server has no valid playback target for seek"
                )

        occurrence_id = target["queue_item_id"]
        try:
            await self._client.async_seek(position, target)
            return
        except MPDServerError as err:
            if not _is_target_conflict(err):
                raise _as_home_assistant_error(err) from err

        await self.coordinator.async_refresh_authoritative()
        refreshed_target = self._control_target()
        if (
            refreshed_target is None
            or refreshed_target["queue_item_id"] != occurrence_id
        ):
            raise HomeAssistantError(
                "MPD-Server current track changed before seek could be applied"
            )

        try:
            await self._client.async_seek(position, refreshed_target)
        except MPDServerError as err:
            raise _as_home_assistant_error(err) from err

    async def async_set_volume_level(self, volume: float) -> None:
        """Set hardware volume, then read back authoritative server state."""
        if self._hardware_volume_percent() is None:
            raise HomeAssistantError("MPD-Server hardware volume is unavailable")

        level = max(0.0, min(1.0, float(volume)))
        percent = int(
            (Decimal(str(level)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )
        try:
            await self._client.async_set_hardware_volume(percent)
        except MPDServerError as err:
            raise _as_home_assistant_error(err) from err
        await self.coordinator.async_refresh_authoritative()

    def _snapshot(self) -> dict[str, Any] | None:
        snapshot = self.coordinator.snapshot
        return snapshot if isinstance(snapshot, dict) else None

    def _playback_state(self) -> str | None:
        snapshot = self._snapshot()
        playback = snapshot.get("playback") if snapshot is not None else None
        if not isinstance(playback, dict):
            return None
        state = playback.get("state")
        return state if isinstance(state, str) else None

    def _current_song(self) -> dict[str, Any] | None:
        snapshot = self._snapshot()
        song = snapshot.get("current_song") if snapshot is not None else None
        return song if isinstance(song, dict) else None

    def _playback_observation(self) -> dict[str, Any] | None:
        snapshot = self._snapshot()
        observation = (
            snapshot.get("playback_observation") if snapshot is not None else None
        )
        return observation if isinstance(observation, dict) else None

    def _control_target(self) -> dict[str, str] | None:
        observation = self._playback_observation()
        target = observation.get("control_target") if observation is not None else None
        if not isinstance(target, Mapping):
            return None
        queue_item_id = target.get("queue_item_id")
        token = target.get("token")
        if (
            not isinstance(queue_item_id, str)
            or not queue_item_id
            or not isinstance(token, str)
            or not token
        ):
            return None
        return {"queue_item_id": queue_item_id, "token": token}

    def _hardware_volume_percent(self) -> int | None:
        snapshot = self._snapshot()
        hardware_volume = (
            snapshot.get("hardware_volume") if snapshot is not None else None
        )
        if not isinstance(hardware_volume, dict):
            return None
        state = hardware_volume.get("state")
        if not isinstance(state, dict) or state.get("status") != "AVAILABLE":
            return None
        percent = state.get("volume_percent")
        if isinstance(percent, bool) or not isinstance(percent, int):
            return None
        return percent if 0 <= percent <= 100 else None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _is_target_conflict(err: MPDServerError) -> bool:
    return err.status == 409 and err.code == _TARGET_CONFLICT


def _as_home_assistant_error(err: MPDServerError) -> HomeAssistantError:
    return HomeAssistantError(err.message)
