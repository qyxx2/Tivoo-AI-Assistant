import pytest
from custom_components.mpd_server.receiver import DENON_ENTITY_ID, DENON_MUSIC_SOURCE
from custom_components.tivoo.display_state import DisplayState
from custom_components.tivoo.music_display import MusicDisplayObserver
from homeassistant.components import media_player
from homeassistant.components.media_player import ATTR_INPUT_SOURCE, ATTR_SOUND_MODE
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.helpers import entity_registry as er


class RecordingDisplay:
    def __init__(self) -> None:
        self.intents = {}

    async def async_set_intent(self, state, command, **_kwargs) -> None:
        self.intents[state] = command

    async def async_clear_intent(self, state, **_kwargs) -> None:
        self.intents.pop(state, None)


def _add_mpd_registry_entry(hass, unique_id: str):
    return er.async_get(hass).async_get_or_create(
        media_player.DOMAIN, "mpd_server", unique_id
    )


def _add_mpd_player(hass, unique_id: str, state: str = "playing") -> str:
    entry = _add_mpd_registry_entry(hass, unique_id)
    hass.states.async_set(entry.entity_id, state)
    return entry.entity_id


def _set_denon(hass, state: str, source: str | None, sound_mode: str = "DIRECT"):
    attributes = {ATTR_SOUND_MODE: sound_mode}
    if source is not None:
        attributes[ATTR_INPUT_SOURCE] = source
    hass.states.async_set(DENON_ENTITY_ID, state, attributes)


def _music_command(display: RecordingDisplay):
    return display.intents.get(DisplayState.MUSIC_PLAYBACK)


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
