"""Wyoming client for the optional wake-anchored target-activity backend."""

from __future__ import annotations

import asyncio
import math
from collections import deque
from dataclasses import dataclass
from typing import Any

from wyoming.client import AsyncTcpClient
from wyoming.event import Event

from .models import GuardDecision, SpeakerAnalysis
from .reference import WakeReference

TARGET_ANCHOR = "tivoo.target_anchor"
TARGET_ANCHOR_READY = "tivoo.target_anchor_ready"
TARGET_WINDOW = "tivoo.target_window"
TARGET_DECISION = "tivoo.target_decision"

_SAMPLE_RATE = 16_000
_SAMPLE_WIDTH = 2
_CHANNELS = 1


class TargetActivityBackendError(RuntimeError):
    """The target-activity service is unavailable for this Guard session."""


class TargetActivityProtocolError(TargetActivityBackendError):
    """The target-activity service returned a malformed response."""


@dataclass(frozen=True, slots=True)
class AnchorReady:
    """Result of creating one connection-local ephemeral wake anchor."""

    status: str
    model_id: str | None
    model_hash: str | None
    reason: str | None


class TargetActivityClient:
    """One Wyoming connection carrying one ephemeral anchor and its windows."""

    def __init__(self, host: str, port: int) -> None:
        self._host = host
        self._port = port
        self._client: AsyncTcpClient | None = None
        self._lock = asyncio.Lock()
        self._stale_requests: deque[tuple[str, int, int]] = deque(maxlen=4)

    async def async_open(self, anchor: WakeReference) -> AnchorReady:
        """Connect and create the connection-local wake anchor."""
        async with self._lock:
            if self._client is not None:
                raise TargetActivityBackendError(
                    "target activity client is already open"
                )

            self._stale_requests.clear()
            client = AsyncTcpClient(self._host, self._port)
            try:
                await client.connect()
                await client.write_event(
                    Event(
                        type=TARGET_ANCHOR,
                        data={
                            "anchor_session_id": anchor.session_id,
                            "sample_rate": _SAMPLE_RATE,
                            "width": _SAMPLE_WIDTH,
                            "channels": _CHANNELS,
                            "wake_word_length_samples": anchor.wake_word_length_samples,
                            "wake_event_offset_samples": anchor.wake_event_offset_samples,
                        },
                        payload=anchor.pcm,
                    )
                )
                event = await client.read_event()
                if event is None:
                    raise TargetActivityBackendError(
                        "target activity service disconnected during anchor setup"
                    )
                ready = self._parse_anchor_ready(event)
            except asyncio.CancelledError:
                await client.disconnect()
                raise
            except Exception:
                await client.disconnect()
                raise

            self._client = client
            return ready

    async def async_analyze(
        self,
        session_id: str,
        start_offset: int,
        end_offset: int,
        pcm: bytes,
    ) -> SpeakerAnalysis:
        """Analyze one exact ingress window and ignore stale prior replies."""
        async with self._lock:
            client = self._client
            if client is None:
                raise TargetActivityBackendError("target activity client is not open")
            if (
                type(start_offset) is not int
                or type(end_offset) is not int
                or start_offset < 0
                or end_offset <= start_offset
                or start_offset % _SAMPLE_WIDTH
                or end_offset % _SAMPLE_WIDTH
                or end_offset - start_offset != len(pcm)
                or not pcm
                or len(pcm) % _SAMPLE_WIDTH
            ):
                raise ValueError("target activity window geometry is invalid")

            request_identity = (session_id, start_offset, end_offset)
            wrote_request = False
            try:
                await client.write_event(
                    Event(
                        type=TARGET_WINDOW,
                        data={
                            "session_id": session_id,
                            "start_offset": start_offset,
                            "end_offset": end_offset,
                        },
                        payload=pcm,
                    )
                )
                wrote_request = True

                while True:
                    event = await client.read_event()
                    if event is None:
                        raise TargetActivityBackendError(
                            "target activity service disconnected during analysis"
                        )
                    if event.type == "error":
                        data = event.data or {}
                        code = data.get("code") or "error"
                        raise TargetActivityBackendError(
                            f"target activity service error: {code}"
                        )
                    if event.type != TARGET_DECISION:
                        raise TargetActivityProtocolError(
                            f"unexpected target activity response: {event.type}"
                        )

                    data = event.data
                    if not isinstance(data, dict):
                        raise TargetActivityProtocolError(
                            "target activity decision data is missing"
                        )
                    response_identity = (
                        data.get("session_id"),
                        data.get("start_offset"),
                        data.get("end_offset"),
                    )
                    if response_identity == request_identity:
                        return self._parse_analysis(data, start_offset, end_offset)
                    if response_identity in self._stale_requests:
                        self._stale_requests.remove(response_identity)
                        continue
                    raise TargetActivityProtocolError(
                        "target activity response offset/session identity does not match request"
                    )
            except asyncio.CancelledError:
                if wrote_request:
                    self._stale_requests.append(request_identity)
                raise

    async def async_close(self) -> None:
        """Close the owned Wyoming connection."""
        async with self._lock:
            client = self._client
            self._client = None
            self._stale_requests.clear()
            if client is not None:
                await client.disconnect()

    @staticmethod
    def _parse_anchor_ready(event: Event) -> AnchorReady:
        if event.type == "error":
            data = event.data or {}
            code = data.get("code") or "error"
            raise TargetActivityBackendError(f"target activity service error: {code}")
        if event.type != TARGET_ANCHOR_READY or not isinstance(event.data, dict):
            raise TargetActivityProtocolError(
                f"unexpected target anchor response: {event.type}"
            )

        data = event.data
        status = data.get("status")
        reason = data.get("reason")
        model_id = data.get("model_id")
        model_hash = data.get("model_hash")
        if status not in {"ready", "degraded"}:
            raise TargetActivityProtocolError("target anchor status is invalid")
        if reason is not None and not isinstance(reason, str):
            raise TargetActivityProtocolError("target anchor reason is invalid")
        if model_id is not None and not isinstance(model_id, str):
            raise TargetActivityProtocolError("target anchor model_id is invalid")
        if model_hash is not None and not isinstance(model_hash, str):
            raise TargetActivityProtocolError("target anchor model_hash is invalid")
        return AnchorReady(
            status=status,
            model_id=model_id,
            model_hash=model_hash,
            reason=reason,
        )

    @staticmethod
    def _parse_analysis(
        data: dict[str, Any], start_offset: int, end_offset: int
    ) -> SpeakerAnalysis:
        if (
            data.get("start_offset") != start_offset
            or data.get("end_offset") != end_offset
        ):
            raise TargetActivityProtocolError(
                "target activity response offset does not match request"
            )
        try:
            decision = GuardDecision(data.get("decision"))
        except (TypeError, ValueError) as err:
            raise TargetActivityProtocolError(
                "target activity decision is invalid"
            ) from err

        score = data.get("score")
        if score is not None:
            if type(score) not in (int, float) or not math.isfinite(float(score)):
                raise TargetActivityProtocolError("target activity score is invalid")
            score = float(score)

        reason = data.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise TargetActivityProtocolError("target activity reason is invalid")

        return SpeakerAnalysis(
            decision=decision,
            start_offset=start_offset,
            end_offset=end_offset,
            score=score,
            reason=reason,
        )
