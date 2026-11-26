"""B4 observes validated Qwen tool facts and final replies, never PCM/deltas."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from custom_components.tivoo.control_center.observer import ControlCenterObserver
from test_control_center_satellite import observed  # noqa: F401
from test_qwen_satellite import begin_turn, finish_turn, qwen_satellite  # noqa: F401


def draft():
    observer = ControlCenterObserver()
    observer.begin_turn("turn", "session", parent_turn_id=None, is_followup=False)
    observer.speech_started("turn", mono=10, started_at=datetime.now(UTC))
    observer.speech_ended("turn", mono=11)
    observer.stt_final("turn", "开灯", mono=12)
    observer.local_route_finished(
        "turn", handled=False, response_kind="none", speech=None, mono=13
    )
    return observer


def tool(observer, status, mono, call="c1", **fields):
    observer.qwen_tool_event(
        "turn",
        {
            "type": "tool.call",
            "callId": call,
            "status": status,
            "name": "mcp__homeassistant__HassTurnOn",
            **fields,
        },
        mono=mono,
    )


def freeze(observer):
    observer.playback_state("turn", "playing", mono=18)
    return observer.playback_state("turn", "completed", mono=20)


def test_lifecycle_aggregates_and_keeps_bounded_real_arguments():
    observer = draft()
    args = {
        "name": "客厅灯",
        "entity_id": "light.living",
        "secret": "do-not-copy",
        "large": [1] * 10000,
    }
    tool(observer, "received", 14, args=args)
    args["name"] = "mutated"
    tool(observer, "running", 14.1)
    tool(observer, "completed", 14.3, durationMs=234, result={"large": [1] * 10000})
    tool(observer, "running", 15)  # late nonterminal must not downgrade
    summary = freeze(observer)
    (record,) = summary.tools
    assert record.tool_call_id == "qwen:c1"
    assert record.source == "qwen" and record.result == "success"
    assert record.duration_ms == 234
    assert record.display_text == "打开 客厅灯"
    assert record.targets == ("light.living",)
    (event,) = [e for e in summary.events if e.kind == "tool"]
    assert event.tool_call_id == record.tool_call_id and event.result == "success"
    assert "do-not-copy" not in str(summary.to_dict())
    assert len(str(summary.to_dict())) < 4000


def test_overlapping_tools_use_span_and_preserve_failure():
    observer = draft()
    tool(observer, "received", 14)
    tool(observer, "running", 14.2, call="c2", name="unknown_tool")
    tool(observer, "failed", 15, result="设备不可用" + "x" * 2000)
    tool(observer, "completed", 15.5, call="c2", name="unknown_tool")
    summary = freeze(observer)
    first, second = summary.tools
    assert first.result == "failed" and first.duration_ms == 1000
    assert (
        first.result_summary.startswith("设备不可用")
        and len(first.result_summary) <= 256
    )
    assert second.result == "success" and second.duration_ms == 1300
    assert second.display_text == "unknown_tool"
    assert summary.milestones["tool_span_ms"] == 1500
    assert summary.milestones["tool_count"] == 2
    assert "tool_span_ms" not in summary.segments
    assert sum(summary.segments.values()) == summary.total_ms == 10000


@pytest.mark.parametrize("duration", [None, -1, True, float("nan"), float("inf"), "12"])
def test_invalid_gateway_duration_falls_back_to_monotonic(duration):
    observer = draft()
    tool(observer, "running", 14)
    tool(observer, "completed", 14.25, durationMs=duration)
    assert freeze(observer).tools[0].duration_ms == 250


def test_missing_terminal_or_start_does_not_invent_duration_or_span():
    observer = draft()
    tool(observer, "received", 14)
    tool(observer, "completed", 15, call="terminal-only")
    summary = freeze(observer)
    assert [t.result for t in summary.tools] == ["unknown", "success"]
    assert all(t.duration_ms is None for t in summary.tools)
    assert "tool_span_ms" not in summary.milestones


def test_final_once_and_owner_milestones_are_auxiliary_and_allowlisted():
    observer = draft()
    timings = {
        "first_output": 300,
        "playback_playing": 500,
        "playback_completed": 2500,
        "secret": 99,
    }
    observer.qwen_result("turn", "开好了", timings, mono=19)
    observer.qwen_result("turn", "重复", timings, mono=19.5)
    timings["first_output"] = 999
    summary = freeze(observer)
    assert summary.assistant_text == "开好了"
    assert [(e.source, e.text) for e in summary.events if e.kind == "assistant"] == [
        ("qwen", "开好了")
    ]
    assert summary.milestones["qwen_first_output_ms"] == 300
    assert summary.milestones["qwen_playback_playing_ms"] == 500
    assert summary.milestones["qwen_playback_completed_ms"] == 2500
    assert "secret" not in summary.milestones
    assert sum(summary.segments.values()) == summary.total_ms
    observer.qwen_result("turn", "stale", {}, mono=21)
    tool(observer, "failed", 21)
    assert summary.assistant_text == "开好了" and not observer.active("turn")


@pytest.mark.parametrize("bad", [True, -1, float("nan"), "5"])
def test_bad_owner_milestone_is_ignored(bad):
    observer = draft()
    observer.qwen_result("turn", "回答", {"first_output": bad}, mono=17)
    assert "qwen_first_output_ms" not in freeze(observer).milestones


async def test_callbacks_observe_only_tools_and_final_result_before_freeze(observed):  # noqa: F811
    entity, manager, _, bridge, observer = observed
    callbacks = []

    async def qwen(owner, text, on_event, *, on_result=None):
        owner.playback_id = "qwen-response"
        owner.timings = {
            "first_output": 123,
            "playback_playing": 234,
            "playback_completed": 345,
        }
        callbacks.extend((on_event, on_result))
        on_event({"type": "transcript.final", "role": "user", "content": text})
        on_event(
            {"type": "transcript.final", "role": "assistant", "content": "中间回复"}
        )
        on_event({"type": "audio.delta", "audio": "not-observed"})
        on_event(
            {
                "type": "tool.call",
                "callId": "c1",
                "name": "unknown",
                "status": "received",
            }
        )
        on_event(
            {
                "type": "tool.call",
                "callId": "c1",
                "name": "unknown",
                "status": "completed",
                "durationMs": 12,
            }
        )
        entity.coordinator.on_playback(owner.playback_id, "playing")
        entity.coordinator.on_playback(owner.playback_id, "completed")
        assert not observer.summaries
        on_result(SimpleNamespace(transcript="最终回复", followup_eligible=False))

    bridge.async_run_text = qwen
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    await entity.hass.async_block_till_done()
    (summary,) = observer.summaries
    assert summary.assistant_text == "最终回复"
    assert summary.tools[0].duration_ms == 12
    assert summary.milestones["qwen_first_output_ms"] == 123
    assert len([e for e in summary.events if e.kind == "user"]) == 1
    assert len([e for e in summary.events if e.kind == "assistant"]) == 1
    callbacks[0]({"type": "tool.call", "callId": "late", "status": "failed"})
    callbacks[1](SimpleNamespace(transcript="迟到", followup_eligible=True))
    assert len(observer.summaries) == 1 and summary.assistant_text == "最终回复"


async def test_observation_failure_does_not_change_qwen_followup(observed, monkeypatch):  # noqa: F811
    entity, manager, _, bridge, observer = observed

    def broken(*args, **kwargs):
        raise RuntimeError("observation failed")

    monkeypatch.setattr(observer, "qwen_tool_event", broken)
    monkeypatch.setattr(observer, "qwen_result", broken)

    async def qwen(owner, text, on_event, *, on_result=None):
        owner.playback_id = "qwen-response"
        on_event({"type": "tool.call", "callId": "c1", "status": "received"})
        on_result(SimpleNamespace(transcript="还需要什么？", followup_eligible=True))

    bridge.async_run_text = qwen
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    assert turn.continue_conversation and turn.tts.keep_socket


@pytest.mark.parametrize("duration,expected", [(0, 0), (12.6, 13)])
def test_terminal_only_gateway_duration_is_authoritative(duration, expected):
    observer = draft()
    tool(observer, "completed", 15, durationMs=duration)
    summary = freeze(observer)
    assert summary.tools[0].duration_ms == expected
    assert "tool_span_ms" not in summary.milestones


@pytest.mark.parametrize(
    "name,args,expected",
    [
        ("mcp__homeassistant__HassTurnOn", {}, "mcp__homeassistant__HassTurnOn"),
        ("SetBrightness", {"value": 30}, "Tivoo 亮度设为 30%"),
        ("SetBrightness", {"value": True}, "SetBrightness"),
        ("unknown", {"name": "灯", "value": 30}, "unknown"),
    ],
)
def test_friendly_mapping_requires_known_name_and_real_arguments(name, args, expected):
    observer = draft()
    tool(observer, "completed", 15, name=name, args=args)
    assert freeze(observer).tools[0].display_text == expected


def test_retired_callbacks_do_not_modify_independent_followup():
    observer = draft()
    freeze(observer)
    observer.begin_turn("child", "followup", parent_turn_id="turn", is_followup=True)
    tool(observer, "completed", 21)
    observer.qwen_result("turn", "stale final", {"first_output": 42}, mono=21)
    summary = observer.terminate("child", "cancelled", mono=22)
    assert summary.tools == () and summary.assistant_text is None
    assert "qwen_first_output_ms" not in summary.milestones
