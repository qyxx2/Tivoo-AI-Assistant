from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import custom_components.tivoo.assist_satellite as assist_satellite_module
import pytest
from custom_components.tivoo.assist_satellite import AudioSessionCoordinator
from custom_components.tivoo.local_music import (
    MusicQuickResult,
    async_handle_music_quick_command,
    async_stop_listening_music,
    match_music_quick_command,
    normalize_music_quick_text,
)
from homeassistant.components import media_player
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("下一首", "next"),
        ("下一曲", "next"),
        ("上一首", "previous"),
        ("上一曲", "previous"),
        ("暂停", "pause"),
        ("暂停播放", "pause"),
        ("停止播放音乐", "stop"),
        ("停止音乐", "stop"),
        ("停止播放", "stop"),
        ("别放了", "stop"),
        ("别播了", "stop"),
        ("继续播放", "play"),
        ("恢复播放", "play"),
        ("  下一首！？  ", "next"),
        ("暂停播放。", "pause"),
    ],
)
def test_music_quick_matcher_accepts_only_exact_v1_phrases(text, expected):
    assert match_music_quick_command(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "继续",
        "随机播放",
        "随机播放周杰伦",
        "下一首是什么",
        "搜索周杰伦",
        "音量调小一点",
        "停一下",
        "",
    ],
)
def test_music_quick_matcher_rejects_semantic_or_ambiguous_phrases(text):
    assert match_music_quick_command(text) is None


def test_music_quick_normalizer_only_trims_outer_space_and_terminal_punctuation():
    assert normalize_music_quick_text("  下一首？！。  ") == "下一首"
    assert normalize_music_quick_text("下一首 是什么") == "下一首 是什么"


def _add_mpd_player(hass, unique_id: str, state: str = "playing") -> str:
    entry = er.async_get(hass).async_get_or_create(
        media_player.DOMAIN, "mpd_server", unique_id
    )
    hass.states.async_set(entry.entity_id, state)
    return entry.entity_id


@pytest.mark.parametrize(
    ("text", "service"),
    [
        ("下一首", media_player.SERVICE_MEDIA_NEXT_TRACK),
        ("上一首", media_player.SERVICE_MEDIA_PREVIOUS_TRACK),
        ("暂停", media_player.SERVICE_MEDIA_PAUSE),
        ("继续播放", media_player.SERVICE_MEDIA_PLAY),
    ],
)
async def test_music_quick_handler_calls_standard_media_player_service_with_context(
    hass, text, service
):
    entity_id = _add_mpd_player(hass, "one")
    calls = []

    async def handle(call):
        calls.append(call)

    hass.services.async_register(media_player.DOMAIN, service, handle)
    context = Context()

    assert await async_handle_music_quick_command(
        hass, text, context=context
    ) == MusicQuickResult(True, True, "")
    assert len(calls) == 1
    assert calls[0].data[ATTR_ENTITY_ID] == entity_id
    assert calls[0].context is context


@pytest.mark.parametrize("count", [0, 2])
async def test_music_quick_handler_falls_through_without_exactly_one_loaded_player(
    hass, count
):
    for index in range(count):
        _add_mpd_player(hass, f"player-{index}")

    called = AsyncMock()
    hass.services.async_register(
        media_player.DOMAIN, media_player.SERVICE_MEDIA_NEXT_TRACK, called
    )

    result = await async_handle_music_quick_command(
        hass, "下一首", context=Context()
    )

    assert result == MusicQuickResult(False, False, "")
    called.assert_not_awaited()


async def test_music_quick_handler_falls_through_when_player_unavailable(hass):
    _add_mpd_player(hass, "one", STATE_UNAVAILABLE)
    called = AsyncMock()
    hass.services.async_register(
        media_player.DOMAIN, media_player.SERVICE_MEDIA_NEXT_TRACK, called
    )

    result = await async_handle_music_quick_command(
        hass, "下一首", context=Context()
    )

    assert result == MusicQuickResult(False, False, "")
    called.assert_not_awaited()


async def test_music_quick_handler_converts_service_failure_to_local_error(hass):
    _add_mpd_player(hass, "one")

    async def fail(_call):
        raise HomeAssistantError("mpd failed")

    hass.services.async_register(
        media_player.DOMAIN, media_player.SERVICE_MEDIA_NEXT_TRACK, fail
    )

    assert await async_handle_music_quick_command(
        hass, "下一首", context=Context()
    ) == MusicQuickResult(True, False, "播放失败，请稍后再试")


async def test_stop_listening_music_pauses_before_turning_receiver_off(hass):
    from custom_components.mpd_server.receiver import DENON_ENTITY_ID

    entity_id = _add_mpd_player(hass, "one")
    hass.states.async_set(DENON_ENTITY_ID, STATE_ON)
    context = Context()
    calls = []

    async def pause(call):
        calls.append(("pause", call.data[ATTR_ENTITY_ID], call.context))

    async def turn_off(call):
        calls.append(("turn_off", call.data[ATTR_ENTITY_ID], call.context))

    hass.services.async_register(media_player.DOMAIN, media_player.SERVICE_MEDIA_PAUSE, pause)
    hass.services.async_register(media_player.DOMAIN, "turn_off", turn_off)

    result = await async_stop_listening_music(hass, context=context)

    assert result == {"status": "accepted", "receiver": "off"}
    assert calls == [
        ("pause", entity_id, context),
        ("turn_off", DENON_ENTITY_ID, context),
    ]


async def test_stop_listening_music_does_not_repeat_power_off_when_receiver_is_off(hass):
    from custom_components.mpd_server.receiver import DENON_ENTITY_ID

    entity_id = _add_mpd_player(hass, "one")
    hass.states.async_set(DENON_ENTITY_ID, STATE_OFF)
    calls = []

    async def pause(call):
        calls.append(("pause", call.data[ATTR_ENTITY_ID]))

    async def turn_off(call):
        calls.append(("turn_off", call.data[ATTR_ENTITY_ID]))

    hass.services.async_register(media_player.DOMAIN, media_player.SERVICE_MEDIA_PAUSE, pause)
    hass.services.async_register(media_player.DOMAIN, "turn_off", turn_off)

    assert await async_stop_listening_music(hass, context=Context()) == {
        "status": "accepted",
        "receiver": "already_off",
    }
    assert calls == [("pause", entity_id)]


async def test_stop_listening_music_never_touches_receiver_if_pause_fails(hass):
    from custom_components.mpd_server.receiver import DENON_ENTITY_ID

    _add_mpd_player(hass, "one")
    hass.states.async_set(DENON_ENTITY_ID, STATE_ON)
    turn_off = AsyncMock()

    async def fail_pause(_call):
        raise HomeAssistantError("pause failed")

    hass.services.async_register(
        media_player.DOMAIN, media_player.SERVICE_MEDIA_PAUSE, fail_pause
    )
    hass.services.async_register(media_player.DOMAIN, "turn_off", turn_off)

    with pytest.raises(HomeAssistantError, match="pause failed"):
        await async_stop_listening_music(hass, context=Context())
    turn_off.assert_not_awaited()


@pytest.mark.parametrize("receiver_state", [None, STATE_UNAVAILABLE, "unknown"])
async def test_stop_listening_music_rejects_untrusted_receiver_state_after_pause(
    hass, receiver_state
):
    from custom_components.mpd_server.receiver import DENON_ENTITY_ID, ReceiverFailure

    _add_mpd_player(hass, "one")
    if receiver_state is not None:
        hass.states.async_set(DENON_ENTITY_ID, receiver_state)
    pause = AsyncMock()
    turn_off = AsyncMock()
    hass.services.async_register(media_player.DOMAIN, media_player.SERVICE_MEDIA_PAUSE, pause)
    hass.services.async_register(media_player.DOMAIN, "turn_off", turn_off)

    with pytest.raises(ReceiverFailure) as exc_info:
        await async_stop_listening_music(hass, context=Context())
    assert exc_info.value.code == "receiver_unavailable"
    pause.assert_awaited_once()
    turn_off.assert_not_awaited()


async def test_stop_listening_music_maps_receiver_power_off_failure(hass):
    from custom_components.mpd_server.receiver import DENON_ENTITY_ID, ReceiverFailure

    _add_mpd_player(hass, "one")
    hass.states.async_set(DENON_ENTITY_ID, STATE_ON)
    hass.services.async_register(media_player.DOMAIN, media_player.SERVICE_MEDIA_PAUSE, AsyncMock())

    async def fail_turn_off(_call):
        raise HomeAssistantError("private receiver failure")

    hass.services.async_register(media_player.DOMAIN, "turn_off", fail_turn_off)

    with pytest.raises(ReceiverFailure) as exc_info:
        await async_stop_listening_music(hass, context=Context())
    assert exc_info.value.code == "receiver_power_off_failed"
    assert exc_info.value.user_message == "功放关闭失败"


@pytest.mark.parametrize(
    ("quick_result", "response_type", "speech"),
    [
        (MusicQuickResult(True, True, ""), "action_done", ""),
        (MusicQuickResult(True, False, "功放暂时无法连接"), "error", "功放暂时无法连接"),
    ],
)
async def test_local_router_maps_music_result_before_sentence_routing(
    hass, monkeypatch, quick_result, response_type, speech
):
    quick = AsyncMock(return_value=quick_result)
    monkeypatch.setattr(
        assist_satellite_module, "async_handle_music_quick_command", quick
    )
    volume = AsyncMock(side_effect=AssertionError("volume route must not run"))
    monkeypatch.setattr(
        assist_satellite_module, "async_handle_listening_volume_command", volume
    )
    pipeline = Mock(side_effect=AssertionError("sentence routing must not run"))
    monkeypatch.setattr(assist_satellite_module, "async_get_pipeline", pipeline)
    coordinator = SimpleNamespace(entity=SimpleNamespace(hass=hass, runtime={}))
    turn = SimpleNamespace(
        transcript="下一首", context=Context(), local_pipeline_id="unused"
    )

    result = await AudioSessionCoordinator._async_route_local_transcript(
        coordinator, turn
    )

    assert result.handled is True
    assert result.speech == speech
    assert result.continue_conversation is False
    assert result.response_type == response_type
    quick.assert_awaited_once_with(hass, "下一首", context=turn.context)
    volume.assert_not_awaited()
    pipeline.assert_not_called()


async def test_music_quick_handler_maps_known_receiver_failure_to_safe_speech(hass):
    from custom_components.mpd_server.receiver import ReceiverFailure

    _add_mpd_player(hass, "one")

    async def fail(_call):
        raise ReceiverFailure("receiver_unavailable", "功放暂时无法连接")

    hass.services.async_register(
        media_player.DOMAIN, media_player.SERVICE_MEDIA_NEXT_TRACK, fail
    )

    result = await async_handle_music_quick_command(
        hass, "下一首", context=Context()
    )

    assert result == MusicQuickResult(True, False, "功放暂时无法连接")


async def test_local_router_runs_volume_after_music_miss_and_stops_before_sentence(
    hass, monkeypatch
):
    music = AsyncMock(return_value=MusicQuickResult(False, False, ""))
    volume = AsyncMock(return_value={"status": "accepted", "target": "receiver"})
    monkeypatch.setattr(
        assist_satellite_module, "async_handle_music_quick_command", music
    )
    monkeypatch.setattr(
        assist_satellite_module, "async_handle_listening_volume_command", volume
    )
    pipeline = Mock(side_effect=AssertionError("sentence routing must not run"))
    monkeypatch.setattr(assist_satellite_module, "async_get_pipeline", pipeline)
    runtime = {"last_tivoo_volume_percent": 50}
    coordinator = SimpleNamespace(entity=SimpleNamespace(hass=hass, runtime=runtime))
    turn = SimpleNamespace(
        transcript="音量调小一点", context=Context(), local_pipeline_id="unused"
    )

    result = await AudioSessionCoordinator._async_route_local_transcript(
        coordinator, turn
    )

    assert result.handled is True
    assert result.response_type == "action_done"
    music.assert_awaited_once()
    volume.assert_awaited_once_with(
        hass, runtime, "音量调小一点", context=turn.context
    )
    pipeline.assert_not_called()


async def test_local_router_volume_miss_keeps_existing_sentence_fallback(
    hass, monkeypatch
):
    music = AsyncMock(return_value=MusicQuickResult(False, False, ""))
    volume = AsyncMock(return_value=None)
    monkeypatch.setattr(
        assist_satellite_module, "async_handle_music_quick_command", music
    )
    monkeypatch.setattr(
        assist_satellite_module, "async_handle_listening_volume_command", volume
    )
    pipeline = SimpleNamespace(
        conversation_language="zh-CN",
        language="zh-CN",
        conversation_engine=None,
        prefer_local_intents=False,
    )
    monkeypatch.setattr(
        assist_satellite_module, "async_get_pipeline", Mock(return_value=pipeline)
    )
    monkeypatch.setattr(
        assist_satellite_module.conversation,
        "async_prepare_intents",
        AsyncMock(),
    )
    monkeypatch.setattr(
        assist_satellite_module.chat_session,
        "async_get_chat_session",
        Mock(return_value=nullcontext(SimpleNamespace())),
    )
    monkeypatch.setattr(
        assist_satellite_module.conversation,
        "async_get_chat_log",
        Mock(return_value=nullcontext(SimpleNamespace())),
    )
    sentence = AsyncMock(return_value="sentence fallback")
    monkeypatch.setattr(
        assist_satellite_module.conversation,
        "async_handle_sentence_triggers",
        sentence,
    )
    entity = SimpleNamespace(
        hass=hass,
        runtime={},
        registry_entry=None,
        entity_id="assist_satellite.tivoo",
    )
    coordinator = SimpleNamespace(entity=entity)
    turn = SimpleNamespace(
        transcript="帮我把音量调小一点",
        context=Context(),
        local_pipeline_id="local",
    )

    result = await AudioSessionCoordinator._async_route_local_transcript(
        coordinator, turn
    )

    assert result == assist_satellite_module.LocalRouteResult(
        True, "sentence fallback", False
    )
    sentence.assert_awaited_once()


async def test_local_router_volume_failure_returns_safe_speech(hass, monkeypatch):
    from custom_components.tivoo.local_volume import ListeningVolumeFailure

    music = AsyncMock(return_value=MusicQuickResult(False, False, ""))
    volume = AsyncMock(
        side_effect=ListeningVolumeFailure(
            "receiver_unavailable", "功放暂时无法连接"
        )
    )
    monkeypatch.setattr(
        assist_satellite_module, "async_handle_music_quick_command", music
    )
    monkeypatch.setattr(
        assist_satellite_module, "async_handle_listening_volume_command", volume
    )
    coordinator = SimpleNamespace(entity=SimpleNamespace(hass=hass, runtime={}))
    turn = SimpleNamespace(
        transcript="音量调小一点", context=Context(), local_pipeline_id="unused"
    )

    result = await AudioSessionCoordinator._async_route_local_transcript(
        coordinator, turn
    )

    assert result.handled is True
    assert result.response_type == "error"
    assert result.speech == "功放暂时无法连接"
