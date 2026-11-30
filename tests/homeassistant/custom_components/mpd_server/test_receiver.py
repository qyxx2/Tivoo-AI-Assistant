"""B1 tests for the Denon playback guard."""

from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError

ENTITY_ID = "media_player.ke_ting_denon_avr_x1200w"
MEDIA_PLAYER = "media_player"


def _receiver():
    return importlib.import_module("custom_components.mpd_server.receiver")


def _set_receiver_state(
    hass,
    state: str,
    *,
    source: str = "CBL/SAT",
    sound_mode: str = "DIRECT",
) -> None:
    hass.states.async_set(
        ENTITY_ID,
        state,
        {"source": source, "sound_mode": sound_mode},
    )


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


def _track_unsubscribe(monkeypatch, receiver) -> tuple[list[str], list[str]]:
    registered: list[str] = []
    unsubscribed: list[str] = []
    original_track = receiver.async_track_state_change_event

    def tracking(hass, entity_ids, action, job_type=None):
        registered.append(str(entity_ids))
        unsubscribe = original_track(hass, entity_ids, action, job_type)

        def tracked_unsubscribe() -> None:
            unsubscribed.append("unsubscribe")
            unsubscribe()

        return tracked_unsubscribe

    monkeypatch.setattr(receiver, "async_track_state_change_event", tracking)
    return registered, unsubscribed


async def test_ready_reads_once_and_calls_no_services(hass, monkeypatch) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "on")
    reads = _count_state_reads(monkeypatch, hass)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.1)
    await guard.async_prepare()

    assert reads == [ENTITY_ID]


async def test_on_correct_source_wrong_mode_only_sets_direct_and_preserves_context(
    hass, monkeypatch
) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "on", sound_mode="STEREO")
    reads = _count_state_reads(monkeypatch, hass)
    calls = []
    context = Context()

    async def select_sound_mode(call) -> None:
        calls.append((call.service, dict(call.data), call.context))

    hass.services.async_register(MEDIA_PLAYER, "select_sound_mode", select_sound_mode)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.1)
    await guard.async_prepare(context=context)

    assert reads == [ENTITY_ID]
    assert [(service, data) for service, data, _context in calls] == [
        (
            "select_sound_mode",
            {"entity_id": ENTITY_ID, "sound_mode": "DIRECT"},
        )
    ]
    assert calls[0][2] is context


async def test_on_wrong_source_always_sets_source_then_direct_even_if_old_mode_is_direct(
    hass, monkeypatch
) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "on", source="TV Audio", sound_mode="DIRECT")
    reads = _count_state_reads(monkeypatch, hass)
    calls = []

    async def record(call) -> None:
        calls.append((call.service, dict(call.data)))

    hass.services.async_register(MEDIA_PLAYER, "select_source", record)
    hass.services.async_register(MEDIA_PLAYER, "select_sound_mode", record)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.1)
    await guard.async_prepare()

    assert reads == [ENTITY_ID]
    assert calls == [
        ("select_source", {"entity_id": ENTITY_ID, "source": "CBL/SAT"}),
        (
            "select_sound_mode",
            {"entity_id": ENTITY_ID, "sound_mode": "DIRECT"},
        ),
    ]


@pytest.mark.parametrize("state", [None, "unknown", "unavailable"])
async def test_untrusted_state_fails_without_services(hass, monkeypatch, state) -> None:
    receiver = _receiver()
    if state is not None:
        _set_receiver_state(hass, state)
    reads = _count_state_reads(monkeypatch, hass)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.1)
    with pytest.raises(receiver.ReceiverFailure) as error:
        await guard.async_prepare()

    assert reads == [ENTITY_ID]
    assert error.value.code == "receiver_unavailable"
    assert error.value.user_message == "功放暂时无法连接"


async def test_off_registers_listener_before_turn_on_and_cleans_up_on_success(
    hass, monkeypatch
) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "off", source="TV Audio", sound_mode="STEREO")
    reads = _count_state_reads(monkeypatch, hass)
    registered, unsubscribed = _track_unsubscribe(monkeypatch, receiver)
    calls = []

    async def turn_on(call) -> None:
        assert registered
        calls.append(call.service)
        _set_receiver_state(hass, "on", source="TV Audio", sound_mode="STEREO")
        await asyncio.sleep(0)

    async def record(call) -> None:
        calls.append(call.service)

    hass.services.async_register(MEDIA_PLAYER, "turn_on", turn_on)
    hass.services.async_register(MEDIA_PLAYER, "select_source", record)
    hass.services.async_register(MEDIA_PLAYER, "select_sound_mode", record)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.1)
    await guard.async_prepare()

    assert reads == [ENTITY_ID]
    assert calls == ["turn_on", "select_source", "select_sound_mode"]
    assert unsubscribed == ["unsubscribe"]


async def test_turn_on_service_error_reads_back_once_no_retry_and_cleans_listener(
    hass, monkeypatch
) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "off")
    reads = _count_state_reads(monkeypatch, hass)
    _registered, unsubscribed = _track_unsubscribe(monkeypatch, receiver)
    calls = []

    async def turn_on(call) -> None:
        calls.append(call.service)
        raise HomeAssistantError("private transport detail")

    hass.services.async_register(MEDIA_PLAYER, "turn_on", turn_on)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.1)
    with pytest.raises(receiver.ReceiverFailure) as error:
        await guard.async_prepare()

    assert calls == ["turn_on"]
    assert reads == [ENTITY_ID, ENTITY_ID]
    assert unsubscribed == ["unsubscribe"]
    assert error.value.code == "receiver_power_on_timeout"
    assert error.value.user_message == "功放没有成功开机"
    assert "private transport detail" not in error.value.user_message


async def test_power_on_timeout_reads_back_once_no_retry_and_cleans_listener(
    hass, monkeypatch
) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "off")
    reads = _count_state_reads(monkeypatch, hass)
    _registered, unsubscribed = _track_unsubscribe(monkeypatch, receiver)
    calls = []

    async def turn_on(call) -> None:
        calls.append(call.service)

    hass.services.async_register(MEDIA_PLAYER, "turn_on", turn_on)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.01)
    with pytest.raises(receiver.ReceiverFailure) as error:
        await guard.async_prepare()

    assert calls == ["turn_on"]
    assert reads == [ENTITY_ID, ENTITY_ID]
    assert unsubscribed == ["unsubscribe"]
    assert error.value.code == "receiver_power_on_timeout"
    assert error.value.user_message == "功放没有成功开机"


async def test_cancelled_power_on_wait_cleans_listener(hass, monkeypatch) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "off")
    reads = _count_state_reads(monkeypatch, hass)
    _registered, unsubscribed = _track_unsubscribe(monkeypatch, receiver)
    service_called = asyncio.Event()

    async def turn_on(_call) -> None:
        service_called.set()

    hass.services.async_register(MEDIA_PLAYER, "turn_on", turn_on)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=10)
    task = asyncio.create_task(guard.async_prepare())
    await service_called.wait()
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert reads == [ENTITY_ID]
    assert unsubscribed == ["unsubscribe"]


async def test_source_failure_reads_back_once_does_not_retry_or_set_mode(
    hass, monkeypatch
) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "on", source="TV Audio", sound_mode="STEREO")
    reads = _count_state_reads(monkeypatch, hass)
    calls = []

    async def select_source(call) -> None:
        calls.append(call.service)
        raise HomeAssistantError("source private detail")

    hass.services.async_register(MEDIA_PLAYER, "select_source", select_source)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.1)
    with pytest.raises(receiver.ReceiverFailure) as error:
        await guard.async_prepare()

    assert calls == ["select_source"]
    assert reads == [ENTITY_ID, ENTITY_ID]
    assert error.value.code == "receiver_source_failed"
    assert error.value.user_message == "功放输入切换失败"
    assert "source private detail" not in error.value.user_message


async def test_sound_mode_failure_reads_back_once_and_does_not_retry(
    hass, monkeypatch
) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "on", source="CBL/SAT", sound_mode="STEREO")
    reads = _count_state_reads(monkeypatch, hass)
    calls = []

    async def select_sound_mode(call) -> None:
        calls.append(call.service)
        raise HomeAssistantError("mode private detail")

    hass.services.async_register(MEDIA_PLAYER, "select_sound_mode", select_sound_mode)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.1)
    with pytest.raises(receiver.ReceiverFailure) as error:
        await guard.async_prepare()

    assert calls == ["select_sound_mode"]
    assert reads == [ENTITY_ID, ENTITY_ID]
    assert error.value.code == "receiver_sound_mode_failed"
    assert error.value.user_message == "功放模式切换失败"
    assert "mode private detail" not in error.value.user_message


async def test_concurrent_prepare_is_serialized_and_each_call_reads_state(
    hass, monkeypatch
) -> None:
    receiver = _receiver()
    _set_receiver_state(hass, "on", source="CBL/SAT", sound_mode="STEREO")
    reads = _count_state_reads(monkeypatch, hass)
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    calls = 0
    active = 0
    max_active = 0

    async def select_sound_mode(_call) -> None:
        nonlocal calls, active, max_active
        calls += 1
        active += 1
        max_active = max(max_active, active)
        try:
            if calls == 1:
                first_entered.set()
                await release_first.wait()
        finally:
            active -= 1

    hass.services.async_register(MEDIA_PLAYER, "select_sound_mode", select_sound_mode)

    guard = receiver.DenonPlaybackGuard(hass, power_on_timeout=0.1)
    first = asyncio.create_task(guard.async_prepare())
    await first_entered.wait()
    second = asyncio.create_task(guard.async_prepare())
    await asyncio.sleep(0)

    assert calls == 1
    assert reads == [ENTITY_ID]

    release_first.set()
    await asyncio.gather(first, second)

    assert calls == 2
    assert max_active == 1
    assert reads == [ENTITY_ID, ENTITY_ID]


async def test_setup_entry_creates_runtime_owned_guard_with_frozen_timeout(
    monkeypatch,
) -> None:
    integration = importlib.import_module("custom_components.mpd_server")
    receiver = _receiver()

    class FakeCoordinator:
        def __init__(self, hass, client) -> None:
            self.hass = hass
            self.client = client

        async def async_refresh(self) -> None:
            return None

        async def async_start(self) -> None:
            return None

    fake_client = object()
    forward = AsyncMock()
    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_forward_entry_setups=forward),
    )
    entry = SimpleNamespace(
        entry_id="entry-1",
        data={"host": "mpd.local", "port": 8000, "name": "Music"},
    )

    monkeypatch.setattr(integration, "async_get_clientsession", lambda _hass: object())
    monkeypatch.setattr(integration, "MPDServerClient", lambda *_args: fake_client)
    monkeypatch.setattr(integration, "MPDServerCoordinator", FakeCoordinator)
    monkeypatch.setattr(integration, "register_services", lambda _hass: None)

    assert await integration.async_setup_entry(hass, entry)

    guard = hass.data["mpd_server"]["entry-1"]["receiver_guard"]
    assert isinstance(guard, receiver.DenonPlaybackGuard)
    assert guard.power_on_timeout == receiver.DENON_POWER_ON_TIMEOUT_SECONDS == 1.5
    forward.assert_awaited_once()
