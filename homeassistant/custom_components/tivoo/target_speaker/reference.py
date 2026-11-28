"""Wake-reference wire codec and one-session bounded assembler."""

from __future__ import annotations

import struct
import uuid
from dataclasses import dataclass

MAX_FRAGMENT_PAYLOAD_BYTES = 4096
MAX_REFERENCE_PCM_BYTES = 64_000
_FRAGMENT_HEADER = struct.Struct("<36sIIIIQ")


def _canonical_session_id(value: str) -> str:
    try:
        parsed = uuid.UUID(value)
    except (AttributeError, ValueError) as err:
        raise ValueError("wake reference session_id must be a canonical UUID") from err
    canonical = str(parsed)
    if value != canonical:
        raise ValueError("wake reference session_id must be canonical")
    return canonical


@dataclass(frozen=True, slots=True)
class WakeReferenceFragment:
    """One validated TVIO wake-reference fragment."""

    session_id: str
    total_pcm_bytes: int
    fragment_offset_bytes: int
    wake_word_length_samples: int
    wake_event_offset_samples: int
    reference_start_afe_sample: int
    pcm: bytes

    @classmethod
    def decode(cls, payload: bytes) -> WakeReferenceFragment:
        if not isinstance(payload, bytes):
            raise TypeError("wake reference payload must be bytes")
        if len(payload) > MAX_FRAGMENT_PAYLOAD_BYTES:
            raise ValueError("wake reference fragment exceeds 4096 bytes")
        if len(payload) < _FRAGMENT_HEADER.size + 2:
            raise ValueError("wake reference fragment is truncated")

        (
            session_raw,
            total_pcm_bytes,
            fragment_offset_bytes,
            wake_word_length_samples,
            wake_event_offset_samples,
            reference_start_afe_sample,
        ) = _FRAGMENT_HEADER.unpack_from(payload)
        try:
            session_id = session_raw.decode("ascii")
        except UnicodeDecodeError as err:
            raise ValueError("wake reference session_id must be ASCII") from err
        session_id = _canonical_session_id(session_id)

        pcm = payload[_FRAGMENT_HEADER.size :]
        if (
            total_pcm_bytes <= 0
            or total_pcm_bytes > MAX_REFERENCE_PCM_BYTES
        ):
            raise ValueError("wake reference total PCM length is invalid")
        if total_pcm_bytes % 2:
            raise ValueError("wake reference total PCM length must be even")
        if fragment_offset_bytes % 2:
            raise ValueError("wake reference fragment offset must be even")
        if fragment_offset_bytes >= total_pcm_bytes:
            raise ValueError("wake reference fragment offset is outside total PCM")
        if not pcm or len(pcm) % 2:
            raise ValueError("wake reference fragment PCM length must be non-zero and even")
        if fragment_offset_bytes + len(pcm) > total_pcm_bytes:
            raise ValueError("wake reference fragment exceeds total PCM length")

        total_samples = total_pcm_bytes // 2
        if not 0 < wake_word_length_samples <= total_samples:
            raise ValueError("wake word length is outside wake reference PCM")
        if wake_event_offset_samples >= total_samples:
            raise ValueError("wake event offset is outside wake reference PCM")

        return cls(
            session_id=session_id,
            total_pcm_bytes=total_pcm_bytes,
            fragment_offset_bytes=fragment_offset_bytes,
            wake_word_length_samples=wake_word_length_samples,
            wake_event_offset_samples=wake_event_offset_samples,
            reference_start_afe_sample=reference_start_afe_sample,
            pcm=pcm,
        )


@dataclass(frozen=True, slots=True)
class WakeReference:
    """One complete ephemeral wake reference."""

    session_id: str
    total_pcm_bytes: int
    wake_word_length_samples: int
    wake_event_offset_samples: int
    reference_start_afe_sample: int
    pcm: bytes


@dataclass(frozen=True, slots=True)
class WakeReferenceFailure:
    """Explicit reference failure delivered without aborting the MIC session."""

    session_id: str | None
    reason: str


class WakeReferenceAssembler:
    """Assemble at most one authoritative reference for the current wake session."""

    def __init__(self) -> None:
        self._session_id: str | None = None
        self._metadata: tuple[int, int, int, int] | None = None
        self._buffer = bytearray()
        self._next_offset = 0
        self._failed = False
        self._complete = False

    @property
    def session_id(self) -> str | None:
        return self._session_id

    def start_session(self, session_id: str) -> None:
        session_id = _canonical_session_id(session_id)
        if session_id == self._session_id:
            return
        self._session_id = session_id
        self._metadata = None
        self._buffer.clear()
        self._next_offset = 0
        self._failed = False
        self._complete = False

    def clear(self) -> None:
        self._session_id = None
        self._metadata = None
        self._buffer.clear()
        self._next_offset = 0
        self._failed = False
        self._complete = False

    def _fail(self, message: str) -> None:
        self._metadata = None
        self._buffer.clear()
        self._next_offset = 0
        self._failed = True
        raise ValueError(message)

    def push(self, fragment: WakeReferenceFragment) -> WakeReference | None:
        if self._session_id is None:
            raise ValueError("wake reference arrived before a local wake session")
        if fragment.session_id != self._session_id:
            raise ValueError("stale wake reference session")
        if self._failed:
            raise ValueError("wake reference session already failed")
        if self._complete:
            raise ValueError("wake reference session already complete")

        metadata = (
            fragment.total_pcm_bytes,
            fragment.wake_word_length_samples,
            fragment.wake_event_offset_samples,
            fragment.reference_start_afe_sample,
        )
        if self._metadata is None:
            if fragment.fragment_offset_bytes != 0:
                self._fail("wake reference is missing its first fragment")
            self._metadata = metadata
        elif metadata != self._metadata:
            self._fail("wake reference metadata changed between fragments")

        if fragment.fragment_offset_bytes != self._next_offset:
            self._fail("wake reference fragment offset is not contiguous")

        self._buffer.extend(fragment.pcm)
        self._next_offset += len(fragment.pcm)
        if self._next_offset > fragment.total_pcm_bytes:
            self._fail("wake reference exceeded declared total PCM length")
        if self._next_offset != fragment.total_pcm_bytes:
            return None

        pcm = bytes(self._buffer)
        self._buffer.clear()
        self._complete = True
        return WakeReference(
            session_id=fragment.session_id,
            total_pcm_bytes=fragment.total_pcm_bytes,
            wake_word_length_samples=fragment.wake_word_length_samples,
            wake_event_offset_samples=fragment.wake_event_offset_samples,
            reference_start_afe_sample=fragment.reference_start_afe_sample,
            pcm=pcm,
        )
