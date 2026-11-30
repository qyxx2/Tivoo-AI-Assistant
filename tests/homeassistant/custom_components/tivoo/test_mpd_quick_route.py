from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import custom_components.tivoo.assist_satellite as assist_satellite_module
import pytest
from custom_components.tivoo.assist_satellite import AudioSessionCoordinator
from custom_components.tivoo.local_music import (
    async_handle_music_quick_command,
    match_music_quick_command,
    normalize_music_quick_text,
)
from homeassistant.components import media_player
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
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
    ["继续", "随机播放", "随机播放周杰伦", "下一首是什么", "搜索周杰伦", ""],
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

    assert (
        await async_handle_music_quick_command(hass, text, context=context)
        == "success"
    )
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

    assert result is None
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

    assert result is None
    called.assert_not_awaited()


async def test_music_quick_handler_converts_service_failure_to_local_error(hass):
    _add_mpd_player(hass, "one")

    async def fail(_call):
        raise HomeAssistantError("mpd failed")

    hass.services.async_register(
        media_player.DOMAIN, media_player.SERVICE_MEDIA_NEXT_TRACK, fail
    )

    assert (
        await async_handle_music_quick_command(
            hass, "下一首", context=Context()
        )
        == "error"
    )


@pytest.mark.parametrize(
    ("quick_result", "response_type"),
    [("success", "action_done"), ("error", "error")],
)
async def test_local_router_maps_music_result_before_sentence_routing(
    hass, monkeypatch, quick_result, response_type
):
    quick = AsyncMock(return_value=quick_result)
    monkeypatch.setattr(
        assist_satellite_module, "async_handle_music_quick_command", quick
    )
    pipeline = Mock(side_effect=AssertionError("sentence routing must not run"))
    monkeypatch.setattr(assist_satellite_module, "async_get_pipeline", pipeline)
    coordinator = SimpleNamespace(entity=SimpleNamespace(hass=hass))
    turn = SimpleNamespace(
        transcript="下一首", context=Context(), local_pipeline_id="unused"
    )

    result = await AudioSessionCoordinator._async_route_local_transcript(
        coordinator, turn
    )

    assert result.handled is True
    assert result.speech == ""
    assert result.continue_conversation is False
    assert result.response_type == response_type
    quick.assert_awaited_once_with(hass, "下一首", context=turn.context)
    pipeline.assert_not_called()
