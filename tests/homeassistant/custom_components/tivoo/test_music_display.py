import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from custom_components.mpd_server.receiver import DENON_ENTITY_ID, DENON_MUSIC_SOURCE
from custom_components.tivoo.commands import TivooCommand
from custom_components.tivoo.display_state import DisplayState, ExpressionCoordinator
from custom_components.tivoo.music_display import MusicDisplayObserver
from custom_components.tivoo.music_display_rendering import (
    build_receiver_volume_command,
)
from homeassistant.components import media_player
from homeassistant.components.media_player import (
    ATTR_INPUT_SOURCE,
    ATTR_MEDIA_ALBUM_NAME,
    ATTR_MEDIA_ARTIST,
    ATTR_MEDIA_DURATION,
    ATTR_MEDIA_POSITION,
    ATTR_MEDIA_POSITION_UPDATED_AT,
    ATTR_MEDIA_TITLE,
    ATTR_SOUND_MODE,
)
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


class RecordingDisplay:
    def __init__(self) -> None:
        self.intents = {}
        self.active_generation = None
        self.set_calls = []

    async def async_set_intent(self, state, command, **kwargs) -> None:
        self.intents[state] = command
        self.set_calls.append((state, command, kwargs))

    async def async_clear_intent(self, state, **_kwargs) -> None:
        self.intents.pop(state, None)


class RecordingAdapter:
    def __init__(self) -> None:
        self.commands = []

    async def async_execute(self, command) -> None:
        self.commands.append(command)


def _add_mpd_registry_entry(hass, unique_id: str):
    return er.async_get(hass).async_get_or_create(
        media_player.DOMAIN, "mpd_server", unique_id
    )


def _add_mpd_player(
    hass, unique_id: str, state: str = "playing", attributes: dict | None = None
) -> str:
    entry = _add_mpd_registry_entry(hass, unique_id)
    hass.states.async_set(entry.entity_id, state, attributes or {})
    return entry.entity_id


def _set_denon(hass, state: str, source: str | None, sound_mode: str = "DIRECT"):
    attributes = {ATTR_SOUND_MODE: sound_mode}
    if source is not None:
        attributes[ATTR_INPUT_SOURCE] = source
    hass.states.async_set(DENON_ENTITY_ID, state, attributes)


def _music_command(display: RecordingDisplay):
    return display.intents.get(DisplayState.MUSIC_PLAYBACK)


def _track_notice_count(display: RecordingDisplay) -> int:
    return sum(
        1 for state, _command, _kwargs in display.set_calls
        if state is DisplayState.TRACK_ANNOUNCEMENT
    )


def _receiver_volume_calls(display: RecordingDisplay):
    return [
        (command, kwargs)
        for state, command, kwargs in display.set_calls
        if state is DisplayState.RECEIVER_VOLUME
    ]


_MISSING = object()


def _set_denon_volume(
    hass,
    level=_MISSING,
    *,
    state: str = STATE_ON,
    source: str | None = DENON_MUSIC_SOURCE,
    sound_mode: str = "DIRECT",
    muted=_MISSING,
):
    attributes = {ATTR_SOUND_MODE: sound_mode}
    if source is not None:
        attributes[ATTR_INPUT_SOURCE] = source
    if level is not _MISSING:
        attributes["volume_level"] = level
    if muted is not _MISSING:
        attributes["is_volume_muted"] = muted
    hass.states.async_set(DENON_ENTITY_ID, state, attributes)


def _progress_row(command):
    return command.data["frames"][0][-1]


def _progress_fill(command) -> int:
    return sum(pixel == (222, 118, 34) for pixel in _progress_row(command))


def _track_attrs(
    title: str | None,
    *,
    artist: str | None = "artist",
    album: str | None = "album",
    duration=100.0,
    position=0.0,
    updated_at=None,
):
    attrs = {
        ATTR_MEDIA_DURATION: duration,
        ATTR_MEDIA_POSITION: position,
        ATTR_MEDIA_POSITION_UPDATED_AT: updated_at,
    }
    if title is not None:
        attrs[ATTR_MEDIA_TITLE] = title
    if artist is not None:
        attrs[ATTR_MEDIA_ARTIST] = artist
    if album is not None:
        attrs[ATTR_MEDIA_ALBUM_NAME] = album
    return attrs


def _set_mpd_snapshot(hass, entity_id: str, state: str, **attrs) -> None:
    hass.states.async_set(entity_id, state, attrs)


@pytest.mark.parametrize(
    ("mpd_state", "denon_state", "source", "expected_name"),
    [
        ("playing", STATE_ON, DENON_MUSIC_SOURCE, "play_animation"),
        ("paused", STATE_ON, DENON_MUSIC_SOURCE, "show_image"),
        ("playing", STATE_OFF, DENON_MUSIC_SOURCE, None),
        ("playing", STATE_ON, "TV Audio", None),
        ("playing", STATE_UNAVAILABLE, DENON_MUSIC_SOURCE, None),
        ("playing", STATE_UNKNOWN, DENON_MUSIC_SOURCE, None),
        ("playing", STATE_ON, None, None),
        ("idle", STATE_ON, DENON_MUSIC_SOURCE, None),
        (STATE_UNAVAILABLE, STATE_ON, DENON_MUSIC_SOURCE, None),
        (STATE_UNKNOWN, STATE_ON, DENON_MUSIC_SOURCE, None),
        ("buffering", STATE_ON, DENON_MUSIC_SOURCE, None),
    ],
)
async def test_joint_state_only_projects_real_receiver_music_path(
    hass, mpd_state, denon_state, source, expected_name
):
    _add_mpd_player(hass, "one", mpd_state)
    _set_denon(hass, denon_state, source)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)

    await observer.async_start()

    command = _music_command(display)
    assert (None if command is None else command.name) == expected_name
    await observer.async_close()


async def test_denon_state_changes_reconcile_existing_mpd_without_sound_mode_gate(hass):
    _add_mpd_player(hass, "one", "playing")
    _set_denon(hass, STATE_ON, "TV Audio")
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()
    assert _music_command(display) is None

    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE, "STEREO")
    await hass.async_block_till_done()
    assert _music_command(display).name == "play_animation"

    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE, "DIRECT")
    await hass.async_block_till_done()
    assert _music_command(display).name == "play_animation"

    _set_denon(hass, STATE_ON, "TV Audio", "DIRECT")
    await hass.async_block_till_done()
    assert _music_command(display) is None
    await observer.async_close()


async def test_denon_power_on_projects_existing_paused_state(hass):
    _add_mpd_player(hass, "one", "paused")
    _set_denon(hass, STATE_OFF, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()
    assert _music_command(display) is None

    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    await hass.async_block_till_done()
    assert _music_command(display).name == "show_image"
    await observer.async_close()


@pytest.mark.parametrize(
    ("mpd_state", "expected_name"),
    [("playing", "play_animation"), ("paused", "show_image")],
)
async def test_start_uses_unique_existing_mpd_snapshot_without_announcement(
    hass, mpd_state, expected_name
):
    _add_mpd_player(hass, "one", mpd_state)
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)

    await observer.async_start()

    assert set(display.intents) == {DisplayState.MUSIC_PLAYBACK}
    assert _music_command(display).name == expected_name
    await observer.async_close()


async def test_missing_denon_fails_closed_without_service_call(hass):
    _add_mpd_player(hass, "one", "playing")
    service_calls = []
    unsubscribe = hass.bus.async_listen(EVENT_CALL_SERVICE, service_calls.append)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)

    await observer.async_start()
    await hass.async_block_till_done()

    assert _music_command(display) is None
    assert service_calls == []
    unsubscribe()
    await observer.async_close()


async def test_event_driven_late_binding_tracks_unique_candidate_lifecycle(hass):
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()
    assert _music_command(display) is None

    first = _add_mpd_registry_entry(hass, "one")
    await hass.async_block_till_done()
    assert _music_command(display) is None

    hass.states.async_set(first.entity_id, "playing")
    await hass.async_block_till_done()
    assert _music_command(display).name == "play_animation"

    er.async_get(hass).async_remove(first.entity_id)
    await hass.async_block_till_done()
    assert _music_command(display) is None

    first = _add_mpd_registry_entry(hass, "one")
    hass.states.async_set(first.entity_id, "paused")
    await hass.async_block_till_done()
    assert _music_command(display).name == "show_image"

    second = _add_mpd_registry_entry(hass, "two")
    hass.states.async_set(second.entity_id, "playing")
    await hass.async_block_till_done()
    assert _music_command(display) is None

    hass.states.async_remove(second.entity_id)
    await hass.async_block_till_done()
    assert _music_command(display).name == "show_image"
    await observer.async_close()


async def test_bound_mpd_state_changes_reconcile_without_denon_event(hass):
    entity_id = _add_mpd_player(hass, "one", "playing")
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()
    assert _music_command(display).name == "play_animation"

    hass.states.async_set(entity_id, "paused")
    await hass.async_block_till_done()
    assert _music_command(display).name == "show_image"

    hass.states.async_set(entity_id, "idle")
    await hass.async_block_till_done()
    assert _music_command(display) is None

    hass.states.async_set(entity_id, "playing")
    await hass.async_block_till_done()
    assert _music_command(display).name == "play_animation"
    await observer.async_close()


async def test_bound_mpd_state_removal_clears_and_rebinds_on_state_return(hass):
    entity_id = _add_mpd_player(hass, "one", "playing")
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()
    assert _music_command(display).name == "play_animation"

    hass.states.async_remove(entity_id)
    await hass.async_block_till_done()
    assert _music_command(display) is None

    hass.states.async_set(entity_id, "paused")
    await hass.async_block_till_done()
    assert _music_command(display).name == "show_image"
    await observer.async_close()


async def test_close_unsubscribes_and_clears_music_intent(hass):
    entity_id = _add_mpd_player(hass, "one", "playing")
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()
    assert _music_command(display).name == "play_animation"

    await observer.async_close()
    assert _music_command(display) is None

    hass.states.async_set(entity_id, "paused")
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    await hass.async_block_till_done()
    assert _music_command(display) is None


@pytest.mark.parametrize(
    ("position", "duration", "expected"),
    [
        (0.0, 100.0, 0),
        (50.0, 100.0, 8),
        (100.0, 100.0, 16),
        (-10.0, 100.0, 0),
        (120.0, 100.0, 16),
    ],
)
def test_progress_segment_uses_sixteen_fixed_clamped_steps(position, duration, expected):
    from custom_components.tivoo.music_display import _progress_segment

    assert _progress_segment(position, duration) == expected


def test_track_identity_uses_only_title_artist_album():
    from custom_components.tivoo.music_display import _track_identity

    base = State(
        "media_player.mpd",
        "playing",
        _track_attrs(
            "Night",
            position=10.0,
            duration=100.0,
            updated_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        ),
    )
    observation_only = State(
        "media_player.mpd",
        "playing",
        _track_attrs(
            "Night",
            position=90.0,
            duration=999.0,
            updated_at=datetime(2026, 12, 1, 12, 5, tzinfo=UTC),
        ),
    )

    assert _track_identity(base) == ("Night", "artist", "album")
    assert _track_identity(observation_only) == _track_identity(base)
    assert _track_identity(State("media_player.mpd", "playing", {})) is None


async def test_playing_progress_interpolates_and_schedules_only_next_segment_boundary(
    hass, monkeypatch
):
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(dt_util, "utcnow", lambda: now)
    entity_id = _add_mpd_player(
        hass,
        "one",
        "playing",
        _track_attrs("A", position=50.0, updated_at=now),
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)

    await observer.async_start()

    assert _progress_fill(_music_command(display)) == 8
    assert observer._progress_timer is not None
    delay = observer._progress_timer.when() - asyncio.get_running_loop().time()
    assert delay == pytest.approx(6.25, abs=0.15)

    old_timer = observer._progress_timer
    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("A", position=25.0, updated_at=now)
    )
    await hass.async_block_till_done()
    assert old_timer.cancelled()
    assert observer._progress_timer is not None
    assert observer._progress_timer is not old_timer
    assert _progress_fill(_music_command(display)) == 4
    await observer.async_close()


async def test_progress_timer_callback_uses_cached_snapshot_without_ha_reads_or_services(
    hass, monkeypatch
):
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(dt_util, "utcnow", lambda: now)
    _add_mpd_player(
        hass,
        "one",
        "playing",
        _track_attrs("A", position=0.0, updated_at=now),
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    service_calls = []
    unsubscribe = hass.bus.async_listen(EVENT_CALL_SERVICE, service_calls.append)
    await observer.async_start()
    revision = observer._progress_revision
    observer._progress_timer.cancel()
    observer._progress_timer = None

    monkeypatch.setattr(dt_util, "utcnow", lambda: now + timedelta(seconds=6.3))
    with monkeypatch.context() as context:
        context.setattr(
            type(hass.states),
            "get",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("HA state read")),
        )
        await observer._async_progress_timer_fired(revision)

    assert _progress_fill(_music_command(display)) == 1
    assert service_calls == []
    unsubscribe()
    await observer.async_close()


@pytest.mark.parametrize("state", ["playing", "paused"])
@pytest.mark.parametrize(
    "invalid_attrs",
    [
        {ATTR_MEDIA_DURATION: None},
        {ATTR_MEDIA_DURATION: 0.0},
        {ATTR_MEDIA_POSITION: None},
        {ATTR_MEDIA_POSITION: "bad"},
        {ATTR_MEDIA_POSITION_UPDATED_AT: None},
        {ATTR_MEDIA_POSITION_UPDATED_AT: "bad"},
    ],
)
async def test_missing_progress_data_keeps_body_without_fabricating_zero_progress(
    hass, state, invalid_attrs
):
    now = datetime.now(UTC)
    attrs = _track_attrs("A", position=50.0, updated_at=now)
    attrs.update(invalid_attrs)
    _add_mpd_player(hass, "one", state, attrs)
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)

    await observer.async_start()

    assert _music_command(display) is not None
    assert _progress_row(_music_command(display)) == [(0, 0, 0)] * 16
    assert observer._progress_timer is None
    await observer.async_close()


async def test_paused_progress_is_authoritative_and_never_interpolates(hass, monkeypatch):
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(dt_util, "utcnow", lambda: now + timedelta(seconds=40))
    _add_mpd_player(
        hass,
        "one",
        "paused",
        _track_attrs("A", position=50.0, updated_at=now),
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)

    await observer.async_start()

    assert _progress_fill(_music_command(display)) == 8
    assert observer._progress_timer is None
    await observer.async_close()


@pytest.mark.parametrize(
    ("denon_state", "source", "mpd_state"),
    [
        (STATE_OFF, DENON_MUSIC_SOURCE, "playing"),
        (STATE_ON, "TV Audio", "playing"),
        (STATE_UNAVAILABLE, DENON_MUSIC_SOURCE, "playing"),
        (STATE_ON, DENON_MUSIC_SOURCE, "paused"),
        (STATE_ON, DENON_MUSIC_SOURCE, STATE_UNAVAILABLE),
    ],
)
async def test_progress_timer_is_absent_when_playing_path_is_not_fully_active(
    hass, denon_state, source, mpd_state
):
    now = datetime.now(UTC)
    _add_mpd_player(
        hass,
        "one",
        mpd_state,
        _track_attrs("A", position=10.0, updated_at=now),
    )
    _set_denon(hass, denon_state, source)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)

    await observer.async_start()

    assert observer._progress_timer is None
    await observer.async_close()


async def test_track_change_announces_once_but_observation_resume_and_source_return_do_not(
    hass
):
    now = datetime.now(UTC)
    entity_id = _add_mpd_player(
        hass, "one", "playing", _track_attrs("A", position=0.0, updated_at=now)
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()
    assert _track_notice_count(display) == 0

    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=0.0, updated_at=now)
    )
    await hass.async_block_till_done()
    assert _track_notice_count(display) == 1
    assert display.intents[DisplayState.TRACK_ANNOUNCEMENT].data["value"] == "正在播放：B"

    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=60.0, duration=200.0, updated_at=now)
    )
    await hass.async_block_till_done()
    _set_mpd_snapshot(
        hass, entity_id, "paused", **_track_attrs("B", position=60.0, duration=200.0, updated_at=now)
    )
    await hass.async_block_till_done()
    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=60.0, duration=200.0, updated_at=now)
    )
    await hass.async_block_till_done()
    _set_denon(hass, STATE_ON, "TV Audio")
    await hass.async_block_till_done()
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    await hass.async_block_till_done()

    assert _track_notice_count(display) == 1
    await observer.async_close()


async def test_paused_track_change_waits_until_same_track_starts_playing(hass):
    now = datetime.now(UTC)
    entity_id = _add_mpd_player(
        hass, "one", "paused", _track_attrs("A", position=0.0, updated_at=now)
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    _set_mpd_snapshot(
        hass, entity_id, "paused", **_track_attrs("B", position=0.0, updated_at=now)
    )
    await hass.async_block_till_done()
    assert _track_notice_count(display) == 0

    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=0.0, updated_at=now)
    )
    await hass.async_block_till_done()
    assert _track_notice_count(display) == 1

    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=5.0, updated_at=now)
    )
    await hass.async_block_till_done()
    assert _track_notice_count(display) == 1
    await observer.async_close()


async def test_track_change_while_receiver_path_inactive_is_not_replayed_later(hass):
    now = datetime.now(UTC)
    entity_id = _add_mpd_player(
        hass, "one", "playing", _track_attrs("A", position=0.0, updated_at=now)
    )
    _set_denon(hass, STATE_ON, "TV Audio")
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=0.0, updated_at=now)
    )
    await hass.async_block_till_done()
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    await hass.async_block_till_done()

    assert _track_notice_count(display) == 0
    await observer.async_close()


async def test_missing_title_never_creates_empty_track_announcement(hass):
    now = datetime.now(UTC)
    entity_id = _add_mpd_player(
        hass, "one", "playing", _track_attrs("A", position=0.0, updated_at=now)
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs(None, artist="new", album="new", position=0.0, updated_at=now)
    )
    await hass.async_block_till_done()

    assert _track_notice_count(display) == 0
    await observer.async_close()


async def test_rebind_uses_new_track_as_baseline_without_announcement(hass):
    now = datetime.now(UTC)
    first = _add_mpd_player(
        hass, "one", "playing", _track_attrs("A", position=0.0, updated_at=now)
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    hass.states.async_remove(first)
    await hass.async_block_till_done()
    hass.states.async_set(
        first, "playing", _track_attrs("B", position=0.0, updated_at=now)
    )
    await hass.async_block_till_done()

    assert _track_notice_count(display) == 0
    await observer.async_close()


async def test_active_voice_suppresses_track_notice_but_keeps_latest_music_snapshot(hass):
    now = datetime.now(UTC)
    entity_id = _add_mpd_player(
        hass, "one", "playing", _track_attrs("A", position=0.0, updated_at=now)
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    adapter = RecordingAdapter()
    display = ExpressionCoordinator(adapter)
    await display.async_start()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    display.begin_generation("voice")
    display.update_voice("voice", state=DisplayState.THINKING, preset="thinking")
    await asyncio.sleep(0)
    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=50.0, updated_at=now)
    )
    await hass.async_block_till_done()
    assert display.desired_state is DisplayState.THINKING

    await display.async_end_generation("voice")
    assert display.desired_state is DisplayState.MUSIC_PLAYBACK
    assert _progress_fill(display.desired_command) == 8
    await observer.async_close()
    await display.async_shutdown()


async def test_track_announcement_ttl_falls_back_to_latest_music_playback(
    hass, monkeypatch
):
    from custom_components.tivoo import music_display

    now = datetime.now(UTC)
    entity_id = _add_mpd_player(
        hass, "one", "playing", _track_attrs("A", position=0.0, updated_at=now)
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    monkeypatch.setattr(
        music_display,
        "build_track_announcement_command",
        lambda title: (
            TivooCommand(name="show_text", data={"value": f"正在播放：{title}"}),
            0.01,
        ),
    )
    adapter = RecordingAdapter()
    display = ExpressionCoordinator(adapter)
    await display.async_start()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=0.0, updated_at=now)
    )
    await hass.async_block_till_done()
    assert display.desired_state is DisplayState.TRACK_ANNOUNCEMENT

    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=50.0, updated_at=now)
    )
    await hass.async_block_till_done()
    await asyncio.sleep(0.03)

    assert display.desired_state is DisplayState.MUSIC_PLAYBACK
    assert _progress_fill(display.desired_command) == 8
    await observer.async_close()
    await display.async_shutdown()


async def test_close_cancels_progress_timer_and_clears_track_announcement(hass):
    now = datetime.now(UTC)
    entity_id = _add_mpd_player(
        hass, "one", "playing", _track_attrs("A", position=0.0, updated_at=now)
    )
    _set_denon(hass, STATE_ON, DENON_MUSIC_SOURCE)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()
    _set_mpd_snapshot(
        hass, entity_id, "playing", **_track_attrs("B", position=0.0, updated_at=now)
    )
    await hass.async_block_till_done()
    timer = observer._progress_timer
    assert timer is not None
    assert DisplayState.TRACK_ANNOUNCEMENT in display.intents

    await observer.async_close()

    assert timer.cancelled()
    assert DisplayState.MUSIC_PLAYBACK not in display.intents
    assert DisplayState.TRACK_ANNOUNCEMENT not in display.intents


async def test_receiver_volume_start_with_valid_level_only_establishes_baseline(hass):
    _set_denon_volume(hass, 0.45)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)

    await observer.async_start()

    assert _receiver_volume_calls(display) == []
    await observer.async_close()


@pytest.mark.parametrize(
    ("initial_state", "initial_level"),
    [
        (STATE_UNAVAILABLE, 0.45),
        (STATE_UNKNOWN, 0.45),
        (STATE_ON, _MISSING),
        (STATE_ON, None),
        (STATE_ON, True),
        (STATE_ON, "0.45"),
        (STATE_ON, -0.01),
        (STATE_ON, 1.01),
        (STATE_ON, float("nan")),
        (STATE_ON, float("inf")),
    ],
)
async def test_receiver_volume_invalid_or_unavailable_recovery_rebaselines_without_overlay(
    hass, initial_state, initial_level
):
    _set_denon_volume(hass, initial_level, state=initial_state)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()
    assert _receiver_volume_calls(display) == []

    _set_denon_volume(hass, 0.50, state=STATE_ON)
    await hass.async_block_till_done()
    assert _receiver_volume_calls(display) == []

    _set_denon_volume(hass, 0.55, state=STATE_ON)
    await hass.async_block_till_done()
    assert _receiver_volume_calls(display) == [
        (build_receiver_volume_command(55), {"ttl": 1.5})
    ]
    await observer.async_close()


async def test_receiver_volume_only_changes_on_different_valid_volume(hass):
    _set_denon_volume(hass, 0.45)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    _set_denon_volume(
        hass,
        0.45,
        state=STATE_OFF,
        source="TV Audio",
        sound_mode="STEREO",
        muted=True,
    )
    await hass.async_block_till_done()
    assert _receiver_volume_calls(display) == []

    _set_denon_volume(hass, 0.50, state=STATE_OFF, source="TV Audio", muted=False)
    await hass.async_block_till_done()
    assert _receiver_volume_calls(display) == [
        (build_receiver_volume_command(50), {"ttl": 1.5})
    ]
    await observer.async_close()


@pytest.mark.parametrize("mpd_state", ["idle", "paused", STATE_UNAVAILABLE])
async def test_receiver_volume_overlay_is_global_across_mpd_state_and_non_music_source(
    hass, mpd_state
):
    _add_mpd_player(hass, "one", mpd_state)
    _set_denon_volume(hass, 0.45, source="TV Audio")
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    _set_denon_volume(hass, 0.50, source="TV Audio")
    await hass.async_block_till_done()

    assert _receiver_volume_calls(display) == [
        (build_receiver_volume_command(50), {"ttl": 1.5})
    ]
    await observer.async_close()


async def test_receiver_volume_continuous_changes_replace_intent_and_restart_ttl(hass):
    _set_denon_volume(hass, 0.40)
    adapter = RecordingAdapter()
    display = ExpressionCoordinator(adapter)
    await display.async_start()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    try:
        _set_denon_volume(hass, 0.45)
        await hass.async_block_till_done()
        first = display._intents[DisplayState.RECEIVER_VOLUME]
        assert display.desired_command == build_receiver_volume_command(45)

        _set_denon_volume(hass, 0.50)
        await hass.async_block_till_done()
        second = display._intents[DisplayState.RECEIVER_VOLUME]

        assert first.expiry is not None and first.expiry.cancelled()
        assert second is not first
        assert second.expiry is not None
        assert second.expiry.when() - asyncio.get_running_loop().time() == pytest.approx(
            1.5, abs=0.15
        )
        assert display.desired_command == build_receiver_volume_command(50)
    finally:
        await observer.async_close()
        await display.async_shutdown()


async def test_receiver_volume_ttl_expires_while_voice_hides_it(hass, monkeypatch):
    from custom_components.tivoo import music_display

    monkeypatch.setattr(music_display, "RECEIVER_VOLUME_TTL_SECONDS", 0.02, raising=False)
    _set_denon_volume(hass, 0.45)
    adapter = RecordingAdapter()
    display = ExpressionCoordinator(adapter)
    await display.async_start()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    try:
        _set_denon_volume(hass, 0.50)
        await hass.async_block_till_done()
        assert display.desired_state is DisplayState.RECEIVER_VOLUME

        display.begin_generation("voice")
        display.update_voice("voice", state=DisplayState.THINKING, preset="thinking")
        await asyncio.sleep(0)
        assert display.desired_state is DisplayState.THINKING

        await asyncio.sleep(0.05)
        await display.async_end_generation("voice")
        assert DisplayState.RECEIVER_VOLUME not in display._intents
        assert display.desired_state is not DisplayState.RECEIVER_VOLUME
    finally:
        await observer.async_close()
        await display.async_shutdown()


async def test_receiver_volume_screen_off_updates_desired_without_waking_and_expiry_does_not_revive(
    hass, monkeypatch
):
    from custom_components.tivoo import music_display

    monkeypatch.setattr(music_display, "RECEIVER_VOLUME_TTL_SECONDS", 0.02, raising=False)
    _set_denon_volume(hass, 0.45)
    adapter = RecordingAdapter()
    display = ExpressionCoordinator(adapter)
    await display.async_start()
    await display.async_acquire_screen_off("night")
    before = list(adapter.commands)
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    try:
        _set_denon_volume(hass, 0.50)
        await hass.async_block_till_done()

        assert display.desired_state is DisplayState.RECEIVER_VOLUME
        assert adapter.commands == before
        assert not any(
            command.name == "set_screen_power" and command.data.get("value") is True
            for command in adapter.commands
        )

        await asyncio.sleep(0.05)
        assert DisplayState.RECEIVER_VOLUME not in display._intents
        await display.async_release_screen_off("night")
        assert build_receiver_volume_command(50) not in adapter.commands
    finally:
        await observer.async_close()
        await display.async_shutdown()


async def test_receiver_volume_intent_is_cleared_on_observer_close(hass):
    _set_denon_volume(hass, 0.45)
    display = RecordingDisplay()
    observer = MusicDisplayObserver(hass, display)
    await observer.async_start()

    _set_denon_volume(hass, 0.50)
    await hass.async_block_till_done()
    assert DisplayState.RECEIVER_VOLUME in display.intents

    await observer.async_close()
    assert DisplayState.RECEIVER_VOLUME not in display.intents
