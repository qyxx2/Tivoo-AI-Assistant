"""B14 Guard telemetry remains bounded, turn-correlated and observation-only."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

from custom_components.tivoo.assist_satellite import TivooAssistSatellite
from custom_components.tivoo.audio_session import AudioSessionManager
from custom_components.tivoo.control_center.observer import ControlCenterObserver

START = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)


def _begin(
    observer: ControlCenterObserver, turn_id: str, session_id: str, *, parent=None
):
    observer.begin_turn(
        turn_id,
        session_id,
        parent_turn_id=parent,
        is_followup=parent is not None,
        mono=10.0,
    )
    observer.speech_started(turn_id, mono=10.0, started_at=START)


def test_guard_summary_aggregates_backend_without_private_features():
    observer = ControlCenterObserver()
    _begin(observer, "turn-1", "session-1")

    observer.guard_event(
        "turn-1",
        "anchor_ready",
        {
            "anchor_session_id": "session-1",
            "conversation_generation": 4,
            "state": "wait_target",
            "model_id": "campplus.onnx",
            "pcm": b"private",
            "embedding": [1.0, 2.0],
            "reference_feature": "private",
        },
        mono=10.1,
    )
    observer.guard_event(
        "turn-1",
        "analysis",
        {
            "decision": "target",
            "score": 0.82,
            "inference_ms": 40,
            "state": "target_active",
            "start_offset": 0,
            "end_offset": 32000,
        },
        mono=10.2,
    )
    observer.guard_event(
        "turn-1",
        "target_active",
        {
            "first_target_offset": 0,
            "last_target_offset": 32000,
            "state": "target_active",
        },
        mono=10.25,
    )
    observer.guard_event(
        "turn-1",
        "analysis",
        {
            "decision": "non_target",
            "score": 0.21,
            "inference_ms": 60,
            "state": "target_grace",
            "start_offset": 8000,
            "end_offset": 40000,
        },
        mono=10.3,
    )
    observer.guard_event(
        "turn-1",
        "target_ended",
        {
            "last_target_offset": 32000,
            "requested_end_offset": 40000,
            "state": "target_ended",
        },
        mono=10.4,
    )
    observer.endpoint_source("turn-1", "server_target", mono=10.5)
    summary = observer.terminate("turn-1", "cancelled", mono=11.0)

    guard = summary.milestones["guard"]
    assert summary.milestones["endpoint_source"] == "server_target"
    assert guard["anchor"]["status"] == "ready"
    assert guard["anchor"]["root_session_id"] == "session-1"
    assert guard["anchor"]["generation"] == 4
    assert guard["anchor"]["ready_ms"] == 100
    assert guard["first_target_offset"] == 0
    assert guard["last_target_offset"] == 32000
    assert guard["target_grace_ms"] == 300
    assert guard["target_ended_ms"] == 400
    assert guard["requested_end_offset"] == 40000
    assert guard["backend"]["decisions"] == {"target": 1, "non_target": 1}
    assert guard["backend"]["score"] == {"last": 0.21, "min": 0.21, "max": 0.82}
    assert guard["backend"]["inference_ms"] == {
        "last": 60,
        "p50": 40,
        "p95": 60,
    }

    serialized = json.dumps(summary.to_dict(), allow_nan=False)
    assert "private" not in serialized
    assert "pcm" not in serialized.lower()
    assert "embedding" not in serialized.lower()
    assert "reference_feature" not in serialized.lower()


def test_no_target_summary_records_bounded_cancel_evidence():
    observer = ControlCenterObserver()
    _begin(observer, "turn-no-target", "session-no-target")

    observer.guard_event(
        "turn-no-target",
        "no_target",
        {
            "anchor_session_id": "session-no-target",
            "deadline_ms": 4750,
            "evidence_ms": 4500,
            "last_analysis_end_offset": 152000,
            "private": "drop-me",
        },
        mono=14.8,
    )
    observer.endpoint_source("turn-no-target", "cancel", mono=14.9)
    summary = observer.terminate("turn-no-target", "cancelled", mono=15.0)

    guard = summary.milestones["guard"]
    assert summary.status == "cancelled"
    assert summary.milestones["endpoint_source"] == "cancel"
    assert guard["no_target"] == {"deadline_ms": 4750, "evidence_ms": 4500}
    assert guard["no_target_ms"] == 4800
    assert "drop-me" not in json.dumps(summary.to_dict())


def test_endpoint_source_is_first_terminal_classification_and_accepts_timeout_cancel():
    observer = ControlCenterObserver()
    for index, source in enumerate(("device", "server_target", "timeout", "cancel"), 1):
        turn_id = f"turn-{index}"
        _begin(observer, turn_id, f"session-{index}")
        observer.endpoint_source(turn_id, source, mono=10.2)
        observer.endpoint_source(turn_id, "cancel", mono=10.3)
        summary = observer.terminate(turn_id, "cancelled", mono=10.4)
        assert summary.milestones["endpoint_source"] == source


def test_followup_keeps_child_turn_identity_but_links_anchor_root_and_stale_is_ignored():
    observer = ControlCenterObserver()
    _begin(observer, "parent-turn", "root-session")
    observer.guard_event(
        "parent-turn",
        "anchor_ready",
        {
            "anchor_session_id": "root-session",
            "conversation_generation": 7,
            "state": "wait_target",
        },
        mono=10.1,
    )
    observer.terminate("parent-turn", "cancelled", mono=10.2)

    _begin(observer, "child-turn", "child-session", parent="parent-turn")
    observer.guard_event(
        "parent-turn",
        "fallback",
        {"reason": "stale", "state": "fallback"},
        mono=10.25,
    )
    observer.guard_event(
        "child-turn",
        "followup_anchor_reused",
        {
            "anchor_session_id": "root-session",
            "parent_session_id": "root-session",
            "conversation_generation": 7,
            "state": "wait_target",
        },
        mono=10.3,
    )
    summary = observer.terminate("child-turn", "cancelled", mono=10.4)

    assert summary.turn_id == "child-turn"
    assert summary.parent_turn_id == "parent-turn"
    assert summary.milestones["guard"]["anchor"] == {
        "status": "reused",
        "root_session_id": "root-session",
        "generation": 7,
        "reused_ms": 300,
    }
    assert "fallback_reason" not in summary.milestones["guard"]


class _Guard:
    def __init__(self):
        self.target_ended = None
        self.no_target = None
        self.guard_event = None

    def set_target_ended_callback(self, callback):
        self.target_ended = callback

    def set_no_target_callback(self, callback):
        self.no_target = callback

    def set_guard_event_callback(self, callback):
        self.guard_event = callback


async def test_assist_binds_guard_observer_and_correlates_only_current_session(hass):
    guard = _Guard()
    observer = Mock()
    manager = AudioSessionManager(Mock())
    adapter = SimpleNamespace(register_playback_handler=Mock())
    display = SimpleNamespace()
    entity = TivooAssistSatellite(
        "entry",
        manager,
        adapter,
        display,
        control_center=observer,
        target_speaker_guard=guard,
    )
    entity.hass = hass

    await entity.async_added_to_hass()
    try:
        assert guard.guard_event is not None
        entity.coordinator._session_id = "session-1"
        entity.coordinator._turn = SimpleNamespace(
            session_id="session-1",
            local_mode=True,
            context=SimpleNamespace(id="turn-1"),
        )
        guard.guard_event(
            "session-1",
            "anchor_ready",
            {"anchor_session_id": "session-1", "conversation_generation": 1},
        )
        observer.guard_event.assert_called_once()
        observer.guard_event.reset_mock()

        guard.guard_event(
            "retired-session",
            "fallback",
            {"reason": "stale"},
        )
        observer.guard_event.assert_not_called()
    finally:
        entity.coordinator._session_id = None
        entity.coordinator._turn = None
        await entity.async_will_remove_from_hass()

    assert guard.guard_event is None


def test_guard_lifecycle_time_is_relative_to_turn_start_not_speech_start():
    observer = ControlCenterObserver()
    observer.begin_turn(
        "turn-time",
        "session-time",
        parent_turn_id=None,
        is_followup=False,
        mono=8.0,
    )
    observer.guard_event(
        "turn-time",
        "anchor_ready",
        {
            "anchor_session_id": "session-time",
            "conversation_generation": 1,
        },
        mono=8.2,
    )
    observer.speech_started("turn-time", mono=10.0, started_at=START)
    summary = observer.terminate("turn-time", "cancelled", mono=10.1)

    assert summary.milestones["guard"]["anchor"]["ready_ms"] == 200


def test_last_target_offset_tracks_latest_active_target_before_turn_terminal():
    observer = ControlCenterObserver()
    _begin(observer, "turn-target", "session-target")
    observer.guard_event(
        "turn-target",
        "target_active",
        {
            "first_target_offset": 16000,
            "last_target_offset": 32000,
            "state": "target_active",
        },
        mono=10.1,
    )
    observer.guard_event(
        "turn-target",
        "analysis",
        {
            "decision": "target",
            "score": 0.9,
            "inference_ms": 20,
            "state": "target_active",
            "start_offset": 16000,
            "end_offset": 40000,
        },
        mono=10.2,
    )
    summary = observer.terminate("turn-target", "cancelled", mono=10.3)

    assert summary.milestones["guard"]["last_target_offset"] == 40000
