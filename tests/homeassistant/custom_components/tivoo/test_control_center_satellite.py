"""B2 observes real coordinator boundaries without changing voice decisions."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from custom_components.tivoo.assist_satellite import LocalRouteResult
from custom_components.tivoo.control_center.observer import ControlCenterObserver
from test_audio_session import SESSION_1, SESSION_2, _start_payload
from test_p68_local_session import activity, gate
from test_qwen_satellite import (
    begin_turn,
    finish_turn,
    qwen_satellite,  # noqa: F401
)


class RecordingObserver(ControlCenterObserver):
    """Capture frozen return values without adding storage to B2."""

    def __init__(self):
        super().__init__()
        self.summaries = []
        self.starts = {}

    def speech_started(self, turn_id, *, mono, started_at):
        self.starts[turn_id] = mono
        super().speech_started(turn_id, mono=mono, started_at=started_at)

    def _freeze(self, *args):
        summary = super()._freeze(*args)
        self.summaries.append(summary)
        return summary


@pytest.fixture
async def observed(qwen_satellite):  # noqa: F811
    entity, manager, stop, bridge = qwen_satellite
    observer = entity.control_center = RecordingObserver()
    return entity, manager, stop, bridge, observer


async def local_response(observed, kind="action_done", followup=False):
    entity, manager, _, bridge, observer = observed
    entity.coordinator._async_route_local_transcript = AsyncMock(
        return_value=LocalRouteResult(True, "客厅现在是二十度", followup, kind)
    )

    async def tts(turn, speech):
        turn.tts._manager.playback_id = "local-tts"
        turn.tts_attempted = True

    entity.coordinator._async_run_local_tts = tts
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    return turn, observer


@pytest.mark.parametrize("kind,response_kind,assistant,status", [
    ("action_done", "action", None, "success"),
    ("query_answer", "query", "客厅现在是二十度", "success"),
    (None, "sentence", "客厅现在是二十度", "success"),
    ("partial_action_done", "action", None, "failed"),
    ("error", "none", None, "failed"),
])
async def test_local_summary_waits_for_matching_completed(
    observed, kind, response_kind, assistant, status
):
    entity, _, _, _, _ = observed
    turn, observer = await local_response(observed, kind)
    assert observer.active(turn.context.id)
    assert not observer.summaries
    entity.coordinator.on_playback("unrelated", "completed")
    assert not observer.summaries
    playback = entity.coordinator._response_playback_id(turn)
    entity.coordinator.on_playback(playback, "playing")
    entity.coordinator.on_playback(playback, "completed")
    entity.coordinator.on_playback(playback, "completed")
    await entity.hass.async_block_till_done()
    assert len(observer.summaries) == 1
    summary = observer.summaries[0]
    assert summary.turn_id == turn.context.id
    assert summary.session_id == SESSION_1
    assert not summary.is_followup and summary.parent_turn_id is None
    assert summary.status == status
    assert summary.route == "local" and summary.response_kind == response_kind
    assert summary.assistant_text == assistant
    assert [(e.kind, e.text) for e in summary.events if e.kind == "user"] == [
        ("user", "打开客厅灯")
    ]
    if assistant:
        assert any(e.source == "local" and e.text == assistant for e in summary.events)
    assert summary.started_at.utcoffset().total_seconds() == 0
    assert summary.total_ms is not None
    assert set(summary.segments) == {
        "speech_capture_ms", "stt_finalize_ms", "local_route_ms",
        "response_prepare_ms", "playback_ms",
    }
    assert abs(sum(summary.segments.values()) - summary.total_ms) <= 3
    assert summary.milestones["breakdown_partial"] is False
    assert not observer.active(turn.context.id)


async def test_local_miss_stays_active_until_qwen_playback(observed):
    entity, manager, _, bridge, observer = observed

    async def qwen(owner, text, on_event, *, on_result=None):
        owner.playback_id = "qwen-response"

    bridge.async_run_text = qwen
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    assert observer.active(turn.context.id) and not observer.summaries
    entity.coordinator.on_playback("qwen-response", "playing")
    entity.coordinator.on_playback("qwen-response", "completed")
    await entity.hass.async_block_till_done()
    summary, = observer.summaries
    assert summary.route == "qwen"
    assert [e.text for e in summary.events if e.kind == "local"] == ["未匹配，交给 Qwen"]
    assert "qwen_prepare_ms" in summary.segments


@pytest.mark.parametrize("state,status", [
    ("failed", "failed"), ("interrupted", "interrupted"), ("stopped", "cancelled")
])
async def test_playback_failure_cannot_become_success(observed, state, status):
    entity, _, _, _, _ = observed
    turn, observer = await local_response(observed)
    playback = entity.coordinator._response_playback_id(turn)
    entity.coordinator.on_playback(playback, "playing")
    entity.coordinator.on_playback(playback, state)
    entity.coordinator.on_playback(playback, "completed")
    await entity.hass.async_block_till_done()
    summary, = observer.summaries
    assert summary.status == status and summary.total_ms is not None


@pytest.mark.parametrize("followup", [True, False])
async def test_new_session_has_independent_turn_and_only_followup_has_parent(observed, followup):
    entity, manager, _, bridge, _ = observed
    first, observer = await local_response(observed, followup=True)
    playback = entity.coordinator._response_playback_id(first)
    entity.coordinator.on_playback(playback, "playing")
    entity.coordinator.on_playback(playback, "completed")
    await entity.hass.async_block_till_done()
    bridge.pipeline_started.clear()
    payload = _start_payload(
        SESSION_2, trigger_source="local_followup" if followup else "local_wake",
        preroll_ms=0, uptime_ms=101,
        **({"parent_session_id": SESSION_1} if followup else {"wake_word_phrase": "嗨，乐鑫"}),
    )
    await manager.async_start_session(payload, persistent=True, local_mode=True)
    second = entity.coordinator._turn
    await asyncio.wait_for(bridge.pipeline_started.wait(), 1)
    await manager.async_handle_gate(gate(SESSION_2))
    await manager.async_handle_activity(activity("speech_start", SESSION_2))
    await finish_turn(manager, second)
    entity.coordinator.on_playback(playback, "completed")  # retired playback
    assert len(observer.summaries) == 1
    entity.coordinator.on_playback(second.local_ack_playback_id, "playing")
    entity.coordinator.on_playback(second.local_ack_playback_id, "completed")
    await entity.hass.async_block_till_done()
    old, new = observer.summaries
    assert first.context.id != second.context.id
    assert old.turn_id != new.turn_id
    assert new.is_followup is followup
    assert new.parent_turn_id == (old.turn_id if followup else None)
    assert new.total_ms is not None and new.milestones["breakdown_partial"] is False


@pytest.mark.parametrize("reason,status", [
    ("superseded", "interrupted"), ("disconnected", "failed"),
    ("pipeline_failed", "failed"), ("shutdown", "cancelled"),
])
async def test_retire_freezes_unfinished_turn(observed, reason, status):
    entity, manager, _, bridge, observer = observed
    turn = await begin_turn(entity, manager, bridge)
    await manager.async_stop_session(turn.session_id, reason)
    await entity.hass.async_block_till_done()
    summary, = observer.summaries
    assert summary.status == status
    assert not observer.active(turn.context.id)


async def test_observer_failure_does_not_break_voice(observed, monkeypatch):
    entity, _, _, _, observer = observed
    def broken(*args, **kwargs):
        raise RuntimeError("observer unavailable")
    for name in ("begin_turn", "speech_started", "speech_ended", "stt_final",
                 "local_route_finished", "playback_state", "terminate"):
        monkeypatch.setattr(observer, name, broken)
    turn, _ = await local_response(observed)
    entity.coordinator.on_playback(turn.local_ack_playback_id, "playing")
    entity.coordinator.on_playback(turn.local_ack_playback_id, "completed")
    await entity.hass.async_block_till_done()
    assert turn.valid_stt and turn.playback_completed and turn.response_finished


async def test_runtime_passes_observer_to_loaded_satellite(hass, enable_custom_integrations):
    from custom_components.tivoo.const import DOMAIN
    from pytest_homeassistant.common import MockConfigEntry

    entry = MockConfigEntry(domain=DOMAIN, title="Tivoo", data={}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = hass.data[DOMAIN][entry.entry_id]
    observer = runtime["control_center"]
    assert isinstance(observer, ControlCenterObserver)
    entity = runtime["audio_session_manager"].on_local_start.__self__.entity
    assert entity.control_center is observer
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("failure", ["error", "send_failed"])
async def test_failed_pipeline_cannot_complete_successfully(observed, failure):
    entity, _, _, _, _ = observed
    turn, observer = await local_response(observed)
    setattr(turn if failure == "error" else turn.tts, failure, True)
    entity.coordinator.on_playback(turn.local_ack_playback_id, "completed")
    await entity.hass.async_block_till_done()
    summary, = observer.summaries
    assert summary.status == "failed"


async def test_qwen_followup_reuses_parent_session_but_starts_independent_summary(observed):
    from types import SimpleNamespace

    entity, manager, _, bridge, observer = observed

    async def qwen(owner, text, on_event, *, on_result=None):
        owner.playback_id = "qwen-" + owner.session_id
        on_result(SimpleNamespace(followup_eligible=True, transcript="还要什么？"))

    bridge.async_run_text = qwen
    first = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, first)
    entity.coordinator.on_playback(first.tts.playback_id, "playing")
    entity.coordinator.on_playback(first.tts.playback_id, "completed")
    await entity.hass.async_block_till_done()
    assert first.tts.keep_socket
    bridge.pipeline_started.clear()
    await manager.async_start_session(
        _start_payload(SESSION_2, trigger_source="local_followup", preroll_ms=0,
                       uptime_ms=101, parent_session_id=SESSION_1),
        persistent=True, local_mode=True,
    )
    second = entity.coordinator._turn
    await asyncio.wait_for(bridge.pipeline_started.wait(), 1)
    await manager.async_handle_gate(gate(SESSION_2))
    await manager.async_handle_activity(activity("speech_start", SESSION_2))
    await finish_turn(manager, second)
    assert observer.active(second.context.id)
    assert len(observer.summaries) == 1
    entity.coordinator.on_playback(first.tts.playback_id, "completed")
    assert len(observer.summaries) == 1
    entity.coordinator.on_playback(second.tts.playback_id, "playing")
    entity.coordinator.on_playback(second.tts.playback_id, "completed")
    await entity.hass.async_block_till_done()
    old, new = observer.summaries
    assert new.turn_id != old.turn_id and new.parent_turn_id == old.turn_id
    assert new.is_followup and new.total_ms is not None
    assert bridge.create_calls == [
        (SESSION_1, first.context.id, None),
        (SESSION_2, second.context.id, SESSION_1),
    ]


@pytest.mark.parametrize("fails", [False, True])
async def test_completed_before_qwen_return_keeps_physical_end_time(observed, fails):
    entity, manager, _, bridge, observer = observed
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def qwen(owner, text, on_event, *, on_result=None):
        owner.playback_id = "pending-qwen"
        waiting.set()
        await release.wait()
        if fails:
            raise RuntimeError("Qwen missing final transcript")

    bridge.async_run_text = qwen
    turn = await begin_turn(entity, manager, bridge)
    await manager.async_push_pcm(SESSION_1, b"a" * 640)
    await manager.async_handle_activity(activity("speech_end", pcm_samples=320))
    await asyncio.wait_for(waiting.wait(), 1)
    entity.coordinator.on_playback("pending-qwen", "playing")
    before = entity.hass.loop.time()
    entity.coordinator.on_playback("pending-qwen", "completed")
    after = entity.hass.loop.time()
    assert not observer.summaries  # owner still has not established its result
    await asyncio.sleep(0.02)
    release.set()
    await asyncio.wait_for(turn.task, 2)
    await entity.hass.async_block_till_done()
    summary, = observer.summaries
    assert summary.status == ("failed" if fails else "success")
    if not fails:
        assert before <= turn.playback_completed_mono <= after
        assert summary.total_ms == round(
            (turn.playback_completed_mono - observer.starts[turn.context.id]) * 1000
        )
        assert not summary.milestones["breakdown_partial"]


async def test_legacy_wake_pipeline_is_not_enrolled_in_local_first_observation(observed):
    entity, manager, _, _, observer = observed
    await manager.async_start_session(_start_payload(), persistent=True)
    await manager.async_handle_activity(activity("speech_start"))
    turn = entity.coordinator._turn
    assert not turn.local_mode
    assert not observer.active(turn.context.id)
    await manager.async_stop_session(SESSION_1, "shutdown")
    await entity.hass.async_block_till_done()
    assert not observer.summaries
