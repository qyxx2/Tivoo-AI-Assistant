"""B8.8 local turns: Sherpa STT precedes any Qwen fallback."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import custom_components.tivoo.assist_satellite as assist_satellite_module
import pytest
from custom_components.tivoo.assist_satellite import (
    AudioSessionCoordinator,
    LocalRouteResult,
    TivooAssistSatellite,
)
from custom_components.tivoo.audio_session import AudioSessionManager
from custom_components.tivoo.diagnostics import TYPE_STT_READY
from custom_components.tivoo.display_state import ExpressionCoordinator
from homeassistant.components import conversation
from homeassistant.components.assist_pipeline.models import (
    PipelineEvent,
    PipelineStage,
)
from homeassistant.components.assist_pipeline.models import (
    PipelineEventType as Event,
)
from homeassistant.core import Context
from homeassistant.helpers import chat_session, intent
from homeassistant.setup import async_setup_component
from test_audio_session import SESSION_1, SESSION_2
from test_display_state import RecordingAdapter
from test_p68_local_session import activity, gate, local_start


class Bridge:
    """Record Qwen admission without making Qwen part of STT tests."""

    def __init__(self):
        self.pipeline_started = asyncio.Event()
        self.frames = []
        self.pipeline_calls = []
        self.create_calls = []
        self.audio_calls = 0
        self.text_calls = []
        self.released = []
        self.playback = []
        self.stt_text = "打开客厅灯"
        self.provider_error = False
        self.inject_vad = False
        self.input_drained_at_stt_end = False

    def create_turn(
        self,
        session_id,
        generation,
        *,
        current,
        prompt_player=None,
        parent_session_id=None,
    ):
        self.create_calls.append((session_id, generation, parent_session_id))
        return SimpleNamespace(
            session_id=session_id,
            generation=generation,
            parent_session_id=parent_session_id,
            playback_id=None,
            send_failed=False,
            keep_socket=False,
            tools={},
            stop_dispatch=Mock(),
            async_stop_playback=AsyncMock(),
            async_close=AsyncMock(),
            on_connection_lost=None,
        )

    async def async_run(self, owner, audio, on_event, *, on_result=None):
        self.audio_calls += 1
        raise AssertionError("B8.8 local STT must not send PCM to Qwen")

    async def async_run_text(self, owner, text, on_event, *, on_result=None):
        self.text_calls.append(text)
        if on_result is not None:
            on_result(SimpleNamespace(followup_eligible=False, transcript=""))
        return SimpleNamespace(followup_eligible=False, transcript="")

    async def async_release_parent(self, session_id):
        self.released.append(session_id)

    def on_playback(self, playback_id, state):
        self.playback.append((playback_id, state))


@pytest.fixture
async def qwen_satellite(hass):
    stop = AsyncMock()
    manager = AudioSessionManager(stop)
    bridge = Bridge()
    adapter = SimpleNamespace(
        async_send_tts_play=AsyncMock(),
        async_send_local_ack=AsyncMock(),
        async_send_message=AsyncMock(),
        register_playback_handler=Mock(),
    )
    display = ExpressionCoordinator(RecordingAdapter())
    await display.async_start()
    entity = TivooAssistSatellite(
        "entry", manager, adapter, display, qwen_bridge=bridge
    )
    entity.hass = hass
    entity.async_write_ha_state = Mock()
    entity.tts_response_finished = Mock()
    entity.coordinator._async_route_local_transcript = AsyncMock(
        return_value=LocalRouteResult(False, "", False)
    )
    entity.validate_local_pipeline = Mock(
        return_value=("select.tivoo_pipeline", "pipeline-local")
    )

    async def pipeline(audio, stage, **kwargs):
        bridge.pipeline_calls.append((stage, kwargs))
        assert stage is PipelineStage.STT
        assert kwargs["end_stage"] is PipelineStage.STT
        entity.on_pipeline_event(
            PipelineEvent(Event.RUN_START, {"pipeline": "pipeline-local"})
        )
        entity.on_pipeline_event(PipelineEvent(Event.STT_START))
        bridge.pipeline_started.set()
        if bridge.inject_vad:
            entity.on_pipeline_event(PipelineEvent(Event.STT_VAD_START))
        async for chunk in audio:
            bridge.frames.append(chunk)
        bridge.input_drained_at_stt_end = manager.local_input_drained(
            manager.active_session_id
        )
        if bridge.provider_error:
            entity.on_pipeline_event(
                PipelineEvent(
                    Event.ERROR,
                    {"code": "stt-provider", "message": "fixture provider error"},
                )
            )
            return
        entity.on_pipeline_event(
            PipelineEvent(Event.STT_END, {"stt_output": {"text": bridge.stt_text}})
        )
        entity.on_pipeline_event(PipelineEvent(Event.RUN_END))

    entity.async_accept_pipeline_from_satellite = AsyncMock(side_effect=pipeline)
    await entity.async_added_to_hass()
    yield entity, manager, stop, bridge
    await entity.async_will_remove_from_hass()
    await display.async_shutdown()


async def begin_turn(entity, manager, bridge, session_id=SESSION_1, sequence=100):
    bridge.pipeline_started.clear()
    await manager.async_start_session(
        local_start(session_id, sequence), persistent=True, local_mode=True
    )
    turn = entity.coordinator._turn
    assert turn is not None
    await asyncio.wait_for(bridge.pipeline_started.wait(), 1)
    await manager.async_handle_gate(gate(session_id))
    await manager.async_handle_activity(activity("speech_start", session_id))
    return turn


async def finish_turn(manager, turn, *, pcm=b"a" * 640):
    await manager.async_push_pcm(turn.session_id, pcm)
    await manager.async_handle_activity(
        activity("speech_end", turn.session_id, pcm_samples=len(pcm) // 2)
    )
    await asyncio.wait_for(turn.task, 2)


async def test_b88_qwen_present_still_runs_sherpa_before_fallback(qwen_satellite):
    entity, manager, stop, bridge = qwen_satellite
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    assert turn.transcript == "打开客厅灯"
    assert turn.valid_stt and turn.stt_started
    assert bridge.frames == [b"a" * 640]
    assert bridge.input_drained_at_stt_end
    assert len(bridge.pipeline_calls) == 1
    _, kwargs = bridge.pipeline_calls[0]
    assert kwargs["context"] is turn.context
    assert kwargs["wake_word_phrase"] == "嗨，乐鑫"
    entity.validate_local_pipeline.assert_called_once()
    assert bridge.create_calls == [(SESSION_1, turn.context.id, None)]
    assert bridge.audio_calls == 0
    assert bridge.text_calls == ["打开客厅灯"]
    entity.adapter.async_send_message.assert_awaited_once()
    assert entity.adapter.async_send_message.call_args.args[0] == TYPE_STT_READY
    entity.adapter.async_send_tts_play.assert_not_awaited()
    stop.assert_awaited_once_with(SESSION_1, "conversation_complete")


@pytest.mark.parametrize("text", ["", "   "])
async def test_b88_empty_sherpa_transcript_never_reaches_qwen(
    qwen_satellite, text
):
    entity, manager, _stop, bridge = qwen_satellite
    bridge.stt_text = text
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    assert turn.transcript is None
    assert not turn.valid_stt
    assert not bridge.create_calls
    assert not bridge.text_calls


async def test_b88_provider_error_never_reaches_qwen(qwen_satellite):
    entity, manager, stop, bridge = qwen_satellite
    bridge.provider_error = True
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    assert turn.transcript is None
    assert turn.error
    assert not bridge.create_calls
    assert not bridge.text_calls
    stop.assert_awaited_once_with(SESSION_1, "pipeline_failed")


async def test_b88_unexpected_ha_vad_never_reaches_qwen(qwen_satellite):
    entity, manager, stop, bridge = qwen_satellite
    bridge.inject_vad = True
    await manager.async_start_session(
        local_start(), persistent=True, local_mode=True
    )
    turn = entity.coordinator._turn
    assert turn is not None
    await asyncio.wait_for(bridge.pipeline_started.wait(), 1)
    await asyncio.gather(turn.task, return_exceptions=True)

    assert turn.transcript is None
    assert turn.error
    assert not bridge.create_calls
    assert not bridge.text_calls
    stop.assert_awaited_once_with(SESSION_1, "pipeline_failed")


async def test_b88_disconnect_before_normal_eof_has_no_transcript_or_qwen(
    qwen_satellite,
):
    entity, manager, _stop, bridge = qwen_satellite
    turn = await begin_turn(entity, manager, bridge)
    await manager.async_push_pcm(SESSION_1, b"x" * 640)
    await manager.async_disconnect()
    await asyncio.gather(turn.task, return_exceptions=True)

    assert turn.transcript is None
    assert not turn.valid_stt
    assert not bridge.create_calls
    assert not bridge.text_calls


async def test_b88_superseded_stt_cannot_publish_old_transcript(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    old = await begin_turn(entity, manager, bridge)
    await manager.async_push_pcm(SESSION_1, b"x" * 640)

    bridge.pipeline_started.clear()
    await manager.async_start_session(
        local_start(SESSION_2, 101), persistent=True, local_mode=True
    )
    new = entity.coordinator._turn
    assert new is not old
    await asyncio.wait_for(bridge.pipeline_started.wait(), 1)
    await asyncio.gather(old.task, return_exceptions=True)

    assert old.transcript is None
    assert not old.valid_stt
    assert not bridge.create_calls
    assert not bridge.text_calls


async def test_b88_superseded_local_route_cannot_submit_old_qwen_text(
    qwen_satellite,
):
    entity, manager, _stop, bridge = qwen_satellite
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked_route(_turn):
        entered.set()
        await release.wait()
        return LocalRouteResult(False, "", False)

    entity.coordinator._async_route_local_transcript = AsyncMock(
        side_effect=blocked_route
    )
    turn = await begin_turn(entity, manager, bridge)
    await manager.async_push_pcm(turn.session_id, b"a" * 640)
    await manager.async_handle_activity(
        activity("speech_end", turn.session_id, pcm_samples=320)
    )
    await asyncio.wait_for(entered.wait(), 1)

    await manager.async_start_session(
        local_start(SESSION_2, 101), persistent=True, local_mode=True
    )
    release.set()
    await asyncio.wait_for(
        asyncio.gather(turn.task, return_exceptions=True),
        2,
    )

    assert not bridge.create_calls
    assert not bridge.text_calls


async def test_entry_reload_reuses_global_pcm_view_and_closes_bridge(
    hass, enable_custom_integrations, monkeypatch
):
    from custom_components.tivoo.const import DOMAIN
    from pytest_homeassistant.common import MockConfigEntry

    entry = MockConfigEntry(domain=DOMAIN, title="Tivoo", data={}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = hass.data[DOMAIN][entry.entry_id]
    bridge = runtime["qwen_bridge"]
    streams = hass.data["tivoo_qwen_streams"]
    close = AsyncMock(wraps=bridge.async_close)
    monkeypatch.setattr(bridge, "async_close", close)
    register_view = Mock(wraps=hass.http.register_view)
    monkeypatch.setattr(hass.http, "register_view", register_view)
    assert await hass.config_entries.async_unload(entry.entry_id)
    close.assert_awaited_once()
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert hass.data["tivoo_qwen_streams"] is streams
    assert hass.data[DOMAIN][entry.entry_id]["qwen_bridge"] is not bridge
    assert list(hass.data[DOMAIN]) == [entry.entry_id]
    register_view.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)



def _route_turn(text):
    return SimpleNamespace(
        transcript=text,
        context=Context(),
        local_pipeline_id="pipeline-local",
    )


def _install_route_context(monkeypatch):
    pipeline = SimpleNamespace(
        id="pipeline-local",
        language="zh-CN",
        conversation_language="zh-CN",
        conversation_engine="conversation.qwen",
        prefer_local_intents=True,
    )
    monkeypatch.setattr(
        "custom_components.tivoo.assist_satellite.async_get_pipeline",
        lambda _hass, _pipeline_id: pipeline,
    )

    @contextmanager
    def session_cm(*_args, **_kwargs):
        yield SimpleNamespace(conversation_id="local-route")

    @contextmanager
    def log_cm(*_args, **_kwargs):
        yield SimpleNamespace()

    monkeypatch.setattr(chat_session, "async_get_chat_session", session_cm)
    monkeypatch.setattr(conversation, "async_get_chat_log", log_cm)
    prepare = AsyncMock()
    sentence = AsyncMock(return_value=None)
    local = AsyncMock(return_value=None)
    monkeypatch.setattr(conversation, "async_prepare_intents", prepare)
    monkeypatch.setattr(conversation, "async_handle_sentence_triggers", sentence)
    monkeypatch.setattr(conversation, "async_handle_intents", local)
    return pipeline, prepare, sentence, local


async def test_b88_sentence_trigger_hit_precedes_local_intent(
    qwen_satellite, monkeypatch
):
    entity, _manager, _stop, bridge = qwen_satellite
    _pipeline, prepare, sentence, local = _install_route_context(monkeypatch)
    sentence.return_value = "已执行场景"

    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator,
        _route_turn("晚安")
    )

    assert result.handled is True
    assert result.speech == "已执行场景"
    assert result.continue_conversation is False
    assert result.response_type is None
    prepare.assert_awaited_once_with(entity.hass, "zh-CN")
    sentence.assert_awaited_once()
    local.assert_not_awaited()
    assert not bridge.create_calls and not bridge.text_calls


async def test_b88_local_intent_hit_after_sentence_miss(qwen_satellite, monkeypatch):
    entity, _manager, _stop, bridge = qwen_satellite
    _pipeline, _prepare, sentence, local = _install_route_context(monkeypatch)
    response = intent.IntentResponse("zh-CN")
    response.response_type = intent.IntentResponseType.ACTION_DONE
    response.async_set_speech("客厅灯已打开")
    local.return_value = response

    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator,
        _route_turn("打开客厅灯")
    )

    assert result.handled is True
    assert result.speech == "客厅灯已打开"
    assert result.continue_conversation is False
    assert result.response_type == "action_done"
    sentence.assert_awaited_once()
    local.assert_awaited_once()
    assert not bridge.create_calls and not bridge.text_calls


async def test_b88_local_miss_returns_unhandled(qwen_satellite, monkeypatch):
    entity, _manager, _stop, bridge = qwen_satellite
    _pipeline, _prepare, sentence, local = _install_route_context(monkeypatch)

    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator,
        _route_turn("讲一个火星故事")
    )

    assert result.handled is False
    assert result.speech == ""
    assert result.continue_conversation is False
    assert result.response_type is None
    sentence.assert_awaited_once()
    local.assert_awaited_once()
    assert not bridge.create_calls and not bridge.text_calls


async def test_b88_local_intent_failure_is_still_handled(qwen_satellite, monkeypatch):
    entity, _manager, _stop, bridge = qwen_satellite
    _pipeline, _prepare, _sentence, local = _install_route_context(monkeypatch)
    response = intent.IntentResponse("zh-CN")
    response.response_type = intent.IntentResponseType.ERROR
    response.async_set_speech("找不到可控制的设备")
    local.return_value = response

    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator,
        _route_turn("打开不存在的灯")
    )

    assert result.handled is True
    assert result.speech == "找不到可控制的设备"
    assert result.continue_conversation is False
    assert result.response_type == "error"
    local.assert_awaited_once()
    assert not bridge.create_calls and not bridge.text_calls


@pytest.mark.parametrize(
    ("response_type", "expected"),
    [
        (intent.IntentResponseType.PARTIAL_ACTION_DONE, "partial_action_done"),
        (intent.IntentResponseType.QUERY_ANSWER, "query_answer"),
    ],
)
async def test_b88_local_intent_preserves_typed_response(
    qwen_satellite, monkeypatch, response_type, expected
):
    entity, _manager, _stop, _bridge = qwen_satellite
    _pipeline, _prepare, _sentence, local = _install_route_context(monkeypatch)
    response = intent.IntentResponse("zh-CN")
    response.response_type = response_type
    response.async_set_speech("本地回复")
    local.return_value = response

    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator, _route_turn("测试本地意图")
    )

    assert result.handled is True
    assert result.response_type == expected


@pytest.mark.parametrize("text", [None, "", "   "])
async def test_b88_local_router_ignores_empty_transcript(
    qwen_satellite, monkeypatch, text
):
    entity, _manager, _stop, bridge = qwen_satellite
    _pipeline, prepare, sentence, local = _install_route_context(monkeypatch)

    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator,
        _route_turn(text)
    )

    assert result.handled is False
    assert result.speech == ""
    assert result.continue_conversation is False
    assert result.response_type is None
    prepare.assert_not_awaited()
    sentence.assert_not_awaited()
    local.assert_not_awaited()
    assert not bridge.create_calls and not bridge.text_calls




@pytest.mark.parametrize(
    ("response_type", "result"),
    [("action_done", "success"), ("partial_action_done", "failure")],
)
async def test_b88_local_action_uses_s3_ack_without_dynamic_tts(
    qwen_satellite, response_type, result
):
    entity, manager, stop, bridge = qwen_satellite
    route = entity.coordinator._async_route_local_transcript
    route.return_value = LocalRouteResult(True, "不应运行时合成", False, response_type)
    local_tts = AsyncMock()
    entity.coordinator._async_run_local_tts = local_tts

    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    local_tts.assert_not_awaited()
    entity.adapter.async_send_local_ack.assert_awaited_once()
    args = entity.adapter.async_send_local_ack.call_args.args
    assert args[1:] == (turn.session_id, result)
    assert turn.local_ack_playback_id == args[0]
    assert not bridge.create_calls and not bridge.text_calls
    stop.assert_not_awaited()


async def test_b88_local_error_with_safe_speech_uses_dynamic_tts(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    route = entity.coordinator._async_route_local_transcript
    route.return_value = LocalRouteResult(
        True, "功放暂时无法连接", False, "error"
    )
    local_tts = AsyncMock()
    entity.coordinator._async_run_local_tts = local_tts

    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    local_tts.assert_awaited_once_with(turn, "功放暂时无法连接")
    entity.adapter.async_send_local_ack.assert_not_awaited()
    assert turn.local_ack_playback_id is None
    assert not bridge.create_calls and not bridge.text_calls


async def test_b88_query_answer_keeps_dynamic_tts_and_sends_no_ack(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    route = entity.coordinator._async_route_local_transcript
    route.return_value = LocalRouteResult(True, "现在是下午两点", False, "query_answer")
    local_tts = AsyncMock()
    entity.coordinator._async_run_local_tts = local_tts

    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    local_tts.assert_awaited_once_with(turn, "现在是下午两点")
    entity.adapter.async_send_local_ack.assert_not_awaited()


async def test_b88_local_intent_hit_stays_ha_owned(qwen_satellite):
    entity, manager, stop, bridge = qwen_satellite
    route = entity.coordinator._async_route_local_transcript
    route.return_value = LocalRouteResult(True, "客厅灯已打开", False)
    local_tts = AsyncMock()
    entity.coordinator._async_run_local_tts = local_tts

    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    route.assert_awaited_once_with(turn)
    local_tts.assert_awaited_once_with(turn, "客厅灯已打开")
    assert turn.tts.__class__.__name__ == "PipelineTtsEvents"
    assert not bridge.create_calls and not bridge.text_calls
    assert bridge.audio_calls == 0
    stop.assert_awaited_once_with(SESSION_1, "conversation_complete")


async def test_b88_local_hit_without_speech_completes_without_playback(qwen_satellite):
    entity, manager, stop, bridge = qwen_satellite
    route = entity.coordinator._async_route_local_transcript
    route.return_value = LocalRouteResult(True, "", False)
    local_tts = AsyncMock()
    entity.coordinator._async_run_local_tts = local_tts

    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    route.assert_awaited_once_with(turn)
    local_tts.assert_not_awaited()
    entity.adapter.async_send_tts_play.assert_not_awaited()
    assert not bridge.create_calls and not bridge.text_calls
    stop.assert_awaited_once_with(SESSION_1, "conversation_complete")


async def test_b88_local_miss_hands_off_once_to_qwen_text(qwen_satellite):
    entity, manager, stop, bridge = qwen_satellite
    route = entity.coordinator._async_route_local_transcript
    route.return_value = LocalRouteResult(False, "", False)
    local_tts = AsyncMock()
    entity.coordinator._async_run_local_tts = local_tts

    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    route.assert_awaited_once_with(turn)
    local_tts.assert_not_awaited()
    assert bridge.create_calls == [(SESSION_1, turn.context.id, None)]
    assert bridge.text_calls == ["打开客厅灯"]
    assert bridge.audio_calls == 0
    stop.assert_awaited_once_with(SESSION_1, "conversation_complete")


async def test_b88_local_tts_uses_dedicated_pipeline_tts_only(
    qwen_satellite, monkeypatch
):
    entity, _manager, _stop, _bridge = qwen_satellite
    pipeline = SimpleNamespace(id="pipeline-local")
    monkeypatch.setattr(
        assist_satellite_module,
        "async_get_pipeline",
        lambda _hass, _pipeline_id: pipeline,
    )

    captured = {}

    class FakeRun:
        def __init__(self, **kwargs):
            captured["run"] = kwargs

    class FakeInput:
        def __init__(self, **kwargs):
            captured["input"] = kwargs

        async def execute(self, validate=False):
            captured["executed"] = True
            captured["validated"] = validate

    monkeypatch.setattr(
        assist_satellite_module, "PipelineRun", FakeRun, raising=False
    )
    monkeypatch.setattr(
        assist_satellite_module, "PipelineInput", FakeInput, raising=False
    )

    @contextmanager
    def session_cm(*_args, **_kwargs):
        yield SimpleNamespace(conversation_id="tts-only")

    monkeypatch.setattr(chat_session, "async_get_chat_session", session_cm)

    async def run_owner(coroutine):
        await coroutine

    owner = SimpleNamespace(async_run=AsyncMock(side_effect=run_owner))
    turn = SimpleNamespace(
        local_pipeline_id="pipeline-local",
        context=Context(),
        tts=owner,
    )

    await entity.coordinator._async_run_local_tts(turn, "本地回答")

    run = captured["run"]
    assert captured["validated"] is True
    assert run["pipeline"] is pipeline
    assert run["start_stage"] is PipelineStage.TTS
    assert run["end_stage"] is PipelineStage.TTS
    assert run["event_callback"] == entity._internal_on_pipeline_event
    assert run["tts_audio_output"] == entity.tts_options
    pipeline_input = captured["input"]
    assert pipeline_input["run"].__class__ is FakeRun
    assert pipeline_input["tts_input"] == "本地回答"
    assert pipeline_input["satellite_id"] == entity.entity_id
    assert captured["executed"] is True
    owner.async_run.assert_awaited_once()



async def test_b88_real_ha_local_intent_matches_before_fallback(
    qwen_satellite, monkeypatch
):
    entity, _manager, _stop, bridge = qwen_satellite
    assert await async_setup_component(entity.hass, "conversation", {})
    pipeline = SimpleNamespace(
        id="pipeline-local",
        language="en",
        conversation_language="en",
        conversation_engine=conversation.HOME_ASSISTANT_AGENT,
        prefer_local_intents=True,
    )
    monkeypatch.setattr(
        assist_satellite_module,
        "async_get_pipeline",
        lambda _hass, _pipeline_id: pipeline,
    )

    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator,
        _route_turn("what time is it"),
    )

    assert result.handled is True
    assert result.speech
    assert result.continue_conversation is False
    assert not bridge.create_calls and not bridge.text_calls

async def test_b88_local_ack_waits_for_physical_completion(qwen_satellite):
    entity, manager, stop, bridge = qwen_satellite
    entity.coordinator._async_route_local_transcript.return_value = LocalRouteResult(
        True, "不应运行时合成", False, "action_done"
    )
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    playback_id = turn.local_ack_playback_id
    assert playback_id is not None
    assert manager.active_session_id == turn.session_id

    entity.coordinator.on_playback(playback_id, "playing")
    await asyncio.sleep(0)
    assert manager.active_session_id == turn.session_id
    assert not turn.response_finished

    entity.coordinator.on_playback(playback_id, "completed")
    for _ in range(20):
        if manager.active_session_id is None:
            break
        await asyncio.sleep(0)
    assert turn.playback_completed and turn.response_finished
    assert manager.active_session_id is None
    assert not bridge.create_calls and not bridge.text_calls
    stop.assert_awaited_once()


@pytest.mark.parametrize("state", ["failed", "stopped", "interrupted"])
async def test_b88_local_ack_bad_terminal_fails_closed(qwen_satellite, state):
    entity, manager, _stop, bridge = qwen_satellite
    entity.coordinator._async_route_local_transcript.return_value = LocalRouteResult(
        True, "不应运行时合成", False, "partial_action_done"
    )
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    playback_id = turn.local_ack_playback_id
    assert playback_id is not None

    entity.coordinator.on_playback(playback_id, state)
    for _ in range(20):
        if manager.active_session_id is None:
            break
        await asyncio.sleep(0)
    assert not turn.playback_completed
    assert manager.active_session_id is None
    assert not bridge.create_calls and not bridge.text_calls
    entity.adapter.async_send_tts_play.assert_not_awaited()


async def test_b88_local_ack_followup_opens_only_after_completed(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    entity.coordinator._async_route_local_transcript.return_value = LocalRouteResult(
        True, "", True, "action_done"
    )
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    playback_id = turn.local_ack_playback_id
    assert playback_id is not None
    entity.adapter.async_send_message.reset_mock()

    entity.coordinator.on_playback(playback_id, "playing")
    await asyncio.sleep(0)
    entity.adapter.async_send_message.assert_not_awaited()

    entity.coordinator.on_playback(playback_id, "completed")
    for _ in range(20):
        if entity.adapter.async_send_message.await_count:
            break
        await asyncio.sleep(0)
    entity.adapter.async_send_message.assert_awaited_once()
    assert not bridge.create_calls and not bridge.text_calls


async def test_local_tts_prepares_real_ha_processor(qwen_satellite, monkeypatch):
    """A local query must reach TTS_END with HA's actual PipelineRun/Input."""
    from homeassistant.components import tts
    from homeassistant.components.assist_pipeline.models import Pipeline
    from homeassistant.components.assist_pipeline.runtime import KEY_ASSIST_PIPELINE

    entity, _manager, _stop, _bridge = qwen_satellite
    assert await async_setup_component(entity.hass, "assist_pipeline", {})
    pipeline = Pipeline(
        id="local-tts-regression", name="Local", language="en",
        conversation_engine="homeassistant", conversation_language="en",
        stt_engine=None, stt_language=None, tts_engine="tts.test",
        tts_language="en", tts_voice=None,
        wake_word_entity=None, wake_word_id=None,
    )
    monkeypatch.setattr(assist_satellite_module, "async_get_pipeline", lambda *_: pipeline)
    stream = SimpleNamespace(
        engine="tts.test", token="test-token", url="/test.wav",
        media_source_id="media-source://tts/test", content_type="audio/wav",
        supports_streaming_input=False, async_set_message=Mock(), delete=Mock(),
    )
    create_stream = Mock(return_value=stream)
    monkeypatch.setattr(tts, "async_create_stream", create_stream)
    events = []
    monkeypatch.setattr(entity, "_internal_on_pipeline_event", events.append)

    async def run_owned(coroutine):
        await coroutine

    turn = SimpleNamespace(
        local_pipeline_id=pipeline.id, context=Context(),
        tts=SimpleNamespace(async_run=AsyncMock(side_effect=run_owned)),
    )
    await entity.coordinator._async_run_local_tts(turn, "The socket is on")

    create_stream.assert_called_once()
    stream.async_set_message.assert_called_once_with("The socket is on")
    assert [event.type for event in events] == [
        Event.RUN_START, Event.TTS_START, Event.TTS_END, Event.RUN_END,
    ]
    assert not entity.hass.data[KEY_ASSIST_PIPELINE].pipeline_runs._pipeline_runs[pipeline.id]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("创建每天七点开灯的工作流", "WORKFLOW_PLAN"),
        ("把早安工作流改成等十分钟再开灯", "WORKFLOW_PLAN"),
        ("有哪些工作流", "WORKFLOW_READ"),
    ],
)
async def test_b3_workflow_routes_never_submit_raw_text_to_qwen(
    qwen_satellite, text, expected
):
    entity, manager, _stop, bridge = qwen_satellite
    bridge.stt_text = text
    speech = AsyncMock()
    entity.coordinator._async_run_local_tts = speech
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    assert bridge.text_calls == []
    assert bridge.create_calls == []
    assert speech.await_count == 1
    assert turn.workflow_route.route == expected
    assert turn.workflow_route.route_ms >= 0


async def test_b3_generic_deep_question_stays_on_fast_qwen_lane(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    bridge.stt_text = "深入分析这个系统的架构取舍"
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    assert bridge.text_calls == ["深入分析这个系统的架构取舍"]
    assert turn.workflow_route.route == "FAST"


async def test_b3_active_draft_does_not_block_unrelated_local_intent(qwen_satellite):
    from custom_components.tivoo.workflows.orchestrator import (
        _NATIVE_ORCHESTRATOR_DATA,
        WorkflowOrchestrator,
    )

    entity, manager, _stop, bridge = qwen_satellite
    entity.hass.data[_NATIVE_ORCHESTRATOR_DATA] = WorkflowOrchestrator(
        entity.hass,
        native_client=object(),
        drafts=SimpleNamespace(
            async_foreground=AsyncMock(
                return_value=SimpleNamespace(
                    status="validating",
                    pending_confirmation=None,
                    pending_selection=None,
                )
            )
        ),
    )
    entity.coordinator._async_route_local_transcript.return_value = LocalRouteResult(
        True, "已打开", False, "action_done"
    )
    entity.coordinator._async_run_local_tts = AsyncMock()
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    entity.coordinator._async_route_local_transcript.assert_awaited_once()
    assert not bridge.text_calls
    assert turn.workflow_route.route == "LOCAL"


async def test_b3_future_rule_is_gated_before_side_effecting_local_matcher(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    bridge.stt_text = "每天七点打开饮水机"
    entity.coordinator._async_run_local_tts = AsyncMock()
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    entity.coordinator._async_route_local_transcript.assert_not_awaited()
    assert not bridge.text_calls
    assert turn.workflow_route.route == "WORKFLOW_PLAN"


async def test_b3_route_features_reach_real_control_center_log(qwen_satellite):
    import json

    from custom_components.tivoo.control_center.technical_log import TechnicalLogBuffer

    entity, manager, _stop, bridge = qwen_satellite
    bridge.stt_text = "你好"
    buffer = TechnicalLogBuffer()
    entity.control_center = Mock(technical_log=buffer)
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    rows = buffer.query(turn_id=turn.context.id, search="Workflow route ")
    assert len(rows) == 1
    record = json.loads(rows[0].message.removeprefix("Workflow route "))
    assert record["route"] == "FAST"
    assert record["route_ms"] >= 0
    assert record["features"]["persistent_or_future"] is False


class _B4VoiceOrchestrator:
    def __init__(self):
        self.plan_calls = []
        self.read_calls = []
        self.manage_calls = []
        self.wait_started = asyncio.Event()
        self.release_plan = asyncio.Event()

    async def endpoint_state(self, endpoint_id):
        return {}

    async def async_start_voice_plan(
        self, text, *, endpoint_id, request_id, source_turn_id, reason
    ):
        from custom_components.tivoo.workflows.orchestrator import PlanningStartResult

        self.plan_calls.append((text, endpoint_id, request_id, source_turn_id, reason))
        return PlanningStartResult(
            "planning_started", "draft-b4", "task-b4", request_id
        )

    async def async_wait_for_plan(self, draft_id, request_id):
        self.wait_started.set()
        await self.release_plan.wait()
        return SimpleNamespace(
            draft_id=draft_id,
            planning_request_id=request_id,
            status="awaiting_user",
            planner_ms=5000.0,
            current_candidate={
                "summary": "每天七点打开饮水机",
                "warnings": [],
                "ambiguities": [],
            },
            pending_selection=None,
            pending_confirmation=SimpleNamespace(confirmation_id="confirm-b4"),
        )

    async def async_notice_current(self, draft_id, request_id):
        if getattr(self, "notice_current", True) is False:
            return None
        return SimpleNamespace(
            draft_id=draft_id,
            planning_request_id=request_id,
            status="awaiting_user",
        )

    @staticmethod
    def plan_result_speech(draft):
        if draft is None:
            return None
        return "规划好了：每天七点打开饮水机。请确认。"

    async def async_handle_native_read(
        self, text, *, endpoint_id, request_id=None, source_turn_id=None
    ):
        from custom_components.tivoo.workflows.orchestrator import (
            AuthoritativeSpeechFacts,
        )

        self.read_calls.append((text, endpoint_id))
        return AuthoritativeSpeechFacts(
            {"status": "ok", "items": [{"entity_id": "automation.morning"}]},
            "你有一个 Tivoo 自动化。",
        )

    async def async_handle_native_manage(
        self, text, *, endpoint_id, request_id, source_turn_id
    ):
        from custom_components.tivoo.workflows.orchestrator import (
            AuthoritativeSpeechFacts,
        )

        self.manage_calls.append((text, endpoint_id, request_id, source_turn_id))
        return AuthoritativeSpeechFacts(
            {"status": "ok", "operation": "run"},
            "已请求运行早安自动化。",
        )


async def test_b4_workflow_plan_voice_acks_without_waiting_for_planner(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    orchestrator = _B4VoiceOrchestrator()
    entity.workflow_orchestrator = orchestrator
    bridge.stt_text = "每天七点打开饮水机"
    speech = AsyncMock()
    entity.coordinator._async_run_local_tts = speech

    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    await asyncio.wait_for(orchestrator.wait_started.wait(), 1)

    assert len(orchestrator.plan_calls) == 1
    assert orchestrator.release_plan.is_set() is False
    speech.assert_awaited_once_with(turn, "已接收，正在整理。")
    assert bridge.text_calls == []
    assert bridge.create_calls == []
    assert turn.workflow_route.route == "WORKFLOW_PLAN"


@pytest.mark.parametrize(
    ("text", "expected_speech", "expected_attr"),
    [
        ("有哪些工作流", "你有一个 Tivoo 自动化。", "read_calls"),
        ("运行早安工作流", "已请求运行早安自动化。", "manage_calls"),
    ],
)
async def test_b4_read_manage_bypass_planner_and_qwen(
    qwen_satellite, text, expected_speech, expected_attr
):
    entity, manager, _stop, bridge = qwen_satellite
    orchestrator = _B4VoiceOrchestrator()
    entity.workflow_orchestrator = orchestrator
    bridge.stt_text = text
    speech = AsyncMock()
    entity.coordinator._async_run_local_tts = speech

    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)

    speech.assert_awaited_once_with(turn, expected_speech)
    assert getattr(orchestrator, expected_attr)
    assert orchestrator.plan_calls == []
    assert bridge.text_calls == []
    assert bridge.create_calls == []


async def test_b4_pending_planner_does_not_block_following_fast_qwen_turn(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    orchestrator = _B4VoiceOrchestrator()
    entity.workflow_orchestrator = orchestrator
    entity.coordinator._async_run_local_tts = AsyncMock()

    bridge.stt_text = "每天七点打开饮水机"
    first = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, first)
    await asyncio.wait_for(orchestrator.wait_started.wait(), 1)
    assert orchestrator.release_plan.is_set() is False

    bridge.stt_text = "今天天气怎么样"
    second = await begin_turn(entity, manager, bridge, session_id=SESSION_2, sequence=200)
    await finish_turn(manager, second)

    assert second.workflow_route.route == "FAST"
    assert bridge.text_calls == ["今天天气怎么样"]
    assert orchestrator.release_plan.is_set() is False

async def test_b4_planner_completion_defers_notice_until_newer_voice_is_idle(
    qwen_satellite,
):
    entity, manager, _stop, bridge = qwen_satellite
    orchestrator = _B4VoiceOrchestrator()
    entity.workflow_orchestrator = orchestrator
    entity.coordinator._async_run_local_tts = AsyncMock()
    play_notice = AsyncMock()
    entity._async_play_workflow_notice = play_notice

    bridge.stt_text = "每天七点打开饮水机"
    first = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, first)
    await asyncio.wait_for(orchestrator.wait_started.wait(), 1)

    bridge.stt_text = "今天天气怎么样"
    second = await begin_turn(entity, manager, bridge, session_id=SESSION_2, sequence=200)
    orchestrator.release_plan.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    play_notice.assert_not_awaited()

    await finish_turn(manager, second)
    for _ in range(20):
        if play_notice.await_count:
            break
        await asyncio.sleep(0)

    play_notice.assert_awaited_once()
    notice = play_notice.await_args.args[0]
    assert notice.draft_id == "draft-b4"
    assert notice.request_id
    assert notice.speech == "规划好了：每天七点打开饮水机。请确认。"


async def test_b4_stale_or_cancelled_planner_notice_is_suppressed(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    orchestrator = _B4VoiceOrchestrator()
    orchestrator.notice_current = False
    entity.workflow_orchestrator = orchestrator
    entity.coordinator._async_run_local_tts = AsyncMock()
    play_notice = AsyncMock()
    entity._async_play_workflow_notice = play_notice

    bridge.stt_text = "每天七点打开饮水机"
    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    await asyncio.wait_for(orchestrator.wait_started.wait(), 1)
    orchestrator.release_plan.set()
    for _ in range(10):
        await asyncio.sleep(0)

    play_notice.assert_not_awaited()


async def test_b4_workflow_notice_playback_is_not_forwarded_to_qwen(qwen_satellite):
    entity, _manager, _stop, bridge = qwen_satellite
    owner = SimpleNamespace(playback_id="workflow-notice-1", async_close=AsyncMock())
    entity._workflow_notice_owner = owner
    entity._pending_workflow_notice = SimpleNamespace(
        draft_id="d", request_id="r", speech="summary", planner_ms=5000.0
    )
    entity.on_workflow_playback = Mock(return_value=True)

    entity.coordinator.on_playback("workflow-notice-1", "playing")

    entity.on_workflow_playback.assert_called_once_with("workflow-notice-1", "playing")
    assert ("workflow-notice-1", "playing") not in bridge.playback

async def test_b4_ack_telemetry_uses_physical_playing_boundary(qwen_satellite):
    import json

    from custom_components.tivoo.control_center.technical_log import TechnicalLogBuffer

    entity, manager, _stop, bridge = qwen_satellite
    orchestrator = _B4VoiceOrchestrator()
    entity.workflow_orchestrator = orchestrator
    buffer = TechnicalLogBuffer()
    entity.control_center = Mock(technical_log=buffer)

    async def synthesize_ack(turn, speech):
        assert speech == "已接收，正在整理。"
        turn.tts._manager.playback_id = "b4-ack-playback"

    entity.coordinator._async_run_local_tts = AsyncMock(side_effect=synthesize_ack)
    bridge.stt_text = "每天七点打开饮水机"

    turn = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, turn)
    assert turn.stt_final_mono is not None
    assert manager.active_session_id == turn.session_id

    entity.coordinator.on_playback("b4-ack-playback", "playing")
    rows = buffer.query(turn_id=turn.context.id, search="Workflow ACK ")
    assert len(rows) == 1
    telemetry = json.loads(rows[0].message.removeprefix("Workflow ACK "))
    assert telemetry["ack_ms"] >= 0
    assert telemetry["route_ms"] >= 0
    assert telemetry["budget_ms"] == 4500
    assert telemetry["hard_ceiling_ms"] == 5000

    entity.coordinator.on_playback("b4-ack-playback", "completed")
    for _ in range(20):
        if manager.active_session_id is None:
            break
        await asyncio.sleep(0)


async def test_b4_planner_notice_uses_existing_pipeline_tts_owner(
    qwen_satellite, monkeypatch
):
    import custom_components.tivoo.audio_resource as audio_resource_module
    from custom_components.tivoo.audio_resource import PipelineTtsEvents
    from homeassistant.components import tts
    from homeassistant.components.assist_pipeline.models import Pipeline

    entity, _manager, _stop, _bridge = qwen_satellite
    assert await async_setup_component(entity.hass, "assist_pipeline", {})
    pipeline = Pipeline(
        id="workflow-notice-pipeline",
        name="Workflow notice",
        language="en",
        conversation_engine="homeassistant",
        conversation_language="en",
        stt_engine=None,
        stt_language=None,
        tts_engine="tts.test",
        tts_language="en",
        tts_voice=None,
        wake_word_entity=None,
        wake_word_id=None,
    )
    monkeypatch.setattr(assist_satellite_module, "async_get_pipeline", lambda *_: pipeline)
    entity.validate_local_pipeline = Mock(
        return_value=("select.tivoo_pipeline", pipeline.id)
    )
    monkeypatch.setattr(
        audio_resource_module,
        "build_internal_tts_url",
        lambda _hass, relative: "http://ha.local" + relative,
    )
    stream = SimpleNamespace(
        engine="tts.test",
        token="workflow-notice-token",
        url="/api/tts_proxy/workflow-notice.wav",
        media_source_id="media-source://tts/workflow-notice",
        content_type="audio/wav",
        supports_streaming_input=False,
        async_set_message=Mock(),
        delete=Mock(),
    )
    monkeypatch.setattr(tts, "async_create_stream", Mock(return_value=stream))
    entity.workflow_orchestrator = _B4VoiceOrchestrator()
    notice = assist_satellite_module._WorkflowNotice(
        "draft-b4", "request-b4", "Workflow is ready", 5000.0
    )
    entity._pending_workflow_notice = notice

    await entity._async_play_workflow_notice(notice)

    assert isinstance(entity._workflow_notice_owner, PipelineTtsEvents)
    entity.adapter.async_send_tts_play.assert_awaited_once()
    assert entity._workflow_notice_owner.playback_id is not None

async def test_b4_pending_planner_does_not_block_following_local_turn(qwen_satellite):
    entity, manager, _stop, bridge = qwen_satellite
    orchestrator = _B4VoiceOrchestrator()
    entity.workflow_orchestrator = orchestrator
    entity.coordinator._async_run_local_tts = AsyncMock()

    bridge.stt_text = "每天七点打开饮水机"
    first = await begin_turn(entity, manager, bridge)
    await finish_turn(manager, first)
    await asyncio.wait_for(orchestrator.wait_started.wait(), 1)
    assert orchestrator.release_plan.is_set() is False

    entity.coordinator._async_route_local_transcript = AsyncMock(
        return_value=LocalRouteResult(True, "已打开测试开关。", False)
    )
    bridge.stt_text = "打开测试开关"
    second = await begin_turn(
        entity, manager, bridge, session_id=SESSION_2, sequence=200
    )
    await finish_turn(manager, second)

    assert second.workflow_route.route == "LOCAL"
    assert orchestrator.release_plan.is_set() is False
    assert bridge.text_calls == []

async def test_b4_barge_in_stops_notice_audio_without_cancelling_pending_draft(
    qwen_satellite,
):
    entity, _manager, _stop, _bridge = qwen_satellite
    orchestrator = _B4VoiceOrchestrator()
    entity.workflow_orchestrator = orchestrator
    notice = assist_satellite_module._WorkflowNotice(
        "draft-b4", "request-b4", "规划好了。请确认。", 5000.0
    )
    owner = SimpleNamespace(
        playback_id="workflow-notice-barge",
        async_stop_playback=AsyncMock(),
        async_close=AsyncMock(),
    )
    entity._pending_workflow_notice = notice
    entity._workflow_notice_owner = owner

    entity.interrupt_workflow_notice()
    for _ in range(20):
        if entity._workflow_notice_owner is None:
            break
        await asyncio.sleep(0)

    owner.async_stop_playback.assert_awaited_once()
    owner.async_close.assert_awaited_once()
    assert entity._workflow_notice_owner is None
    assert entity._pending_workflow_notice is notice
    assert await orchestrator.async_notice_current(
        notice.draft_id, notice.request_id
    ) is not None
