# Wake-Anchored Target Activity Guard V1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Execution rule:** B1～B4 是本分支已经提交的历史批次；从 B5 起按顺序执行。每个 Batch 必须在一个独立上下文中完成“读取设计/合同 → 读取 owning code → RED → 最小实现 → 聚焦测试 → 必要回归 → diff 复核 → 单独提交”，然后停止，不得顺手进入下一 Batch。
>
> **B8 engineering bootstrap gate:** B8 不再要求先取得“两真人 + TV”完整声学 corpus 才允许继续。第一版吸收成熟 speaker-embedding + cosine 模式，结合 exact model fingerprint、真实 NAS compute budget、uncertain band、多窗 hysteresis、bounded queue 与 fail-open 放行 B9+。真实多真人/TV/距离数据改为问题驱动 calibration；若实际证明 CAMPPlus 短 wake 不可用，再切 wake-conditioned PVAD，禁止回退 enrollment/profile。
>
> **Conditional task:** B13（no-target）仍保持独立硬门禁；当前 B8 bootstrap 不启用 no-target，因此 B13 默认跳过。以后只有专门真实证据证明该终态可靠并冻结 target-wait 预算时才执行。leading trim 不在本计划内自动实现，真实 A/B 若证明需要，必须先修订合同再另建 follow-up 计划。

**Goal:** 基于本轮合法 WakeNet wake 自动建立临时 WakeAnchor，在不改变现有 SR AFE 主图、不引入永久声纹注册的前提下，持续判断“刚刚唤醒设备的人”是否仍在讲话；电视/他人人声持续时由 server_target normal EOF 及时结束输入，安静场景继续由现有 device endpoint 零固定等待地完成。

**Architecture:** ESP32-S3 继续由唯一 ESP-SR SR/HIGH_PERF/MMNR AFE 输出 16 kHz mono enhanced PCM；新增独立、短小、PSRAM 优先的 wake-reference ring，只在 authoritative local wake 后通过 TVIO 有界低优先级分片发送一次。HA 继续让 `AudioSessionManager` 和 Sherpa Device Endpoint 拥有唯一 STT consumer；Guard 仅通过 B3 non-owning PCM observer 形成窗口，并通过同一 NAS Sherpa/Wyoming 服务的独立 target-activity 会话做重推理。WakeAnchor 只活在当前 conversation；follow-up 复用 anchor 但每轮重新确认 target，新合法 wake 立即 supersede 旧 anchor。

**Tech Stack:** ESP-IDF 6.1、ESP-SR 2.6.1、TVIO v1、Home Assistant 2026.11 custom integration、Python/asyncio、Wyoming 1.10.2、sherpa-onnx 2.0.1、CAMPPlus 第一候选、pytest/ESP32 host tests、现有 Tivoo Control Center。

**Spec:**
- `docs/superpowers/specs/2026-11-27-target-speaker-guard-v1-design.md`
- `docs/superpowers/specs/2026-11-27-target-speaker-guard-v1-contract-matrix.md`

**Dependency references:**
- `docs/superpowers/specs/2026-11-18-p6-8-b0-3-audio-afe-design.md`
- `docs/superpowers/specs/2026-11-18-p6-8-b0-4-ha-stt-prompt-design.md`
- `docs/superpowers/specs/2026-11-18-p6-8-b0-5-lifecycle-display-design.md`
- `docs/superpowers/specs/2026-11-25-p6-8-b8-8-stt-local-intent-qwen-text-contract-matrix.md`
- `docs/superpowers/specs/2026-11-26-tivoo-control-center-contract-matrix.md`
- `docs/superpowers/reports/2026-11-28-target-speaker-backend-probe.md`

## Global Constraints

- 当前实现分支：`feature/target-speaker-guard-v1`；新设计基线：`e8e5966`。B1～B4 已提交能力只能按新合同重新核销，不能因为已有 commit 就视为完成新语义。
- 当前生产 S3 AFE 保持 **ESP-SR 2.6.1 / AFE_TYPE_SR / AFE_MODE_HIGH_PERF / MMNR / AEC+SE(BSS)+VADNet+WakeNet**；本功能不得切 FD、叠 NSNet、固定 `trigger_channel_id`、创建第二套 AFE/BSS。
- Wake reference 只能来自 `afe_fetch_result_t.data`：16 kHz、mono、S16LE enhanced target-channel PCM。不得把 `raw_data` 或双麦 raw 作为 V1 主数据面。
- `wake_word_length` 的单位已由锁定 ESP-SR header 确认为 samples；它只能辅助确定 wake 区间，不能把 “confirmed - wake_word_length” 当绝对精确起点。
- 当前 `p68_afe_flow.c::detect()` 已拥有 authoritative wake 规则：单麦 DETECTED、多麦 DETECTED→CHANNEL_VERIFIED、prompt/rearm/latched/candidate 去重。WakeAnchor 只能挂在最终 `TIVOO_AFE_WAKE` 上，不能旁路复制 vendor 原始事件判断。
- 当前 TVIO 全局单消息上限 16 KiB、MIC_PCM 上限 4 KiB；wake reference 不扩大这两个既有上限，不混入 `MIC_PCM`。新增 reference fragment 自身也限制为 <=4 KiB。
- reference 发送不得一次把 48～64 KiB 全塞进现有 64 深度实时 FIFO；使用单槽/单分片的低优先级 background 发送，任何 command START/GATE/ACTIVITY/PCM 都优先。最坏只允许一个 reference fragment 等待发送。
- local STT consumer 仍是 STT_READY、consumer cursor、normal EOF 和 `input_drained` 的唯一 owner；Guard 不得创建第二个 local `audio_subscription()`。
- HA 容器当前没有 `sherpa_onnx`。重推理放在现有 NAS `sherpa_wyoming` 运行时；HA 只做有界窗口、网络请求和状态协调。
- 生产 target-activity backend 复用现有 Sherpa/Wyoming **device STT service host/port** 建独立 Wyoming connection，不新增一套公网/HTTP 服务，不改变 Paraformer Device Endpoint 合同。
- speaker model 是可选能力：模型缺失、校验失败、服务忙、推理异常、reference 缺失、结果过期都只能使当前 Guard FALLBACK；不得使现有 KWS/STT/TTS 服务启动失败。
- WakeAnchor 只属于当前 conversation。无 profile_id、owner_id、enrollment store、持久 embedding；conversation terminal/unload/disconnect 后必须释放 reference、embedding、连接、队列和 timer。
- follow-up 复用同一 anchor，但每个新 MIC session 都重新进入 WAIT_TARGET；新合法 wake 无条件替换旧 anchor，不要求新 speaker 与旧 anchor 相似。
- command analysis offset 使用 HA local MIC ingress 的 **S16LE byte offset**；S3 wake reference 的 AFE sample index 是独立坐标，只用于 reference 元数据/诊断，禁止混用。
- device/server_target 都是 normal EOF；timeout/cancel/no-target 不是 normal EOF。server seal 先成立，再 best-effort `MIC_CAPTURE_STOP`。
- server requested_end 可以落在已接收 tail 之前，但不得 rewind Sherpa：`effective_end = max(current_delivered_cursor, min(requested_end, physical_tail))`。不为了保证尾部裁剪给安静命令增加固定 holdback。
- `uncertain` 必须中断 target-end 的连续证据和 grace 进度；`insufficient_speech` 默认也不能冒充 `non_target`。持续不确定进入 FALLBACK。
- no-target 是可选高风险优化，不是 V1 放行条件；当前 bootstrap 明确 `no_target_enabled=false`，保持现有 device endpoint / timeout。
- Guard 不修改 transcript、prompt、local intent、Qwen、TTS、display 或 follow-up owner。fallback 后只要现有 Sherpa 得到有效 transcript，仍按原 local-first → Qwen 路由。
- 生产默认不落盘 wake/command PCM 和完整 embedding。真实声学校准只有问题需要时才显式开启、短时、带标签，结束后按测试约定清理。
- 每个 Batch 只提交本批 owning files；文档/测试/实现一起提交。若发现上一批合同缺陷，回到 owning Batch 修正，不在后续批次顺手跨层重构。

## File Structure

从 B5 起新增/修改职责固定为：

- `esp32/firmware/main/wake_reference.c/.h`：独立 enhanced PCM ring、连续性、bounded snapshot；不做网络、不做 speaker inference。
- `esp32/firmware/main/p68_afe_flow.c/.h`：只把 authoritative WAKE 所需 `wake_word_length` 元数据传给上层，不拥有 reference buffer。
- `esp32/firmware/main/s3_afe.c/.h`：每个成功 fetch O(1) 喂 reference ring；AFE gap/reset 清 ring；暴露一次 snapshot seam。
- `esp32/firmware/main/diagnostics.c/.h`：TVIO `WAKE_REFERENCE` 类型、capability、单槽低优先级 fragment 发送；不改变 command FIFO 语义。
- `esp32/firmware/main/s3_local_turn.c/.h`：authoritative wake 后创建 UUID、绑定一次 reference、START 成功后驱动低优先级分片发送。
- `homeassistant/custom_components/tivoo/diagnostics.py`：reference fragment 二进制 codec/上限。
- `homeassistant/custom_components/tivoo/transport.py`：capability negotiation、reference fragment 路由；不把 reference 当 MIC_PCM。
- `homeassistant/custom_components/tivoo/target_speaker/reference.py`：按 session UUID 有界组装完整 WakeReference。
- `homeassistant/custom_components/tivoo/target_speaker/models.py`：WakeAnchor/decision/state/配置的纯数据模型；无持久 profile。
- `homeassistant/custom_components/tivoo/target_speaker/state.py`：纯 WAIT_ANCHOR→WAIT_TARGET→ACTIVE→GRACE→ENDED/FALLBACK 状态机，按音频 offset 推进。
- `services/sherpa_wyoming/providers/target_activity.py`：一次 Wyoming connection 内的 ephemeral anchor + command window inference。
- `services/sherpa_wyoming/model_utils.py` / `models.py` / `run.py`：可选 target model 校验、独立 bounded executor、custom Wyoming events；主 STT/KWS/TTS 仍可独立启动。
- `homeassistant/custom_components/tivoo/target_speaker/backend.py`：HA 侧 Wyoming target client；不加载 ONNX。
- `homeassistant/custom_components/tivoo/target_speaker/runtime.py`：conversation anchor、per-session window scheduler、stale/fallback、endpoint callback owner。
- `homeassistant/custom_components/tivoo/audio_session.py`：只负责 ingress、effective normal EOF 和 B3 side tap。
- `homeassistant/custom_components/tivoo/assist_satellite.py`：把现有 local start/gate/activity/end/follow-up 生命周期转交 Guard，并消费 server-target/no-target callback；不转移 Qwen/TTS owner。
- `homeassistant/custom_components/tivoo/control_center/*`：最后只记录/展示摘要，不成为 Guard owner。

## Review Focus

1. **Reference 反而阻塞 command PCM**：B6 必须证明低优先级 fragment 最多占一个 background slot，START/GATE/ACTIVITY/MIC_PCM 在 backlog 下仍先发。
2. **短 wake anchor 被 TV 前史污染**：第一版按 B8 bootstrap slice/margin 实现；实际出现污染或 target miss 后再针对问题校准。统一参数仍无法修正时判 backend NO-GO，不用 enrollment 补救。
3. **推理迟到导致错误封口**：B10/B11 必须让旧 window 被替换或丢弃，超过 freshness budget 的 result 直接使该 session FALLBACK，禁止补算几秒前数据。
4. **server requested_end 已被 Sherpa 读过**：B12 必须验证 effective_end 取当前 consumer cursor，不 rewind、不重复发送，也不为了裁剪固定延迟正常 STT。
5. **follow-up / new wake 复用错 anchor**：B11 必须覆盖 follow-up 保留 anchor、每轮状态 reset、新 wake supersede、旧 reference/result/timer stale、conversation terminal 真正释放。

---

## B1～B4：已提交历史基线，不重新执行

| Batch | Commit | 新合同裁决 |
|---|---|---|
| B1 | `62c2249` | **部分复用。** 领域状态机框架保留；缺 WAIT_ANCHOR，grace 使用 `now_ms`，且 `INSUFFICIENT_SPEECH` 会推进 missing evidence，必须在 B7 按新合同修订。 |
| B2 | `5e2d275` | **部分复用。** normal seal/drain/late-frame 方向保留；B12 补 effective_end=consumer cursor 边界与 coordinator speech-ended 收口。 |
| B3 | `9715116` | **复用 seam。** non-owning PCM observer 保留；B10/B11 的 callback 必须轻量、有界并隔离异常。 |
| B4 | `9d8ecef` | **只保留性能证据。** CAMPPlus 在真实 NAS 的 0.8～1.2 s window p95 约 86～127 ms；旧 fixed-user/enrollment 语料缺失导致的 NO-GO 不再是新路线门禁结果。 |

`2b734af` / `9d8ecef` 的旧测试/报告可作为回归证据，但不能把旧 B4 的 enrollment 结论带入 B5+。

---

## Batch 5: S3 Wake Reference Capture Core

**目标：** 在不改变 SR AFE 主图和 command history 的前提下，建立独立 bounded enhanced-PCM ring，并提供可在 accepted authoritative `TIVOO_AFE_WAKE` 路径同步取得 snapshot 的 seam。B5 只做 capture core；真正与 local_wake UUID 绑定并发送放在 B6，避免 detector event 尚未成为实际 MIC session 时提前创建 anchor。此批不发网络、不改 HA。

**Files:**
- Create: `esp32/firmware/main/wake_reference.h`
- Create: `esp32/firmware/main/wake_reference.c`
- Modify: `esp32/firmware/main/CMakeLists.txt`
- Modify: `esp32/firmware/main/p68_afe_flow.h`
- Modify: `esp32/firmware/main/p68_afe_flow.c`
- Modify: `esp32/firmware/main/s3_afe.h`
- Modify: `esp32/firmware/main/s3_afe.c`
- Modify: `tests/esp32/p68_afe_host.c`
- Modify: `tests/esp32/test_p68_afe.py`
- Create: `tests/esp32/wake_reference_host.c`
- Create: `tests/esp32/test_wake_reference.py`

**Interfaces:**
- `tivoo_wake_reference_init(size_t capacity_samples) -> esp_err_t`：生产 capacity 上限固定为 2.0 s / 32,000 samples；实际 anchor slice 使用 B8 bootstrap profile，后续按真实问题校准。
- `tivoo_wake_reference_push(uint64_t first, const int16_t *pcm, size_t count) -> bool`：只接受连续 16 kHz enhanced PCM；O(1) ring write。
- `tivoo_wake_reference_reset(void)`：AFE gap/reset/discontinuity 清除旧时间轴；`tivoo_s3_afe_begin_prompt()` / prompt-end 边界也清 ring，prompt suppress 期间不写 reference history，确保当前/上一提示音不会进入后续 anchor envelope。
- `tivoo_wake_reference_snapshot(uint64_t wake_fetch_first, uint32_t wake_word_length_samples, tivoo_wake_reference_snapshot_t *out) -> bool`：复制当前最多 2 s bounded envelope，并返回 reference_start/end AFE sample index、wake event offset、wake_word_length；不声称 wake 起点精确。
- `tivoo_afe_event_t` 的 WAKE 事件新增 `wake_word_length_samples`，其它 event 必须为 0。
- `tivoo_afe_flow_frame(..., int wake_word_length_samples, ...)` 只把 vendor metadata 携带到最终 authoritative WAKE；candidate 不创建 snapshot。

- [ ] **Step 1: 写 RED host tests**
  - 连续 fetch 只保留最近 32,000 samples，wrap 后顺序正确。
  - DETECTED candidate 不产生 authoritative snapshot；现有多麦 VERIFIED 后仅一次 WAKE。
  - snapshot 包含当前 detection fetch，`wake_word_length_samples` 与锁定 header 值原样保留。
  - prompt suppress/rearm 期间不产生 wake snapshot；prompt begin/end 会清 ring，suppressed fetch 不写 reference history。
  - `tivoo_afe_flow_gap()`、AFE reset/discontinuity 后旧 ring 不与新 PCM 拼接。
  - command gate 的现有 500 ms `TIVOO_AFE_HISTORY_SAMPLES` 行为不因新 ring 改写。
- [ ] **Step 2: 运行 RED**
  - `pytest -q tests/esp32/test_p68_afe.py tests/esp32/test_wake_reference.py`（若复用单文件则只运行对应 test）。
  - Expected: 新 API/metadata 断言失败，旧 AFE tests 仍保持原基线。
- [ ] **Step 3: 实现独立 ring**
  - ESP 平台优先 PSRAM 分配；不得把 64 KiB 静态塞入 internal DRAM。
  - fetch task 在每次通过现有 `data/data_size` 校验后、调用 `tivoo_afe_flow_frame` 前复制 `result->data` 到 ring；但 `flow->prompt` suppress 期间不写，并在 prompt begin/end、AFE gap/reset 时 reset ring。
  - ring 写入不得 await/socket/log PCM；失败只使 reference unavailable，不停止 AFE。
- [ ] **Step 4: 传递 `wake_word_length`**
  - 从真实 `afe_fetch_result_t.wake_word_length` 传入 flow；只在最终 WAKE event 暴露。
  - 现有 `wake trace sample=...` 日志增加 `wake_word_length_samples`，供 B8 将 one-shot `p68_trace` 与 reference sample index 对齐；不得打印 PCM。
- [ ] **Step 5: 运行 GREEN + 既有 AFE 回归**
  - `pytest -q tests/esp32/test_p68_afe.py tests/esp32/test_p68_afe_boot_log.py tests/esp32/test_wake_reference.py`
  - 编译 host harness；确认无新 warning。
- [ ] **Step 6: 资源检查**
  - host/静态检查确认 snapshot/ring bounded；生产 build 不修改 AFE mode/model/Kconfig。
- [ ] **Step 7: 提交**
  - `git commit -m "feat(s3): capture bounded wake reference"`

**Stop after this commit.**

---

## Batch 6: TVIO Wake Reference Fragment Transport + HA Assembler

**目标：** 把 B5 的一次 reference 绑定到本轮 local_wake UUID，通过现有 7778 TVIO 连接以独立、低优先级、有界分片发送并在 HA 完整重组。此批仍不做 speaker inference。

**Files:**
- Modify: `esp32/firmware/main/diagnostics.h`
- Modify: `esp32/firmware/main/diagnostics.c`
- Modify: `esp32/firmware/main/s3_local_turn.c`
- Modify: `esp32/firmware/main/s3_local_turn.h`
- Modify: `homeassistant/custom_components/tivoo/diagnostics.py`
- Modify: `homeassistant/custom_components/tivoo/transport.py`
- Create: `homeassistant/custom_components/tivoo/target_speaker/reference.py`
- Test: `tests/esp32/test_p5b2_diagnostics.py`
- Test: `tests/esp32/test_p68_turn.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_transport.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_reference.py`

**Wire contract:**
- New message type: `TYPE_WAKE_REFERENCE = 0x29` (S3→HA only).
- New capability: `wake_reference_v1`；只有 device HELLO advertises 且 HA HELLO_ACK 回显后才能发送。
- 每个 fragment 最大 4096 bytes，总 reference PCM 最大 64,000 bytes。
- fragment 使用固定 little-endian binary header，不走 JSON：
  - `session_id_ascii[36]`：canonical local_wake UUID。
  - `total_pcm_bytes:u32`。
  - `fragment_offset_bytes:u32`。
  - `wake_word_length_samples:u32`。
  - `wake_event_offset_samples:u32`：相对 reference start，只是辅助坐标。
  - `reference_start_afe_sample:u64`：诊断坐标；不得用于 command trim。
  - 剩余 payload 为 S16LE PCM，偶数字节。
- 每个 fragment 重复携带同一 metadata；offset 必须从 0 连续增长，无重传协议。重复/越界/缺片/metadata 改变 → 当前 reference 失败，Guard 后续 fail-open。

**Interfaces:**
- S3 `tivoo_diagnostics_send_mic_background(...)`：独立 **one-slot background**；实时 message FIFO 非空时不发送 background，任何 START/GATE/ACTIVITY/MIC_PCM 后来入队都优先于 background。
- `WakeReferenceFragment.decode(payload: bytes) -> WakeReferenceFragment`。
- `WakeReferenceAssembler.push(fragment) -> WakeReference | None`；每个 session 最多组装一次，内存上限 64 KiB。
- `Esp32ConnectionAdapter.register_wake_reference_handler(handler)`：handler 只接完整 reference 或显式失败事件，不接 command PCM。

- [x] **Step 1: RED codec/capability tests**
  - 0x29 方向、4 KiB 上限、UUID/offset/length/alignment 校验。
  - 未协商 `wake_reference_v1` 时 S3 不发送、HA 不把 capability 当可用。
  - local_wake capability 原有协商不回归。
- [x] **Step 2: RED priority tests**
  - 64-depth command FIFO 有流量时 background slot 不能挤占/覆盖 realtime message。
  - background 最多持有一个 fragment；不能一次 enqueue 整个 reference。
  - START 必须先于第一片 reference；后续 MIC_PCM 能越过尚未发送的 background reference。
- [x] **Step 3: RED assembler tests**
  - 16 个左右分片可重组 64 KiB reference。
  - session UUID/metadata/offset 不一致、缺片、重复片、超限全部失败且释放 buffer。
  - 新 local wake supersede 时旧 assembler 清理；follow-up 不期待第二份 reference。
- [x] **Step 4: 实现 S3 binding**
  - 只有现有 local-turn WAKE guard 已确认 `current generation + wake_phrase + audio resource` 可接管时才创建 anchor：先 `begin_turn()` 生成 UUID，紧接着获取 B5 snapshot，**必须发生在该 WAKE callback 调用 `tivoo_s3_local_turn_tick()` 启动 ready prompt 之前**。
  - detector WAKE 若因 generation/prompt/audio-resource 条件被现有代码拒绝，不创建 authoritative reference。
  - 只有 `TIVOO_TURN_START` 已成功入 realtime FIFO 后才允许驱动第一片 reference。
  - snapshot 发送完成或失败后立即释放 snapshot copy；常驻 ring 继续 bounded 覆盖。
- [x] **Step 5: 实现 HA codec/transport**
  - 0x29 不进入 `AudioSessionManager.async_push_pcm()`。
  - handler/assembler 异常只记录 reference failure；不得关闭整个 7778 或中止现有 MIC session。
- [x] **Step 6: GREEN + 回归**
  - ESP32 diagnostics/turn tests。
  - `./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_transport.py tests/homeassistant/custom_components/tivoo/test_target_speaker_reference.py -q`
- [x] **Step 7: S3 build smoke**
  - 用锁定 IDF/ESP-SR 完整编译；检查新增 ring/snapshot 的内存分区，不改变 AFE effective pipeline。
- [x] **Step 8: 提交**
  - `git commit -m "feat(tivoo): transport wake reference fragments"`

**Stop after this commit.**

---

## Batch 7: Rebase Guard Domain State on WakeAnchor Semantics

**目标：** 修订旧 B1 纯领域状态机，使其真正符合新合同。此批不接网络、不接 worker、不触发 endpoint。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/target_speaker/models.py`
- Modify: `homeassistant/custom_components/tivoo/target_speaker/state.py`
- Modify: `homeassistant/custom_components/tivoo/target_speaker/__init__.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_target_speaker_state.py`

**Interfaces:**
- `GuardState = wait_anchor | wait_target | target_active | target_grace | target_ended | fallback`；删除“无 profile 才 disabled”的旧语义。
- `TargetSpeakerStateMachine.begin_session(anchor_ready: bool = False) -> None`。
- `TargetSpeakerStateMachine.anchor_ready() -> None`：只允许 WAIT_ANCHOR→WAIT_TARGET。
- `TargetSpeakerStateMachine.fallback(reason: str) -> GuardTransition.FALLBACK`。
- `TargetSpeakerStateMachine.push(analysis: SpeakerAnalysis) -> GuardTransition`：不再接 `now_ms`。
- `TargetSpeakerStateConfig(target_confirmations, end_confirmations, target_end_grace_bytes)`；runtime 负责把 bootstrap config 的 ms 换算为 16 kHz S16LE byte 距离。
- `non_target` 是默认唯一 target-end missing evidence；`uncertain` 和 `insufficient_speech` 都清除当前连续 missing/grace 进度，但不丢已确认 target identity。

- [x] **Step 1: RED**
  - new session 无 anchor = WAIT_ANCHOR；analysis 在 WAIT_ANCHOR 无 authoritative effect。
  - anchor ready → WAIT_TARGET；需要连续 target 才 ACTIVE。
  - non_target 从 ACTIVE 进入 GRACE，grace 按 `analysis.end_offset` 的音频进度而非推理返回时间计算。
  - uncertain / insufficient_speech 在 GRACE 中断连续证据并重新起算，不能因 wall time 已过而结束。
  - target 恢复回 ACTIVE，last_target_offset 更新。
  - 从未 ACTIVE 的 session 永远不能 TARGET_ENDED。
  - degraded/fallback 终态后任何 late analysis 都 no-op。
- [x] **Step 2: 运行 RED**
  - `./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_target_speaker_state.py -q`
- [x] **Step 3: 最小实现**
  - 保留纯函数/纯状态性质，不导入 HA/asyncio/model/network。
  - 所有 offset 必须偶数且单调；无效/倒退 analysis 由测试锁定为拒绝或 fallback，不静默推进。
- [x] **Step 4: GREEN + compile**
  - focused test + `python -m compileall homeassistant/custom_components/tivoo/target_speaker`。
- [x] **Step 5: 提交**
  - `git commit -m "refactor(tivoo): align guard state with wake anchors"`

**Stop after this commit.**

---

## Batch 8: Wake-Anchor Backend Engineering Bootstrap Gate

**2026-11-28 修订结果：ENGINEERING GO；B9+ UNBLOCKED。** 本批已经把 probe 从 fixed-user enrollment 改成 per-wake anchor，并在真实 NAS 上用 exact CAMPPlus fingerprint 完成计算门禁：800/1000/1200 ms 三组窗口的 p95 均低于 250 ms step。先前因为缺“两真人 A/B + TV” corpus 而给出的 `NO-GO / B9+ HOLD` 现改为**声学校准未完成，但不阻塞工程实现**。历史执行事实保留在 B8 report，并由 policy revision 明确覆盖旧的阻断结论。

**目标：** 第一版优先复用成熟 speaker-verification 实现模式，而不是先做完整本地声学研究。B8 只需证明“该 backend 路线能以保守、可配置、fail-open 的方式安全进入工程实现”；真实 false-target/miss-target/距离/TV 分布在出现实际问题时再校准。

**行业 bootstrap 依据：**
- 3D-Speaker/CAMPPlus：16 kHz speaker embedding + cosine similarity 是成熟路线；
- sherpa-onnx speaker identification 示例提供 embedding manager + threshold，并明确 threshold 需按 use case 调整；
- 公开示例阈值并不一致，说明 score/threshold 不能跨实现机械照抄；
- 因此本项目第一版复用“统一 threshold + uncertain band + hysteresis + fail-open”的模式，参数集中配置，不宣称 bootstrap 数值已在本房间统计最优。

**第一版 bootstrap profile：**
- model: `3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`
- SHA-256: `e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25`
- `wake_reference_history_ms=2000`
- anchor candidate margin: pre `100 ms`, post `200 ms`
- `analysis_window_ms=1000`
- `analysis_step_ms=250`
- `target_threshold=0.45`（bootstrap，严格于 exact CAMPPlus ModelScope 示例 `0.31`，优先减少 false target）
- `non_target_threshold=0.20`（bootstrap）；`0.20 < score < 0.45` 一律 `uncertain`
- `target_confirmations=2`
- `end_confirmations=3`
- `target_end_grace_ms=500`
- `tail_ms=250`
- `analysis_freshness_ms=500`；更旧结果直接 stale/fallback
- `persistent_uncertain_ms=2000`；超出后当前 session fail-open
- 上述均为统一 bootstrap config，不得按用户分叉，也不是本房间统计最优值
- queue: one in-flight + latest pending，过期窗口直接 drop/fallback
- `no_target_enabled=false`
- reference/backend/inference/backlog/持续 uncertain 均 fail-open

**本批已有工程证据：**
- [x] wake-anchor probe，不再使用 fixed-user enrollment mean profile
- [x] exact CAMPPlus fingerprint
- [x] 真实 NAS compute benchmark，1000 ms p95 `109.33 ms < 250 ms step`
- [x] threshold 可配置、uncertain decision 支持
- [x] 不持久化 embedding
- [x] B8 report 与 cleanup

**移出前置门禁、改为后续 calibration：**
- [ ] 两真人 A/B wake→command
- [ ] wake(A)→TV/person-B separation
- [ ] 近/常用中距离与不同位置
- [ ] 本房间 false-target / missed-target 分布
- [ ] target-end 人工标注 p95

以上未勾选不再表示 B9 禁止执行。只有真实使用出现问题或条件方便时才采集；不得为凑 gate 结果使用生成 TTS、无 provenance PCM 或单用户专属阈值。

**no-target 裁决：** 当前仍为 `false`。未来若要执行 B13，必须单独采集“wake 后无 command + TV/他人”与短命令漏检样本，证明能安全区分后再启用。

**Gate:** B8 engineering gate 已通过，允许 B9～B12 继续。若后续真实问题证明 CAMPPlus 短 wake 路线无法通过统一参数修正，再评估 wake-reference-conditioned PVAD；禁止回退永久 enrollment/profile。

**Stop after this commit.**

---

## Batch 9: Production Target-Activity Provider in Sherpa/Wyoming

**前置：** B8 engineering bootstrap GO。使用 B8 bootstrap profile；声学校准未完成不阻塞本批。若后续真实问题已经把 CAMPPlus 判定为 technical NO-GO，才停止本批路线。

**目标：** 在现有 NAS `sherpa_wyoming` 服务中增加可选 target-activity provider；同一 target connection 只保存一个 ephemeral anchor，不改变现有 KWS/STT/TTS 和 device ASR 合同。

**Files:**
- Create: `services/sherpa_wyoming/providers/target_activity.py`
- Modify: `services/sherpa_wyoming/config.py`
- Modify: `services/sherpa_wyoming/model_utils.py`
- Modify: `services/sherpa_wyoming/models.py`
- Modify: `services/sherpa_wyoming/run.py`
- Modify: `services/sherpa_wyoming/MODEL_SHA256SUMS`
- Modify: `services/sherpa_wyoming/MODEL_SOURCES.md`
- Modify: `deploy/nas/compose/sherpa-wyoming.yml`
- Modify: `deploy/nas/scripts/prepare-sherpa-wyoming-models.sh`
- Create: `tests/services/sherpa_wyoming/test_target_activity.py`
- Modify: `tests/services/sherpa_wyoming/test_config.py`
- Modify: `tests/services/sherpa_wyoming/test_models.py`
- Modify: `tests/services/sherpa_wyoming/test_server.py`
- Modify: `tests/services/sherpa_wyoming/test_runtime.py`
- Modify: `tests/services/sherpa_wyoming/test_compose.py`
- Create: `docs/superpowers/reports/2026-11-28-target-activity-provider-b9.md`

**Deployment contract (CAMPPlus PASS path):**
- Model path: `speaker/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`。
- Required SHA-256: `e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25`，并再次与 B8 exact model 核对。
- `TARGET_ACTIVITY_MODEL` 未配置、文件缺失、hash 不匹配或 load 失败 → target provider unavailable；**主 Sherpa 服务照常启动**。
- 使用已有 `BoundedExecutor`，target 独立 `max_workers=1`；pending 采用 B8 bootstrap 的 one in-flight + latest pending，不能借用 STT executor 导致互相饿死。

**Custom Wyoming events on the existing device-STT port:**
- client → `Event(type="tivoo.target_anchor", data={anchor_session_id, sample_rate:16000, width:2, channels:1, wake_word_length_samples, wake_event_offset_samples}, payload=reference_pcm)`。
- server → `tivoo.target_anchor_ready`：`status=ready|degraded`、model_id/hash、reason；不回传 embedding。
- client → `tivoo.target_window`：`data={session_id,start_offset,end_offset}` + window PCM。
- server → `tivoo.target_decision`：`decision=target|non_target|uncertain|insufficient_speech|degraded`、同一 session/offset、有限 score、inference_ms、reason。
- 一个 Wyoming connection 只拥有一个 anchor；重复 anchor 或 malformed state 不覆盖旧 anchor。connection close 立即释放 embedding。

- [x] **Step 1: RED optional model loading**
  - target model 缺失/坏 hash 时 KWS/STT/TTS server 仍能启动，target anchor 返回 degraded/unavailable。
  - 模型存在且 hash 正确时只加载一次。
- [x] **Step 2: RED protocol/session tests**
  - window 不能早于 anchor ready。
  - anchor/window PCM 必须 16 kHz mono S16LE、长度/offset 有界。
  - duplicate anchor、window session mismatch、connection close 清 anchor。
- [x] **Step 3: RED bounded execution**
  - queue full / inference exception → current target session degraded；不无限排队。
  - response 的 offsets 原样关联请求，绝不由 server wall clock 猜音频边界。
- [x] **Step 4: 实现 B8 bootstrap anchor slice + decision rule**
  - Sherpa provider 集中配置 window/margin 与 target/non-target threshold；`250 ms` step 保留为 B8 compute/scheduling bootstrap，由 B10 window scheduler 实际消费，禁止按用户分叉。
  - `target_confirmations/end_confirmations/grace/tail` 继续由 B7 状态机及后续 runtime/endpoint 层统一消费，不在逐窗 Sherpa provider 复制一套未使用配置。
  - bootstrap 参数允许后续基于真实问题调整，不需要先重做多真人 gate。
  - 不在普通日志写 embedding/reference PCM。
- [x] **Step 5: Wyoming compatibility regression**
  - Describe/device ASR 仍只对 HA 宣告原 `Sherpa ONNX Paraformer Device Endpoint`；custom target events 是项目内部扩展，不把第二套 ASR/VAD 注册给 HA。
  - 现有 KWS/STT/TTS tests 全部保持。
- [x] **Step 6: 真实 NAS smoke**
  - 使用同一 sherpa_onnx 2.0.1 CPU runtime；重复 B8 chosen window 的 p95，确认仍 < step。
- [x] **Step 7: 提交**
  - `git commit -m "feat(sherpa): add ephemeral target activity provider"`

**Stop after this commit.**

---

## Batch 10: HA Target Client + Bounded Window Scheduler

**目标：** HA 通过同一 selected device-STT Wyoming service 建独立 target connection；把 B3 observer PCM 聚合成 B8 bootstrap 窗口并实时送 B9。此批不拥有 conversation 生命周期、不触发 endpoint。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/local_pipeline.py`
- Create: `homeassistant/custom_components/tivoo/target_speaker/backend.py`
- Create: `homeassistant/custom_components/tivoo/target_speaker/window.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_backend.py`

**Interfaces:**
- `resolve_tivoo_device_stt_service(hass, entry_id) -> tuple[str, int]`：复用 `validate_tivoo_local_pipeline` 的同一 Wyoming provider/service，不新增 host/port 配置。
- `TargetActivityClient.async_open(anchor: WakeReference) -> AnchorReady`。
- `TargetActivityClient.async_analyze(session_id, start_offset, end_offset, pcm) -> SpeakerAnalysis`。
- `TargetActivityClient.async_close() -> None`。
- `BoundedWindowScheduler.on_pcm(session_id, start_offset, pcm) -> None`：同步、轻量；只维护一个 rolling window + one in-flight + one latest pending candidate。
- scheduler callback `on_analysis(session_id, analysis)`、`on_degraded(session_id, reason)`；不直接调用 `AudioSessionManager`。

- [x] **Step 1: RED provider resolution**
  - selected local pipeline 必须还是现有 device endpoint；拿到的 host/port 与 HA STT provider 相同。
  - provider unavailable/pipeline changed → Guard backend unavailable，但不影响原 STT setup。
- [x] **Step 2: RED custom Wyoming client**
  - anchor ready/window decision round-trip、disconnect、server degraded、malformed reply。
  - 取消旧 request 后 late response 不能误配新 session。
- [x] **Step 3: RED scheduler**
  - 20 ms / 640-byte ingress 可形成 B8 bootstrap `1000/250 ms` window/step。
  - 始终只保留 current rolling window、一个 in-flight 和一个 latest pending；pending 被新 window 替换，不形成 N 秒 backlog。
  - inference result 超过 bootstrap freshness budget → degraded，不补做 stale endpoint；该 budget 为统一配置，可在集成压力测试后调整。
  - callback 抛异常被 scheduler/runtime 边界隔离，不传播回 `AudioSessionManager._push_ingress`。
- [x] **Step 4: 实现**
  - HA event loop 只做 bytes ring/async socket；无 ONNX/sherpa inference。
  - WAIT_ANCHOR 最多保留一个 analysis window 所需 PCM；anchor 太晚则上层 fallback，不复制完整 HANDOFF history。
- [x] **Step 5: GREEN + local pipeline regression**
  - target backend tests + Control Center health/local pipeline existing tests。
- [x] **Step 6: 提交**
  - `git commit -m "feat(tivoo): add bounded target activity client"`

**Stop after this commit.**

---

## Batch 11: Conversation WakeAnchor Runtime + Follow-up/Supersede Lifecycle

**目标：** 把 B6 reference、B7 state、B10 scheduler 组合成真正的 per-conversation/per-session Guard runtime。此批只发 semantic callbacks，不 seal ingress。

**Files:**
- Create: `homeassistant/custom_components/tivoo/target_speaker/runtime.py`
- Modify: `homeassistant/custom_components/tivoo/target_speaker/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_runtime.py`

**Interfaces:**
- `TargetSpeakerGuardRuntime.on_local_start(session_id, *, parent_session_id, is_followup) -> None`。
- `on_reference(reference: WakeReference) -> None`。
- `on_gate(session_id) -> None`。
- `on_activity(session_id, state) -> None`。
- `on_pcm(session_id, start_offset, pcm) -> None`。
- `on_session_end(session_id, reason) -> None`。
- `async_close() -> None`。
- callbacks:
  - `on_target_ended(session_id, requested_end_offset)`
  - `on_no_target(session_id)` only wired if B13 enabled later
  - `on_guard_event(session_id, event, summary)` observation only.

**Ownership rules:**
- First `local_wake` session UUID becomes `anchor_session_id` and starts WAIT_ANCHOR。
- 完整 B6 reference 到达且 B9 anchor ready 后 → WAIT_TARGET；此过程不阻塞 STT_READY、COMMAND_GATE 或 PCM。
- `local_followup` 必须由现有 `parent_session_id` / `grant_followup` 链接到当前 anchor owner；新 MIC session state/scheduler 清空，但同一 target connection/anchor 可继续。
- 新 `local_wake` 无条件关闭旧 target connection/anchor、取消旧 scheduler/timer、使旧 result/reference stale，再等待新 reference。
- `on_end(reason="followup")` 是 handoff，不销毁 anchor；`conversation_complete`、cancel/error、disconnect、unload、最终 timeout 销毁。
- session 一旦 FALLBACK，本轮不能因 backend 恢复重新 authoritative；下一合法 follow-up 可在有效 anchor 上开新状态机。

- [x] **Step 1: RED first-turn lifecycle**
  - start→WAIT_ANCHOR，reference incomplete/late 不阻塞 baseline。
  - anchor ready→WAIT_TARGET；稳定 target→ACTIVE；稳定 non-target+grace→TARGET_ENDED callback 一次。
- [x] **Step 2: RED fallback**
  - missing/corrupt reference、anchor init timeout、backend degraded、worker backlog、single inference exception、persistent uncertain 都只让当前 session FALLBACK。
  - fallback 后 device speech_end + valid STT downstream 仍可继续；Guard 不触发 Qwen。
- [x] **Step 3: RED follow-up**
  - `reason=followup` 保留 anchor connection。
  - child session state 从 WAIT_TARGET 重置，不继承 ACTIVE/GRACE/score history。
  - child command 必须重新确认 target。
- [x] **Step 4: RED new wake/supersede**
  - B 新 wake 替换 A anchor，不比较 A/B similarity。
  - 旧 reference fragment、worker result、timer、endpoint callback 全 stale no-op。
- [x] **Step 5: RED cleanup**
  - conversation_complete/unload/disconnect/timeout 后 connection/task/queue/reference/embedding proxy 全释放，无 task leak。
- [x] **Step 6: 实现 runtime + wiring**
  - coordinator 现有 `on_local_start/on_gate/on_activity/on_end` 同步通知 Guard。
  - B3 observer 直接指向 Guard 的轻量 `on_pcm`；所有异常在 Guard 边界吞掉并切 FALLBACK。
- [x] **Step 7: GREEN + lifecycle regression**
  - runtime/state/backend tests + `test_p68_lifecycle.py` / `test_qwen_lifecycle.py`。
- [x] **Step 8: 提交**
  - `git commit -m "feat(tivoo): manage ephemeral wake anchor lifecycle"`

**Stop after this commit.**

---

## Batch 12: server_target Production Integration + B2 Effective EOF Repair

**目标：** 只接通成功 target-end 路径：TARGET_ENDED → requested_end → effective normal EOF → best-effort S3 stop → Sherpa natural drain → 原 local-first/Qwen。同步修复新合同审查发现的 B2 两个缺口。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/audio_session.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `homeassistant/custom_components/tivoo/target_speaker/runtime.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_p68_local_session.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py`
- Regression: `tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py`, `tests/homeassistant/custom_components/tivoo/test_p68_real_pipeline.py`, `tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py`（只运行，不因本批无关原因改写）。

**Interfaces/repairs:**
- `AudioSessionManager.async_server_target_endpoint(session_id, requested_end_offset) -> bool` 仍保持 bool winner API。
- 内部 `effective_end = max(local_consumer_cursor, min(requested_end, session.tail))`；保存 effective value 为 authoritative `logical_end_offset`。
- 增加只读 `local_logical_end_offset(session_id) -> int | None` 供 telemetry/tests，不改变 consumer ownership。
- server seal 成功后，在发送 stop 前/同一 HA 生命周期内只发一次正常 `on_activity(session_id, "speech_end")` 语义通知，让现有 coordinator 清 ACTIVE_LISTENING/记录 speech_ended；真正 `input_drained` 仍只由 iterator EOF callback 设置并取消 17 s timer。
- requested_end = B7 `last_target_offset + configured tail_bytes`，第一版使用 bootstrap tail，frame/sample 对齐；若 consumer 已越过 requested_end，保留已交付 PCM并直接在 current cursor 形成 EOF。

- [x] **Step 1: RED effective cursor**
  - consumer 尚未读 requested_end 后的尾部：可裁未读 tail。
  - consumer 已读过 requested_end：effective_end=cursor，已交付 PCM 不回滚、不重复。
  - consumer 已读 physical tail：server_target 仍可 normal EOF，但不能声称裁掉历史 TV PCM。
- [x] **Step 2: RED coordinator normal end**
  - server seal 触发一次 speech_ended observation/display clear。
  - `input_drained` 只有 iterator 到 effective_end 才为 true；STT_END 前条件保持。
- [x] **Step 3: RED races/late terminal**
  - device/server first winner exactly-once。
  - server seal 后 late PCM / late speech_end / `MIC_SESSION_END(ha_stop)` 幂等，不 abort/clear。
  - stop send failure 不撤销 HA normal EOF。
  - device endpoint 先到时不等 Guard、无固定 0.8～1.2 s 台阶。
- [x] **Step 4: RED routing**
  - 同一 final transcript 的 local intent hit 仍本地。
  - miss 仍交 Qwen text；Guard 不改 transcript/prompt。
  - empty/failed STT 不因 target_seen 变 valid。
- [x] **Step 5: 最小 glue**
  - runtime callback 只对 current session 调 `async_server_target_endpoint`；winner 失败即 stale。
  - 不接管 TTS/playback/display/follow-up owner。
- [x] **Step 6: GREEN + real pipeline regression**
  - focused integration + local session + qwen + real Wyoming fake peer。
- [x] **Step 7: 提交**
  - `git commit -m "feat(tivoo): finalize input from wake anchored target guard"`

**Stop after this commit.**

---

## Batch 13（条件）: Reliable no-target Clean Cancel

**执行条件：** 当前 B8 bootstrap 明确 `no_target_enabled=false`，因此本批默认 **SKIPPED**。未来只有专门真实 no-target 校准把它改为 true，并给出统一 confident-non-target rule 与 target-wait deadline，才允许重新开启本批。

**2026-11-28 执行记录：SKIPPED（gate closed）。** 已复核当前 B8 engineering gate、合同矩阵与 production wiring：`no-target` 仍未启用，HA 未绑定 `on_no_target` callback，也没有满足 C063/C067 所要求的独立真实 no-target 校准证据。本次不修改 runtime/assist/tests，不连接 NAS、不刷写 S3；以下实现步骤保留未勾选，作为未来 empirical gate 真正通过后的重入计划。

**2026-11-29 重入记录：empirical gate PASS，按保守策略启用。** 真人校准共 25 轮（安静 5、电视干扰命令 5、持续电视尾音命令 4、纯电视/无命令 10，另 1 轮持续尾音采集无有效音频；第三项早先误做的前 5 轮按纯电视重新归类）。使用生产 CAMPPlus、`target_threshold=0.40`、`non_target_threshold=0.25` 对首轮命令 PCM 离线复放后，最终 no-target 规则对所有 14 轮“用户确实说了命令”的样本均不取消；10 轮纯电视中仅 4 轮满足从首个分析窗开始始终 confident non_target 的严格条件并会被取消，其余 uncertain/无充分分析样本全部 fail-open。该门禁只证明当前保守取消规则可投入第一版，不声称多人/所有电视内容泛化完成。

**目标：** 只解决“用户完成 wake 后没有说 command，但 TV/他人 speech_start 把现有输入拖到 15～17 s”的场景。no-target 是 controlled cancel，不是 normal EOF。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/target_speaker/runtime.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py`

**Contract:**
- deadline 从本轮 `COMMAND_GATE` 起；真人校准冻结为首轮 `4750 ms`、follow-up `5750 ms`。它们分别由 S3 合法 speech-start 预算 `3/4 s` + 两个 1 s/250 ms step 身份窗口所需 `1.25 s` + `500 ms` freshness 预算组成，不能把 HA 5/6 s 或 S3 3/4 s 单独冒充这个 deadline。
- S3 普通 `speech_start` 仍按现有代码取消 HA command_timeout 并开启 17 s local_speech_timeout；Guard 自己的 target-wait deadline 不因此延长。
- 只有 anchor ready + 从首个有效分析窗开始始终为 confident `non_target` + 至少 `2000 ms` 分析跨度 + deadline 到达时最后分析仍在 `500 ms` freshness 内，才允许 no-target。
- 任一 `target`、`uncertain` 或 `insufficient_speech` **永久取消本 MIC session 的 no-target 资格**，但不关闭既有 target-end Guard；后续仍可正常确认 target 并走 server_target。backend degraded 则继续按既有全 Guard FALLBACK。
- no-target 调既有 `async_stop_session(..., "no_target_speaker")` / MIC_CAPTURE_STOP 路径；不设置 endpoint_source=server_target，不形成 empty transcript，不进 local intent/Qwen，不播放操作成功/失败反馈。

- [x] **Step 1: RED deadline**
  - TV speech_start 后独立 Guard deadline 仍按 no-target calibration budget 收口。
  - first/follow-up 使用相同语义、不同冻结预算 `4750/5750 ms`。
- [x] **Step 2: RED false-negative protection**
  - 任一 target/uncertain/insufficient evidence 永久中断本轮 no-target 资格。
  - 当前真人命令 hard cases 离线门禁 `0/14` 被取消。
- [x] **Step 3: RED downstream**
  - no-target 复用 current local turn 的 controlled cancel；不形成 server_target normal EOF；Control Center 记录 cancel + bounded no-target evidence。
- [x] **Step 4: 实现最小 timer/cancel**
  - 不重构现有 timer 系统；Guard runtime 自己拥有一个 generation-fenced per-session target-wait timer。
- [x] **Step 5: GREEN + lifecycle regression**
  - 增加 stale/session fence、follow-up budget、callback self-cancel、Control Center bounded telemetry 回归。
- [x] **Step 6: 提交**
  - `git commit -m "feat(tivoo): cancel turns with confirmed no target command"`

**Stop after this commit.**

---

## Batch 14: Guard Observability Data Plane

**目标：** 把合同要求的最小 Guard 摘要接入现有 Control Center turn/technical 数据面。观察层不拥有 endpoint，不增加 PCM 级推送。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/control_center/observer.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `homeassistant/custom_components/tivoo/target_speaker/models.py`（为现有 analysis 摘要补 backend call latency 字段）。
- Modify: `homeassistant/custom_components/tivoo/target_speaker/window.py`（在现有 bounded worker 内测量单次 backend call latency）。
- Modify: `homeassistant/custom_components/tivoo/target_speaker/runtime.py`（通过既有 observation callback 发出 lifecycle/analysis 摘要，不改变 endpoint 所有权）。
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_target_speaker.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_control_center_websocket.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_target_speaker_runtime.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py`
- Regression: `tests/homeassistant/custom_components/tivoo/test_control_center_storage.py`, `tests/homeassistant/custom_components/tivoo/test_control_center_observer.py`, `tests/homeassistant/custom_components/tivoo/test_control_center_technical_log.py`（只运行，不因本批无关原因改写）。

**Data contract:**
- 每轮 summary 至少能区分 `endpoint_source=device|server_target|timeout|cancel`。
- `milestones` 或等价结构记录：anchor ready/fail/replaced/destroyed、anchor generation/root session、first_target、last_target、TARGET_GRACE、TARGET_ENDED、fallback reason。
- backend 只记录 decision counts、有限 last/min/max score（若 B8 backend 有 score）和 inference p50/p95/last 摘要；不写 embedding/reference PCM。
- server-target “节省时间”只在有明确 baseline deadline 的情况下计算，不伪造“设备原本会在何时 endpoint”。
- 相同 reference/backend/backlog 错误每轮只记录一次状态转移，不每 200～300 ms 刷 warning。

- [x] **Step 1: RED turn summary**
  - device/server_target/timeout/cancel round-trip。
  - follow-up 的 guard milestones 属于 child turn，但 anchor root 可关联 parent。
- [x] **Step 2: RED stale/privacy**
  - retired session event 不污染新 turn。
  - serialized history/log 不含 PCM bytes、embedding、model feature。
- [x] **Step 3: 实现 observer API**
  - 扩宽现有 `_Draft.milestones` 为 JSON-safe object 摘要；尽量复用现有 `TurnSummary.milestones: Mapping[str, object]`，不另建大 schema。
- [x] **Step 4: 实现 runtime observation glue**
  - 所有 observer 异常仍由现有 `_observe`/Guard observation boundary 隔离。
- [x] **Step 5: GREEN + Control Center regressions**
  - 2026-11-28：B14/跨层定向回归 246 passed；最终 Tivoo 全量回归 885 passed / 1 inherited failure。唯一失败为 `test_diagnostics.py::test_codec_exposes_all_p6_message_types`：提交 `495a620` 已加入 `TYPE_WAKE_REFERENCE=0x29`，旧 `EXPECTED_MESSAGE_TYPES` 未同步；`diagnostics.py` 与该测试均未被 B14 修改，按本批边界不顺带修复。
- [x] **Step 6: 提交**
  - `git commit -m "feat(tivoo): record wake anchor guard telemetry"`

**Stop after this commit.**

---

## Batch 15: Control Center Minimal Guard Display

**目标：** 只展示 B14 已有结构化数据；不增加模型配置、阈值编辑、enrollment、手动 endpoint 按钮。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js`
- Modify: `tests/homeassistant/custom_components/tivoo/test_control_center_frontend.py`

**UI minimum:**
- endpoint source。
- anchor 状态 / 是否复用 follow-up anchor。
- first/last target、grace/end/fallback timing。
- backend decision/latency 摘要。
- degraded/fallback reason。
- 无 Guard 数据的旧 turn 正常显示，不报错。

- [x] **Step 1: RED frontend/backward compatibility**
  - 使用 B14 已经由现有 WebSocket `row.to_dict()` 暴露的 milestones fixture；旧 turn 没有 Guard keys 时详情页仍可渲染。
  - 2026-11-28：新增 B14-shaped Guard fixture，首次运行按预期因缺少 Guard 详情展示失败；旧 turn 兼容用例纳入同一真实 JS 渲染测试。
- [x] **Step 2: RED/static frontend assertions**
  - 不存在 threshold/profile/enrollment 控件。
  - 不主动轮询 PCM/score stream。
  - 这些 guardrail 在 B14 基线本就成立，因此新增静态断言本身保持 GREEN；本批功能 RED 由 Step 1 的缺失展示行为提供。
- [x] **Step 3: 实现最小详情展示**
  - 仅消费 `milestones.endpoint_source` 与 `milestones.guard`；展示 anchor 状态/复用、target 位置与时间、backend decision/score/latency、degraded/fallback reason，不新增控制或数据源。
- [x] **Step 4: GREEN + Control Center suite**
  - frontend focused：13 passed；Control Center 全套：204 passed。
  - Tivoo 全量：887 passed / 1 inherited failure；唯一失败仍为 B14 已记录的 `test_diagnostics.py::test_codec_exposes_all_p6_message_types`（旧 fixture 未包含 `TYPE_WAKE_REFERENCE=0x29`），B15 不跨批修复。
  - `node --check`、Ruff check/format、`git diff --check` 均通过。
- [x] **Step 5: 提交**
  - `git commit -m "feat(tivoo): show wake anchor guard status"`

**Stop after this commit.**

---

## Batch 16: Real S3 + NAS + HA Engineering Acceptance and V1 Closeout

**目标：** 验证第一版工程链在真实生产环境中安全、可回退、不会破坏现有语音链；不再把“两真人 + TV 完整声学统计”作为 closeout 前置。条件方便时可以顺带记录真实声学表现，但没有样本不阻塞第一版收口。

**Files:**
- Create: `docs/superpowers/reports/2026-11-28-wake-anchor-target-activity-v1-acceptance.md`
- Update: `docs/superpowers/plans/2026-11-28-target-speaker-guard-v1-implementation-plan.md`
- Update: `docs/README.md`

**阻断性工程验收：**
- exact B8 model fingerprint 与 bootstrap config 被 production provider 使用。
- S3 reference ring/fragment、HA assembler、target provider、scheduler、runtime、server_target normal EOF 接通。
- 安静短命令 device endpoint 不等待 Guard。
- target provider unavailable、connection drop、queue overload、stale/uncertain 都 fail-open。
- server endpoint race/late PCM/late speech_end/late ha_stop/stop-send failure 不反杀正常 STT。
- 长时间运行 queue/memory/task 有界；S3 AFE 无新增持续 overrun。
- local intent / Qwen / TTS / display / follow-up 非回归。
- `no_target_enabled=false`，B13 未误启用。
- 生产不长期落盘 raw PCM/embedding。

**可选真实声学 smoke / calibration：**
- 当前可用真人 + TV 条件下若方便，可验证 TARGET_ACTIVE→GRACE→ENDED→server_target。
- 第二真人、不同距离/位置、交叉 speaker negative 均为 `[CALIBRATION]`；无条件时记录 SKIP，不阻塞第一版。
- 若真实使用中已经出现 false target/missed target/截尾/延迟问题，本批必须记录该问题并回对应 owning config/Batch 做针对性校准，不在 B16 临时拍参数。

**B16 closeout (2026-11-28):** **ENGINEERING PASS / CALIBRATION-SKIP**。真实 S3、NAS Sherpa、HA 已部署并通过最终回归；详细证据见 [V1 acceptance](../reports/2026-11-28-wake-anchor-target-activity-v1-acceptance.md)。

**Measurements:**
- S3 app hash、ESP-SR/model版本、effective AFE pipeline。
- reference ring/snapshot bytes、fragment count、transport latency、command PCM continuity。
- S3 feed/fetch error、RX gap、capture overrun、PSRAM/internal/DMA余量。
- target inference p50/p95、window freshness、queue replacement/drop。
- quiet baseline device endpoint/STT total latency。
- 若进行了真实 target smoke：target last speech → HA server seal latency。
- final transcript/local route/Qwen/playback non-regression。
- Control Center 只保留允许摘要，原始 PCM/embedding 清理完成。

- [x] **Step 1: 全部自动化专项**
  - ESP32 wake-reference/AFE/diagnostics/turn tests。
  - Sherpa target + existing KWS/STT/TTS tests。
  - HA target state/reference/backend/runtime/integration + local/Qwen/Control Center regressions。
- [x] **Step 2: 完整 build/import/static verification**
  - S3 locked build。
  - HA compile/import。
  - `git diff --check`。
- [x] **Step 3: 真实部署前核对**
  - model fingerprint、bootstrap profile、`no_target_enabled=false` 与文档一致。
- [x] **Step 4: 工程 smoke**
  - reference/provider/scheduler/runtime/EOF 主链可运行；安静 device endpoint 无固定 Guard 等待。
- [x] **Step 5: fault/stress**
  - target provider unavailable、connection drop、queue overload、unload/supersede、持续输入。
- [x] **Step 6: 可选声学 smoke**
  - 有真人/TV 条件则记录；无条件标 `[CALIBRATION-SKIP]`，不作为工程 FAIL。
- [x] **Step 7: 问题驱动参数裁决**
  - 没有真实问题就不为调参而调参；若出现可复现问题，再回 owning config/Batch 修正并记录 before/after。
- [x] **Step 8: leading contamination 裁决**
  - 如果实际使用稳定出现 target 前 TV 污染 transcript，只记录 follow-up issue；根据 C087 修订合同后另建计划，不临时加 rewind/holdback。
- [x] **Step 9: 写 acceptance**
  - 区分 `ENGINEERING PASS/FAIL` 与 `CALIBRATION PASS/FAIL/SKIP`。
- [x] **Step 10: 文档收口提交**
  - `git commit -m "docs(tivoo): record wake anchored guard v1 acceptance"`

**Stop after this commit.**

---

## Dependency Summary

```text
B1 state core (historical, partial)
B2 server normal EOF (historical, partial)
B3 non-owning PCM observer (historical, reusable)
B4 old CAMPPlus CPU probe (historical, performance evidence only)
        |
        v
B5 S3 wake-reference capture
        |
        v
B6 bounded TVIO reference transport + HA assembler
        |
        +-------> B7 state rebase
        |           |
        +-----------+
              |
              v
B8 engineering bootstrap gate  -- GO --> B9+
              |
    acoustic calibration deferred
              v
B9 Sherpa/Wyoming target provider
              |
              v
B10 HA target client + bounded window scheduler
              |
              v
B11 conversation anchor runtime / follow-up / supersede
              |
              v
B12 server_target normal EOF integration
              |
              +------ B13 no-target (ONLY after independent no-target empirical gate)
              |
              v
B14 observability data
              |
              v
B15 minimal UI
              |
              v
B16 real end-to-end acceptance
```

## Contract Coverage Map

| Contract area | Owning batches |
|---|---|
| WTAG-C001～C010 product/architecture boundaries | Global Constraints, B11, B12, B16 |
| WTAG-C011～C024 / A007～A012 S3 reference | B5, B6, B8, B16 |
| WTAG-C025～C032 / A001～A006 anchor lifecycle | B11, B16 |
| WTAG-C033～C042 / A013～A019 backend | B8 engineering gate, B9; A013～A018 calibration when needed, A019 B16 |
| WTAG-C043～C051 worker/side tap | B10, B11, B16 |
| WTAG-C052～C061 state | B7, B11 |
| WTAG-C062～C068 / A025 no-target | B11, conditional B13 |
| WTAG-C069～C083 / A020～A033 endpoint | B12, B16 |
| WTAG-C084～C089 PCM boundary | B8, B12, B16 |
| WTAG-C090～C102 follow-up/failure | B11, B16 |
| WTAG-C103～C116 downstream/performance | B9～B12, B16 |
| WTAG-C117～C124 observability/privacy | B14～B16 |
| WTAG-C125～C134 out-of-scope guardrails | Global Constraints + every review gate |

## Self-Review Notes

- **Spec coverage:** 新合同 C001～C134、A001～A042 均有明确 owning Batch；旧 plan 中 profile/enrollment 相关 B5/B6 已完全删除。
- **真实代码一致性:** authoritative wake 复用 `p68_afe_flow::detect()`/WAKE；START 由 `p68_local_turn` 先发；TVIO 使用现有 7778/capability/FIFO；HA 继续由 `AudioSessionManager` 唯一消费；follow-up 复用现有 parent/grant；重推理落在已有 sherpa_onnx NAS runtime。
- **单会话可执行性:** S3 capture、wire transport、纯状态机、engineering bootstrap gate、NAS provider、HA client、runtime lifecycle、server EOF、optional no-target、telemetry、UI、live acceptance 分开；任何批次都不同时做模型研究 + 生命周期 + UI + 实机。
- **YAGNI:** 不实现永久 profile、owner authorization、second AFE、TSE/TS-ASR、TV false-wake 判定、leading holdback、云端 speaker service；no-target 有数据才做。
- **Fail-open:** reference/backend/worker/uncertain/CPU/IPC 的失败都只影响 Guard；现有 device endpoint/Sherpa/local-first/Qwen 保留。
- **Latency:** reference 不阻塞 command FIFO；quiet device endpoint 不等 Guard；TV 场景第一版以显著优于现有 15～17 s timeout 为工程目标，并以约 1～2 s 作为优化方向。真实 p95 只有在有可用声学样本时记录，明显过慢再校准 window/grace/tail。
- **Privacy:** 生产不存 PCM/embedding；只有实际问题需要 calibration 时才显式短期采样。
- **Old B4:** 只保留 CAMPPlus CPU 性能证据，不再把“没有 fixed enrollment 样本”作为路线 NO-GO。

## Execution Handoff

从下一会话开始应明确指定“仅完成 B9”。每个 Batch 完成并提交后停止；B8 engineering gate 已 GO，后续从 B9 继续。推荐继续使用每 Batch 独立上下文，涉及 B6/B11/B12 的协议与生命周期竞态尤其不适合在一个超长上下文中连续跨批执行。
