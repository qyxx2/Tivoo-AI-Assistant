"""B4 tests for the deterministic listening-volume router."""

from __future__ import annotations

import importlib

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError

ENTITY_ID = "media_player.ke_ting_denon_avr_x1200w"
MEDIA_PLAYER = "media_player"
TIVOO = "tivoo"


def _volume():
    return importlib.import_module("custom_components.tivoo.local_volume")


def _set_receiver_state(hass, state: str) -> None:
    hass.states.async_set(ENTITY_ID, state, {})


def _count_state_reads(monkeypatch, hass) -> list[str]:
    reads: list[str] = []
    state_machine_type = type(hass.states)
    original_get = state_machine_type.get

    def counting_get(self, entity_id: str):
        if entity_id == ENTITY_ID:
            reads.append(entity_id)
        return original_get(self, entity_id)

    monkeypatch.setattr(state_machine_type, "get", counting_get)
    return reads


def _register_tivoo_volume_service(hass, runtime: dict, calls: list) -> None:
    async def set_volume(call) -> None:
        volume = call.data["volume"]
        calls.append((volume, call.context))
        runtime["last_tivoo_volume_percent"] = volume

    hass.services.async_register(TIVOO, "set_volume", set_volume)


async def test_explicit_receiver_relative_defaults_to_five_percent_volume_set(
    hass, monkeypatch
) -> None:
    volume = _volume()
    hass.states.async_set(ENTITY_ID, "on", {"volume_level": 0.45})
    reads = _count_state_reads(monkeypatch, hass)
    calls = []

    async def volume_set(call) -> None:
        calls.append(dict(call.data))

    hass.services.async_register(MEDIA_PLAYER, "volume_set", volume_set)

    result = await volume.async_adjust_listening_volume(
        hass,
        {"last_tivoo_volume_percent": 50},
        direction="up",
        target="receiver",
    )

    assert reads == [ENTITY_ID]
    assert calls == [{"entity_id": ENTITY_ID, "volume_level": 0.50}]
    assert result == {"status": "accepted", "target": "receiver"}


async def test_explicit_receiver_relative_preserves_explicit_percentage(hass) -> None:
    volume = _volume()
    hass.states.async_set(ENTITY_ID, "on", {"volume_level": 0.45})
    calls = []

    async def volume_set(call) -> None:
        calls.append(dict(call.data))

    hass.services.async_register(MEDIA_PLAYER, "volume_set", volume_set)

    await volume.async_adjust_listening_volume(
        hass,
        {"last_tivoo_volume_percent": 50},
        direction="up",
        target="receiver",
        amount_percent=10,
    )

    assert calls == [{"entity_id": ENTITY_ID, "volume_level": 0.55}]


@pytest.mark.parametrize(
    ("current", "direction", "expected"),
    [(0.03, "down", 0.0), (0.97, "up", 1.0)],
)
async def test_receiver_relative_clamps_percentage_target(
    hass, current, direction, expected
) -> None:
    volume = _volume()
    hass.states.async_set(ENTITY_ID, "on", {"volume_level": current})
    calls = []

    async def volume_set(call) -> None:
        calls.append(dict(call.data))

    hass.services.async_register(MEDIA_PLAYER, "volume_set", volume_set)

    await volume.async_adjust_listening_volume(
        hass,
        {"last_tivoo_volume_percent": 50},
        direction=direction,
        target="receiver",
    )

    assert calls == [{"entity_id": ENTITY_ID, "volume_level": expected}]


@pytest.mark.parametrize("bad_level", [None, True, "0.45", -0.1, 1.1])
async def test_receiver_relative_rejects_missing_or_invalid_volume_level(
    hass, bad_level
) -> None:
    volume = _volume()
    attributes = {} if bad_level is None else {"volume_level": bad_level}
    hass.states.async_set(ENTITY_ID, "on", attributes)
    calls = []

    async def volume_set(call) -> None:
        calls.append(dict(call.data))

    hass.services.async_register(MEDIA_PLAYER, "volume_set", volume_set)

    with pytest.raises(volume.ListeningVolumeFailure) as error:
        await volume.async_adjust_listening_volume(
            hass,
            {"last_tivoo_volume_percent": 50},
            direction="up",
            target="receiver",
        )

    assert error.value.code == "receiver_volume_unknown"
    assert error.value.user_message == "功放当前音量无法读取"
    assert calls == []


async def test_auto_receiver_on_reads_once_and_routes_receiver(
    hass, monkeypatch
) -> None:
    volume = _volume()
    hass.states.async_set(ENTITY_ID, "on", {"volume_level": 0.45})
    reads = _count_state_reads(monkeypatch, hass)
    calls = []

    async def volume_set(call) -> None:
        calls.append(dict(call.data))

    hass.services.async_register(MEDIA_PLAYER, "volume_set", volume_set)

    result = await volume.async_adjust_listening_volume(
        hass,
        {"last_tivoo_volume_percent": 20},
        direction="up",
        target="auto",
    )

    assert reads == [ENTITY_ID]
    assert calls == [{"entity_id": ENTITY_ID, "volume_level": 0.50}]
    assert result == {"status": "accepted", "target": "receiver"}


async def test_auto_receiver_off_reads_once_and_routes_tivoo(hass, monkeypatch) -> None:
    volume = _volume()
    _set_receiver_state(hass, "off")
    reads = _count_state_reads(monkeypatch, hass)
    runtime = {"last_tivoo_volume_percent": 50}
    calls = []
    _register_tivoo_volume_service(hass, runtime, calls)

    result = await volume.async_adjust_listening_volume(
        hass, runtime, direction="down", target="auto"
    )

    assert reads == [ENTITY_ID]
    assert calls[0][0] == 45
    assert result == {"status": "accepted", "target": "tivoo"}


@pytest.mark.parametrize("state", [None, "unknown", "unavailable"])
async def test_auto_untrusted_receiver_state_fails_without_tivoo_fallback(
    hass, monkeypatch, state
) -> None:
    volume = _volume()
    if state is not None:
        _set_receiver_state(hass, state)
    reads = _count_state_reads(monkeypatch, hass)
    tivoo_calls = []
    runtime = {"last_tivoo_volume_percent": 50}
    _register_tivoo_volume_service(hass, runtime, tivoo_calls)

    with pytest.raises(volume.ListeningVolumeFailure) as error:
        await volume.async_adjust_listening_volume(
            hass, runtime, direction="down", target="auto"
        )

    assert reads == [ENTITY_ID]
    assert tivoo_calls == []
    assert error.value.code == "receiver_unavailable"
    assert error.value.user_message == "功放暂时无法连接"


async def test_explicit_receiver_off_fails_without_turn_on(hass) -> None:
    volume = _volume()
    _set_receiver_state(hass, "off")

    with pytest.raises(volume.ListeningVolumeFailure) as error:
        await volume.async_adjust_listening_volume(
            hass,
            {"last_tivoo_volume_percent": 50},
            direction="up",
            target="receiver",
        )

    assert error.value.code == "receiver_off"
    assert error.value.user_message == "功放现在是关闭的"


async def test_explicit_tivoo_never_reads_receiver(hass, monkeypatch) -> None:
    volume = _volume()
    _set_receiver_state(hass, "on")
    reads = _count_state_reads(monkeypatch, hass)
    runtime = {"last_tivoo_volume_percent": 40}
    calls = []
    _register_tivoo_volume_service(hass, runtime, calls)

    result = await volume.async_adjust_listening_volume(
        hass, runtime, direction="up", target="tivoo"
    )

    assert reads == []
    assert calls[0][0] == 45
    assert result == {"status": "accepted", "target": "tivoo"}


async def test_receiver_absolute_uses_volume_set_and_preserves_context(hass) -> None:
    volume = _volume()
    _set_receiver_state(hass, "on")
    calls = []
    context = Context()

    async def volume_set(call) -> None:
        calls.append((dict(call.data), call.context))

    hass.services.async_register(MEDIA_PLAYER, "volume_set", volume_set)

    result = await volume.async_set_listening_volume(
        hass,
        {"last_tivoo_volume_percent": 50},
        volume=40,
        target="receiver",
        context=context,
    )

    assert calls == [({"entity_id": ENTITY_ID, "volume_level": 0.40}, context)]
    assert result == {"status": "accepted", "target": "receiver"}


async def test_receiver_service_error_does_not_fallback_to_tivoo(hass) -> None:
    volume = _volume()
    hass.states.async_set(ENTITY_ID, "on", {"volume_level": 0.45})
    tivoo_calls = []
    runtime = {"last_tivoo_volume_percent": 50}
    _register_tivoo_volume_service(hass, runtime, tivoo_calls)

    async def fail(_call) -> None:
        raise HomeAssistantError("receiver service failed")

    hass.services.async_register(MEDIA_PLAYER, "volume_set", fail)

    with pytest.raises(HomeAssistantError, match="receiver service failed"):
        await volume.async_adjust_listening_volume(
            hass, runtime, direction="up", target="receiver"
        )

    assert tivoo_calls == []


@pytest.mark.parametrize(
    ("current", "direction", "expected"),
    [(2, "down", 0), (98, "up", 100)],
)
async def test_tivoo_relative_steps_five_percent_and_clamps(
    hass, current, direction, expected
) -> None:
    volume = _volume()
    runtime = {"last_tivoo_volume_percent": current}
    calls = []
    _register_tivoo_volume_service(hass, runtime, calls)

    await volume.async_adjust_listening_volume(
        hass, runtime, direction=direction, target="tivoo"
    )

    assert calls[0][0] == expected
    assert runtime["last_tivoo_volume_percent"] == expected


async def test_tivoo_relative_preserves_explicit_percentage(hass) -> None:
    volume = _volume()
    runtime = {"last_tivoo_volume_percent": 50}
    calls = []
    _register_tivoo_volume_service(hass, runtime, calls)

    await volume.async_adjust_listening_volume(
        hass,
        runtime,
        direction="down",
        target="tivoo",
        amount_percent=10,
    )

    assert calls[0][0] == 40
    assert runtime["last_tivoo_volume_percent"] == 40


async def test_tivoo_relative_unknown_cache_requires_absolute_volume(hass) -> None:
    volume = _volume()
    runtime = {"last_tivoo_volume_percent": None}
    calls = []
    _register_tivoo_volume_service(hass, runtime, calls)

    with pytest.raises(volume.ListeningVolumeFailure) as error:
        await volume.async_adjust_listening_volume(
            hass, runtime, direction="up", target="tivoo"
        )

    assert calls == []
    assert error.value.code == "tivoo_volume_unknown"
    assert error.value.user_message == "我不知道当前本体音量，请直接说调到多少"


async def test_tivoo_absolute_uses_service_and_establishes_cache(hass) -> None:
    volume = _volume()
    runtime = {"last_tivoo_volume_percent": None}
    calls = []
    _register_tivoo_volume_service(hass, runtime, calls)
    context = Context()

    result = await volume.async_set_listening_volume(
        hass, runtime, volume=40, target="tivoo", context=context
    )

    assert calls == [(40, context)]
    assert runtime["last_tivoo_volume_percent"] == 40
    assert result == {"status": "accepted", "target": "tivoo"}


@pytest.mark.parametrize(
    ("text", "operation", "target", "value"),
    [
        ("音量调小一点", "relative_down", "auto", None),
        ("声音大一点", "relative_up", "auto", None),
        ("功放音量调大一点", "relative_up", "receiver", None),
        ("天龙音量调小一点", "relative_down", "receiver", None),
        ("Tivoo 音量调小一点", "relative_down", "tivoo", None),
        ("本体声音大一点", "relative_up", "tivoo", None),
        ("音量调到 40%", "absolute", "auto", 40),
        ("音响音量调到40％", "absolute", "receiver", 40),
        ("Tivoo 本体音量调到 40%", "absolute", "tivoo", 40),
    ],
)
def test_volume_quick_matcher_accepts_only_high_confidence_phrases(
    text, operation, target, value
):
    volume = _volume()

    command = volume.match_listening_volume_command(text)

    assert command == volume.VolumeCommand(operation, target, value)


@pytest.mark.parametrize(
    "text",
    [
        "帮我把音量调小一点",
        "音量稍微小一点",
        "音量调到四十",
        "音量调到五十",
        "把音量调到50%",
        "把音量调大10%",
        "音量调到 101%",
        "下一首",
        "继续播放",
        "",
    ],
)
def test_volume_quick_matcher_rejects_complex_ambiguous_and_music_phrases(text):
    volume = _volume()

    assert volume.match_listening_volume_command(text) is None


def test_volume_quick_matcher_normalizes_whitespace_terminal_punctuation_and_percent():
    volume = _volume()

    assert volume.match_listening_volume_command(
        "  Tivoo 本体音量调到 40％！？  "
    ) == volume.VolumeCommand("absolute", "tivoo", 40)


async def test_volume_quick_handler_routes_once_with_context(hass):
    volume = _volume()
    hass.states.async_set(ENTITY_ID, "on", {"volume_level": 0.45})
    calls = []
    context = Context()

    async def volume_set(call) -> None:
        calls.append(call)

    hass.services.async_register(MEDIA_PLAYER, "volume_set", volume_set)

    result = await volume.async_handle_listening_volume_command(
        hass,
        {"last_tivoo_volume_percent": 50},
        "音量调小一点",
        context=context,
    )

    assert result == {"status": "accepted", "target": "receiver"}
    assert len(calls) == 1
    assert calls[0].context is context


async def test_volume_quick_handler_returns_none_for_complex_phrase(hass):
    volume = _volume()

    assert (
        await volume.async_handle_listening_volume_command(
            hass,
            {"last_tivoo_volume_percent": 50},
            "帮我把音量调小一点",
            context=Context(),
        )
        is None
    )
