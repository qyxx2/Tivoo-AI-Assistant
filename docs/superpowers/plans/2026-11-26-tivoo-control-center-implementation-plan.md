# Tivoo Control Center Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Execution rule:** 本计划按 **Batch 1 → Batch 10** 顺序执行。每个 Batch 都必须在一个独立上下文中完成“实现 → 聚焦测试 → 必要回归 → 复核 diff → 单独提交”，然后停止；**不得在同一上下文顺手进入下一 Batch**。

**收尾状态（2026-11-26）：** B1–B10 已按批次完成并提交（B10 为本文同次提交）。[最终验收](../reports/2026-11-26-tivoo-control-center-acceptance.md)：195 项专项通过；最终 Tivoo 全量 770 passed / 33 failed，失败集合与同环境 `main@06ac14b` 完全一致；全仓入口有 7 个 Sherpa 依赖收集错误；真实浏览器 smoke 为 GAP。步骤勾选表示已执行并记录结果，**不表示全量已全绿或已部署**。计划归档，不合并 main。

**Goal:** 在现有 Home Assistant Tivoo 集成内实现一个手机优先的 Control Center，用极低运行开销提供项目健康状态、每轮独立的对话/工具流水账、总耗时与分链路耗时、少量技术日志和现有 Tivoo 基础控制。

**Architecture:** Home Assistant 仍是唯一管理后端。新增轻量 `control_center` 子包承载结构化模型、观察器、历史存储、健康检查、技术 ring、WebSocket API 和 panel 注册；现有语音主链只在已有生命周期节点做 O(1) 结构化打点。前端只消费 HA 鉴权后的 WebSocket/API 并调用现有 `tivoo.*` services，不引入容器、数据库或新音频数据面。

**Tech Stack:** Home Assistant 2026.11 runtime、Python/asyncio、HA WebSocket API、HA custom panel/Web Component、JSONL、现有 aiohttp/Wyoming、现有 pytest-homeassistant 测试环境。

**Spec:**
- `docs/superpowers/specs/2026-11-26-tivoo-control-center-design.md`
- `docs/superpowers/specs/2026-11-26-tivoo-control-center-contract-matrix.md`

## Global Constraints

- 基线：`main@06ac14b`；实现分支：`feature/tivoo-control-center`。
- 不新增容器、sidecar、Docker socket、数据库服务、Prometheus/Grafana/Loki。
- 不修改 STT → local-first → Qwen fallback → playback → follow-up 的业务决策。
- 不在 MIC PCM、Qwen PCM、SRC chunk、HTTP PCM write 热路径增加 JSON、文件 IO、UI 推送或逐 chunk timing。
- 一轮用户发言对应一个 `TurnSummary`；immediate follow-up 也必须是新 Context、新 turn、独立总耗时。
- 总耗时起点固定为本轮命令 `speech_start`，成功终点固定为匹配 playback_id 的 `AUDIO_STATE=completed`。
- 所有时长使用 HA 同一单调时钟；wall clock 只用于展示/排序。
- 本地工具记录必须来自真实 HA service/IntentResponse；Qwen 工具必须来自真实 `tool.call`，禁止从用户文本猜。
- Qwen/Sherpa health 只检查业务能力，不检查 Docker 容器状态。
- 对话历史保留 7 天；内存快速索引最多 200 轮；技术 ring 最多 500 条。
- Qwen/Sherpa health TTL 15 秒；无页面访问时不建立 Control Center 专属后台轮询。
- 观察、持久化、health、WebSocket、前端错误全部 fail-open，不得影响现有语音主链。
- 每 Batch 结束必须提交自己的改动；后续 Batch 只基于前一 Batch 已提交状态继续。

## File Structure

新增文件职责固定为：

- `homeassistant/custom_components/tivoo/control_center/__init__.py`：Control Center runtime 聚合器/生命周期。
- `homeassistant/custom_components/tivoo/control_center/models.py`：TurnSummary、ConversationEvent、ToolRecord、HealthItem、TechnicalLogEntry 及序列化。
- `homeassistant/custom_components/tivoo/control_center/observer.py`：active turn、timing marks、用户可读事件、工具聚合和 freeze。
- `homeassistant/custom_components/tivoo/control_center/tools.py`：local/Qwen 工具事件规范化和友好显示映射。
- `homeassistant/custom_components/tivoo/control_center/storage.py`：JSONL append、7 天 retention、200 轮缓存、历史分页/筛选。
- `homeassistant/custom_components/tivoo/control_center/health.py`：S3/SPP/Sherpa/Qwen/MCP health + 15 s TTL/coalesce。
- `homeassistant/custom_components/tivoo/control_center/technical_log.py`：500 条项目级结构化 ring。
- `homeassistant/custom_components/tivoo/control_center/websocket.py`：鉴权后的 status/history/detail/log/subscribe WebSocket 命令。
- `homeassistant/custom_components/tivoo/control_center/panel.py`：静态资源和 HA custom panel 注册/卸载。
- `homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js`：手机优先三页 UI。

现有文件只做最小接入：
- `homeassistant/custom_components/tivoo/__init__.py`
- `homeassistant/custom_components/tivoo/assist_satellite.py`
- 必要时 `homeassistant/custom_components/tivoo/manifest.json`
- 不主动重构其它稳定文件。

## Review Focus

1. **follow-up 复用 Qwen socket 但必须新 turn**：Batch 2 测试首轮/续聊拥有不同 Context/TurnSummary，且 parent_turn_id 正确。
2. **本地 sentence trigger 只有 service start 没有 typed terminal**：Batch 3 测试结果显示 unknown/“已调用”，禁止伪造成功。
3. **Qwen 多工具交叠和失败**：Batch 4 测试 callId 独立聚合、duration/span 不错误求和、失败结果保留。
4. **JSONL 最后一行损坏/写入失败**：Batch 5 测试跳过坏尾行、写失败 fail-open，现有 turn 仍正常完成。
5. **health 缓存同时过期时多个 UI 请求**：Batch 6 测试只产生一个 in-flight Qwen/Sherpa probe，且页面无人访问时没有 timer。

---

## Batch 1: 结构化模型与纯内存 Turn Observer

**本批目标：** 先建立不依赖 HA 业务主链的纯结构化核心，冻结 turn、主时间线、结果分类和序列化；不接入现有语音代码、不做文件 IO。

**Files:**
- Create: `homeassistant/custom_components/tivoo/control_center/__init__.py`
- Create: `homeassistant/custom_components/tivoo/control_center/models.py`
- Create: `homeassistant/custom_components/tivoo/control_center/observer.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_observer.py`

**Interfaces:**
- Produce `ControlCenterObserver`:
  - `begin_turn(turn_id: str, session_id: str, *, parent_turn_id: str | None, is_followup: bool) -> None`
  - `speech_started(turn_id: str, *, mono: float, started_at: datetime) -> None`
  - `speech_ended(turn_id: str, *, mono: float) -> None`
  - `stt_final(turn_id: str, text: str, *, mono: float) -> None`
  - `local_route_finished(turn_id: str, *, handled: bool, response_kind: str, speech: str | None, mono: float) -> None`
  - `playback_state(turn_id: str, state: str, *, mono: float) -> TurnSummary | None`
  - `terminate(turn_id: str, status: str, *, mono: float, failure: dict | None = None) -> TurnSummary | None`
  - `active(turn_id: str) -> bool`
- Produce immutable/serializable `TurnSummary`, `ConversationEvent`, `ToolRecord` models matching contract §3.
- Observer clock is injected by caller; unit tests use explicit float values.

- [x] **Step 1: Add RED tests for identity and timing**
  - 首轮/follow-up metadata。
  - speech_start 前不产生 total。
  - local action/query/Qwen-compatible marker sequence生成正确 `speech_capture_ms/stt_finalize_ms/local_route_ms/response_prepare_ms/playback_ms`。
  - success 只有 playback completed。
  - failed/cancelled/interrupted 使用明确 terminate。
  - 缺 marker 时 breakdown 标记 partial，不用 subtraction 猜值。

- [x] **Step 2: Run only the new observer tests and verify RED**

Run:
```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_observer.py -q
```

Expected: FAIL because the control_center models/observer do not yet exist.

- [x] **Step 3: Implement models.py and observer.py**
  - 使用 slots/dataclass 或等价轻量结构。
  - active draft 只存必要 metadata、marks、events、tools。
  - `TurnSummary.total_ms` 只由合法 speech_start→terminal 计算。
  - 不做任何 HA bus、文件或网络操作。

- [x] **Step 4: Run Batch 1 tests and focused import check**

Run:
```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_observer.py -q
PYTHONPATH=homeassistant .venv/bin/python -m compileall -q homeassistant/custom_components/tivoo/control_center
```

Expected: PASS / exit 0.

- [x] **Step 5: Diff review**
  - 确认本批没有修改 `assist_satellite.py`、`qwen_realtime.py`、transport、PCM 路径。
  - `git diff --check`。

- [x] **Step 6: Commit Batch 1**

```bash
git add homeassistant/custom_components/tivoo/control_center tests/homeassistant/custom_components/tivoo/test_control_center_observer.py
git commit -m "feat(tivoo): add control center turn observer core"
```

**Stop after this commit.**

---

## Batch 2: 接入现有语音 Turn 生命周期与本地回复

**本批目标：** 把 Batch 1 observer 以最小侵入接到当前 `AudioSessionCoordinator`，先完成用户文本、本地 miss、本地 query/action、总耗时和 follow-up 独立轮；不做工具明细、不做 Qwen tool、不落盘。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/observer.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_satellite.py`
- Reuse: existing `test_assist_satellite.py`, `test_qwen_satellite.py`

**Interfaces:**
- `runtime["control_center"]` holds one `ControlCenterObserver`.
- `TivooAssistSatellite(..., control_center: ControlCenterObserver | None = None)`.
- Coordinator keeps observational `_followup_parent_turn_id: str | None`; it must not affect existing follow-up authorization.
- All timestamps from `self.entity.hass.loop.time()`; `started_at` from HA UTC helper only at speech_start.

- [x] **Step 1: Add RED integration tests**
  - local `speech_start→speech_end→STT_END→local hit→playing→completed` freezes one summary。
  - transcript appears once as user event。
  - local query speech becomes assistant/local event。
  - local miss produces “交给 Qwen” event but remains active until later Qwen response。
  - immediate follow-up starts a new Context/TurnSummary and parent_turn_id points to previous turn。
  - independent new wake has no parent。
  - playback failed/interrupted freezes failed/interrupted instead of success。

- [x] **Step 2: Verify RED on focused tests**

Run:
```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_satellite.py -q
```

- [x] **Step 3: Wire observer into runtime and satellite**
  - Create observer in `async_setup_entry` and store in runtime.
  - Pass it through assist satellite setup.
  - Hook only existing turn creation/activity/STT/local route/playback/retire nodes.
  - Do not change existing decisions/timers/owner behavior.

- [x] **Step 4: Run focused regression**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_control_center_satellite.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py   tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py -q
```

Expected: PASS.

- [x] **Step 5: Verify no hot-path additions**
  - inspect diff: no `TYPE_MIC_PCM` handler changes, no audio chunk/SRC changes, no per-chunk observer calls。
  - `git diff --check`。

- [x] **Step 6: Commit Batch 2**

```bash
git add homeassistant/custom_components/tivoo/__init__.py         homeassistant/custom_components/tivoo/assist_satellite.py         homeassistant/custom_components/tivoo/control_center/observer.py         tests/homeassistant/custom_components/tivoo/test_control_center_satellite.py
git commit -m "feat(tivoo): observe conversation turn lifecycle"
```

**Stop after this commit.**

---

## Batch 3: HA 本地工具事实采集与友好显示

**本批目标：** 对 local action 记录真实 HA service/IntentResponse 事实；不碰 Qwen 工具，不改变本地 intent 执行。

**Files:**
- Create: `homeassistant/custom_components/tivoo/control_center/tools.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/observer.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `homeassistant/custom_components/tivoo/__init__.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_local_tools.py`

**Interfaces:**
- Produce:
  - `record_service_call(turn_id: str, domain: str, service: str, service_data: dict, *, mono: float) -> None`
  - `apply_local_intent_result(turn_id: str, intent_response, *, mono: float) -> None`
  - `format_local_tool(domain: str, service: str, service_data: Mapping, targets: Sequence[str]) -> str`
- Register one `EVENT_CALL_SERVICE` listener for the loaded Tivoo runtime and unregister it on unload.
- Capture only exact `event.context.id == active turn_id`; do not follow only-parent Context cascades.

- [x] **Step 1: Add RED tests**
  - exact Context service call creates ToolRecord。
  - child automation/service with only parent_id does not get attributed。
  - `action_done` maps success targets; `partial_action_done` preserves success+failed target result。
  - sentence trigger with only service start stays `unknown`/“已调用”。
  - no per-tool duration is fabricated for local service。
  - friendly mapping handles common turn_on/turn_off/Tivoo service; unknown domain/service falls back to internal name。

- [x] **Step 2: Verify RED**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_local_tools.py -q
```

- [x] **Step 3: Implement local tool normalizer and event listener**
  - Bound persisted service data to target-relevant short fields.
  - Derive result from IntentResponse, not transcript.
  - Explicitly document “HA execution success ≠ extra physical state verification”。

- [x] **Step 4: Focused regression**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_control_center_local_tools.py   tests/homeassistant/custom_components/tivoo/test_p68_real_pipeline.py   tests/homeassistant/custom_components/tivoo/test_tivoo_llm.py -q
```

Expected: PASS.

- [x] **Step 5: Diff/cleanup check**
  - listener removed on unload。
  - no new service calls or state-readbacks。
  - `git diff --check`。

- [x] **Step 6: Commit Batch 3**

```bash
git add homeassistant/custom_components/tivoo/control_center         homeassistant/custom_components/tivoo/assist_satellite.py         homeassistant/custom_components/tivoo/__init__.py         tests/homeassistant/custom_components/tivoo/test_control_center_local_tools.py
git commit -m "feat(tivoo): capture local tool activity"
```

**Stop after this commit.**

---

## Batch 4: Qwen 回复、工具与内部耗时观测

**本批目标：** 将现有 Qwen final transcript、tool.call 和 owner timings 接入同一 turn；不修改 GCP 协议、Qwen 调度或音频输出。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/control_center/tools.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/observer.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_control_center_qwen.py`
- Reuse regression: `test_qwen_realtime.py`, `test_qwen_lifecycle.py`, `test_qwen_satellite.py`

**Interfaces:**
- Produce:
  - `qwen_tool_event(turn_id: str, event: Mapping, *, mono: float) -> None`
  - `qwen_result(turn_id: str, transcript: str, owner_timings: Mapping[str, int], *, mono: float) -> None`
- Qwen tool `callId` is unique key; completed/failed terminal updates existing record.
- Prefer valid Gateway `durationMs`; otherwise compute monotonic first-seen→terminal.
- Copy only bounded args/result preview.
- Reuse `QwenTurnOwner.started_at/timings["first_output"/"playback_playing"/"playback_completed"]`; do not add duplicate Qwen clock.

- [x] **Step 1: Add RED tests**
  - received→running→completed becomes one tool。
  - failed preserves short result summary。
  - two tools remain independent。
  - overlapping tools report wall-span separately from per-tool duration; no naive sum as chain stage。
  - assistant final appears once。
  - stale response/tool for retired turn ignored。
  - owner timing milestones imported without changing main additive segments。

- [x] **Step 2: Verify RED**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_qwen.py -q
```

- [x] **Step 3: Wire current `on_qwen_event/on_qwen_result` callbacks to observer**
  - Do not change `QwenRealtimeBridge._handle()` protocol semantics unless a purely observational field is unavailable.
  - No new Gateway message and no new network request.

- [x] **Step 4: Run Qwen regression**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_control_center_qwen.py   tests/homeassistant/custom_components/tivoo/test_qwen_realtime.py   tests/homeassistant/custom_components/tivoo/test_qwen_lifecycle.py   tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py -q
```

Expected: PASS.

- [x] **Step 5: Inspect diff for hard freeze**
  - no changes to audio.delta PCM decode、SRC、HTTP stream、playback dispatch。
  - `git diff --check`。

- [x] **Step 6: Commit Batch 4**

```bash
git add homeassistant/custom_components/tivoo/control_center         homeassistant/custom_components/tivoo/assist_satellite.py         tests/homeassistant/custom_components/tivoo/test_control_center_qwen.py
git commit -m "feat(tivoo): observe qwen replies and tools"
```

**Stop after this commit.**

---

## Batch 5: JSONL 历史存储、7 天保留与结构化查询

**本批目标：** 将 frozen TurnSummary 低开销持久化并提供分页/筛选；不做 WebSocket/UI。

**Files:**
- Create: `homeassistant/custom_components/tivoo/control_center/storage.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/observer.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_storage.py`

**Interfaces:**
- Produce `TurnHistoryStore`:
  - `async_start() -> None`
  - `async_append(summary: TurnSummary) -> None`
  - `async_query(*, limit: int = 50, before: str | None = None, route: str | None = None, result: str | None = None, source: str | None = None, since: datetime | None = None, search: str | None = None) -> list[TurnSummary]`
  - `recent(limit: int = 200) -> Sequence[TurnSummary]`
  - `async_cleanup_if_due(now: datetime) -> None`
- Directory: `hass.config.path("tivoo", "control-center")`.
- File: `turns-YYYY-MM-DD.jsonl` by HA local calendar day; `started_at` remains UTC.
- Observer publishes one frozen summary to store; persistence exceptions are swallowed/logged outside main path.

- [x] **Step 1: Add RED tests**
  - one frozen turn → one JSON line。
  - 7-day retention。
  - max 200 in-memory recent。
  - page 50 default / 100 hard max。
  - route/result/source/time/search filters use structured fields。
  - malformed final JSONL line skipped。
  - append failure does not throw into observer/turn completion。
  - cleanup runs at most daily。

- [x] **Step 2: Verify RED**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_storage.py -q
```

- [x] **Step 3: Implement store**
  - file read/write/cleanup through HA executor-safe boundary。
  - no fsync/WAL/database。
  - no per-event persistence。

- [x] **Step 4: Focused regression**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_control_center_storage.py   tests/homeassistant/custom_components/tivoo/test_control_center_observer.py   tests/homeassistant/custom_components/tivoo/test_control_center_satellite.py -q
```

- [x] **Step 5: Diff/performance check**
  - grep confirms no append in PCM/tool status delta path except final freeze callback。
  - `git diff --check`。

- [x] **Step 6: Commit Batch 5**

```bash
git add homeassistant/custom_components/tivoo/control_center         tests/homeassistant/custom_components/tivoo/test_control_center_storage.py
git commit -m "feat(tivoo): persist control center turn history"
```

**Stop after this commit.**

---

## Batch 6: 项目能力 Health 聚合与 15 秒缓存

**本批目标：** 建立状态页后端能力判断，不访问 Docker、不加常驻轮询。

**Files:**
- Create: `homeassistant/custom_components/tivoo/control_center/health.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/models.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/__init__.py`
- Create: `homeassistant/custom_components/tivoo/local_pipeline.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_health.py`

**Interfaces:**
- Produce `ControlCenterHealth`:
  - `async_snapshot() -> dict[str, HealthItem]`
  - internal `_async_qwen()`, `_async_sherpa()`, local S3/SPP snapshot helpers.
- 15.0 s success/failure TTL per external dependency.
- One in-flight task per dependency; concurrent callers await it.
- Qwen health URL derives from current `QwenRealtimeBridge.gateway_url` origin and uses `/api/health` with same token policy when needed.
- Extract `validate_tivoo_local_pipeline(hass: HomeAssistant, entry_id: str) -> tuple[str, str]` into `local_pipeline.py`; satellite and health both call this helper, preserving the current `WyomingSttProvider`/device-endpoint capability checks without duplicating them.

- [x] **Step 1: Add RED tests**
  - S3 ready/degraded/offline from current adapter status/diagnostic facts。
  - SPP displays “Tivoo / SPP”; does not invent Classic heartbeat。
  - Qwen Gateway and Qwen→HA MCP are separate HealthItems。
  - Sherpa requires correct device-endpoint ASR capability, not TCP-only。
  - 15 s cache prevents repeat probe。
  - simultaneous expired requests coalesce to one probe。
  - failed probe cached for TTL。
  - no timer/task exists before `async_snapshot()` call。

- [x] **Step 2: Verify RED**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_health.py -q
```

- [x] **Step 3: Implement health coordinator**
  - use existing HA aiohttp session。
  - no Docker/SSH subprocess。
  - Qwen/Sherpa 单次外部 probe timeout 固定 3 s。
  - health exceptions become offline/unknown items only。

- [x] **Step 4: Run focused regression**
  - run existing local-pipeline/real-pipeline tests after extracting the shared validator.

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_control_center_health.py   tests/homeassistant/custom_components/tivoo/test_p68_real_pipeline.py   tests/homeassistant/custom_components/tivoo/test_assist_satellite.py -q
```

- [x] **Step 5: Verify no background polling**
  - inspect tasks/timers in tests and diff。
  - `git diff --check`。

- [x] **Step 6: Commit Batch 6**

```bash
git add homeassistant/custom_components/tivoo/control_center         homeassistant/custom_components/tivoo/local_pipeline.py         homeassistant/custom_components/tivoo/assist_satellite.py         tests/homeassistant/custom_components/tivoo/test_control_center_health.py
git commit -m "feat(tivoo): aggregate control center health"
```

**Stop after this commit.**

---

## Batch 7: 小型技术日志 Ring

**本批目标：** 增加 500 条项目相关结构化技术日志，作为第二层诊断；不拦截 root logger、不拉容器日志。

**Files:**
- Create: `homeassistant/custom_components/tivoo/control_center/technical_log.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/health.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `homeassistant/custom_components/tivoo/transport.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_technical_log.py`

**Interfaces:**
- Produce `TechnicalLogBuffer(maxlen=500)`:
  - `append(source: str, level: str, message: str, *, turn_id: str | None = None, at: datetime | None = None) -> None`
  - `query(*, source=None, level=None, turn_id=None, since=None, search=None, limit=100) -> list[TechnicalLogEntry]`
- Add `Esp32ConnectionAdapter.register_technical_log_handler(handler: Callable[[str, str, str], None]) -> None`, receiving validated/redacted `(level, module, message)` from existing ESP32 diagnostic logs plus concise connection-ready/disconnect events.
- Assist satellite emits only STT/Qwen/playback lifecycle errors/terminals with current turn_id; health emits only health state transitions, not every cached read.
- Sources limited to `tivoo/esp32/sherpa/qwen/audio/health`.
- Levels limited to INFO/WARNING/ERROR.
- No parsing of existing text logger output.

- [x] **Step 1: Add RED tests**
  - max 500 overwrite oldest。
  - filters work。
  - turn_id optional。
  - unsupported giant message is bounded/truncated。
  - validated/redacted ESP32 diagnostic log enters ring once; raw secret/URL never appears。
  - repeated identical cached health read does not spam ring; health state transition does。
  - buffer is memory-only and recreated empty after setup reload。
  - no root logger handler registration。

- [x] **Step 2: Verify RED**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_technical_log.py -q
```

- [x] **Step 3: Implement ring and exact hooks**
  - transport forwards already validated/redacted ESP32 diagnostic entries and connection-ready/disconnect summaries through the registered handler。
  - assist satellite appends only STT/Qwen/playback terminal/error summaries using current turn_id。
  - health appends only status transitions。
  - do not duplicate every existing logger line。

- [x] **Step 4: Focused regression**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_control_center_technical_log.py   tests/homeassistant/custom_components/tivoo/test_transport.py   tests/homeassistant/custom_components/tivoo/test_qwen_realtime.py -q
```

- [x] **Step 5: Diff check**
  - no container logs, subprocess, root logger interception。
  - `git diff --check`。

- [x] **Step 6: Commit Batch 7**

```bash
git add homeassistant/custom_components/tivoo/control_center/technical_log.py         homeassistant/custom_components/tivoo/control_center/__init__.py         homeassistant/custom_components/tivoo/control_center/health.py         homeassistant/custom_components/tivoo/assist_satellite.py         homeassistant/custom_components/tivoo/transport.py         tests/homeassistant/custom_components/tivoo/test_control_center_technical_log.py
git commit -m "feat(tivoo): add bounded control center technical log"
```

**Stop after this commit.**

---

## Batch 8: WebSocket API、订阅与 Panel 注册骨架

**本批目标：** 提供 HA 鉴权后的后端读取/订阅接口并注册空壳 panel；不实现完整页面视觉。

**Files:**
- Create: `homeassistant/custom_components/tivoo/control_center/websocket.py`
- Create: `homeassistant/custom_components/tivoo/control_center/panel.py`
- Create: `homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js`（仅最小可加载壳）
- Modify: `homeassistant/custom_components/tivoo/control_center/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/manifest.json`（将 `panel_custom` 加入 integration dependencies，确保使用已核对的 panel 注册 API）
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_websocket.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_panel.py`

**Interfaces:**
- Register commands:
  - `tivoo/control_center/status`
  - `tivoo/control_center/turns`
  - `tivoo/control_center/turn`
  - `tivoo/control_center/technical_logs`
  - `tivoo/control_center/subscribe`
- `turns` enforces default 50/max 100.
- `subscribe` emits at most one event when a turn freezes; no delta/PCM/tool-state streaming.
- If no subscriber, observer does not serialize frontend payload.
- Panel frontend path fixed: `tivoo-control-center`（HA sidebar route `/tivoo-control-center`）；module URL fixed as `/tivoo-control-center-static/tivoo-control-center.js`.
- Register the integration frontend directory once per HA process with `StaticPathConfig("/tivoo-control-center-static", <frontend dir>, False)`; unload removes the panel, reload reuses the already-registered static path instead of registering it twice.

- [x] **Step 1: Add RED API tests**
  - unauthenticated connection cannot access commands。
  - status returns health + recent turn/error summary。
  - turns filters/page limits。
  - turn detail。
  - technical log filters。
  - subscribe receives exactly one frozen-turn update。
  - no subscriber means no serialization callback。

- [x] **Step 2: Add RED panel lifecycle tests**
  - setup registers panel/static path once。
  - unload removes panel。
  - reload does not duplicate registration。

- [x] **Step 3: Verify RED**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_control_center_websocket.py   tests/homeassistant/custom_components/tivoo/test_control_center_panel.py -q
```

- [x] **Step 4: Implement WebSocket + panel skeleton**
  - use HA `websocket_api` schemas and connection result/subscription patterns。
  - use current HA `panel_custom.async_register_panel` / `frontend.async_remove_panel` or equivalent verified API。
  - JS shell only proves custom element loads and receives `hass`/panel config。

- [x] **Step 5: Run integration setup/unload regression**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_control_center_websocket.py   tests/homeassistant/custom_components/tivoo/test_control_center_panel.py   tests/homeassistant/custom_components/tivoo/test_tivoo_config_flow.py   tests/homeassistant/custom_components/tivoo/test_services.py -q
```

- [x] **Step 6: Commit Batch 8**

```bash
git add homeassistant/custom_components/tivoo/control_center         homeassistant/custom_components/tivoo/__init__.py         homeassistant/custom_components/tivoo/manifest.json         tests/homeassistant/custom_components/tivoo/test_control_center_websocket.py         tests/homeassistant/custom_components/tivoo/test_control_center_panel.py
git commit -m "feat(tivoo): expose control center websocket api"
```

**Stop after this commit.**

---

## Batch 9: 手机优先三页前端与 Tivoo 基础控制

**本批目标：** 完成实际可用的状态/日志/Tivoo 三页界面；只消费 Batch 8 API 和现有 services，不增加后端业务语义。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js`
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_frontend.py`（静态合同/资源检查，不做浏览器端完整视觉测试）

**Frontend contracts:**
- Bottom/top mobile navigation only: 状态 / 日志 / Tivoo.
- Status:
  - S3、Tivoo/SPP、Sherpa、Qwen、Qwen→HA MCP。
  - 最近一轮 user text/status/route/total。
  - 最近异常。
  - only active/visible tab polls status every 15 s; hidden pauses.
- Logs:
  - default “对话”。
  - each row: timestamp + user text + total + status。
  - expand: readable events + additive main timing + non-additive internal milestones/tools。
  - filters: type/source/path/result/time/search。
  - pagination, no 7-day DOM preload。
- Tivoo:
  - set_volume、set_brightness、set_screen_power、set_mood、show_text、start_countdown、stop_countdown。
  - remaining low-frequency services under “更多” only if trivial; no new API proxy.
- No chart library, no animation telemetry dashboard.

- [x] **Step 1: Add static contract tests**
  - panel JS references only documented WebSocket commands/services。
  - contains three top-level views and required filter/control service names。
  - no Docker/container management strings/endpoints。
  - no high-frequency interval below 15 s。

- [x] **Step 2: Implement responsive custom element**
  - plain Web Component/Lit-compatible HA panel style; no new npm build toolchain unless repository already has one (it does not currently).
  - keep one shipped JS module.

- [x] **Step 3: Validate JS syntax**
  - use available Node `node --check` if installed; otherwise use a minimal parser/runtime available on ccc and record the actual command in the batch commit notes.
  - run static contract tests.

- [x] **Step 4: HA focused tests**

```bash
./scripts/test-ha.sh   tests/homeassistant/custom_components/tivoo/test_control_center_frontend.py   tests/homeassistant/custom_components/tivoo/test_control_center_websocket.py   tests/homeassistant/custom_components/tivoo/test_control_center_panel.py -q
```

- [x] **Step 5: Manual local frontend smoke if HA dev runtime is available in this context**
  - load panel in authenticated HA。
  - verify narrow mobile viewport does not horizontally overflow。
  - verify filters/expand/control calls work。
  - If no browser/runtime is available, record this as a UI smoke GAP; do not block code-level Batch 9 completion on unavailable infrastructure.

- [x] **Step 6: Commit Batch 9**

```bash
git add homeassistant/custom_components/tivoo/control_center/frontend         tests/homeassistant/custom_components/tivoo/test_control_center_frontend.py
git commit -m "feat(tivoo): add mobile control center panel"
```

**Stop after this commit.**

---

## Batch 10: 整体回归、性能边界、文档与收尾

本批实测结果与合同逐项映射见[验收报告](../reports/2026-11-26-tivoo-control-center-acceptance.md)。Step 3 已执行，但 Expected all pass 未满足：33 个失败均在同环境基线复现；Step 7 显式保留 UI smoke GAP。只修复本功能的 C38 查询遗漏，无新功能。

**本批目标：** 不新增功能；只验证合同覆盖、修复本功能引入的回归、更新当前文档并形成可合并状态。

**Files:**
- No planned production-code changes; verification failure must be fixed only in the owning Batch 1–9 file, then the failed verification rerun before continuing.
- Modify: `docs/README.md`
- Modify: `docs/superpowers/plans/README.md`
- Create: `docs/superpowers/reports/2026-11-26-tivoo-control-center-acceptance.md`
- Modify: this plan checkboxes/status as batches complete.

**Interfaces:** None new.

- [x] **Step 1: Contract coverage review**
  - map TCC-C01…C103 to implementing batch/test。
  - no unimplemented HARD BOUNDARY/HARD PERFORMANCE contract。
  - any intentional GAP must be explicit and non-core, not silently marked PASS。

- [x] **Step 2: Run all Control Center tests**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_*.py -q
```

Expected: all pass.

- [x] **Step 3: Run full Tivoo HA regression**

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo -q
```

Expected: all pass.

- [x] **Step 4: Static/runtime checks**

```bash
PYTHONPATH=homeassistant .venv/bin/python -m compileall -q homeassistant/custom_components/tivoo
git diff --check
```

If Node exists:
```bash
node --check homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js
```

- [x] **Step 5: Performance-boundary inspection**
  - grep/diff prove no Control Center call in `TYPE_MIC_PCM` per-chunk path。
  - no observer call per `audio.delta` payload/chunk; only existing Qwen lifecycle callback boundaries。
  - no per-delta disk write。
  - no periodic health task without page request。
  - one frozen turn ≤ one history append。
  - no Docker/subprocess/container management code。

- [x] **Step 6: Setup/unload/reload regression**
  - integration load → panel/API/store/health runtime present。
  - unload removes listeners/subscriptions/panel and closes Control Center resources。
  - reload does not duplicate service listener/panel/static registration or subscribers。

- [x] **Step 7: Write acceptance report**
  - record test counts/commands。
  - summarize local action/local query/Qwen/follow-up timing coverage。
  - list UI smoke result or GAP。
  - state that no real ESP32/NAS mutation was required unless this batch explicitly performed one.

- [x] **Step 8: Update docs maps**
  - `docs/README.md` points to design、contract、plan、acceptance。
  - `plans/README.md` moves this plan from active to archived only after all Batches are complete; until then it remains under Active Plan.

- [x] **Step 9: Final diff/status verification**

```bash
git status --short --branch
git diff --check
git log --oneline --decorate -12
```

- [x] **Step 10: Commit Batch 10**

```bash
git add docs homeassistant/custom_components/tivoo tests/homeassistant/custom_components/tivoo
git commit -m "test(tivoo): close out control center"
```

Stage only intended Control Center changes if unrelated work exists.

**Stop after this commit. Do not merge to main unless explicitly requested.**

---

## Contract Coverage Map

| 合同范围 | 主实现批次 | 最终复核 |
|---|---|---|
| TCC-C01–C06 架构/范围/主链隔离 | B2、B8、B9 | B10 |
| TCC-C07–C12 turn 身份/follow-up | B1、B2 | B10 |
| TCC-C13–C18 用户可读流水 | B2、B4 | B10 |
| TCC-C19–C25 本地工具事实 | B3 | B10 |
| TCC-C26–C32 Qwen 工具 | B4 | B10 |
| TCC-C33–C39 总耗时 | B1、B2 | B10 |
| TCC-C40–C46 主时间线分段 | B1、B2、B4 | B10 |
| TCC-C47–C51 Qwen/工具辅助耗时 | B4 | B10 |
| TCC-C52–C57 turn 结果分类 | B1、B2 | B10 |
| TCC-C58–C65 health 判定 | B6 | B10 |
| TCC-C66–C70 health TTL/刷新 | B6、B9 | B10 |
| TCC-C71–C79 持久化 | B5 | B10 |
| TCC-C80–C84 查询/筛选 | B5、B8、B9 | B10 |
| TCC-C85–C88 技术日志 | B7 | B10 |
| TCC-C89–C95 panel/API/控制 | B8、B9 | B10 |
| TCC-C96–C103 性能/故障隔离 | B1–B9 各批硬约束 | B10 |

## Batch Dependency Map

```text
B1 models + observer core
        │
        ▼
B2 turn lifecycle/local timing
        │
        ├────────► B3 local tools
        │
        └────────► B4 Qwen tools/replies
                       │
B3 + B4 + B2 ──────────┤
                       ▼
                  B5 persistence/query
                       │
B2 runtime ───────► B6 health
                       │
                  B7 technical ring
                       │
         B5 + B6 + B7 ─┤
                       ▼
                  B8 WebSocket/panel shell
                       │
                       ▼
                  B9 mobile UI/control
                       │
                       ▼
                  B10 full acceptance
```

执行时仍按编号顺序进行；依赖图只说明接口关系，不授权跳批。

## Per-Batch Context Safety Rule

每次新上下文开始时，执行者只需要：

1. 读设计、合同矩阵、本文当前 Batch。
2. `git status --short --branch`，确认前一 Batch 已提交且工作区干净。
3. 只读当前 Batch “Files / Interfaces / Steps”。
4. 使用 TDD 完成本批。
5. 运行本批指定测试和 `git diff --check`。
6. 单独提交。
7. 汇报 commit、测试和任何 GAP 后停止。

如果本批发现必须修改**下一批职责范围**才能继续，应停止并更新计划/合同，而不是把下一批一起实现。
