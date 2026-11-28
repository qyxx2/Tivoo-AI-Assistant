from __future__ import annotations

from collections.abc import Iterable

import numpy as np
from sherpa_wyoming.config import ServiceConfig
from sherpa_wyoming.models import TargetActivityModel
from sherpa_wyoming.providers.target_activity import (
    TARGET_ANCHOR,
    TARGET_ANCHOR_READY,
    TARGET_DECISION,
    TARGET_WINDOW,
    TargetActivityProvider,
)
from wyoming.event import Event

ANCHOR_SESSION = "11111111-1111-4111-8111-111111111111"
COMMAND_SESSION = "22222222-2222-4222-8222-222222222222"
FOLLOWUP_SESSION = "33333333-3333-4333-8333-333333333333"
MODEL_HASH = "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25"


class FakeStream:
    def __init__(self) -> None:
        self.rate: int | None = None
        self.samples: list[float] = []
        self.finished = False

    def accept_waveform(self, rate: int, samples) -> None:
        self.rate = rate
        self.samples = list(samples)

    def input_finished(self) -> None:
        self.finished = True


class FakeExtractor:
    def __init__(
        self,
        outputs: Iterable[list[float]],
        *,
        ready: Iterable[bool] | None = None,
    ) -> None:
        self.outputs = iter(outputs)
        self.ready = iter(ready or [])
        self.streams: list[FakeStream] = []
        self.compute_calls = 0

    def create_stream(self) -> FakeStream:
        stream = FakeStream()
        self.streams.append(stream)
        return stream

    def is_ready(self, stream: FakeStream) -> bool:
        try:
            return next(self.ready)
        except StopIteration:
            return True

    def compute(self, stream: FakeStream) -> list[float]:
        self.compute_calls += 1
        return next(self.outputs)


def _pcm(sample_count: int, value: int = 1000) -> bytes:
    return np.full(sample_count, value, dtype="<i2").tobytes()


def _anchor_event(**data_overrides) -> Event:
    data = {
        "anchor_session_id": ANCHOR_SESSION,
        "sample_rate": 16_000,
        "width": 2,
        "channels": 1,
        "wake_word_length_samples": 8_000,
        "wake_event_offset_samples": 16_000,
        **data_overrides,
    }
    return Event(type=TARGET_ANCHOR, data=data, payload=_pcm(32_000))


def _window_event(
    *,
    session_id: str = COMMAND_SESSION,
    start_offset: int = 0,
    pcm: bytes | None = None,
) -> Event:
    payload = _pcm(16_000) if pcm is None else pcm
    return Event(
        type=TARGET_WINDOW,
        data={
            "session_id": session_id,
            "start_offset": start_offset,
            "end_offset": start_offset + len(payload),
        },
        payload=payload,
    )


def _provider(
    extractor: FakeExtractor | None,
    *,
    unavailable_reason: str | None = None,
) -> TargetActivityProvider:
    model = None
    if extractor is not None:
        model = TargetActivityModel(
            extractor=extractor,
            model_id="3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx",
            sha256=MODEL_HASH,
        )
    return TargetActivityProvider(
        ServiceConfig(wake_word_phrase="test", target_activity_model="speaker/model.onnx"),
        model,
        unavailable_reason,
    )


def test_anchor_uses_bootstrap_slice_and_returns_only_model_metadata() -> None:
    extractor = FakeExtractor([[3.0, 4.0]])
    session = _provider(extractor).create_session()

    response = session.prepare_anchor(_anchor_event())

    assert response.type == TARGET_ANCHOR_READY
    assert response.data == {
        "status": "ready",
        "model_id": "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx",
        "model_hash": MODEL_HASH,
        "reason": None,
    }
    assert response.payload is None
    assert extractor.compute_calls == 1
    assert extractor.streams[0].rate == 16_000
    assert extractor.streams[0].finished is True
    assert len(extractor.streams[0].samples) == 12_800


def test_unavailable_model_degrades_anchor_without_throwing() -> None:
    session = _provider(None, unavailable_reason="asset_error:model missing").create_session()

    response = session.prepare_anchor(_anchor_event())

    assert response.type == TARGET_ANCHOR_READY
    assert response.data["status"] == "degraded"
    assert response.data["reason"] == "asset_error:model missing"
    late = session.analyze(_window_event())
    assert late.data["decision"] == "degraded"
    assert late.data["reason"] == "asset_error:model missing"


def test_duplicate_anchor_does_not_replace_existing_embedding() -> None:
    extractor = FakeExtractor([[1.0, 0.0], [1.0, 0.0]])
    session = _provider(extractor).create_session()
    assert session.prepare_anchor(_anchor_event()).data["status"] == "ready"

    duplicate = session.prepare_anchor(
        _anchor_event(anchor_session_id="44444444-4444-4444-8444-444444444444")
    )
    decision = session.analyze(_window_event())

    assert duplicate.data["status"] == "degraded"
    assert duplicate.data["reason"] == "duplicate_anchor"
    assert extractor.compute_calls == 2
    assert decision.data["decision"] == "target"


def test_window_before_anchor_ready_is_degraded() -> None:
    extractor = FakeExtractor([[1.0, 0.0]])
    session = _provider(extractor).create_session()

    response = session.analyze(_window_event())

    assert response.type == TARGET_DECISION
    assert response.data["decision"] == "degraded"
    assert response.data["reason"] == "anchor_not_ready"
    assert extractor.compute_calls == 0


def test_window_decision_has_uncertain_band_and_echoes_audio_offsets() -> None:
    for embedding, expected, expected_score in (
        ([1.0, 0.0], "target", 1.0),
        ([0.0, 1.0], "non_target", 0.0),
        ([0.3, (1.0 - 0.3**2) ** 0.5], "uncertain", 0.3),
    ):
        extractor = FakeExtractor([[1.0, 0.0], embedding])
        session = _provider(extractor).create_session()
        assert session.prepare_anchor(_anchor_event()).data["status"] == "ready"

        response = session.analyze(_window_event(start_offset=64_000))

        assert response.type == TARGET_DECISION
        assert response.data["decision"] == expected
        assert response.data["session_id"] == COMMAND_SESSION
        assert response.data["start_offset"] == 64_000
        assert response.data["end_offset"] == 96_000
        assert abs(response.data["score"] - expected_score) < 1e-6
        assert response.data["inference_ms"] >= 0
        assert response.data["reason"] is None


def test_insufficient_window_is_not_non_target() -> None:
    extractor = FakeExtractor([[1.0, 0.0]], ready=[True, False])
    session = _provider(extractor).create_session()
    assert session.prepare_anchor(_anchor_event()).data["status"] == "ready"

    response = session.analyze(_window_event())

    assert response.data["decision"] == "insufficient_speech"
    assert response.data["score"] is None
    assert response.data["reason"] == "embedding_not_ready"


def test_window_requires_exact_pcm_geometry_and_session_boundary() -> None:
    extractor = FakeExtractor([[1.0, 0.0], [1.0, 0.0]])
    session = _provider(extractor).create_session()
    assert session.prepare_anchor(_anchor_event()).data["status"] == "ready"

    bad_size = session.analyze(_window_event(pcm=_pcm(15_999)))
    bad_offset = session.analyze(
        Event(
            type=TARGET_WINDOW,
            data={
                "session_id": COMMAND_SESSION,
                "start_offset": 0,
                "end_offset": 31_998,
            },
            payload=_pcm(16_000),
        )
    )

    assert bad_size.data["decision"] == "degraded"
    assert bad_size.data["reason"] == "window_size"
    assert bad_offset.data["decision"] == "degraded"
    assert bad_offset.data["reason"] == "offset_mismatch"


def test_followup_session_can_start_at_zero_but_midstream_session_swap_degrades() -> None:
    extractor = FakeExtractor(
        [[1.0, 0.0], [1.0, 0.0], [1.0, 0.0], [1.0, 0.0]]
    )
    session = _provider(extractor).create_session()
    assert session.prepare_anchor(_anchor_event()).data["status"] == "ready"
    assert session.analyze(_window_event()).data["decision"] == "target"

    swapped = session.analyze(
        _window_event(session_id=FOLLOWUP_SESSION, start_offset=32_000)
    )
    followup = session.analyze(
        _window_event(session_id=FOLLOWUP_SESSION, start_offset=0)
    )

    assert swapped.data["decision"] == "degraded"
    assert swapped.data["reason"] == "session_mismatch"
    assert followup.data["decision"] == "target"


def test_close_releases_anchor_and_makes_late_windows_degraded() -> None:
    extractor = FakeExtractor([[1.0, 0.0]])
    session = _provider(extractor).create_session()
    assert session.prepare_anchor(_anchor_event()).data["status"] == "ready"

    session.close()
    response = session.analyze(_window_event())

    assert response.data["decision"] == "degraded"
    assert response.data["reason"] == "closed"


def test_inference_exception_degrades_current_target_session() -> None:
    class FailingExtractor(FakeExtractor):
        def compute(self, stream: FakeStream) -> list[float]:
            if self.compute_calls == 0:
                self.compute_calls += 1
                return [1.0, 0.0]
            self.compute_calls += 1
            raise RuntimeError("simulated inference failure")

    extractor = FailingExtractor([])
    session = _provider(extractor).create_session()
    assert session.prepare_anchor(_anchor_event()).data["status"] == "ready"

    failed = session.analyze(_window_event())
    late = session.analyze(_window_event(start_offset=32_000))

    assert failed.data["decision"] == "degraded"
    assert failed.data["reason"] == "inference_error:RuntimeError"
    assert late.data["decision"] == "degraded"
    assert late.data["reason"] == "inference_error:RuntimeError"
    reanchor = session.prepare_anchor(
        _anchor_event(anchor_session_id="44444444-4444-4444-8444-444444444444")
    )
    assert reanchor.data["status"] == "degraded"
    assert reanchor.data["reason"] == "inference_error:RuntimeError"
