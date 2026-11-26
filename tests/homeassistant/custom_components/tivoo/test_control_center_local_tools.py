"""B3: actual HA calls, exact Context attribution and typed target results."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from custom_components.tivoo.const import DOMAIN
from custom_components.tivoo.control_center.observer import ControlCenterObserver
from custom_components.tivoo.control_center.tools import format_local_tool
from homeassistant.core import Context
from homeassistant.helpers import intent
from pytest_homeassistant.common import MockConfigEntry
from test_control_center_satellite import RecordingObserver
from test_qwen_satellite import (
    _install_route_context,
    qwen_satellite,  # noqa: F401
)


def started(observer, turn_id="turn"):
    observer.begin_turn(turn_id, "session", parent_turn_id=None, is_followup=False)
    observer.speech_started(turn_id, mono=1, started_at=datetime.now(UTC))
    observer.stt_final(turn_id, "不是动作推断来源", mono=2)


def freeze(observer, turn_id="turn"):
    return observer.terminate(turn_id, "cancelled", mono=5)


def response(kind="action_done", successes=(), failures=()):
    result = intent.IntentResponse("zh-CN")
    # A value object also covers the historical partial_action_done wire value
    # without accessing Core's deprecated enum member.
    result.response_type = SimpleNamespace(value=kind)
    result.async_set_results(
        [
            intent.IntentResponseTarget(
                name, intent.IntentResponseTargetType.ENTITY, id
            )
            for id, name in successes
        ],
        [
            intent.IntentResponseTarget(
                name, intent.IntentResponseTargetType.ENTITY, id
            )
            for id, name in failures
        ],
    )
    return result


@pytest.mark.parametrize("kind", ["action_done", "partial_action_done", "error"])
def test_typed_results_keep_each_call_and_target_outcome(kind):
    observer = ControlCenterObserver()
    started(observer)
    observer.record_service_call(
        "turn",
        "light",
        "turn_off",
        {
            "entity_id": ["light.good", "light.bad"],
            "secret": "never-store",
        },
        mono=2.1,
    )
    observer.record_service_call(
        "turn",
        "switch",
        "turn_on",
        {
            "entity_id": "switch.good",
        },
        mono=2.2,
    )
    observer.apply_local_intent_result(
        "turn",
        response(
            kind,
            [("light.good", "客厅灯"), ("switch.good", "插座")],
            [("light.bad", "卧室灯")],
        ),
        mono=3,
    )
    summary = freeze(observer)
    first, second = summary.tools
    assert first.internal_name == "light.turn_off"
    assert first.targets == ("light.good", "light.bad")
    assert first.result == "partial" and second.result == "success"
    assert "客厅灯" in first.display_text and "卧室灯" in first.display_text
    assert "成功" in first.result_summary and "失败" in first.result_summary
    assert "卧室灯" in first.result_summary
    assert all(tool.duration_ms is None for tool in summary.tools)
    events = [event for event in summary.events if event.kind == "tool"]
    assert len(events) == 2
    assert events[0].tool_call_id == first.tool_call_id
    assert events[0].result == "partial"
    assert events[1].result == "success"
    assert events[0].offset_ms == 1100
    assert "never-store" not in str(summary.to_dict())


def test_sentence_service_start_is_unknown_and_stale_events_are_ignored():
    observer = ControlCenterObserver()
    started(observer)
    observer.record_service_call(
        "turn", "scene", "turn_on", {"entity_id": "scene.night"}, mono=2.1
    )
    observer.local_route_finished(
        "turn", handled=True, response_kind="sentence", speech="晚安", mono=3
    )
    summary = freeze(observer)
    (tool,) = summary.tools
    assert tool.result == "unknown" and tool.result_summary == "已调用"
    assert tool.duration_ms is None
    observer.record_service_call("turn", "light", "turn_on", {}, mono=6)
    observer.apply_local_intent_result("turn", response(), mono=7)
    assert not observer.active("turn") and len(summary.tools) == 1


def test_unmatched_and_query_targets_do_not_certify_calls():
    observer = ControlCenterObserver()
    started(observer)
    observer.record_service_call(
        "turn", "light", "turn_on", {"entity_id": "light.other"}, mono=2.1
    )
    observer.apply_local_intent_result(
        "turn", response(successes=[("light.good", "灯")]), mono=3
    )
    observer.apply_local_intent_result(
        "turn", response("query_answer", [("light.other", "其它灯")]), mono=4
    )
    assert freeze(observer).tools[0].result == "unknown"


def test_large_unknown_service_data_is_not_retained():
    observer = ControlCenterObserver()
    started(observer)
    data = {
        "entity_id": ["light." + "x" * 1000] * 10000,
        "payload": {"token": "secret" * 10000},
    }
    observer.record_service_call("turn", "custom", "do_it", data, mono=2.1)
    summary = freeze(observer)
    assert len(str(summary.to_dict())) < 12000
    assert "secret" not in str(summary.to_dict())


@pytest.mark.parametrize(
    "domain,service,data,targets,want",
    [
        ("light", "turn_on", {}, ["客厅灯"], "打开 客厅灯"),
        ("switch", "turn_off", {}, ["插座"], "关闭 插座"),
        ("tivoo", "set_brightness", {"value": 30}, [], "Tivoo 亮度设为 30%"),
        ("tivoo", "set_volume", {"volume": 45}, [], "Tivoo 音量设为 45%"),
        ("tivoo", "set_screen_power", {"value": False}, [], "关闭 Tivoo 屏幕"),
        (
            "tivoo",
            "set_brightness",
            {"value": {"bad": "object"}},
            [],
            "tivoo.set_brightness",
        ),
        ("alien", "turn_on", {}, ["目标"], "alien.turn_on"),
        ("light", "turn_on", {}, [], "light.turn_on"),
    ],
)
def test_friendly_mapping_requires_known_service_and_real_arguments(
    domain, service, data, targets, want
):
    assert format_local_tool(domain, service, data, targets) == want


async def test_runtime_listener_exact_context_unload_and_fail_open(
    hass, enable_custom_integrations, monkeypatch
):
    entry = MockConfigEntry(domain=DOMAIN, title="Tivoo", data={}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    observer = hass.data[DOMAIN][entry.entry_id]["control_center"]
    context = Context()
    started(observer, context.id)
    hass.services.async_register("light", "turn_on", lambda call: None)
    for ctx in [context, Context(parent_id=context.id), Context()]:
        await hass.services.async_call(
            "light", "turn_on", {"entity_id": "light.real"}, blocking=True, context=ctx
        )
    await hass.async_block_till_done()
    summary = freeze(observer, context.id)
    assert len(summary.tools) == 1 and summary.tools[0].targets == ("light.real",)

    started(observer, context.id)
    original = observer.record_service_call

    def broken(*args, **kwargs):
        raise RuntimeError("observation failed")

    monkeypatch.setattr(observer, "record_service_call", broken)
    await hass.services.async_call(
        "light", "turn_on", {}, blocking=True, context=context
    )
    await hass.async_block_till_done()
    monkeypatch.setattr(observer, "record_service_call", original)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.services.async_call(
        "light", "turn_on", {}, blocking=True, context=context
    )
    await hass.async_block_till_done()
    assert not freeze(observer, context.id).tools


async def test_real_local_route_applies_typed_result(qwen_satellite, monkeypatch):  # noqa: F811
    from custom_components.tivoo.assist_satellite import AudioSessionCoordinator

    entity, _, _, _ = qwen_satellite
    observer = entity.control_center = RecordingObserver()
    _, _, _, local = _install_route_context(monkeypatch)
    context = Context()
    started(observer, context.id)
    observer.record_service_call(
        context.id, "light", "turn_on", {"entity_id": "light.good"}, mono=2.1
    )
    local.return_value = response(successes=[("light.good", "客厅灯")])
    turn = SimpleNamespace(
        transcript="打开灯",
        context=context,
        local_pipeline_id="pipeline-local",
        local_mode=True,
    )
    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator, turn
    )
    assert result.handled and result.response_type == "action_done"
    summary = observer.terminate(context.id, "cancelled", mono=entity.hass.loop.time())
    assert summary.tools[0].result == "success"


@pytest.mark.parametrize("sentence", [False, True])
async def test_service_event_and_actual_route_share_turn(
    hass, enable_custom_integrations, monkeypatch, sentence
):
    """Dropping either runtime listener or route result hook loses these facts."""
    from custom_components.tivoo.assist_satellite import AudioSessionCoordinator

    entry = MockConfigEntry(domain=DOMAIN, title="Tivoo", data={}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = hass.data[DOMAIN][entry.entry_id]
    entity = runtime["audio_session_manager"].on_local_start.__self__.entity
    observer = runtime["control_center"]
    context = Context()
    started(observer, context.id)
    _, _, trigger, local = _install_route_context(monkeypatch)
    hass.services.async_register("light", "turn_on", lambda call: None)

    async def handle(_hass, user_input, _chat_log):
        await hass.services.async_call(
            "light",
            "turn_on",
            {"entity_id": "light.good"},
            blocking=True,
            context=user_input.context,
        )
        return (
            "已调用场景" if sentence else response(successes=[("light.good", "客厅灯")])
        )

    (trigger if sentence else local).side_effect = handle
    turn = SimpleNamespace(
        transcript="打开灯",
        context=context,
        local_pipeline_id="pipeline-local",
        local_mode=True,
    )
    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator, turn
    )
    await hass.async_block_till_done()
    summary = observer.terminate(context.id, "cancelled", mono=hass.loop.time())
    (tool,) = summary.tools
    assert result.handled
    assert tool.result == ("unknown" if sentence else "success")
    assert tool.duration_ms is None
    if sentence:
        assert tool.result_summary == "已调用"
    else:
        assert "客厅灯" in tool.display_text
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_intent_observer_error_keeps_local_result(qwen_satellite, monkeypatch):  # noqa: F811
    from custom_components.tivoo.assist_satellite import AudioSessionCoordinator

    entity, _, _, _ = qwen_satellite
    observer = entity.control_center = ControlCenterObserver()
    _, _, _, local = _install_route_context(monkeypatch)
    local.return_value = response(successes=[("light.good", "客厅灯")])

    def broken(*args, **kwargs):
        raise RuntimeError("observation failed")

    monkeypatch.setattr(observer, "apply_local_intent_result", broken)
    turn = SimpleNamespace(
        transcript="打开灯",
        context=Context(),
        local_pipeline_id="pipeline-local",
        local_mode=True,
    )
    result = await AudioSessionCoordinator._async_route_local_transcript(
        entity.coordinator, turn
    )
    assert result.handled and result.response_type == "action_done"


def test_typed_target_matching_includes_type_and_unknown_targets():
    observer = ControlCenterObserver()
    started(observer)
    observer.record_service_call(
        "turn",
        "homeassistant",
        "turn_on",
        {
            "area_id": "same",
            "entity_id": ["same", "switch.unknown"],
        },
        mono=2.1,
    )
    observer.apply_local_intent_result(
        "turn", response(successes=[("same", "实体")]), mono=3
    )
    (tool,) = freeze(observer).tools
    assert tool.result == "unknown"  # the area and other entity have no terminal
    assert tool.result_summary == "实体: 成功"


def test_bounded_targets_cannot_turn_incomplete_evidence_into_success():
    observer = ControlCenterObserver()
    started(observer)
    targets = [f"light.lamp_{number}" for number in range(33)]
    observer.record_service_call(
        "turn", "light", "turn_on", {"entity_id": targets}, mono=2.1
    )
    observer.apply_local_intent_result(
        "turn",
        response(
            successes=[(target, target) for target in targets[:32]],
            failures=[(targets[32], "失败灯")],
        ),
        mono=3,
    )
    (tool,) = freeze(observer).tools
    assert tool.result != "success"


async def test_listener_cleanup_after_failed_setup_retry_and_unload(
    hass, enable_custom_integrations, monkeypatch
):
    from custom_components.tivoo.transport import Esp32ConnectionAdapter

    entry = MockConfigEntry(domain=DOMAIN, title="Tivoo", data={}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    original_start = Esp32ConnectionAdapter.async_start
    listeners_before = hass.bus.async_listeners().get("call_service", 0)

    async def broken_start(self):
        raise RuntimeError("transport start failed")

    monkeypatch.setattr(Esp32ConnectionAdapter, "async_start", broken_start)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.bus.async_listeners().get("call_service", 0) == listeners_before
    monkeypatch.setattr(Esp32ConnectionAdapter, "async_start", original_start)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert hass.bus.async_listeners().get("call_service", 0) == listeners_before + 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass.bus.async_listeners().get("call_service", 0) == listeners_before


def test_current_core_action_done_with_failed_targets_is_partial_turn():
    """Core 2026.11 reports mixed targets using ACTION_DONE, not the old enum."""
    observer = ControlCenterObserver()
    started(observer)
    observer.record_service_call(
        "turn", "light", "turn_on", {"entity_id": "light.good"}, mono=2.1
    )
    observer.record_service_call(
        "turn", "light", "turn_on", {"entity_id": "light.bad"}, mono=2.2
    )
    observer.apply_local_intent_result(
        "turn",
        response(
            successes=[("light.good", "客厅灯")],
            failures=[("light.bad", "卧室灯")],
        ),
        mono=3,
    )
    observer.local_route_finished(
        "turn", handled=True, response_kind="action_done", speech=None, mono=3
    )
    observer.playback_state("turn", "playing", mono=4)
    summary = observer.playback_state("turn", "completed", mono=5)
    assert summary.status == "failed"
    assert [tool.result for tool in summary.tools] == ["success", "failed"]
    assert any(
        event.kind == "local" and event.result == "partial" for event in summary.events
    )
