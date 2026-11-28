"""B6 wake-reference fragment codec and bounded assembler contracts."""

import struct
import uuid

import pytest
from custom_components.tivoo.target_speaker.reference import (
    MAX_FRAGMENT_PAYLOAD_BYTES,
    MAX_REFERENCE_PCM_BYTES,
    WakeReferenceAssembler,
    WakeReferenceFragment,
)

SESSION_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SESSION_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
HEADER = struct.Struct("<36sIIIIQ")


def _payload(
    session_id: str,
    total: int,
    offset: int,
    pcm: bytes,
    *,
    wake_length: int = 1,
    wake_offset: int = 0,
    afe_start: int = 123456,
) -> bytes:
    return HEADER.pack(
        session_id.encode("ascii"),
        total,
        offset,
        wake_length,
        wake_offset,
        afe_start,
    ) + pcm


def _fragments(session_id: str, pcm: bytes):
    chunk = MAX_FRAGMENT_PAYLOAD_BYTES - HEADER.size
    assert chunk > 0 and chunk % 2 == 0
    for offset in range(0, len(pcm), chunk):
        piece = pcm[offset : offset + chunk]
        yield WakeReferenceFragment.decode(
            _payload(
                session_id,
                len(pcm),
                offset,
                piece,
                wake_length=1600,
                wake_offset=2000,
            )
        )


def test_fragment_decodes_fixed_little_endian_header_and_pcm():
    pcm = bytes(range(32))
    fragment = WakeReferenceFragment.decode(
        _payload(SESSION_A, len(pcm), 0, pcm, wake_length=12, wake_offset=15)
    )

    assert fragment.session_id == SESSION_A
    assert fragment.total_pcm_bytes == 32
    assert fragment.fragment_offset_bytes == 0
    assert fragment.wake_word_length_samples == 12
    assert fragment.wake_event_offset_samples == 15
    assert fragment.reference_start_afe_sample == 123456
    assert fragment.pcm == pcm


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        (_payload(str(uuid.UUID(SESSION_A)).upper(), 2, 0, b"\x00\x00"), "canonical"),
        (_payload(SESSION_A, MAX_REFERENCE_PCM_BYTES + 2, 0, b"\x00\x00"), "total"),
        (_payload(SESSION_A, 3, 0, b"\x00\x00"), "even"),
        (_payload(SESSION_A, 4, 1, b"\x00\x00"), "offset"),
        (_payload(SESSION_A, 4, 0, b"\x00\x00\x00"), "even"),
        (_payload(SESSION_A, 2, 0, b"\x00\x00", wake_length=2), "wake"),
        (_payload(SESSION_A, 2, 0, b"\x00\x00", wake_offset=2), "wake"),
        (b"x" * (MAX_FRAGMENT_PAYLOAD_BYTES + 1), "4096"),
    ],
)
def test_fragment_rejects_invalid_uuid_lengths_offsets_alignment_and_bounds(payload, match):
    with pytest.raises(ValueError, match=match):
        WakeReferenceFragment.decode(payload)


def test_assembler_reassembles_maximum_reference_from_bounded_fragments():
    pcm = bytes(index % 251 for index in range(MAX_REFERENCE_PCM_BYTES))
    assembler = WakeReferenceAssembler()
    assembler.start_session(SESSION_A)

    completed = None
    count = 0
    for fragment in _fragments(SESSION_A, pcm):
        count += 1
        result = assembler.push(fragment)
        if result is not None:
            assert completed is None
            completed = result

    assert count == 16
    assert completed is not None
    assert completed.session_id == SESSION_A
    assert completed.pcm == pcm
    assert completed.total_pcm_bytes == MAX_REFERENCE_PCM_BYTES
    assert completed.wake_word_length_samples == 1600
    assert completed.wake_event_offset_samples == 2000
    assert completed.reference_start_afe_sample == 123456


@pytest.mark.parametrize("mode", ["gap", "duplicate", "metadata"])
def test_assembler_rejects_broken_current_reference_and_does_not_complete(mode):
    assembler = WakeReferenceAssembler()
    assembler.start_session(SESSION_A)
    first = WakeReferenceFragment.decode(
        _payload(SESSION_A, 8, 0, b"\x01\x00\x02\x00")
    )
    assert assembler.push(first) is None

    if mode == "gap":
        bad = WakeReferenceFragment.decode(
            _payload(SESSION_A, 8, 6, b"\x04\x00")
        )
    elif mode == "duplicate":
        bad = first
    else:
        bad = WakeReferenceFragment.decode(
            _payload(
                SESSION_A,
                8,
                4,
                b"\x03\x00\x04\x00",
                wake_length=2,
            )
        )

    with pytest.raises(ValueError):
        assembler.push(bad)

    with pytest.raises(ValueError, match="failed"):
        assembler.push(
            WakeReferenceFragment.decode(
                _payload(SESSION_A, 8, 4, b"\x03\x00\x04\x00")
            )
        )


def test_new_local_wake_supersedes_incomplete_reference_without_cross_session_mix():
    assembler = WakeReferenceAssembler()
    assembler.start_session(SESSION_A)
    assert (
        assembler.push(
            WakeReferenceFragment.decode(
                _payload(SESSION_A, 8, 0, b"\x01\x00\x02\x00")
            )
        )
        is None
    )

    assembler.start_session(SESSION_B)
    with pytest.raises(ValueError, match="stale"):
        assembler.push(
            WakeReferenceFragment.decode(
                _payload(SESSION_A, 8, 4, b"\x03\x00\x04\x00")
            )
        )

    complete = assembler.push(
        WakeReferenceFragment.decode(
            _payload(SESSION_B, 4, 0, b"\x05\x00\x06\x00")
        )
    )
    assert complete is not None
    assert complete.session_id == SESSION_B
    assert complete.pcm == b"\x05\x00\x06\x00"


def test_completed_session_accepts_only_one_authoritative_reference():
    assembler = WakeReferenceAssembler()
    assembler.start_session(SESSION_A)
    fragment = WakeReferenceFragment.decode(
        _payload(SESSION_A, 2, 0, b"\x01\x00", wake_length=1, wake_offset=0)
    )
    assert assembler.push(fragment) is not None

    with pytest.raises(ValueError, match="complete"):
        assembler.push(fragment)
