"""Bounded PCM window scheduler for wake-anchored target activity."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Protocol

from .models import SpeakerAnalysis

_SAMPLE_RATE = 16_000
_SAMPLE_WIDTH = 2
_BYTES_PER_SECOND = _SAMPLE_RATE * _SAMPLE_WIDTH

DEFAULT_WINDOW_MS = 1_000
DEFAULT_STEP_MS = 250
DEFAULT_FRESHNESS_MS = 500


class TargetAnalysisBackend(Protocol):
    """Minimal backend contract consumed by the scheduler."""

    async def async_analyze(
        self,
        session_id: str,
        start_offset: int,
        end_offset: int,
        pcm: bytes,
    ) -> SpeakerAnalysis: ...


AnalysisCallback = Callable[[str, SpeakerAnalysis], None | Awaitable[None]]
DegradedCallback = Callable[[str, str], None | Awaitable[None]]


@dataclass(frozen=True, slots=True)
class _Candidate:
    session_id: str
    start_offset: int
    end_offset: int
    pcm: bytes
    created_at: float


class BoundedWindowScheduler:
    """Build overlapping windows while bounding work to in-flight + latest pending."""

    def __init__(
        self,
        backend: TargetAnalysisBackend,
        *,
        on_analysis: AnalysisCallback,
        on_degraded: DegradedCallback,
        window_ms: int = DEFAULT_WINDOW_MS,
        step_ms: int = DEFAULT_STEP_MS,
        freshness_ms: int = DEFAULT_FRESHNESS_MS,
    ) -> None:
        if (
            type(window_ms) is not int
            or type(step_ms) is not int
            or type(freshness_ms) is not int
            or window_ms <= 0
            or step_ms <= 0
            or freshness_ms <= 0
            or step_ms > window_ms
        ):
            raise ValueError("target activity scheduler timing is invalid")

        window_bytes = _BYTES_PER_SECOND * window_ms
        step_bytes = _BYTES_PER_SECOND * step_ms
        if window_bytes % 1000 or step_bytes % 1000:
            raise ValueError("target activity scheduler timing must align to PCM bytes")

        self._backend = backend
        self._on_analysis = on_analysis
        self._on_degraded = on_degraded
        self._window_bytes = window_bytes // 1000
        self._step_bytes = step_bytes // 1000
        self._freshness_seconds = freshness_ms / 1000

        self._session_id: str | None = None
        self._buffer = bytearray()
        self._buffer_start_offset = 0
        self._stream_end_offset = 0
        self._next_window_end_offset = 0

        self._task: asyncio.Task[None] | None = None
        self._pending: _Candidate | None = None
        self._degraded = False
        self._closed = False

    def on_pcm(self, session_id: str, start_offset: int, pcm: bytes) -> None:
        """Observe accepted local ingress PCM without owning its consumer."""
        if self._closed or self._degraded:
            return
        try:
            self._on_pcm(session_id, start_offset, pcm)
        except Exception as err:  # noqa: BLE001 - observer must not break ingress
            self._mark_degraded(f"observer_error:{type(err).__name__}")

    def _on_pcm(self, session_id: str, start_offset: int, pcm: bytes) -> None:
        if (
            not isinstance(session_id, str)
            or not session_id
            or type(start_offset) is not int
            or start_offset < 0
            or start_offset % _SAMPLE_WIDTH
            or not isinstance(pcm, bytes)
            or not pcm
            or len(pcm) % _SAMPLE_WIDTH
        ):
            raise ValueError("invalid PCM observer frame")

        if self._session_id is None:
            self._session_id = session_id
            self._buffer_start_offset = start_offset
            self._stream_end_offset = start_offset
            self._next_window_end_offset = start_offset + self._window_bytes
        elif session_id != self._session_id:
            raise ValueError("PCM observer session changed without reset")

        if start_offset != self._stream_end_offset:
            raise ValueError("PCM observer offset is discontinuous")

        self._buffer.extend(pcm)
        self._stream_end_offset += len(pcm)

        while self._next_window_end_offset <= self._stream_end_offset:
            window_start = self._next_window_end_offset - self._window_bytes
            relative_start = window_start - self._buffer_start_offset
            relative_end = self._next_window_end_offset - self._buffer_start_offset
            if (
                relative_start < 0
                or relative_end > len(self._buffer)
                or relative_end - relative_start != self._window_bytes
            ):
                raise ValueError("rolling PCM window is unavailable")

            candidate = _Candidate(
                session_id=session_id,
                start_offset=window_start,
                end_offset=self._next_window_end_offset,
                pcm=bytes(self._buffer[relative_start:relative_end]),
                created_at=time.monotonic(),
            )
            self._submit_candidate(candidate)
            self._next_window_end_offset += self._step_bytes

        earliest_needed = self._next_window_end_offset - self._window_bytes
        trim = earliest_needed - self._buffer_start_offset
        if trim > 0:
            del self._buffer[:trim]
            self._buffer_start_offset += trim

    def _submit_candidate(self, candidate: _Candidate) -> None:
        task = self._task
        if task is None or task.done():
            self._task = asyncio.create_task(
                self._run(candidate),
                name="Tivoo target activity window scheduler",
            )
            return
        self._pending = candidate

    async def _run(self, candidate: _Candidate) -> None:
        current: _Candidate | None = candidate
        while current is not None and not self._closed and not self._degraded:
            if self._is_stale(current):
                self._mark_degraded("stale_pending")
                return
            try:
                inference_started = time.monotonic()
                analysis = await self._backend.async_analyze(
                    current.session_id,
                    current.start_offset,
                    current.end_offset,
                    current.pcm,
                )
                analysis = replace(
                    analysis,
                    inference_ms=max(
                        0, round((time.monotonic() - inference_started) * 1000)
                    ),
                )
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - backend is fail-open
                self._mark_degraded(f"backend_error:{type(err).__name__}")
                return

            if self._is_stale(current):
                self._mark_degraded("stale_result")
                return

            try:
                callback_result = self._on_analysis(current.session_id, analysis)
                if inspect.isawaitable(callback_result):
                    await callback_result
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - callback is isolated
                self._mark_degraded(f"analysis_callback_error:{type(err).__name__}")
                return

            current = self._pending
            self._pending = None

    def _is_stale(self, candidate: _Candidate) -> bool:
        return time.monotonic() - candidate.created_at > self._freshness_seconds

    def _mark_degraded(self, reason: str) -> None:
        if self._degraded or self._closed:
            return
        self._degraded = True
        self._pending = None
        session_id = self._session_id
        if session_id is None:
            return
        try:
            result = self._on_degraded(session_id, reason)
        except Exception:  # noqa: BLE001 - degraded callback is best-effort
            return
        if inspect.isawaitable(result):
            asyncio.create_task(
                self._consume_callback(result),
                name="Tivoo target activity degraded callback",
            )

    @staticmethod
    async def _consume_callback(result: Awaitable[None]) -> None:
        try:
            await result
        except Exception:  # noqa: BLE001 - async degraded callback is best-effort
            return

    async def async_close(self) -> None:
        """Cancel scheduler-owned work and release all buffered PCM."""
        self._closed = True
        self._pending = None
        self._buffer.clear()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
