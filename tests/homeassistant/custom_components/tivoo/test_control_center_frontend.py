"""B9 shipped-module contracts; browser layout smoke is a separate gate."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONTEND = (
    Path(__file__).parents[4]
    / "homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js"
)


@pytest.fixture
def source():
    return FRONTEND.read_text(encoding="utf-8")


def test_three_views_and_bounded_history(source):
    for view in ('data-view="status"', 'data-view="logs"', 'data-view="tivoo"'):
        assert view in source
    for field in ("kind", "source", "route", "result", "since", "search", "before"):
        assert f'"{field}"' in source
    assert "PAGE_SIZE = 50" in source
    assert 'kind: "conversation"' in source
    for label in ("最近 1 小时", "今天", "7 天", "主时间线", "辅助里程碑", "技术详情"):
        assert label in source


def test_only_existing_read_commands_and_direct_services(source):
    commands = set(re.findall(r"tivoo/control_center/([a-z_]+)", source))
    assert {"status", "turns", "turn", "technical_logs"} <= commands
    assert commands <= {"status", "turns", "turn", "technical_logs", "subscribe"}
    services = set(re.findall(r'data-service="([a-z_]+)"', source))
    assert services == {
        "set_volume",
        "set_audio_source",
        "set_brightness",
        "set_screen_power",
        "set_expression",
        "show_text",
        "start_countdown",
        "stop_countdown",
    }
    assert 'callService("tivoo",' in source
    assert "callWS(" in source
    assert not re.search(r"\b(fetch|XMLHttpRequest|WebSocket)\s*\(", source)


def test_visible_status_only_slow_polling_and_cleanup(source):
    assert "15000" in source
    assert "visibilitychange" in source
    assert "document.hidden" in source
    assert "disconnectedCallback" in source
    assert "clearTimeout" in source
    assert "removeEventListener" in source
    assert not re.search(r"setInterval\s*\(", source)
    assert not re.search(
        r"setTimeout\s*\([^,]+,\s*(?:[1-9]\d{0,3}|1[0-4]\d{3})\s*\)", source
    )


def test_safe_rendering_and_mobile_theme(source):
    assert "escapeHTML" in source
    assert "var(--primary-text-color)" in source
    assert "min-width: 0" in source
    assert "overflow-wrap: anywhere" in source
    assert 'aria-live="polite"' in source
    for forbidden in (
        "docker",
        "container",
        "/api/",
        "chart.js",
        "requestAnimationFrame",
        "localStorage",
        "access_token",
    ):
        assert forbidden.lower() not in source.lower()


@pytest.fixture
def node_module(source):
    """Exercise shipped JS against a tiny host, without a new build dependency."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node unavailable; static resource contracts still run")
    return (
        node,
        r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
let Panel;
let now = Date.parse("2026-11-26T03:04:05Z");
const timers = new Map();
let timerID = 0;
const shadow = { childNodes: [], addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; } };
const document = { hidden: false, addEventListener() {}, removeEventListener() {} };
const context = {
  HTMLElement: class { attachShadow() { this.shadowRoot = shadow; } },
  customElements: { define(name, klass) { Panel = klass; } }, document, Intl,
  Date: class extends Date { constructor(...args) { super(...(args.length ? args : [now])); } static now() { return now; } },
  setTimeout(fn, delay) { timers.set(++timerID, { fn, delay }); return timerID; },
  clearTimeout(id) { timers.delete(id); },
  FormData: class { constructor(form) { return Object.entries(form.values); } },
};
vm.runInNewContext(SOURCE, context);
const panel = new Panel();
panel.isConnected = true;
panel._render = panel._renderStatus = panel._renderLogs = () => {};
const calls = [];
panel._hass = { config: { time_zone: "Asia/Shanghai" }, async callWS(query) { calls.push(query); return []; } };
const flush = () => new Promise((resolve) => setImmediate(resolve));
""".replace("SOURCE", json.dumps(source)),
    )


def run_node(node_module, script):
    node, setup = node_module
    result = subprocess.run(
        [
            node,
            "-e",
            setup
            + "\n(async () => {\n"
            + script
            + "\n})().catch(e => { console.error(e); process.exitCode = 1; });",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_js_polling_pauses_throttles_and_cleans_up(node_module):
    run_node(
        node_module,
        r"""
assert.equal(timers.size, 0);
panel._syncPolling(); await flush();
assert.equal(calls.length, 1);
assert.equal([...timers.values()][0].delay, 15000);
panel._view = "logs"; panel._syncPolling();
assert.equal(timers.size, 0);
panel._view = "status"; now += 1000; panel._syncPolling();
assert.equal(calls.length, 1);
assert.equal([...timers.values()][0].delay, 14000);
document.hidden = true; panel._syncPolling();
assert.equal(timers.size, 0);
now += 15000; document.hidden = false; panel._syncPolling(); await flush();
assert.equal(calls.length, 2);
panel.disconnectedCallback(); assert.equal(timers.size, 0);
""",
    )


def test_js_query_schema_pagination_and_stale_responses(node_module):
    run_node(
        node_module,
        r"""
panel._view = "logs";
panel._filters = { kind: "tool", source: "local", route: "local", result: "failed", search: "灯", time: "today" };
panel._cursors = [undefined, "cursor1"]; panel._page = 1;
await panel._loadLogs();
assert.equal(calls[0].type, "tivoo/control_center/turns");
assert.equal(calls[0].limit, 50); assert.equal(calls[0].before, "cursor1");
assert.equal(calls[0].since, "2026-11-25T16:00:00.000Z");
assert.equal(calls[0].kind, "tool"); assert.equal(calls[0].result, "failed");
let first;
panel._hass.callWS = () => new Promise(resolve => { first = resolve; });
const old = panel._loadLogs();
panel._hass.callWS = async () => [{ turn_id: "new" }];
await panel._loadLogs(); first([{ turn_id: "old" }]); await old;
assert.equal(panel._rows[0].turn_id, "new");
panel._filters = { kind: "technical", source: "esp32", level: "ERROR", turn_id: "abc", time: "week", search: "x" };
panel._hass.callWS = async query => { calls.push(query); return []; };
await panel._loadLogs();
const query = calls.at(-1);
assert.equal(query.type, "tivoo/control_center/technical_logs");
assert.equal(query.limit, 500); assert.equal(query.source, "esp32");
assert.equal(query.since, "2026-11-19T16:00:00.000Z");
assert.equal(query.turn_id, "abc"); assert.equal(query.before, undefined);
assert.equal(query.kind, undefined); assert.equal(query.route, undefined);
""",
    )


def test_js_guard_detail_is_compact_and_user_facing(node_module):
    run_node(
        node_module,
        r"""
const html = panel._guardDetail({
  endpoint_source: "server_target",
  guard: {
    first_target_ms: 2532,
    target_grace_ms: 3256,
    target_ended_ms: 3769,
    backend: {
      decisions: { target: 3, uncertain: 1, non_target: 3 },
      score: { last: 0.1048945678, min: 0.0477608004, max: 0.5189459524 },
      inference_ms: { last: 114, p50: 114, p95: 127 },
    },
    anchor: { status: "destroyed", generation: 61, ready_ms: 793, reason: "pipeline_failed" },
    first_target_offset: 0,
    last_target_offset: 48000,
    requested_end_offset: 56000,
  },
});
for (const text of ["结束方式", "Guard 主动结束", "确认目标", "2.53 s", "完成封口", "3.77 s",
                    "尾音确认", "513 ms", "最高相似度", "0.52", "推理 P95", "127 ms",
                    "窗口判断", "目标 3", "非目标 3", "不确定 1"]) assert.ok(html.includes(text), text);
for (const text of ["Backend 分数", "Backend 推理", "首次目标位置", "最后目标位置",
                    "Generation", "Anchor 销毁", "0.5189459524"]) assert.ok(!html.includes(text), text);
""",
    )


def test_js_controls_use_existing_typed_service_fields(node_module):
    run_node(
        node_module,
        r"""
const feedback = {};
panel.shadowRoot.querySelector = () => feedback;
const services = [];
panel._hass.callService = async (...args) => services.push(args);
for (const [name, values, key, expected] of [
  ["set_volume", { volume: "31" }, "volume", 31],
  ["set_audio_source", { value: "linein" }, "value", "linein"],
  ["set_brightness", { value: "42" }, "value", 42],
  ["set_screen_power", { value: "false" }, "value", false],
  ["set_expression", { name: "happy", duration: "5" }, "duration", 5],
  ["show_text", { value: "你好" }, "value", "你好"],
  ["start_countdown", { countdown: "05:00" }, "countdown", "05:00"],
  ["stop_countdown", {}, undefined, undefined],
]) {
  await panel._submit({ preventDefault() {}, target: { dataset: { service: name }, values } });
  const args = services.at(-1); assert.equal(args[0], "tivoo"); assert.equal(args[1], name);
  assert.equal(args[2][key], expected);
}
panel._hass.callService = async () => { throw new Error("unavailable"); };
await panel._submit({ preventDefault() {}, target: { dataset: { service: "stop_countdown" }, values: {} } });
assert.match(feedback.textContent, /控制失败/); assert.equal(panel._serviceBusy, false);
""",
    )


def test_js_details_escape_content_and_separate_timing(node_module):
    run_node(
        node_module,
        r"""
const turn = { turn_id: "secret-id", session_id: "secret-session", started_at: null,
  user_text: "<img onerror=alert(1)>", status: "failed", route: "local", total_ms: null,
  segments: { local_route_ms: 0 }, milestones: { breakdown_partial: true, tool_span_ms: 12 },
  events: [{ text: "<script>bad()</script>", kind: "tool", source: "local", offset_ms: null }],
  tools: [{ display_text: "<b>灯</b>", result: "unknown", duration_ms: null }] };
const summary = panel._turnSummary(turn);
assert.ok(!summary.includes("<img")); assert.ok(!summary.includes("secret-id"));
assert.ok(summary.includes("—"));
const detail = panel._turnDetail(turn);
assert.ok(!detail.includes("<script>")); assert.ok(detail.includes("&lt;script&gt;"));
assert.ok(detail.includes("分段不完整")); assert.ok(detail.includes("0 ms"));
assert.ok(detail.includes("不与主时间线相加"));
assert.ok(detail.indexOf("secret-id") > detail.indexOf("技术详情"));
""",
    )


def test_js_real_observer_milestones_have_readable_labels(node_module):
    run_node(
        node_module,
        r"""
const detail = panel._turnDetail({ segments: {}, tools: [], events: [], milestones: {
  qwen_first_output_ms: 12, qwen_playback_playing_ms: 34, qwen_playback_completed_ms: 56,
} });
assert.ok(!detail.includes("qwen_playback_playing_ms"));
assert.ok(!detail.includes("qwen_playback_completed_ms"));
assert.ok(detail.includes("Qwen 播放开始"));
assert.ok(detail.includes("Qwen 播放完成"));
""",
    )


def test_js_logs_reconnect_after_detached_inflight_request(node_module):
    run_node(
        node_module,
        r"""
panel._view = "logs";
let finish;
panel._hass.callWS = () => new Promise(resolve => { finish = resolve; });
const pending = panel._loadLogs();
panel.disconnectedCallback(); panel.isConnected = false;
finish([{ turn_id: "obsolete" }]); await pending;
assert.equal(panel._logsLoading, false);
panel.isConnected = true;
panel._hass.callWS = async query => { calls.push(query); return [{ turn_id: "fresh" }]; };
panel.connectedCallback(); await flush();
assert.equal(calls.length, 1);
assert.equal(panel._rows[0].turn_id, "fresh");
""",
    )


def test_js_control_failure_survives_view_replacement(node_module):
    run_node(
        node_module,
        r"""
let currentFeedback = {};
panel.shadowRoot.querySelector = () => currentFeedback;
let fail;
panel._hass.callService = () => new Promise((resolve, reject) => { fail = reject; });
const pending = panel._submit({ preventDefault() {}, target: { dataset: { service: "stop_countdown" }, values: {} } });
currentFeedback = {}; // View navigation replaces the shadow DOM.
fail(new Error("device offline")); await pending;
assert.match(currentFeedback.textContent || "", /控制失败/);
assert.match(panel._controls(), /控制失败/);
""",
    )


def test_js_guard_summary_is_compact_and_old_turns_still_render(node_module):
    run_node(
        node_module,
        r"""
const detail = panel._turnDetail({ segments: {}, tools: [], events: [], milestones: {
  endpoint_source: "server_target",
  guard: {
    anchor: { status: "reused", generation: 7, reused_ms: 120, reason: "anchor_degraded:noisy_reference" },
    first_target_offset: 1600, last_target_offset: 32000,
    first_target_ms: 180, target_grace_ms: 900, target_ended_ms: 1200, fallback_ms: 1300,
    fallback_reason: "persistent_uncertain",
    backend: {
      decisions: { target: 2, non_target: 1, uncertain: 3, degraded: 1 },
      score: { last: 0.61, min: 0.21, max: 0.843219 },
      inference_ms: { last: 52, p50: 44, p95: 68 },
    },
  },
} });
assert.ok(detail.includes("目标说话者 Guard"));
assert.ok(detail.includes("Guard 主动结束"));
assert.ok(detail.includes("确认目标"));
assert.ok(detail.includes("180 ms"));
assert.ok(detail.includes("完成封口"));
assert.ok(detail.includes("1.20 s"));
assert.ok(detail.includes("尾音确认"));
assert.ok(detail.includes("300 ms"));
assert.ok(detail.includes("目标 2")); assert.ok(detail.includes("非目标 1"));
assert.ok(detail.includes("不确定 3"));
assert.ok(detail.includes("最高相似度")); assert.ok(detail.includes("0.84"));
assert.ok(detail.includes("推理 P95")); assert.ok(detail.includes("68 ms"));
assert.ok(detail.includes("persistent_uncertain"));
for (const hidden of ["Generation 7", "1600 B", "32000 B", "已复用", "降级 1",
                      "P50 44 ms", "最近 52 ms", "anchor_degraded:noisy_reference", "0.843219"]) {
  assert.ok(!detail.includes(hidden), hidden);
}
assert.ok(!detail.includes("[object Object]"));

const oldDetail = panel._turnDetail({ segments: {}, tools: [], events: [], milestones: { tool_span_ms: 12 } });
assert.ok(oldDetail.includes("工具跨度"));
assert.ok(oldDetail.includes("12 ms"));
assert.ok(!oldDetail.includes("目标说话者 Guard"));
""",
    )


def test_guard_display_adds_no_guard_controls_or_stream_polling(source):
    for forbidden in (
        'name="threshold"',
        'name="profile"',
        'name="enrollment"',
        'data-service="target_endpoint"',
        "tivoo/control_center/guard_stream",
        "tivoo/control_center/pcm",
        "tivoo/control_center/score_stream",
    ):
        assert forbidden not in source


def test_workflow_view_is_ha_native_mobile_surface(source):
    assert 'data-view="workflows"' in source
    assert "工作流" in source
    assert "trigger_summary" in source
    assert "validation_status" in source
    assert "recent_trace" in source
    assert "tivoo/workflows/" in source
    for forbidden in ("DAG editor", "Reasoning Trace", "Builder UI", "localStorage"):
        assert forbidden not in source


def test_js_workflow_list_keeps_last_ha_facts_when_gateway_goes_offline(node_module):
    run_node(
        node_module,
        r"""
panel._view = "workflows";
panel._renderWorkflows = () => {};
panel._hass.callWS = async query => {
  assert.equal(query.type, "tivoo/workflows/list");
  return [{
    entity_id: "automation.morning", alias: "晨间灯光", enabled: true,
    trigger_summary: "time · 07:30:00", validation_status: "ok",
    recent_trace: { run_id: "r1", state: "finished", timestamp: "2026-12-02T11:00:00Z" },
  }];
};
await panel._loadWorkflows();
assert.equal(panel._workflows.length, 1);
assert.equal(panel._workflows[0].alias, "晨间灯光");
assert.equal(panel._workflowError, "");

panel._hass.callWS = async () => { const error = new Error("offline"); error.code = "unavailable"; throw error; };
await panel._loadWorkflows();
assert.equal(panel._workflows.length, 1);
assert.match(panel._workflowError, /暂不可用/);
""",
    )


def test_js_workflow_card_shows_compact_ha_facts_without_trace_body(node_module):
    run_node(
        node_module,
        r"""
const html = panel._workflowCard({
  entity_id: "automation.morning", alias: "<晨间灯光>", enabled: true,
  trigger_summary: "time · 07:30:00", validation_status: "error",
  validation: { errors: ["bad"] },
  recent_trace: {
    run_id: "r1", state: "finished", timestamp: "2026-12-02T11:00:00Z",
    raw: { hidden: "must-not-render" },
  },
});
for (const text of ["&lt;晨间灯光&gt;", "已启用", "time · 07:30:00", "校验异常", "finished"]) {
  assert.ok(html.includes(text), text);
}
assert.ok(!html.includes("must-not-render"));
assert.ok(!html.includes("hidden"));
""",
    )


def test_js_workflow_plan_uses_background_draft_and_conflict_refreshes_ha(node_module):
    run_node(
        node_module,
        r"""
panel._view = "workflows";
panel._renderWorkflows = () => {};
const workflowCalls = [];
panel._hass.callWS = async query => {
  workflowCalls.push(query);
  if (query.type === "tivoo/workflows/plan") {
    return { status: "planning_started", draft_id: "d1", request_id: "q1", task_session_id: "t1" };
  }
  if (query.type === "tivoo/workflows/draft") {
    return {
      draft_id: "d1", status: "awaiting_user", summary: "每天七点开灯",
      operation: "create", warnings: [], ambiguities: [], planner_ms: 123,
      selection: null, confirmation: { confirmation_id: "c1", operation: "create" },
    };
  }
  throw new Error("unexpected " + query.type);
};
await panel._startWorkflowPlan("每天七点开灯");
assert.equal(workflowCalls[0].type, "tivoo/workflows/plan");
assert.equal(workflowCalls[1].type, "tivoo/workflows/draft");
assert.equal(panel._workflowDraft.status, "awaiting_user");
assert.equal(panel._workflowDraft.planner_ms, 123);

let listRefresh = 0;
let detailRefresh = 0;
panel._loadWorkflows = async () => { listRefresh += 1; };
panel._loadWorkflowDetail = async () => { detailRefresh += 1; };
panel._workflowDetail = { entity_id: "automation.a", config_hash: "h1" };
panel._hass.callWS = async query => {
  assert.equal(query.type, "tivoo/workflows/confirm");
  const error = new Error("conflict"); error.code = "conflict"; throw error;
};
await panel._confirmWorkflowDraft();
assert.match(panel._workflowFeedback, /外部修改/);
assert.equal(listRefresh, 1);
assert.equal(detailRefresh, 1);
assert.equal(panel._workflowDraft.status, "awaiting_user");
""",
    )
