"""B12 production wiring from Guard target-end to normal local STT EOF."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from custom_components.tivoo.assist_satellite import TivooAssistSatellite
from custom_components.tivoo.audio_session import AudioSessionManager
from test_audio_session import SESSION_1, SESSION_2
from test_p68_local_session import activity, gate, local_start


class _Guard:
    def __init__(self) -> None:
        self.target_ended = None
        self.no_target = None
        self.guard_event = None
        self.activities = []
        self.session_ends = []

    def set_target_ended_callback(self, callback) -> None:
        self.target_ended = callback

    def set_no_target_callback(self, callback) -> None:
        self.no_target = callback

    def set_guard_event_callback(self, callback) -> None:
        self.guard_event = callback

    def on_activity(self, session_id: str, state: str) -> None:
        self.activities.append((session_id, state))

    def on_session_end(self, session_id: str, reason: str) -> None:
        self.session_ends.append((session_id, reason))


async def test_target_end_callback_seals_only_current_turn_and_drains_normally(hass):
    stop = AsyncMock()
    manager = AudioSessionManager(stop)
    guard = _Guard()
    observer = Mock()
    display = SimpleNamespace(update_voice=Mock())
    adapter = SimpleNamespace(register_playback_handler=Mock())
    entity = TivooAssistSatellite(
        "entry",
        manager,
        adapter,
        display,
        control_center=observer,
        target_speaker_guard=guard,
    )
    entity.hass = hass

    await manager.async_start_session(
        local_start(), persistent=True, local_mode=True
    )
    await manager.async_handle_gate(gate())

    async with manager.audio_subscription(
        SESSION_1, start=0, on_pull=AsyncMock()
    ) as audio:
        pending = asyncio.create_task(anext(audio))
        await asyncio.sleep(0)
        await manager.async_handle_activity(activity("speech_start"))
        await manager.async_push_pcm(SESSION_1, b"a" * 640)
        assert await pending == b"a" * 640

        await entity.async_added_to_hass()
        assert guard.target_ended is not None
        entity.coordinator._session_id = SESSION_1
        entity.coordinator._turn = SimpleNamespace(
            session_id=SESSION_1,
            local_mode=True,
            context=SimpleNamespace(id="turn-1"),
        )

        assert not await guard.target_ended(SESSION_2, 640)
        assert manager.local_endpoint_source(SESSION_1) is None
        assert not observer.speech_ended.called

        assert await guard.target_ended(SESSION_1, 640)
        assert manager.local_endpoint_source(SESSION_1) == "server_target"
        assert manager.local_logical_end_offset(SESSION_1) == 640
        assert not manager.local_input_drained(SESSION_1)
        assert [part async for part in audio] == []
        assert manager.local_input_drained(SESSION_1)
        observer.endpoint_source.assert_called_once()
        source_args, source_kwargs = observer.endpoint_source.call_args
        assert source_args == ("turn-1", "server_target")
        assert isinstance(source_kwargs["mono"], float)
        observer.speech_ended.assert_called_once()
        args, kwargs = observer.speech_ended.call_args
        assert args == ("turn-1",)
        assert isinstance(kwargs["mono"], float)
        # Endpoint seals audio input, but listening stays visible until STT_END.
        display.update_voice.assert_not_called()
        assert guard.activities[-1] == (SESSION_1, "speech_end")
        stop.assert_awaited_once_with(SESSION_1, "server_target")

    entity.coordinator._session_id = None
    entity.coordinator._turn = None
    await entity.async_will_remove_from_hass()
    assert guard.target_ended is None
    assert guard.no_target is None
    assert guard.guard_event is None


async def test_no_target_callback_stops_only_the_current_local_turn(hass):
    ingress = SimpleNamespace(
        on_activity=None,
        on_end=None,
        on_local_start=None,
        on_gate=None,
        async_stop_session=AsyncMock(),
        async_shutdown=AsyncMock(),
    )
    guard = _Guard()
    display = SimpleNamespace()
    adapter = SimpleNamespace(register_playback_handler=Mock())
    entity = TivooAssistSatellite(
        "entry",
        ingress,
        adapter,
        display,
        target_speaker_guard=guard,
    )
    entity.hass = hass
    await entity.async_added_to_hass()

    entity.coordinator._session_id = SESSION_1
    entity.coordinator._turn = SimpleNamespace(
        session_id=SESSION_1,
        local_mode=True,
    )
    assert guard.no_target is not None

    assert not await guard.no_target(SESSION_2)
    ingress.async_stop_session.assert_not_awaited()

    assert await guard.no_target(SESSION_1)
    ingress.async_stop_session.assert_awaited_once_with(
        SESSION_1, "no_target_speaker"
    )

    entity.coordinator._session_id = None
    entity.coordinator._turn = None
    await entity.async_will_remove_from_hass()
    assert guard.no_target is None
