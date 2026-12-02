"""B3 tests for the standard MPD-Server media player entity."""

from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, ClassVar

import pytest
from custom_components.mpd_server.client import MPDServerError
from custom_components.mpd_server.const import DOMAIN
from homeassistant.components.media_player import (
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

TARGET_A = {"queue_item_id": "item-a", "token": "token-a"}
TARGET_A_NEW = {"queue_item_id": "item-a", "token": "token-a-new"}
TARGET_B = {"queue_item_id": "item-b", "token": "token-b"}


def _snapshot(
    playback_state: str = "PAUSED",
    *,
    target: dict[str, str] | None = TARGET_A,
    observed_at: str | None = "2026-11-29T10:00:00Z",
    volume_status: str = "AVAILABLE",
    volume_percent: int | None = 63,
) -> dict[str, Any]:
    return {
        "epoch": "epoch-a",
        "sequence": 7,
        "playback": {
            "song_id": "song-a",
            "state": playback_state,
            "playback_context_id": "context-a",
            "position_seconds": 10.0,
            "autoplay_enabled": True,
            "updated_at": "2026-11-29T09:59:59Z",
        },
        "current_song": {
            "song_id": "song-a",
            "title": "Song A",
            "artists": ["Artist One", "Artist Two"],
            "album": "Album A",
            "duration": 180.0,
        },
        "playback_observation": {
            "actual_state": playback_state.lower(),
            "control_target": deepcopy(target),
            "position_seconds": 37.5,
            "duration_seconds": 181.0,
            "observed_at": observed_at,
        },
        "hardware_volume": {
            "state": {
                "status": volume_status,
                "volume_percent": volume_percent,
                "stale": False,
            },
            "last_request": None,
        },
    }


class FakeCoordinator:
    def __init__(
        self,
        snapshot: dict[str, Any] | None,
        *,
        refresh_snapshots: list[dict[str, Any] | None] | None = None,
        available: bool = True,
    ) -> None:
        self.data = deepcopy(snapshot)
        self.last_update_success = available
        self._refresh_snapshots = deque(deepcopy(refresh_snapshots or []))
        self.refresh_calls = 0

    @property
    def snapshot(self) -> dict[str, Any] | None:
        return self.data

    async def async_refresh_authoritative(self) -> None:
        self.refresh_calls += 1
        if self._refresh_snapshots:
            self.data = self._refresh_snapshots.popleft()

    async def async_request_refresh(self) -> None:
        await self.async_refresh_authoritative()

    def async_add_listener(self, update_callback, context=None):
        del update_callback, context
        return lambda: None


class FakeGuard:
    def __init__(
        self,
        *,
        events: list[str] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.calls: list[Context | None] = []
        self.events = events
        self.error = error

    async def async_prepare(self, *, context: Context | None = None) -> None:
        self.calls.append(context)
        if self.events is not None:
            self.events.append("guard")
        if self.error is not None:
            raise self.error


class FakeClient:
    def __init__(self, *, events: list[str] | None = None) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.events = events
        self.resume_results: deque[object] = deque()
        self.seek_results: deque[object] = deque()

    @staticmethod
    def _resolve(results: deque[object]) -> object:
        result = results.popleft() if results else {}
        if isinstance(result, Exception):
            raise result
        return result

    async def async_resume(self, target: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("resume", deepcopy(target)))
        if self.events is not None:
            self.events.append("resume")
        return self._resolve(self.resume_results)  # type: ignore[return-value]

    async def async_seek(
        self, seconds: float, target: dict[str, Any]
    ) -> dict[str, Any] | None:
        self.calls.append(("seek", (seconds, deepcopy(target))))
        return self._resolve(self.seek_results)  # type: ignore[return-value]

    async def async_pause(self) -> dict[str, Any] | None:
        self.calls.append(("pause", None))
        return {}

    async def async_next(self) -> dict[str, Any] | None:
        self.calls.append(("next", None))
        if self.events is not None:
            self.events.append("next")
        return {}

    async def async_previous(self) -> dict[str, Any] | None:
        self.calls.append(("previous", None))
        if self.events is not None:
            self.events.append("previous")
        return {}

    async def async_set_hardware_volume(self, percent: int) -> dict[str, Any]:
        self.calls.append(("volume", percent))
        return {"volumePercent": percent}


def _entity(
    coordinator: FakeCoordinator,
    client: FakeClient | None = None,
    guard: FakeGuard | None = None,
):
    from custom_components.mpd_server.media_player import MPDServerMediaPlayer

    return MPDServerMediaPlayer(
        coordinator,
        client or FakeClient(),
        guard or FakeGuard(),
        entry_id="entry-1",
        name="Bedroom Music",
    )


@pytest.mark.parametrize(
    ("server_state", "ha_state"),
    [
        ("PLAYING", MediaPlayerState.PLAYING),
        ("PAUSED", MediaPlayerState.PAUSED),
        ("STOPPED", MediaPlayerState.IDLE),
    ],
)
def test_state_maps_authoritative_playback_state(
    server_state: str, ha_state: MediaPlayerState
) -> None:
    entity = _entity(FakeCoordinator(_snapshot(server_state)))

    assert entity.state is ha_state


def test_unreachable_coordinator_makes_entity_unavailable() -> None:
    entity = _entity(FakeCoordinator(_snapshot(), available=False))

    assert entity.available is False


def test_metadata_and_position_come_from_current_snapshot_and_observation() -> None:
    entity = _entity(FakeCoordinator(_snapshot()))

    assert entity.media_title == "Song A"
    assert entity.media_artist == "Artist One, Artist Two"
    assert entity.media_album_name == "Album A"
    assert entity.media_duration == 181.0
    assert entity.media_position == 37.5
    assert entity.media_position_updated_at == datetime(2026, 11, 29, 10, 0, tzinfo=UTC)


def test_missing_observed_at_does_not_fabricate_position_timestamp() -> None:
    entity = _entity(FakeCoordinator(_snapshot(observed_at=None)))

    assert entity.media_position == 37.5
    assert entity.media_position_updated_at is None


def test_hardware_volume_feature_is_only_exposed_when_available_with_percent() -> None:
    available = _entity(FakeCoordinator(_snapshot(volume_percent=63)))
    unavailable = _entity(
        FakeCoordinator(_snapshot(volume_status="UNAVAILABLE", volume_percent=None))
    )

    assert available.volume_level == 0.63
    assert available.supported_features & MediaPlayerEntityFeature.VOLUME_SET
    assert unavailable.volume_level is None
    assert not unavailable.supported_features & MediaPlayerEntityFeature.VOLUME_SET


async def test_media_play_prepares_receiver_before_playing_early_return() -> None:
    client = FakeClient()
    guard = FakeGuard()
    entity = _entity(FakeCoordinator(_snapshot("PLAYING")), client, guard)
    context = Context()
    entity.async_set_context(context)

    await entity.async_media_play()

    assert guard.calls == [context]
    assert client.calls == []


async def test_media_play_resumes_with_current_control_target() -> None:
    client = FakeClient()
    entity = _entity(FakeCoordinator(_snapshot("PAUSED")), client)

    await entity.async_media_play()

    assert client.calls == [("resume", TARGET_A)]


async def test_media_play_refreshes_once_when_target_missing_then_resumes() -> None:
    initial = _snapshot("PAUSED", target=None)
    refreshed = _snapshot("PAUSED", target=TARGET_A_NEW)
    coordinator = FakeCoordinator(initial, refresh_snapshots=[refreshed])
    client = FakeClient()
    entity = _entity(coordinator, client)

    await entity.async_media_play()

    assert coordinator.refresh_calls == 1
    assert client.calls == [("resume", TARGET_A_NEW)]


async def test_media_play_fails_when_target_still_missing_after_one_refresh() -> None:
    coordinator = FakeCoordinator(
        _snapshot("STOPPED", target=None),
        refresh_snapshots=[_snapshot("STOPPED", target=None)],
    )
    client = FakeClient()
    entity = _entity(coordinator, client)

    with pytest.raises(HomeAssistantError):
        await entity.async_media_play()

    assert coordinator.refresh_calls == 1
    assert client.calls == []


async def test_resume_conflict_retries_once_only_if_refreshed_state_is_paused() -> None:
    conflict = MPDServerError(
        409, "PLAYBACK_TARGET_CONFLICT", "stale target", {"actual": "item-a"}
    )
    coordinator = FakeCoordinator(
        _snapshot("PAUSED", target=TARGET_A),
        refresh_snapshots=[_snapshot("PAUSED", target=TARGET_A_NEW)],
    )
    client = FakeClient()
    client.resume_results.extend([conflict, {"ok": True}])
    entity = _entity(coordinator, client)

    await entity.async_media_play()

    assert coordinator.refresh_calls == 1
    assert client.calls == [
        ("resume", TARGET_A),
        ("resume", TARGET_A_NEW),
    ]


async def test_resume_conflict_does_not_repeat_when_refresh_is_already_playing() -> (
    None
):
    conflict = MPDServerError(409, "PLAYBACK_TARGET_CONFLICT", "stale target")
    coordinator = FakeCoordinator(
        _snapshot("PAUSED", target=TARGET_A),
        refresh_snapshots=[_snapshot("PLAYING", target=TARGET_A_NEW)],
    )
    client = FakeClient()
    client.resume_results.append(conflict)
    entity = _entity(coordinator, client)

    await entity.async_media_play()

    assert coordinator.refresh_calls == 1
    assert client.calls == [("resume", TARGET_A)]


async def test_seek_refreshes_once_when_target_missing_then_seeks() -> None:
    coordinator = FakeCoordinator(
        _snapshot("PLAYING", target=None),
        refresh_snapshots=[_snapshot("PLAYING", target=TARGET_A_NEW)],
    )
    client = FakeClient()
    entity = _entity(coordinator, client)

    await entity.async_media_seek(52.25)

    assert coordinator.refresh_calls == 1
    assert client.calls == [("seek", (52.25, TARGET_A_NEW))]


async def test_seek_fails_when_target_still_missing_after_one_refresh() -> None:
    coordinator = FakeCoordinator(
        _snapshot("PLAYING", target=None),
        refresh_snapshots=[_snapshot("PLAYING", target=None)],
    )
    client = FakeClient()
    entity = _entity(coordinator, client)

    with pytest.raises(HomeAssistantError):
        await entity.async_media_seek(52.25)

    assert coordinator.refresh_calls == 1
    assert client.calls == []


async def test_seek_conflict_retries_with_new_token_for_same_occurrence() -> None:
    conflict = MPDServerError(409, "PLAYBACK_TARGET_CONFLICT", "stale target")
    coordinator = FakeCoordinator(
        _snapshot("PLAYING", target=TARGET_A),
        refresh_snapshots=[_snapshot("PLAYING", target=TARGET_A_NEW)],
    )
    client = FakeClient()
    client.seek_results.extend([conflict, {"ok": True}])
    entity = _entity(coordinator, client)

    await entity.async_media_seek(52.25)

    assert coordinator.refresh_calls == 1
    assert client.calls == [
        ("seek", (52.25, TARGET_A)),
        ("seek", (52.25, TARGET_A_NEW)),
    ]


async def test_seek_conflict_never_applies_old_seek_to_new_queue_occurrence() -> None:
    conflict = MPDServerError(409, "PLAYBACK_TARGET_CONFLICT", "stale target")
    coordinator = FakeCoordinator(
        _snapshot("PLAYING", target=TARGET_A),
        refresh_snapshots=[_snapshot("PLAYING", target=TARGET_B)],
    )
    client = FakeClient()
    client.seek_results.append(conflict)
    entity = _entity(coordinator, client)

    with pytest.raises(HomeAssistantError):
        await entity.async_media_seek(52.25)

    assert coordinator.refresh_calls == 1
    assert client.calls == [("seek", (52.25, TARGET_A))]


async def test_next_and_previous_prepare_receiver_before_mpd_mutation() -> None:
    events: list[str] = []
    client = FakeClient(events=events)
    guard = FakeGuard(events=events)
    entity = _entity(FakeCoordinator(_snapshot("PLAYING")), client, guard)

    await entity.async_media_next_track()
    await entity.async_media_previous_track()

    assert events == ["guard", "next", "guard", "previous"]
    assert client.calls == [("next", None), ("previous", None)]


@pytest.mark.parametrize(
    "method_name", ["async_media_next_track", "async_media_previous_track"]
)
async def test_track_mutation_is_blocked_when_receiver_prepare_fails(
    method_name: str,
) -> None:
    client = FakeClient()
    guard = FakeGuard(error=HomeAssistantError("prepare failed"))
    entity = _entity(FakeCoordinator(_snapshot("PLAYING")), client, guard)

    with pytest.raises(HomeAssistantError, match="prepare failed"):
        await getattr(entity, method_name)()

    assert client.calls == []


async def test_two_consecutive_next_actions_execute_two_mpd_mutations() -> None:
    events: list[str] = []
    client = FakeClient(events=events)
    guard = FakeGuard(events=events)
    entity = _entity(FakeCoordinator(_snapshot("PLAYING")), client, guard)

    await entity.async_media_next_track()
    await entity.async_media_next_track()

    assert events == ["guard", "next", "guard", "next"]
    assert client.calls == [("next", None), ("next", None)]


async def test_pause_seek_and_hardware_volume_do_not_prepare_receiver() -> None:
    coordinator = FakeCoordinator(
        _snapshot("PLAYING"),
        refresh_snapshots=[_snapshot("PLAYING", volume_percent=51)],
    )
    client = FakeClient()
    guard = FakeGuard()
    entity = _entity(coordinator, client, guard)

    await entity.async_media_pause()
    await entity.async_media_seek(12.5)
    await entity.async_set_volume_level(0.51)

    assert guard.calls == []
    assert client.calls == [
        ("pause", None),
        ("seek", (12.5, TARGET_A)),
        ("volume", 51),
    ]


async def test_volume_rounds_to_percent_and_display_uses_server_readback() -> None:
    coordinator = FakeCoordinator(
        _snapshot(volume_percent=63),
        refresh_snapshots=[_snapshot(volume_percent=47)],
    )
    client = FakeClient()
    entity = _entity(coordinator, client)

    await entity.async_set_volume_level(0.51)

    assert client.calls == [("volume", 51)]
    assert coordinator.refresh_calls == 1
    assert entity.volume_level == 0.47


@pytest.mark.parametrize(
    ("level", "percent"),
    [
        (0.005, 1),
        (0.145, 15),
        (0.505, 51),
        (0.995, 100),
    ],
)
async def test_volume_half_percent_uses_decimal_half_up_rounding(
    level: float, percent: int
) -> None:
    coordinator = FakeCoordinator(
        _snapshot(volume_percent=50),
        refresh_snapshots=[_snapshot(volume_percent=percent)],
    )
    client = FakeClient()
    entity = _entity(coordinator, client)

    await entity.async_set_volume_level(level)

    assert client.calls == [("volume", percent)]


async def test_config_entry_load_creates_and_unloads_media_player(
    hass, enable_custom_integrations, monkeypatch
) -> None:
    class RuntimeClient:
        instances: ClassVar[list[RuntimeClient]] = []

        def __init__(self, session, host: str, port: int) -> None:
            del session
            self.host = host
            self.port = port
            self.cancelled = asyncio.Event()
            self.instances.append(self)

        async def async_get_state(self) -> dict[str, Any]:
            return _snapshot("PAUSED")

        async def async_realtime_messages(self):
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled.set()
            if False:
                yield {}

    monkeypatch.setattr("custom_components.mpd_server.MPDServerClient", RuntimeClient)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom Music",
        data={"host": "mpd.local", "port": 8000, "name": "Bedroom Music"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get("media_player.bedroom_music")
    assert state is not None
    assert state.state == MediaPlayerState.PAUSED
    assert state.attributes["media_title"] == "Song A"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert RuntimeClient.instances[0].cancelled.is_set()
