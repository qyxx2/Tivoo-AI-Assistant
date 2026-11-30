from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from custom_components.tivoo import local_pipeline
from custom_components.tivoo.target_speaker.backend import (
    TARGET_ANCHOR,
    TARGET_ANCHOR_READY,
    TARGET_DECISION,
    TARGET_WINDOW,
    TargetActivityBackendError,
    TargetActivityClient,
    TargetActivityProtocolError,
)
from custom_components.tivoo.target_speaker.models import GuardDecision, SpeakerAnalysis
from custom_components.tivoo.target_speaker.reference import WakeReference
from custom_components.tivoo.target_speaker.window import BoundedWindowScheduler
from wyoming.event import Event, async_read_event, async_write_event

ANCHOR_SESSION = "11111111-1111-4111-8111-111111111111"
COMMAND_SESSION = "22222222-2222-4222-8222-222222222222"
NEXT_SESSION = "33333333-3333-4333-8333-333333333333"


def _reference() -> WakeReference:
    return WakeReference(
        session_id=ANCHOR_SESSION,
        total_pcm_bytes=64_000,
        wake_word_length_samples=8_000,
        wake_event_offset_samples=16_000,
        reference_start_afe_sample=123_456,
        pcm=b"\x01\x00" * 32_000,
    )


def _analysis(session_id: str, start_offset: int, end_offset: int) -> SpeakerAnalysis:
    return SpeakerAnalysis(
        decision=GuardDecision.TARGET,
        start_offset=start_offset,
        end_offset=end_offset,
        score=0.75,
    )


def test_resolve_target_service_reuses_selected_device_stt_provider(
    monkeypatch,
) -> None:
    hass = object()
    pipeline = SimpleNamespace(stt_engine="stt.device")
    provider = SimpleNamespace(
        available=True,
        service=SimpleNamespace(host="192.0.2.10", port=10400),
    )
    calls: list[tuple[object, str]] = []

    def validate(arg_hass, entry_id):
        calls.append((arg_hass, entry_id))
        return "select.tivoo_pipeline", "pipeline-id"

    monkeypatch.setattr(local_pipeline, "validate_tivoo_local_pipeline", validate)
    monkeypatch.setattr(local_pipeline, "async_get_pipeline", lambda *_: pipeline)
    monkeypatch.setattr(
        local_pipeline.stt, "async_get_speech_to_text_entity", lambda *_: provider
    )

    assert local_pipeline.resolve_tivoo_device_stt_service(hass, "entry") == (
        "192.0.2.10",
        10400,
    )
    assert calls == [(hass, "entry")]


def test_resolve_target_service_fails_closed_for_provider_race(monkeypatch) -> None:
    hass = object()
    pipeline = SimpleNamespace(stt_engine="stt.device")
    monkeypatch.setattr(
        local_pipeline,
        "validate_tivoo_local_pipeline",
        lambda *_: ("select.tivoo_pipeline", "pipeline-id"),
    )
    monkeypatch.setattr(local_pipeline, "async_get_pipeline", lambda *_: pipeline)
    monkeypatch.setattr(
        local_pipeline.stt, "async_get_speech_to_text_entity", lambda *_: None
    )

    with pytest.raises(ValueError, match="provider is unavailable"):
        local_pipeline.resolve_tivoo_device_stt_service(hass, "entry")


@pytest.mark.enable_socket
async def test_target_client_round_trip_uses_custom_wyoming_events() -> None:
    wire: list[Event] = []
    peer_closed = asyncio.Event()

    async def connection(reader, writer):
        try:
            anchor = await async_read_event(reader)
            assert anchor is not None
            wire.append(anchor)
            await async_write_event(
                Event(
                    type=TARGET_ANCHOR_READY,
                    data={
                        "status": "ready",
                        "model_id": "campplus.onnx",
                        "model_hash": "abc123",
                        "reason": None,
                    },
                ),
                writer,
            )
            window = await async_read_event(reader)
            assert window is not None
            wire.append(window)
            await async_write_event(
                Event(
                    type=TARGET_DECISION,
                    data={
                        "decision": "target",
                        "session_id": COMMAND_SESSION,
                        "start_offset": 8_000,
                        "end_offset": 40_000,
                        "score": 0.81,
                        "inference_ms": 120.0,
                        "reason": None,
                    },
                ),
                writer,
            )
            await reader.read()
        finally:
            peer_closed.set()
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(connection, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = TargetActivityClient("127.0.0.1", port)
    try:
        ready = await client.async_open(_reference())
        result = await client.async_analyze(
            COMMAND_SESSION, 8_000, 40_000, b"\x02\x00" * 16_000
        )
        assert ready.status == "ready"
        assert ready.model_id == "campplus.onnx"
        assert ready.model_hash == "abc123"
        assert result == SpeakerAnalysis(
            decision=GuardDecision.TARGET,
            start_offset=8_000,
            end_offset=40_000,
            score=0.81,
            reason=None,
        )

        assert wire[0].type == TARGET_ANCHOR
        assert wire[0].data == {
            "anchor_session_id": ANCHOR_SESSION,
            "sample_rate": 16_000,
            "width": 2,
            "channels": 1,
            "wake_word_length_samples": 8_000,
            "wake_event_offset_samples": 16_000,
        }
        assert wire[0].payload == _reference().pcm
        assert wire[1].type == TARGET_WINDOW
        assert wire[1].data == {
            "session_id": COMMAND_SESSION,
            "start_offset": 8_000,
            "end_offset": 40_000,
        }
        assert len(wire[1].payload or b"") == 32_000
    finally:
        await client.async_close()
        await asyncio.wait_for(peer_closed.wait(), 1)
        server.close()
        await server.wait_closed()


@pytest.mark.enable_socket
async def test_target_client_rejects_malformed_matching_reply() -> None:
    async def connection(reader, writer):
        try:
            assert (await async_read_event(reader)).type == TARGET_ANCHOR
            await async_write_event(
                Event(
                    type=TARGET_ANCHOR_READY,
                    data={
                        "status": "ready",
                        "model_id": "campplus.onnx",
                        "model_hash": "abc123",
                        "reason": None,
                    },
                ),
                writer,
            )
            assert (await async_read_event(reader)).type == TARGET_WINDOW
            await async_write_event(
                Event(
                    type=TARGET_DECISION,
                    data={
                        "decision": "target",
                        "session_id": COMMAND_SESSION,
                        "start_offset": 0,
                        "end_offset": 31_998,
                        "score": 0.9,
                        "reason": None,
                    },
                ),
                writer,
            )
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(connection, "127.0.0.1", 0)
    client = TargetActivityClient("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        await client.async_open(_reference())
        with pytest.raises(TargetActivityProtocolError, match="offset"):
            await client.async_analyze(COMMAND_SESSION, 0, 32_000, b"\x00\x00" * 16_000)
    finally:
        await client.async_close()
        server.close()
        await server.wait_closed()


@pytest.mark.enable_socket
async def test_cancelled_analysis_drops_late_reply_before_new_session() -> None:
    first_seen = asyncio.Event()
    release_first = asyncio.Event()

    async def connection(reader, writer):
        try:
            assert (await async_read_event(reader)).type == TARGET_ANCHOR
            await async_write_event(
                Event(
                    type=TARGET_ANCHOR_READY,
                    data={
                        "status": "ready",
                        "model_id": "campplus.onnx",
                        "model_hash": "abc123",
                        "reason": None,
                    },
                ),
                writer,
            )
            first = await async_read_event(reader)
            assert first is not None and first.type == TARGET_WINDOW
            first_seen.set()
            await release_first.wait()
            await async_write_event(
                Event(
                    type=TARGET_DECISION,
                    data={
                        "decision": "target",
                        "session_id": COMMAND_SESSION,
                        "start_offset": 0,
                        "end_offset": 32_000,
                        "score": 0.7,
                        "reason": None,
                    },
                ),
                writer,
            )
            second = await async_read_event(reader)
            assert second is not None and second.data["session_id"] == NEXT_SESSION
            await async_write_event(
                Event(
                    type=TARGET_DECISION,
                    data={
                        "decision": "non_target",
                        "session_id": NEXT_SESSION,
                        "start_offset": 0,
                        "end_offset": 32_000,
                        "score": 0.1,
                        "reason": None,
                    },
                ),
                writer,
            )
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(connection, "127.0.0.1", 0)
    client = TargetActivityClient("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        await client.async_open(_reference())
        old = asyncio.create_task(
            client.async_analyze(COMMAND_SESSION, 0, 32_000, b"\x00\x00" * 16_000)
        )
        await asyncio.wait_for(first_seen.wait(), 1)
        old.cancel()
        with pytest.raises(asyncio.CancelledError):
            await old

        new = asyncio.create_task(
            client.async_analyze(NEXT_SESSION, 0, 32_000, b"\x01\x00" * 16_000)
        )
        release_first.set()
        result = await asyncio.wait_for(new, 1)
        assert result.decision is GuardDecision.NON_TARGET
        assert result.start_offset == 0
        assert result.end_offset == 32_000
    finally:
        await client.async_close()
        server.close()
        await server.wait_closed()


class _RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, int, bytes]] = []

    async def async_analyze(self, session_id, start_offset, end_offset, pcm):
        self.calls.append((session_id, start_offset, end_offset, pcm))
        return _analysis(session_id, start_offset, end_offset)


class _BlockingClient(_RecordingClient):
    def __init__(self) -> None:
        super().__init__()
        self.first_seen = asyncio.Event()
        self.release = asyncio.Event()
        self.second_seen = asyncio.Event()

    async def async_analyze(self, session_id, start_offset, end_offset, pcm):
        self.calls.append((session_id, start_offset, end_offset, pcm))
        if len(self.calls) == 1:
            self.first_seen.set()
            await self.release.wait()
        else:
            self.second_seen.set()
        return _analysis(session_id, start_offset, end_offset)


def _feed_20ms_frames(
    scheduler: BoundedWindowScheduler,
    *,
    session_id: str = COMMAND_SESSION,
    first_frame: int = 0,
    count: int,
) -> None:
    for frame in range(first_frame, first_frame + count):
        scheduler.on_pcm(session_id, frame * 640, b"\x01\x00" * 320)


async def test_scheduler_forms_1000ms_windows_on_250ms_steps() -> None:
    client = _RecordingClient()
    analyses: list[SpeakerAnalysis] = []
    degraded: list[str] = []
    scheduler = BoundedWindowScheduler(
        client,
        on_analysis=lambda _session_id, analysis: analyses.append(analysis),
        on_degraded=lambda _session_id, reason: degraded.append(reason),
    )
    try:
        _feed_20ms_frames(scheduler, count=50)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert [(call[1], call[2], len(call[3])) for call in client.calls] == [
            (0, 32_000, 32_000)
        ]

        _feed_20ms_frames(scheduler, first_frame=50, count=13)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert [(call[1], call[2], len(call[3])) for call in client.calls] == [
            (0, 32_000, 32_000),
            (8_000, 40_000, 32_000),
        ]
        assert len(analyses) == 2
        assert not degraded
    finally:
        await scheduler.async_close()


async def test_scheduler_keeps_one_inflight_and_only_latest_pending_window() -> None:
    client = _BlockingClient()
    analyses: list[SpeakerAnalysis] = []
    scheduler = BoundedWindowScheduler(
        client,
        on_analysis=lambda _session_id, analysis: analyses.append(analysis),
        on_degraded=lambda *_: None,
    )
    try:
        _feed_20ms_frames(scheduler, count=50)
        await asyncio.wait_for(client.first_seen.wait(), 1)

        _feed_20ms_frames(scheduler, first_frame=50, count=50)
        assert len(client.calls) == 1
        client.release.set()
        await asyncio.wait_for(client.second_seen.wait(), 1)
        await asyncio.sleep(0)

        assert [(call[1], call[2]) for call in client.calls] == [
            (0, 32_000),
            (32_000, 64_000),
        ]
        assert len(analyses) == 2
    finally:
        await scheduler.async_close()


async def test_scheduler_stale_inference_degrades_instead_of_delivering_result(
    monkeypatch,
) -> None:
    now = 0.0
    monkeypatch.setattr(
        "custom_components.tivoo.target_speaker.window.time",
        SimpleNamespace(monotonic=lambda: now),
    )

    class SlowClient(_RecordingClient):
        async def async_analyze(self, session_id, start_offset, end_offset, pcm):
            nonlocal now
            self.calls.append((session_id, start_offset, end_offset, pcm))
            now = 0.02
            return _analysis(session_id, start_offset, end_offset)

    client = SlowClient()
    analyses: list[SpeakerAnalysis] = []
    degraded: list[str] = []
    scheduler = BoundedWindowScheduler(
        client,
        on_analysis=lambda _session_id, analysis: analyses.append(analysis),
        on_degraded=lambda _session_id, reason: degraded.append(reason),
        freshness_ms=10,
    )
    try:
        _feed_20ms_frames(scheduler, count=50)
        for _ in range(10):
            if degraded:
                break
            await asyncio.sleep(0)
        assert analyses == []
        assert degraded == ["stale_result"]
    finally:
        await scheduler.async_close()


async def test_scheduler_isolates_analysis_callback_failure_from_ingress() -> None:
    client = _RecordingClient()
    degraded: list[str] = []

    def broken_callback(_session_id, _analysis):
        raise RuntimeError("runtime callback failed")

    scheduler = BoundedWindowScheduler(
        client,
        on_analysis=broken_callback,
        on_degraded=lambda _session_id, reason: degraded.append(reason),
    )
    try:
        _feed_20ms_frames(scheduler, count=50)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert degraded == ["analysis_callback_error:RuntimeError"]
        # Once degraded, additional observer frames are a no-op and never throw.
        _feed_20ms_frames(scheduler, first_frame=50, count=10)
        assert len(client.calls) == 1
    finally:
        await scheduler.async_close()


@pytest.mark.enable_socket
async def test_target_client_surfaces_server_degraded_decision() -> None:
    async def connection(reader, writer):
        try:
            assert (await async_read_event(reader)).type == TARGET_ANCHOR
            await async_write_event(
                Event(
                    type=TARGET_ANCHOR_READY,
                    data={
                        "status": "ready",
                        "model_id": "campplus.onnx",
                        "model_hash": "abc123",
                        "reason": None,
                    },
                ),
                writer,
            )
            assert (await async_read_event(reader)).type == TARGET_WINDOW
            await async_write_event(
                Event(
                    type=TARGET_DECISION,
                    data={
                        "decision": "degraded",
                        "session_id": COMMAND_SESSION,
                        "start_offset": 0,
                        "end_offset": 32_000,
                        "score": None,
                        "inference_ms": 0.0,
                        "reason": "server_busy",
                    },
                ),
                writer,
            )
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(connection, "127.0.0.1", 0)
    client = TargetActivityClient("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        await client.async_open(_reference())
        result = await client.async_analyze(
            COMMAND_SESSION, 0, 32_000, b"\x00\x00" * 16_000
        )
        assert result.decision is GuardDecision.DEGRADED
        assert result.reason == "server_busy"
    finally:
        await client.async_close()
        server.close()
        await server.wait_closed()


@pytest.mark.enable_socket
async def test_target_client_disconnect_during_analysis_is_backend_error() -> None:
    async def connection(reader, writer):
        assert (await async_read_event(reader)).type == TARGET_ANCHOR
        await async_write_event(
            Event(
                type=TARGET_ANCHOR_READY,
                data={
                    "status": "ready",
                    "model_id": "campplus.onnx",
                    "model_hash": "abc123",
                    "reason": None,
                },
            ),
            writer,
        )
        assert (await async_read_event(reader)).type == TARGET_WINDOW
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(connection, "127.0.0.1", 0)
    client = TargetActivityClient("127.0.0.1", server.sockets[0].getsockname()[1])
    try:
        await client.async_open(_reference())
        with pytest.raises(TargetActivityBackendError, match="disconnected"):
            await client.async_analyze(COMMAND_SESSION, 0, 32_000, b"\x00\x00" * 16_000)
    finally:
        await client.async_close()
        server.close()
        await server.wait_closed()
