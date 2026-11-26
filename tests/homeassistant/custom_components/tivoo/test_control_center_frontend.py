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
