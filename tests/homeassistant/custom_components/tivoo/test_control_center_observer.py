"""Pure turn observation: identity, authoritative terminals and monotonic timing."""

import json
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone

import pytest
from custom_components.tivoo.control_center.models import (
    ConversationEvent,
    ToolRecord,
    TurnSummary,
)
from custom_components.tivoo.control_center.observer import ControlCenterObserver

START = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)


def begin(observer, turn_id="t1", *, parent=None):
    observer.begin_turn(
        turn_id, "s1", parent_turn_id=parent, is_followup=parent is not None
    )


def routed(observer, *, turn_id="t1", kind="action_done", speech=None, handled=True):
    observer.speech_started(turn_id, mono=10.0, started_at=START)
    observer.speech_ended(turn_id, mono=10.7)
    observer.stt_final(turn_id, "打开饮水机", mono=11.0)
    observer.local_route_finished(
        turn_id, handled=handled, response_kind=kind, speech=speech, mono=11.1
    )


@pytest.mark.parametrize(
    ("kind", "speech", "handled", "route", "response_kind", "prepare"),
    [
        ("action_done", None, True, "local", "action", "response_prepare_ms"),
        ("query_answer", "目前已开启", True, "local", "query", "response_prepare_ms"),
        ("sentence", "你好", True, "local", "sentence", "response_prepare_ms"),
        ("none", None, False, "qwen", "conversation", "qwen_prepare_ms"),
    ],
)
def test_main_timeline(kind, speech, handled, route, response_kind, prepare):
    """Dropping/replacing a real boundary must break the additive breakdown."""
    observer = ControlCenterObserver()
    begin(observer)
    routed(observer, kind=kind, speech=speech, handled=handled)
    assert observer.playback_state("t1", "playing", mono=11.5) is None
    assert observer.active("t1")
    summary = observer.playback_state("t1", "completed", mono=12.0)
    assert isinstance(summary, TurnSummary)
    assert summary.status == "success"
    assert summary.route == route
    assert summary.response_kind == response_kind
    assert summary.total_ms == 2000
    assert summary.started_at == START
    assert summary.segments == {
        "speech_capture_ms": 700,
        "stt_finalize_ms": 300,
        "local_route_ms": 100,
        prepare: 400,
        "playback_ms": 500,
    }
    assert summary.milestones["breakdown_partial"] is False
    assert summary.user_text == "打开饮水机"
    assert summary.assistant_text == (
        speech if response_kind in {"query", "sentence"} else None
    )
    assert summary.tools == ()  # Text never fabricates a tool.
    assert not observer.active("t1")
    assert observer.playback_state("t1", "completed", mono=13.0) is None
    if not handled:
        assert any(
            e.kind == "local" and e.source == "local" and "Qwen" in e.text
            for e in summary.events
        )


def test_followup_identity_and_late_events_stay_separate():
    observer = ControlCenterObserver()
    begin(observer)
    routed(observer)
    first = observer.playback_state("t1", "completed", mono=12.0)
    begin(observer, "t2", parent="t1")
    observer.speech_started("t2", mono=20.0, started_at=START + timedelta(seconds=10))
    observer.stt_final("t1", "旧文本", mono=20.5)
    assert observer.terminate("t1", "failed", mono=21.0) is None
    second = observer.terminate("t2", "interrupted", mono=21.0)
    begin(observer, "t3")
    third = observer.terminate("t3", "cancelled", mono=22.0)
    assert (
        first.turn_id,
        first.session_id,
        first.parent_turn_id,
        first.is_followup,
    ) == ("t1", "s1", None, False)
    assert (
        second.turn_id,
        second.parent_turn_id,
        second.is_followup,
        second.total_ms,
    ) == ("t2", "t1", True, 1000)
    assert second.user_text == ""
    assert (third.parent_turn_id, third.is_followup, third.total_ms) == (
        None,
        False,
        None,
    )


@pytest.mark.parametrize("status", ["failed", "cancelled", "interrupted"])
def test_explicit_termination_without_playback(status):
    observer = ControlCenterObserver()
    begin(observer)
    observer.speech_started("t1", mono=10.0, started_at=START)
    summary = observer.terminate(
        "t1", status, mono=10.2, failure={"category": "stt", "summary": "未能识别"}
    )
    assert summary.status == status
    assert summary.total_ms == 200
    assert summary.failure == {"category": "stt", "summary": "未能识别"}
    assert summary.route == "unresolved"
    assert not observer.active("t1")


def test_no_speech_start_means_no_total_or_wallclock_guess():
    observer = ControlCenterObserver()
    begin(observer)
    observer.stt_final("t1", "你好", mono=11.0)
    summary = observer.terminate("t1", "failed", mono=12.0)
    assert summary.total_ms is None
    assert summary.started_at is None
    assert summary.events[0].offset_ms is None
    assert summary.milestones["breakdown_partial"] is True


def test_missing_marker_keeps_total_without_inventing_segments():
    observer = ControlCenterObserver()
    begin(observer)
    observer.speech_started("t1", mono=10.0, started_at=START)
    observer.stt_final("t1", "你好", mono=11.0)
    observer.local_route_finished(
        "t1", handled=True, response_kind="query_answer", speech="你好", mono=11.1
    )
    summary = observer.playback_state("t1", "completed", mono=12.0)
    assert summary.total_ms == 2000
    assert summary.segments == {"local_route_ms": 100}
    assert summary.milestones["breakdown_partial"] is True


@pytest.mark.parametrize("missing", ["text", "route"])
def test_completed_alone_cannot_claim_success(missing):
    observer = ControlCenterObserver()
    begin(observer)
    observer.speech_started("t1", mono=10.0, started_at=START)
    if missing == "route":
        observer.stt_final("t1", "你好", mono=11.0)
    assert observer.playback_state("t1", "completed", mono=12.0) is None
    assert observer.active("t1")
    assert observer.terminate("t1", "failed", mono=12.0).status == "failed"


@pytest.mark.parametrize(
    "state",
    [
        "queued",
        "started",
        "eof",
        "tts_end",
        "response_completed",
        "failed",
        "interrupted",
    ],
)
def test_only_playback_completed_freezes_success(state):
    observer = ControlCenterObserver()
    begin(observer)
    routed(observer)
    assert observer.playback_state("t1", state, mono=11.5) is None
    assert observer.active("t1")


@pytest.mark.parametrize(
    ("kind", "result"), [("partial_action_done", "partial"), ("error", "failed")]
)
def test_local_failure_not_overwritten_by_completed_feedback(kind, result):
    observer = ControlCenterObserver()
    begin(observer)
    routed(observer, kind=kind)
    summary = observer.playback_state("t1", "completed", mono=12.0)
    assert summary.status == "failed"
    assert summary.failure["category"] == "local"
    assert any(e.source == "local" and e.result == result for e in summary.events)


def test_duplicate_marks_and_transcript_cannot_reset_clock_or_add_events():
    observer = ControlCenterObserver()
    begin(observer)
    routed(observer)
    begin(observer)  # A duplicate begin cannot erase the draft.
    observer.speech_started("t1", mono=11.2, started_at=START + timedelta(days=1))
    observer.stt_final("t1", "重复文本", mono=11.3)
    observer.playback_state("t1", "playing", mono=11.5)
    observer.playback_state("t1", "playing", mono=11.8)
    summary = observer.playback_state("t1", "completed", mono=12.0)
    assert summary.total_ms == 2000
    assert summary.started_at == START
    assert summary.segments["playback_ms"] == 500
    assert [e.text for e in summary.events if e.kind == "user"] == ["打开饮水机"]
    assert summary.events[0].offset_ms == 1000


@pytest.mark.parametrize("bad", [9.0, float("nan"), float("inf")])
def test_invalid_terminal_time_cannot_produce_duration(bad):
    observer = ControlCenterObserver()
    begin(observer)
    routed(observer)
    summary = observer.terminate("t1", "failed", mono=bad)
    assert summary.total_ms is None
    assert summary.milestones["breakdown_partial"] is True


def test_reverse_marker_is_not_a_negative_segment():
    observer = ControlCenterObserver()
    begin(observer)
    observer.speech_started("t1", mono=10.0, started_at=START)
    observer.speech_ended("t1", mono=9.0)
    observer.stt_final("t1", "你好", mono=11.0)
    observer.local_route_finished(
        "t1", handled=True, response_kind="sentence", speech="你好", mono=11.1
    )
    summary = observer.playback_state("t1", "completed", mono=12.0)
    assert "speech_capture_ms" not in summary.segments
    assert "stt_finalize_ms" not in summary.segments
    assert summary.milestones["breakdown_partial"] is True


def test_empty_stt_does_not_route_or_make_user_event():
    observer = ControlCenterObserver()
    begin(observer)
    observer.stt_final("t1", "   ", mono=11.0)
    summary = observer.terminate("t1", "failed", mono=12.0)
    assert summary.user_text == ""
    assert summary.events == ()


def test_serialization_is_json_safe_utc_and_detached_from_frozen_record():
    event = ConversationEvent(
        offset_ms=10,
        kind="tool",
        source="local",
        text="已调用",
        result="unknown",
        tool_call_id="local:1",
    )
    tool = ToolRecord(
        tool_call_id="local:1",
        source="local",
        internal_name="switch.turn_on",
        display_text="打开 饮水机",
        result="unknown",
        targets=["switch.water"],
        duration_ms=None,
        result_summary=None,
    )
    segments = {"local_route_ms": 100}
    failure = {"category": "local", "summary": "部分完成"}
    summary = TurnSummary(
        turn_id="t1",
        session_id="s1",
        parent_turn_id=None,
        is_followup=False,
        started_at=START.astimezone(timezone(timedelta(hours=8))),
        route="local",
        response_kind="action",
        status="failed",
        user_text="打开饮水机",
        assistant_text=None,
        total_ms=100,
        segments=segments,
        milestones={"breakdown_partial": True},
        events=[event],
        tools=[tool],
        failure=failure,
    )
    segments["local_route_ms"] = 999
    failure["summary"] = "mutated"
    data = json.loads(json.dumps(summary.to_dict(), allow_nan=False))
    assert data["schema_version"] == 1
    assert data["started_at"] == "2026-11-26T10:00:00+00:00"
    assert data["events"][0] == {
        "offset_ms": 10,
        "kind": "tool",
        "source": "local",
        "text": "已调用",
        "result": "unknown",
        "tool_call_id": "local:1",
    }
    assert data["tools"][0]["targets"] == ["switch.water"]
    assert data["segments"] == {"local_route_ms": 100}
    assert data["failure"]["summary"] == "部分完成"
    data["segments"]["local_route_ms"] = 888
    assert summary.segments["local_route_ms"] == 100
    with pytest.raises((FrozenInstanceError, AttributeError)):
        summary.status = "success"
    with pytest.raises(TypeError):
        summary.segments["new"] = 1
    with pytest.raises((FrozenInstanceError, AttributeError)):
        tool.result = "success"
    with pytest.raises((FrozenInstanceError, AttributeError)):
        event.text = "changed"


def test_failure_retains_only_bounded_category_and_summary():
    observer = ControlCenterObserver()
    begin(observer)
    summary = observer.terminate(
        "t1",
        "failed",
        mono=12.0,
        failure={
            "category": "qwen",
            "summary": "x" * 1000,
            "token": "secret",
            "traceback": "private",
        },
    )
    assert set(summary.failure) == {"category", "summary"}
    assert len(summary.failure["summary"]) <= 256


def test_late_earlier_stage_cannot_create_negative_breakdown():
    observer = ControlCenterObserver()
    begin(observer)
    observer.speech_started("t1", mono=10.0, started_at=START)
    observer.stt_final("t1", "你好", mono=11.0)
    observer.speech_ended("t1", mono=11.2)
    observer.local_route_finished(
        "t1", handled=True, response_kind="query_answer", speech="你好", mono=11.3
    )
    summary = observer.playback_state("t1", "completed", mono=12.0)
    assert "stt_finalize_ms" not in summary.segments
    assert "speech_capture_ms" not in summary.segments
    assert summary.total_ms == 2000
    assert summary.milestones["breakdown_partial"] is True


def test_terminate_cannot_bypass_playback_success_gate():
    observer = ControlCenterObserver()
    begin(observer)
    routed(observer)
    with pytest.raises(ValueError):
        observer.terminate("t1", "success", mono=12.0)
    assert observer.active("t1")


def test_failure_does_not_stringify_provider_payloads():
    class ProviderPayload:
        def __str__(self):
            raise AssertionError("Provider payloads must never be stringified")

    observer = ControlCenterObserver()
    begin(observer)
    summary = observer.terminate(
        "t1",
        "failed",
        mono=12.0,
        failure={
            "category": ProviderPayload(),
            "summary": {"token": "secret", "traceback": ["private"]},
        },
    )
    assert summary.failure == {"category": "unknown", "summary": ""}


@pytest.mark.parametrize(
    "milestones",
    [
        {"observed": {"x"}},
        {"observed": object()},
        {1: "invalid key"},
        {"observed": float("nan")},
        {"observed": float("inf")},
    ],
)
def test_summary_rejects_non_json_milestones(milestones):
    observer = ControlCenterObserver()
    begin(observer)
    summary = observer.terminate("t1", "failed", mono=12.0)
    from dataclasses import replace

    with pytest.raises((TypeError, ValueError)):
        replace(summary, milestones=milestones)


def test_nested_json_milestones_are_frozen_and_serialized_as_copies():
    from dataclasses import replace

    observer = ControlCenterObserver()
    begin(observer)
    summary = observer.terminate("t1", "failed", mono=12.0)
    original = {"details": [{"duration_ms": 1.5, "available": True, "missing": None}]}
    summary = replace(summary, milestones=original)
    original["details"][0]["duration_ms"] = 999
    data = json.loads(json.dumps(summary.to_dict(), allow_nan=False))
    assert data["milestones"]["details"] == [
        {"duration_ms": 1.5, "available": True, "missing": None}
    ]
    with pytest.raises(TypeError):
        summary.milestones["details"][0]["duration_ms"] = 222
