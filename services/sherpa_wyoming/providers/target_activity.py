from __future__ import annotations

import math
import time
import uuid
from typing import Any

import numpy as np
from wyoming.event import Event

from ..config import ServiceConfig
from ..models import TargetActivityModel

TARGET_ANCHOR = "tivoo.target_anchor"
TARGET_ANCHOR_READY = "tivoo.target_anchor_ready"
TARGET_WINDOW = "tivoo.target_window"
TARGET_DECISION = "tivoo.target_decision"

_SAMPLE_RATE = 16_000
_SAMPLE_WIDTH = 2
_CHANNELS = 1
_BYTES_PER_SAMPLE = _SAMPLE_WIDTH


class _EmbeddingNotReady(RuntimeError):
    pass


class TargetActivityProvider:
    """Creates connection-local target activity sessions around one optional model."""

    def __init__(
        self,
        config: ServiceConfig,
        model: TargetActivityModel | None,
        unavailable_reason: str | None,
    ) -> None:
        self.config = config
        self.model = model
        self.unavailable_reason = unavailable_reason

    def create_session(self) -> TargetActivitySession:
        return TargetActivitySession(
            self.config,
            self.model,
            self.unavailable_reason,
        )


class TargetActivitySession:
    """One Wyoming connection owns at most one ephemeral wake anchor."""

    def __init__(
        self,
        config: ServiceConfig,
        model: TargetActivityModel | None,
        unavailable_reason: str | None,
    ) -> None:
        self._config = config
        self._model = model
        self._unavailable_reason = unavailable_reason or "unavailable"
        self._anchor_session_id: str | None = None
        self._anchor_embedding: tuple[float, ...] | None = None
        self._window_session_id: str | None = None
        self._degraded_reason: str | None = None
        self._closed = False

    def prepare_anchor(self, event: Event) -> Event:
        if self._closed:
            return self._anchor_ready("degraded", "closed")
        if self._degraded_reason is not None:
            return self._anchor_ready("degraded", self._degraded_reason)
        if self._anchor_embedding is not None:
            return self._anchor_ready("degraded", "duplicate_anchor")
        if self._model is None:
            self.degrade(self._unavailable_reason)
            return self._anchor_ready("degraded", self._degraded_reason)

        try:
            anchor_session_id = _canonical_uuid(event.data.get("anchor_session_id"))
            _require_audio_format(event.data)
            wake_word_length = _positive_int(
                event.data.get("wake_word_length_samples"),
                "wake_word_length_samples",
            )
            wake_event_offset = _nonnegative_int(
                event.data.get("wake_event_offset_samples"),
                "wake_event_offset_samples",
            )
            samples = _pcm_samples(event.payload)
            if wake_event_offset > len(samples):
                raise ValueError("wake_event_offset")
            pre_samples = _SAMPLE_RATE * self._config.target_activity_pre_margin_ms // 1000
            post_samples = (
                _SAMPLE_RATE * self._config.target_activity_post_margin_ms // 1000
            )
            start = max(0, wake_event_offset - wake_word_length - pre_samples)
            end = min(len(samples), wake_event_offset + post_samples)
            if end <= start:
                raise ValueError("anchor_geometry")
            embedding = self._embed(samples[start:end])
        except _EmbeddingNotReady:
            self.degrade("embedding_not_ready")
            return self._anchor_ready("degraded", self._degraded_reason)
        except ValueError as exc:
            self.degrade(str(exc))
            return self._anchor_ready("degraded", self._degraded_reason)
        except Exception as exc:  # noqa: BLE001
            self.degrade(f"anchor_inference_error:{type(exc).__name__}")
            return self._anchor_ready("degraded", self._degraded_reason)

        self._anchor_session_id = anchor_session_id
        self._anchor_embedding = embedding
        return self._anchor_ready("ready", None)

    def analyze(self, event: Event) -> Event:
        session_id = event.data.get("session_id")
        start_offset = event.data.get("start_offset")
        end_offset = event.data.get("end_offset")

        if self._closed:
            return self._decision(
                "degraded", session_id, start_offset, end_offset, None, 0.0, "closed"
            )
        if self._degraded_reason is not None:
            return self._decision(
                "degraded",
                session_id,
                start_offset,
                end_offset,
                None,
                0.0,
                self._degraded_reason,
            )
        if self._anchor_embedding is None:
            return self._decision(
                "degraded",
                session_id,
                start_offset,
                end_offset,
                None,
                0.0,
                "anchor_not_ready",
            )

        try:
            session_id = _canonical_uuid(session_id)
            start_offset = _nonnegative_int(start_offset, "start_offset")
            end_offset = _nonnegative_int(end_offset, "end_offset")
            payload = event.payload or b""
            expected_bytes = (
                _SAMPLE_RATE
                * _BYTES_PER_SAMPLE
                * self._config.target_activity_window_ms
                // 1000
            )
            if len(payload) != expected_bytes:
                return self._decision(
                    "degraded",
                    session_id,
                    start_offset,
                    end_offset,
                    None,
                    0.0,
                    "window_size",
                )
            if start_offset % _BYTES_PER_SAMPLE or end_offset % _BYTES_PER_SAMPLE:
                return self._decision(
                    "degraded",
                    session_id,
                    start_offset,
                    end_offset,
                    None,
                    0.0,
                    "offset_alignment",
                )
            if end_offset - start_offset != len(payload):
                return self._decision(
                    "degraded",
                    session_id,
                    start_offset,
                    end_offset,
                    None,
                    0.0,
                    "offset_mismatch",
                )
            if self._window_session_id is not None and session_id != self._window_session_id:
                if start_offset != 0:
                    return self._decision(
                        "degraded",
                        session_id,
                        start_offset,
                        end_offset,
                        None,
                        0.0,
                        "session_mismatch",
                    )
                self._window_session_id = session_id
            elif self._window_session_id is None:
                self._window_session_id = session_id

            samples = _pcm_samples(payload)
            started = time.perf_counter()
            try:
                embedding = self._embed(samples)
            except _EmbeddingNotReady:
                elapsed_ms = (time.perf_counter() - started) * 1000
                return self._decision(
                    "insufficient_speech",
                    session_id,
                    start_offset,
                    end_offset,
                    None,
                    elapsed_ms,
                    "embedding_not_ready",
                )
            score = sum(
                left * right
                for left, right in zip(
                    self._anchor_embedding, embedding, strict=True
                )
            )
            if not math.isfinite(score):
                raise ValueError("non_finite_score")
            score = max(-1.0, min(1.0, score))
            if score >= self._config.target_activity_target_threshold:
                decision = "target"
            elif score <= self._config.target_activity_non_target_threshold:
                decision = "non_target"
            else:
                decision = "uncertain"
            elapsed_ms = (time.perf_counter() - started) * 1000
            return self._decision(
                decision,
                session_id,
                start_offset,
                end_offset,
                score,
                elapsed_ms,
                None,
            )
        except ValueError as exc:
            return self._decision(
                "degraded",
                session_id,
                start_offset,
                end_offset,
                None,
                0.0,
                str(exc),
            )
        except Exception as exc:  # noqa: BLE001
            self.degrade(f"inference_error:{type(exc).__name__}")
            return self._decision(
                "degraded",
                session_id,
                start_offset,
                end_offset,
                None,
                0.0,
                self._degraded_reason,
            )

    def degrade_event(self, event: Event, reason: str) -> Event:
        """Terminally degrade this connection and preserve request correlation."""

        self.degrade(reason)
        if event.type == TARGET_ANCHOR:
            return self._anchor_ready("degraded", reason)
        return self._decision(
            "degraded",
            event.data.get("session_id"),
            event.data.get("start_offset"),
            event.data.get("end_offset"),
            None,
            0.0,
            reason,
        )

    def degrade(self, reason: str) -> None:
        self._degraded_reason = reason
        self._anchor_session_id = None
        self._anchor_embedding = None
        self._window_session_id = None

    def close(self) -> None:
        self._closed = True
        self._anchor_session_id = None
        self._anchor_embedding = None
        self._window_session_id = None
        self._degraded_reason = None

    def _embed(self, samples: np.ndarray) -> tuple[float, ...]:
        assert self._model is not None
        stream = self._model.extractor.create_stream()
        stream.accept_waveform(_SAMPLE_RATE, samples)
        stream.input_finished()
        if not self._model.extractor.is_ready(stream):
            raise _EmbeddingNotReady
        values = tuple(float(value) for value in self._model.extractor.compute(stream))
        norm = math.sqrt(sum(value * value for value in values))
        if not values or not math.isfinite(norm) or norm <= 0:
            raise ValueError("invalid_embedding")
        return tuple(value / norm for value in values)

    def _anchor_ready(self, status: str, reason: str | None) -> Event:
        return Event(
            type=TARGET_ANCHOR_READY,
            data={
                "status": status,
                "model_id": self._model.model_id if self._model is not None else None,
                "model_hash": self._model.sha256 if self._model is not None else None,
                "reason": reason,
            },
        )

    @staticmethod
    def _decision(
        decision: str,
        session_id: Any,
        start_offset: Any,
        end_offset: Any,
        score: float | None,
        inference_ms: float,
        reason: str | None,
    ) -> Event:
        return Event(
            type=TARGET_DECISION,
            data={
                "decision": decision,
                "session_id": session_id,
                "start_offset": start_offset,
                "end_offset": end_offset,
                "score": score,
                "inference_ms": inference_ms,
                "reason": reason,
            },
        )


def _canonical_uuid(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("session_id")  # noqa: TRY004 - protocol value validation
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError("session_id") from exc
    canonical = str(parsed)
    if canonical != value.lower():
        raise ValueError("session_id")
    return canonical


def _require_audio_format(data: dict[str, Any]) -> None:
    if (
        data.get("sample_rate"),
        data.get("width"),
        data.get("channels"),
    ) != (_SAMPLE_RATE, _SAMPLE_WIDTH, _CHANNELS):
        raise ValueError("audio_format")


def _positive_int(value: Any, name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(name)
    return value


def _nonnegative_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(name)
    return value


def _pcm_samples(payload: bytes | None) -> np.ndarray:
    if not payload or len(payload) % _BYTES_PER_SAMPLE:
        raise ValueError("audio_format")
    samples = np.frombuffer(payload, dtype="<i2").astype(np.float32)
    samples /= 32_768.0
    return samples
