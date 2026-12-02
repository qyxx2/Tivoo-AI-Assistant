"""Tests for the independent receiver-volume duck state machine."""

from __future__ import annotations

import math

import pytest
from custom_components.mpd_server.receiver import DENON_ENTITY_ID
from custom_components.tivoo.receiver_duck import ReceiverVolumeDuck
from homeassistant.components import media_player
from homeassistant.components.media_player import ATTR_INPUT_SOURCE, ATTR_SOUND_MODE
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError


def _set_denon(
    hass,
    state: str,
    *,
    volume: object = None,
    include_volume: bool = True,
    source: str = "TV AUDIO",
    sound_mode: str = "MOVIE",
    context: Context | None = None,
) -> None:
    attributes = {
        ATTR_INPUT_SOURCE: source,
        ATTR_SOUND_MODE: sound_mode,
    }
    if include_volume:
        attributes["volume_level"] = volume
    hass.states.async_set(DENON_ENTITY_ID, state, attributes, context=context)


def _register_volume_recorder(hass, calls: list) -> None:
    async def volume_set(call) -> None:
        calls.append((dict(call.data), call.context))

    hass.services.async_register(media_player.DOMAIN, "volume_set", volume_set)


@pytest.mark.parametrize(
    ("volume", "expected"),
    [
        (0.50, [0.38]),
        (0.38, []),
        (0.25, []),
    ],
)
async def test_begin_enforces_cap_without_raising_quiet_receiver(
    hass, volume: float, expected: list[float]
) -> None:
    _set_denon(
        hass,
        STATE_ON,
        volume=volume,
        source="GAME",
        sound_mode="DOLBY SURROUND",
    )
    calls = []
    _register_volume_recorder(hass, calls)

    duck = ReceiverVolumeDuck(hass)
    await duck.async_begin("owner-a")

    assert [call[0]["volume_level"] for call in calls] == expected
    assert all(call[0][ATTR_ENTITY_ID] == DENON_ENTITY_ID for call in calls)
    assert all(call[1] is not None for call in calls)


@pytest.mark.parametrize(
    ("state", "volume", "include_volume"),
    [
        (STATE_OFF, 0.70, True),
        (STATE_UNAVAILABLE, 0.70, True),
        (STATE_UNKNOWN, 0.70, True),
        (STATE_ON, None, False),
        (STATE_ON, None, True),
        (STATE_ON, True, True),
        (STATE_ON, -0.01, True),
        (STATE_ON, 1.01, True),
        (STATE_ON, math.nan, True),
        (STATE_ON, math.inf, True),
    ],
)
async def test_begin_fail_safe_noops_for_untrusted_receiver_state(
    hass, state: str, volume: object, include_volume: bool
) -> None:
    _set_denon(hass, state, volume=volume, include_volume=include_volume)
    calls = []
    _register_volume_recorder(hass, calls)

    duck = ReceiverVolumeDuck(hass)
    await duck.async_begin("owner-a")
    await duck.async_finish("owner-a")

    assert calls == []


async def test_begin_fail_safe_noops_when_receiver_entity_missing(hass) -> None:
    calls = []
    _register_volume_recorder(hass, calls)

    duck = ReceiverVolumeDuck(hass)
    await duck.async_begin("owner-a")
    await duck.async_finish("owner-a")

    assert calls == []


async def test_failed_duck_service_is_one_shot_and_creates_no_restore(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    attempts = []

    async def fail(call) -> None:
        attempts.append(dict(call.data))
        raise HomeAssistantError("receiver write failed")

    hass.services.async_register(media_player.DOMAIN, "volume_set", fail)
    duck = ReceiverVolumeDuck(hass)

    await duck.async_begin("owner-a")
    await duck.async_finish("owner-a")

    assert attempts == [
        {ATTR_ENTITY_ID: DENON_ENTITY_ID, "volume_level": 0.38}
    ]


async def test_delayed_on_captures_once_and_ignores_later_source_mode_events(hass) -> None:
    _set_denon(hass, STATE_OFF, volume=0.72)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    assert calls == []

    _set_denon(hass, STATE_ON, volume=0.55, source="TV AUDIO", sound_mode="MOVIE")
    await hass.async_block_till_done()
    assert [call[0]["volume_level"] for call in calls] == [0.38]

    _set_denon(hass, STATE_ON, volume=0.55, source="GAME", sound_mode="DIRECT")
    await hass.async_block_till_done()
    assert [call[0]["volume_level"] for call in calls] == [0.38]

    _set_denon(
        hass,
        STATE_ON,
        volume=0.38,
        source="GAME",
        sound_mode="STEREO",
        context=calls[0][1],
    )
    await hass.async_block_till_done()
    await duck.async_finish("owner-a")
    await duck.async_close()

    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.55]


async def test_successor_owner_takes_over_without_reduck_or_stale_restore(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)

    await duck.async_begin("owner-a")
    await duck.async_begin("owner-b")
    await duck.async_finish("owner-a")
    assert [call[0]["volume_level"] for call in calls] == [0.38]

    _set_denon(hass, STATE_ON, volume=0.38)
    await duck.async_finish("owner-b")
    await duck.async_finish("owner-b")

    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.50]


async def test_finish_without_active_owner_is_noop(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.80)
    calls = []
    _register_volume_recorder(hass, calls)

    duck = ReceiverVolumeDuck(hass)
    await duck.async_finish("nobody")

    assert calls == []

async def test_own_duck_and_restore_reports_do_not_become_external_intent(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    duck_context = calls[0][1]
    _set_denon(hass, STATE_ON, volume=0.38, context=duck_context)
    await hass.async_block_till_done()

    assert [call[0]["volume_level"] for call in calls] == [0.38]

    await duck.async_finish("owner-a")
    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.50]

    restore_context = calls[1][1]
    _set_denon(hass, STATE_ON, volume=0.50, context=restore_context)
    await hass.async_block_till_done()

    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.50]
    await duck.async_close()


async def test_external_volume_above_cap_becomes_latest_restore_and_reducks_once(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    _set_denon(hass, STATE_ON, volume=0.38, context=calls[0][1])
    await hass.async_block_till_done()

    _set_denon(hass, STATE_ON, volume=0.60, context=Context())
    await hass.async_block_till_done()
    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.38]

    _set_denon(hass, STATE_ON, volume=0.38, context=calls[1][1])
    await hass.async_block_till_done()
    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.38]

    await duck.async_finish("owner-a")
    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.38, 0.60]
    await duck.async_close()


async def test_external_volume_at_or_below_cap_is_kept_and_not_restored_upward(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    _set_denon(hass, STATE_ON, volume=0.38, context=calls[0][1])
    await hass.async_block_till_done()

    _set_denon(hass, STATE_ON, volume=0.20, context=Context())
    await hass.async_block_till_done()
    await duck.async_finish("owner-a")

    assert [call[0]["volume_level"] for call in calls] == [0.38]
    await duck.async_close()


async def test_service_success_without_duck_state_report_never_creates_pending_restore(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    assert [call[0]["volume_level"] for call in calls] == [0.38]

    _set_denon(hass, STATE_UNAVAILABLE, volume=0.50)
    await hass.async_block_till_done()
    await duck.async_finish("owner-a")

    _set_denon(hass, STATE_ON, volume=0.38)
    await hass.async_block_till_done()

    assert [call[0]["volume_level"] for call in calls] == [0.38]
    await duck.async_close()


async def test_pending_restore_uses_quantized_observed_duck_and_epsilon_match(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    _set_denon(hass, STATE_ON, volume=0.375, context=calls[0][1])
    await hass.async_block_till_done()

    _set_denon(hass, STATE_UNAVAILABLE, volume=0.375)
    await hass.async_block_till_done()
    await duck.async_finish("owner-a")

    _set_denon(hass, STATE_ON, volume=0.37505)
    await hass.async_block_till_done()
    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.50]

    _set_denon(hass, STATE_UNAVAILABLE, volume=0.37505)
    _set_denon(hass, STATE_ON, volume=0.375)
    await hass.async_block_till_done()
    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.50]
    await duck.async_close()


async def test_pending_restore_cancels_on_one_native_step_difference(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    _set_denon(hass, STATE_ON, volume=0.375, context=calls[0][1])
    await hass.async_block_till_done()
    _set_denon(hass, STATE_UNAVAILABLE, volume=0.375)
    await hass.async_block_till_done()
    await duck.async_finish("owner-a")

    _set_denon(hass, STATE_ON, volume=0.380)
    await hass.async_block_till_done()
    _set_denon(hass, STATE_UNAVAILABLE, volume=0.380)
    _set_denon(hass, STATE_ON, volume=0.375)
    await hass.async_block_till_done()

    assert [call[0]["volume_level"] for call in calls] == [0.38]
    await duck.async_close()


async def test_pending_restore_cancels_when_receiver_reconnects_off(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    _set_denon(hass, STATE_ON, volume=0.38, context=calls[0][1])
    await hass.async_block_till_done()
    _set_denon(hass, STATE_UNAVAILABLE, volume=0.38)
    await hass.async_block_till_done()
    await duck.async_finish("owner-a")

    _set_denon(hass, STATE_OFF, volume=0.38)
    await hass.async_block_till_done()
    _set_denon(hass, STATE_ON, volume=0.38)
    await hass.async_block_till_done()

    assert [call[0]["volume_level"] for call in calls] == [0.38]
    await duck.async_close()


async def test_pending_restore_failure_is_one_shot_without_retry(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []

    async def volume_set(call) -> None:
        calls.append((dict(call.data), call.context))
        if len(calls) == 2:
            raise HomeAssistantError("restore failed")

    hass.services.async_register(media_player.DOMAIN, "volume_set", volume_set)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    _set_denon(hass, STATE_ON, volume=0.38, context=calls[0][1])
    await hass.async_block_till_done()
    _set_denon(hass, STATE_UNAVAILABLE, volume=0.38)
    await hass.async_block_till_done()
    await duck.async_finish("owner-a")

    _set_denon(hass, STATE_ON, volume=0.38)
    await hass.async_block_till_done()
    _set_denon(hass, STATE_UNAVAILABLE, volume=0.38)
    _set_denon(hass, STATE_ON, volume=0.38)
    await hass.async_block_till_done()

    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.50]
    await duck.async_close()


async def test_close_restores_once_when_online_then_unsubscribes(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    _set_denon(hass, STATE_ON, volume=0.38, context=calls[0][1])
    await hass.async_block_till_done()

    await duck.async_close()
    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.50]

    _set_denon(hass, STATE_ON, volume=0.70, context=Context())
    await hass.async_block_till_done()
    assert [call[0]["volume_level"] for call in calls] == [0.38, 0.50]


async def test_close_while_unavailable_drops_restore_without_persisting_pending(hass) -> None:
    _set_denon(hass, STATE_ON, volume=0.50)
    calls = []
    _register_volume_recorder(hass, calls)
    duck = ReceiverVolumeDuck(hass)
    await duck.async_start()

    await duck.async_begin("owner-a")
    _set_denon(hass, STATE_ON, volume=0.38, context=calls[0][1])
    await hass.async_block_till_done()
    _set_denon(hass, STATE_UNAVAILABLE, volume=0.38)
    await hass.async_block_till_done()

    await duck.async_close()
    _set_denon(hass, STATE_ON, volume=0.38)
    await hass.async_block_till_done()

    assert [call[0]["volume_level"] for call in calls] == [0.38]
