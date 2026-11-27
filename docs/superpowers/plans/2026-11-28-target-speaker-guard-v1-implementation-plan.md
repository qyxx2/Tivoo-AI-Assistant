# Target Speaker Guard V1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Execution rule:** 本计划按 **Batch 1 → Batch 14** 顺序执行；Batch 13 为条件任务。每个 Batch 必须在一个独立上下文中完成“读取合同 → 实现/实测 → 聚焦测试 → 必要回归 → diff 复核 → 单独提交”，然后停止；**不得在同一上下文顺手进入下一 Batch**。
>
> **Empirical gates:** Batch 4 未找到可实时运行且能把目标用户与真实电视对白拉开可用分离区间的 backend 时，停止后续生产实现。Batch 12 只有在真实 A/B 证明首部电视对白明显污染 STT 时才进入 Batch 13，否则直接跳到 Batch 14。

**Goal:** 在不修改 ESP32-S3 固件和现有 SR AFE / AEC / WakeNet / VAD 链的前提下，在 HA/NAS 侧增加 Target Speaker Guard，使持续电视/他人人声存在时能识别目标用户是否出现以及何时结束，并通过合法 server normal EOF 提前结束本轮输入，同时保持安静环境原 device endpoint 路径无固定新增延迟。

**Architecture:** 当前 `AudioSessionManager` 继续拥有 local PCM history、唯一 STT consumer、STT_READY 和正常 drain 语义；Target Speaker Guard 只能通过非拥有型 PCM observer 旁路观察。纯状态机消费 speaker decisions，独立 backend/worker 做本地 speaker verification，server target endpoint 只扩展 logical end/normal EOF，不替换 Sherpa，不修改后半 local-first → Qwen 路由。no-target 是受控无命令终态，不伪装为 transcript 或 STT 成功。

**Tech Stack:** Home Assistant 2026.11 custom integration、Python/asyncio、现有 16 kHz mono S16LE local ingress、现有 Sherpa ONNX Paraformer Device Endpoint、NAS 本地 speaker verification backend（由 Batch 4 实测选择）、pytest-homeassistant、现有 Tivoo Control Center。

**Spec:**
- `docs/superpowers/specs/2026-11-27-target-speaker-guard-v1-design.md`
- `docs/superpowers/specs/2026-11-27-target-speaker-guard-v1-contract-matrix.md`

## Global Constraints

- 基线：`main@eb8b9de`；实现分支：`feature/target-speaker-guard-v1`。
- ESP32-S3 固件、wire protocol、SR AFE、AEC、WakeNet、S3 VAD、播放调度零变更。
- local STT consumer 仍是 STT_READY、正常 EOF、`input_drained` 的唯一 owner；Guard 不得建立第二个 local `audio_subscription()`。
- 最终 ASR 仍是 `Sherpa ONNX Paraformer Device Endpoint`；Guard 不生成 transcript，不改 local-first → Qwen fallback。
- speaker inference 不得在 HA event loop / transport RX 热路径同步执行；所有队列、worker、ring、timer 必须有界。
- device endpoint 与 server_target 都是 normal EOF；timeout/cancel/no-target 不是 normal EOF。
- server seal 必须先于 `MIC_CAPTURE_STOP`；stop 后 S3 的 `MIC_SESSION_END(reason=ha_stop)` 只能作为 sealed-session 迟到终态/ack，不能 abort/clear 已形成的正常 STT。
- no-target deadline 从 command gate 起计：首轮 5 s、follow-up 6 s；non-target `speech_start` 不得取消或延长该 Guard deadline。
- analysis window 初始允许 800–1200 ms、step 200–300 ms、target end grace 约 600–1000 ms；具体值只能由 Batch 4 的真实 S3 PCM 正/负样本冻结。
- leading trim/holdback 不是 V1 server endpoint 的前置条件；仅 Batch 11 A/B 证明有必要时执行 Batch 12。
- profile、speaker 特征、命令 PCM 均只在本地处理；普通日志不得写完整 profile/embedding，命令原始 PCM 默认不落盘。
- 每 Batch 结束必须提交自己的改动；后续 Batch 只基于前一 Batch 已提交状态继续。

## File Structure

新增文件职责建议固定为：

- `homeassistant/custom_components/tivoo/target_speaker/__init__.py`：公开类型和 runtime 出口。
- `homeassistant/custom_components/tivoo/target_speaker/models.py`：GuardDecision、GuardState、SpeakerProfile、SpeakerAnalysis、配置/事件数据类。
- `homeassistant/custom_components/tivoo/target_speaker/state.py`：纯 Target Speaker 状态机；不依赖 HA、模型或网络。
- `homeassistant/custom_components/tivoo/target_speaker/backend.py`：稳定 backend protocol、所选本地 backend adapter、bounded worker。
- `homeassistant/custom_components/tivoo/target_speaker/profile.py`：profile validation/persistence；不保存 enrollment 原始音频。
- `homeassistant/custom_components/tivoo/target_speaker/runtime.py`：per-session owner、PCM window 调度、worker 结果、stale/fallback、endpoint/no-target callback。
- `tests/homeassistant/custom_components/tivoo/test_target_speaker_*.py`：按职责拆开的纯单测/集成测试。

现有文件只做最小接入：

- `homeassistant/custom_components/tivoo/audio_session.py`
- `homeassistant/custom_components/tivoo/assist_satellite.py`
- `homeassistant/custom_components/tivoo/__init__.py`
- `homeassistant/custom_components/tivoo/transport.py` 仅在真实需要时修改；优先让 manager 自己吸收 sealed-session late terminal。
- `homeassistant/custom_components/tivoo/control_center/{models,observer,storage,websocket}.py` 只加必要观察字段/事件。
- 必要时 `homeassistant/custom_components/tivoo/manifest.json`；不得提前加入未被 Batch 4 选中的模型依赖。

## Review Focus

1. **server seal 后 stop 回包反杀 STT**：Batch 2/8 必须测试 `MIC_SESSION_END(ha_stop)` 不触发 local abort/clear。
2. **Guard 误占第二个 local consumer**：Batch 3/7 必须证明 Guard 只通过 non-owning observer 接 PCM，STT_READY/input_drained owner 未变化。
3. **电视 speech_start 把 no-target 拖到 17 s**：Batch 9 必须测试 gate→target 5 s/6 s deadline 独立存在，non-target speech_start 不取消。
4. **device/server endpoint 竞态与 stale callback**：Batch 2/7/8 必须测试 exactly-once endpoint、supersede/unload 后旧结果无副作用。
5. **推理 backlog 造成迟到误封口**：Batch 5/7 必须测试 bounded queue、过期窗口丢弃/fallback，不能数秒后用旧 score 触发 endpoint。

---

## Batch 1: 纯 Guard 领域模型与状态机

**本批目标：** 冻结不依赖 speaker backend、HA、PCM transport 的最小状态机语义。只接受已经形成的 `GuardDecision` 和 ingress offsets，不做模型推理、不接现有语音链。

**Files:**
- Create: `homeassistant/custom_components/tivoo/target_speaker/__init__.py`
- Create: `homeassistant/custom_components/tivoo/target_speaker/models.py`
- Create: `homeassistant/custom_components/tivoo/target_speaker/state.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_state.py`

**Interfaces:**
- `GuardDecision = target | non_target | uncertain | insufficient_speech | degraded`
- `GuardState = disabled | wait_target | target_active | target_grace | target_ended | fallback`
- `SpeakerAnalysis(decision, start_offset, end_offset, score, reason)`
- `TargetSpeakerStateMachine.push(analysis, *, now_ms: int) -> GuardTransition`
- `GuardTransition` 只能表达 `none / target_confirmed / target_ended / no_target / fallback`；不得直接做 HA side effect。

- [ ] **Step 1:** 写 RED 单测覆盖连续 target 才进入 TARGET_ACTIVE、自然短停顿进入/退出 grace、持续 non-target 后 target_ended、uncertain 不强制结束、degraded 进入 fallback、每轮 reset。
- [ ] **Step 2:** 运行 `./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_target_speaker_state.py -q`，确认 RED。
- [ ] **Step 3:** 实现最小 models/state；具体 window/step/threshold 数值不写死在状态机。
- [ ] **Step 4:** 跑新测试与 `python -m compileall`，确认 PASS。
- [ ] **Step 5:** `git diff --check`；确认未修改 audio_session/assist_satellite。
- [ ] **Step 6:** 提交 `feat(tivoo): add target speaker guard state core`。

**Stop after this commit.**

---

## Batch 2: AudioSessionManager server normal endpoint

**本批目标：** 只扩展 local ingress 的 normal EOF 合同，建立 server_target logical end、exactly-once endpoint、late PCM/late terminal 幂等语义；不接 speaker model、不接 Guard runtime。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/audio_session.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_p68_local_session.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_audio_session.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_transport.py`

**Interfaces:**
- `async_server_target_endpoint(session_id: str, logical_end_offset: int) -> bool`：只有当前 active local session 可成功；winner 先原子 seal，再 best-effort 发既有 MIC_CAPTURE_STOP；返回是否赢得 normal endpoint。
- `local_endpoint_source(session_id: str) -> str | None`：返回 `device/server_target`。
- local session 增加内部 `logical_end_offset` 与 `endpoint_source`；device endpoint 保持 physical tail 校验不变。

- [ ] **Step 1:** 写 RED 测试：server logical end 正常 drain、logical_end 截断 physical tail、device/server race exactly-once、server seal 后 late PCM 丢弃不 abort、late speech_end 幂等、stop 后 `MIC_SESSION_END(ha_stop)` 不 abort/clear。
- [ ] **Step 2:** 跑上述三个测试文件的聚焦用例，确认 RED。
- [ ] **Step 3:** 实现 server normal seal；不得复用会设置 `aborted=true` 的现有 `_finish_session()`。
- [ ] **Step 4:** 让 iterator 对 server endpoint 只 drain 到 logical end；只有自然耗尽才设置 `input_drained=true`。
- [ ] **Step 5:** 保留 device speech_end 的 `pcm_samples * 2 == physical tail` 合同；只对已 server-sealed session 特判迟到设备终态。
- [ ] **Step 6:** 跑聚焦测试 + `test_qwen_satellite.py` / `test_p68_lifecycle.py` 回归。
- [ ] **Step 7:** diff 复核，确认没有 speaker/Control Center 代码。
- [ ] **Step 8:** 提交 `feat(tivoo): add server target normal audio endpoint`。

**Stop after this commit.**

---

## Batch 3: 非拥有型 local PCM observer seam

**本批目标：** 给 Guard 一个 O(1)、不阻塞、不会成为第二个 local consumer 的旁路 PCM 入口。只提供数据面 seam，不实现 speaker inference。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/audio_session.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_audio_session.py`
- Test: `tests/homeassistant/custom_components/tivoo/test_p68_local_session.py`

**Interfaces:**
- `LocalPcmObserver = Callable[[str, int, bytes], None]`
- `AudioSessionManager.set_local_pcm_observer(observer: LocalPcmObserver | None) -> None`
- callback 参数为 `session_id, start_offset, accepted_pcm`；只在 local PCM 已合法进入 ingress 后同步 O(1) 通知，observer 自己只能 `put_nowait`/记录轻量状态，不得 await。

- [ ] **Step 1:** RED：observer 收到正确 ingress byte offset 和同一 accepted PCM；非 local path 不触发；observer 缺失不改变旧行为。
- [ ] **Step 2:** RED：即使 observer 存在，第二个 local `audio_subscription()` 仍被拒绝；唯一 STT consumer 的 STT_READY/input_drained 语义不变。
- [ ] **Step 3:** 实现 observer seam，不复制整轮 history、不在 RX callback 做模型推理。
- [ ] **Step 4:** 聚焦测试 + local session 回归。
- [ ] **Step 5:** 提交 `feat(tivoo): expose non-owning local pcm observer`。

**Stop after this commit.**

---

## Batch 4: 真实 backend/模型/参数经验门禁

**本批目标：** 在生产接入前，用 NAS + 真实 S3 SR-AFE PCM 选择本地 speaker verification backend，并冻结第一组可用参数。此批允许测试性、显式 raw PCM 采集；不得把采集逻辑留进默认生产路径。

**Files:**
- Create/Reuse probe helper under: `scripts/target_speaker_probe.py` 或 `.superpowers/target-speaker-guard/`
- Create: `docs/superpowers/reports/2026-11-28-target-speaker-backend-probe.md`
- No retained production HA behavior changes.

**Empirical output must record:**
- backend/deployment shape、model_id、model fingerprint/checksum。
- 真实 NAS window inference p50/p95。
- 目标用户多句近/中距离 score/decision 分布。
- 真实电视常用音量对白负样本分布；有条件再加真人负样本。
- 选定 `analysis_window_ms`（800–1200）、`analysis_step_ms`（200–300）、enter hysteresis、target_end_grace、tail。
- 若使用 accept/retain 双阈值，冻结二者；若 backend 使用等价参数，记录其含义。
- 明确 PASS/NO-GO。

> **2026-11-28 B4 execution:** **NO-GO**。CAMPPlus 已通过真实 NAS 实时预算，WeSpeaker 因 p95 超出 200–300 ms step 预算淘汰；现有证据没有可验证标签的“目标用户近/中距离 + 真实电视常用音量”S3 SR-AFE 语料，因此 TSG-C101/C102/C103 不允许冻结阈值或进入 B5。详见 [B4 probe report](../reports/2026-11-28-target-speaker-backend-probe.md)。

- [x] **Step 1:** 检查 NAS 现有可复用 sherpa-onnx/本地 speaker 能力和 CPU 环境；只保留 1–2 个合理候选。
- [x] **Step 2:** 核对显式测试采集路径与现有语料；现有一次性 P68TRACE 可采真实 S3 AFE PCM、默认关闭，但本轮没有满足合同标签要求的正/负样本，按硬门禁记为采集验收失败而不是伪造样本。
- [x] **Step 3:** 对候选完成真实 NAS 持续 realtime benchmark；离线 target/TV 分离度因 Step 2 缺少合法标注语料无法成立，不用生成/未标注 PCM 代替。
- [x] **Step 4:** 无候选获得“实时 step + 可接受 target/TV 分离度”的完整证据，报告 NO-GO 并停止后续 Batch，不降低阈值硬上线。
- [x] **Step 5:** NO-GO 分支不适用 PASS 参数冻结；确认阈值、window/step、hysteresis/grace/tail 均未伪冻结，临时采集保持默认关闭。
- [x] **Step 6:** 提交 probe/report（不提交模型二进制和用户原始音频）。

**Stop after this commit.**


---

## Batch 5: 生产 Speaker Backend Adapter 与 bounded worker

**本批目标：** 只把 Batch 4 已选定的 backend/model 接成稳定本地接口，并建立有界 worker；不接 Assist 生命周期、不做 profile 持久化、不触发 endpoint。

**Files:**
- Create: `homeassistant/custom_components/tivoo/target_speaker/backend.py`
- Modify: `homeassistant/custom_components/tivoo/target_speaker/models.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_backend.py`
- Modify only if required by selected backend: `homeassistant/custom_components/tivoo/manifest.json`

**Interfaces:**
- `SpeakerVerifierBackend.async_analyze(pcm: bytes, profile: SpeakerProfile) -> SpeakerAnalysis`
- `SpeakerVerifierBackend.async_build_profile(utterances: Sequence[bytes], *, metadata: Mapping[str, object]) -> SpeakerProfile`
- `BoundedSpeakerWorker.submit(session_id: str, start_offset: int, end_offset: int, pcm: bytes) -> bool`
- `BoundedSpeakerWorker.async_close() -> None`
- worker result carries the original session_id/offsets; stale ownership is decided by runtime, not backend.

- [ ] **Step 1:** RED：选定 backend 对合法 16 kHz mono S16LE window 返回稳定 SpeakerAnalysis；模型/profile mismatch 返回 degraded/明确异常而不是猜阈值。
- [ ] **Step 2:** RED：worker queue 满或推理超过实时预算时不无限排队，返回拒绝/overload signal；event loop 不同步跑重推理。
- [ ] **Step 3:** 实现 Batch 4 选定 backend adapter；model fingerprint 与 profile compatibility 必须可验证。
- [ ] **Step 4:** 实现 bounded worker；不得在普通日志打印完整 speaker feature/profile。
- [ ] **Step 5:** 跑 backend tests + 实际 NAS 小 benchmark，确认 p95 仍满足 Batch 4 gate。
- [ ] **Step 6:** 提交 `feat(tivoo): add target speaker verifier backend`。

**Stop after this commit.**

---

## Batch 6: Speaker Profile validation/persistence

**本批目标：** 建立单 active target profile 的本地持久化与原子替换语义。只处理 profile，不接 command PCM、不接 Guard runtime。

**Files:**
- Create: `homeassistant/custom_components/tivoo/target_speaker/profile.py`
- Modify: `homeassistant/custom_components/tivoo/target_speaker/models.py`
- Create: `scripts/target_speaker_enroll.py`（部署/维护人员显式使用，不挂到普通对话链）
- Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_profile.py`
- Modify: `homeassistant/custom_components/tivoo/__init__.py` only if runtime setup needs store creation.

**Interfaces:**
- `TargetSpeakerProfileStore(hass, entry_id, backend) `
- `async_load() -> SpeakerProfile | None`
- `async_replace(profile: SpeakerProfile) -> None`
- `async_clear() -> None`
- `scripts/target_speaker_enroll.py --entry-id <id> --pcm <file>...`：只接受显式本地 PCM/WAV 样本，调用同一 backend 构建 profile 并通过同一 validation/atomic replace 路径写入；不得从普通对话自动学习。
- profile minimum fields: schema version, stable profile_id, backend/model fingerprint, backend payload version/payload, enrollment utterance/speech summary, calibrated decision parameters, created_at.

- [ ] **Step 1:** RED：valid profile round-trip、backend/model mismatch disables profile、unknown schema/payload version fail-open、损坏存储不阻断 Tivoo setup。
- [ ] **Step 2:** RED：新 profile 完整校验成功前旧 profile 仍保持；失败不得留下半个 profile。
- [ ] **Step 3:** 实现本地 store；不保存 enrollment 原始 PCM。
- [ ] **Step 4:** 实现 backend compatibility validation；无 profile 时 Guard 未来应能保持 disabled，不影响语音。
- [ ] **Step 5:** 实现显式 operator enrollment CLI；用测试 PCM 验证它不会保存原始录音、不会绕过 fingerprint/validation/atomic replace。
- [ ] **Step 6:** 跑 profile tests + CLI smoke + setup/unload 聚焦回归。
- [ ] **Step 7:** 提交 `feat(tivoo): persist target speaker profile`。

**Stop after this commit.**

---

## Batch 7: TargetSpeakerGuardRuntime 旁路运行时

**本批目标：** 把 Batch 1 状态机、Batch 3 PCM observer、Batch 5 worker、Batch 6 profile 组合成 per-session Guard runtime。仍不直接修改 Assist turn，不直接 seal ingress。

**Files:**
- Create: `homeassistant/custom_components/tivoo/target_speaker/runtime.py`
- Modify: `homeassistant/custom_components/tivoo/target_speaker/__init__.py`
- Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_runtime.py`

**Interfaces:**
- `TargetSpeakerGuardRuntime.async_start() -> None`
- `TargetSpeakerGuardRuntime.on_local_session(session_id: str, *, followup: bool) -> None`
- `TargetSpeakerGuardRuntime.on_gate(session_id: str, *, gate_mono: float) -> None`
- `TargetSpeakerGuardRuntime.on_pcm(session_id: str, start_offset: int, pcm: bytes) -> None`
- `TargetSpeakerGuardRuntime.on_device_endpoint(session_id: str) -> None`
- `TargetSpeakerGuardRuntime.on_session_retired(session_id: str) -> None`
- callbacks: `on_target_ended(session_id, logical_end_offset)`, `on_no_target(session_id)`, `on_fallback(session_id, reason)`, optional observation callback for Control Center.

- [ ] **Step 1:** RED：按冻结 window/step 形成连续窗口；不复制整轮 15 s history；只保留 window/pre-roll/少量步进需要的数据。
- [ ] **Step 2:** RED：target/non-target/uncertain 序列正确驱动 state；TARGET_ENDED 只在已见 target 后产生；logical end 不越过 current received offset。
- [ ] **Step 3:** RED：worker overload/inference exception/profile invalid 使本轮 FALLBACK；旧任务不补算后迟到触发 endpoint。
- [ ] **Step 4:** RED：新 session/supersede/unload 后旧 worker result stale no-op；所有 task/timer 可清理。
- [ ] **Step 5:** 实现 runtime，PCM observer callback 只做 bounded `put_nowait`/轻量状态，不 await inference。
- [ ] **Step 6:** 跑 pure state + backend + runtime tests。
- [ ] **Step 7:** 提交 `feat(tivoo): add target speaker guard runtime`。

**Stop after this commit.**

---

## Batch 8: server_target 接入现有 Assist / Sherpa normal EOF

**本批目标：** 只接通成功 target 路径：Guard 识别目标用户结束 → AudioSessionManager server normal endpoint → S3 stop → Sherpa 正常 EOF → 原 local-first/Qwen 路由。no-target 仍不在本批实现。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `homeassistant/custom_components/tivoo/audio_session.py` only if Batch 2 interface needs final glue
- Create/Modify: `tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py`
- Reuse: `test_qwen_satellite.py`, `test_p68_lifecycle.py`, `test_p68_real_pipeline.py`

**Interfaces:**
- setup entry creates one Guard runtime per Tivoo ConfigEntry and attaches Batch 3 observer seam.
- Guard `on_target_ended` only requests `async_server_target_endpoint(session_id, logical_end_offset)` for the current session.
- device speech_end immediately tells Guard that device endpoint won; Guard must stop making server decisions for that turn.

- [ ] **Step 1:** RED：TV-like continuous PCM + fake target decisions → server_target → consumer natural EOF → `input_drained=true` → STT_END accepted。
- [ ] **Step 2:** RED：server seal 后 late PCM、late speech_end、`MIC_SESSION_END(ha_stop)` 不反杀 STT；endpoint_source 保持 server_target。
- [ ] **Step 3:** RED：device speech_end 先到时仍走 device endpoint，Guard 不增加固定 speaker wait。
- [ ] **Step 4:** RED：同一 final transcript 的 local hit/local miss→Qwen 行为与基线一致。
- [ ] **Step 5:** 接线 Guard runtime；不改 Qwen socket、playback、follow-up ownership。
- [ ] **Step 6:** 跑 integration + qwen/local pipeline 回归。
- [ ] **Step 7:** 提交 `feat(tivoo): finalize local input from target speaker guard`。

**Stop after this commit.**

---

## Batch 9: no_target_speaker 生命周期与独立 deadline

**本批目标：** 只实现“电视/他人持续讲话但目标用户从未出现”的受控无命令终态；不得把 no-target 伪装为 empty STT、valid transcript 或 Qwen fallback。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `homeassistant/custom_components/tivoo/target_speaker/runtime.py`
- Modify: `homeassistant/custom_components/tivoo/audio_session.py` only if controlled cancel needs a narrow helper
- Modify/Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py`
- Reuse: `test_assist_satellite.py`, `test_qwen_lifecycle.py`

**Interfaces:**
- Guard gate deadline uses the same semantic values as current command timeout: wake 5 s / follow-up 6 s.
- non-target S3 `speech_start` must not cancel Guard deadline.
- `on_no_target(session_id)` retires the current command as controlled cancel and requests existing MIC_CAPTURE_STOP; no normal endpoint is forged.

- [ ] **Step 1:** RED：只有 confident non_target 时，wake 在 gate+5 s 内、follow-up 在 gate+6 s 内 no-target；不得继续到 17 s speech timeout。
- [ ] **Step 2:** RED：uncertain/insufficient_speech 不能触发 no-target，仍回退现有 device/timeout。
- [ ] **Step 3:** RED：no-target 后不产生 valid_stt、不调用 local intent、不调用 Qwen、不播放“操作失败”类误导反馈。
- [ ] **Step 4:** 实现独立 target deadline；避免复制两套漂移的 magic number，抽出最小共享常量/语义即可，不重构整个 timer 系统。
- [ ] **Step 5:** 实现 controlled no-command cleanup；旧 Guard callback stale no-op。
- [ ] **Step 6:** 跑 focused integration + assist/qwen lifecycle 回归。
- [ ] **Step 7:** 提交 `feat(tivoo): end local turns with no target speaker`。

**Stop after this commit.**


---

## Batch 10: Guard 可观测性数据面接入 Control Center

**本批目标：** 只把 Guard 的结构化摘要写入现有 Control Center turn/technical 数据面，不改前端布局，不让观察层成为 Guard owner。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/control_center/models.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/observer.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/storage.py` only if persisted turn schema requires it
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py` / Guard observation callback glue only
- Create/Modify: `tests/homeassistant/custom_components/tivoo/test_control_center_target_speaker.py`

**Data contract:**
- 每轮可查询 `endpoint_source=device|server_target|timeout|cancel`。
- Guard enabled 时记录相对 timing：first_target、last_target、server_endpoint/no_target/fallback。
- score 只保留必要摘要（例如 min/max/last 或 decision counts），不得保存完整 profile/embedding/model feature。
- server endpoint “节省时间”只能相对已知原 deadline 计算；不能虚构设备原本何时会 endpoint。

- [ ] **Step 1:** RED：device/server_target/timeout/cancel 序列化与历史 round-trip。
- [ ] **Step 2:** RED：target milestones/fallback/no-target 与当前 turn/session 关联；stale Guard event 不污染新 turn。
- [ ] **Step 3:** RED：普通日志/历史 JSON 不包含完整 profile payload、embedding 或 raw PCM。
- [ ] **Step 4:** 实现最小模型和 observer glue；不得从 Control Center 反向驱动 endpoint/state。
- [ ] **Step 5:** 跑 Control Center observer/storage + target-speaker focused tests。
- [ ] **Step 6:** 提交 `feat(tivoo): record target speaker guard telemetry`。

**Stop after this commit.**

---

## Batch 11: Control Center 最小展示

**本批目标：** 在现有对话详情/技术视图显示 Batch 10 已有数据；只做观察展示，不增加模型调参、阈值编辑或 enrollment 控制台。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/control_center/websocket.py` only if current detail API未自动带出新字段
- Modify: `homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js`
- Modify: `tests/homeassistant/custom_components/tivoo/test_control_center_websocket.py`
- Modify: `tests/homeassistant/custom_components/tivoo/test_control_center_frontend.py`

**UI minimum:**
- endpoint source。
- target first/last timing。
- server target / no-target / fallback 状态。
- similarity/decision 摘要。
- 可计算时显示 server endpoint 相对原 deadline 节省量。
- degraded 原因只显示一次摘要，不逐 window 刷屏。

- [ ] **Step 1:** RED：WebSocket detail 返回最小 Guard summary，缺 Guard 数据的历史 turn 仍兼容。
- [ ] **Step 2:** RED/静态断言：前端能渲染 device/server_target/no-target/fallback，且没有阈值输入/模型控制。
- [ ] **Step 3:** 实现最小展示，不增加主动轮询和 PCM 级 UI 推送。
- [ ] **Step 4:** 跑 websocket/frontend + Control Center 全部专项测试。
- [ ] **Step 5:** 提交 `feat(tivoo): show target speaker guard status`。

**Stop after this commit.**

---

## Batch 12: 真实 NAS + S3 + 电视端到端 A/B 与 leading-trim 决策

**本批目标：** 用已经接通的生产路径做真实验收，冻结实际可部署参数，并只回答一个额外问题：target 前电视对白是否严重污染 Sherpa，以至于必须做 leading trim。此批不实现 leading trim。

**Files:**
- Create: `docs/superpowers/reports/2026-11-28-target-speaker-guard-v1-live-ab.md`
- Optional evidence under ignored `.superpowers/target-speaker-guard/`
- Production code only允许修正明显测试夹具/参数配置错误；发现功能缺陷时停止并单独回到 owning Batch 修复，不在验收批“顺手改”。

**Required scenarios:**
- 安静环境目标用户短命令：device endpoint，应与 baseline 等价，无固定 0.8–1.2 s 台阶。
- TV 持续 + 目标用户命令：server_target，target end→endpoint p95 目标约 <=1.2 s。
- 只有 TV：清晰 non-target 时在 gate 5 s/6 s 内 no-target；不进 Qwen。
- overlap/低置信度：允许 uncertain/fallback，不能为了快误截断。
- backend/profile/推理故障：完整退回 device endpoint + timeout。
- 长时间 TV：worker/PCM/task 有界，无 backlog 累积。

- [ ] **Step 1:** 部署当前分支到真实 HA/NAS；确认 S3 固件 hash 未改变。
- [ ] **Step 2:** 运行安静 baseline A/B，记录 endpoint、STT 文本、总耗时和 Guard 调度增量。
- [ ] **Step 3:** 运行真实 TV 正/负场景，记录 similarity/decision 分布、target end→endpoint、错误类型。
- [ ] **Step 4:** 验证 no-target、fallback、stop ack、late terminal、unload/supersede。
- [ ] **Step 5:** 比较“target 前 TV 声保留”对 Sherpa final transcript 的实际影响；只有出现稳定且明显的首部污染才判定 `leading_trim_required=true`。
- [ ] **Step 6:** 报告 PASS/FAIL 与最终参数；删除非必要原始命令 PCM，只保留允许的统计/日志证据。
- [ ] **Step 7:** 若不需要 leading trim，跳过 Batch 13；若需要，明确记录失败样本与最小所需 pre-roll 目标后进入 Batch 13。
- [ ] **Step 8:** 提交验收报告和必要参数文档更新。

**Stop after this commit.**

---

## Batch 13（条件）: leading holdback / 首部 logical boundary

**执行条件：** 只有 Batch 12 明确记录 `leading_trim_required=true` 才执行。否则整个 Batch 跳过，不为了“完整功能”实现。

**本批目标：** 只解决 target 前电视对白对 Sherpa 的已证实污染；不改变 server logical-end、Guard state、backend、no-target。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/audio_session.py`
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py` only for start-boundary glue if needed
- Modify/Create: `tests/homeassistant/custom_components/tivoo/test_target_speaker_integration.py`
- Reuse: `test_p68_local_session.py`, `test_qwen_satellite.py`

**Contract:**
- Pipeline/consumer 仍立即建立并发送 STT_READY；ingress 持续接 PCM。
- 只有尚未向 Sherpa yield 任何命令 PCM 时，才允许一次性把 logical start 推进到 `first_target - pre_roll`。
- device endpoint 抢先、Guard fallback 或首裁剪无收益时，立即按原 start 释放，不固定等待完整 speaker window。
- 一旦已经向 Sherpa yield PCM，禁止 rewind/reopen/重复发送。
- 命令内部不按 speaker score 剪洞。

- [ ] **Step 1:** RED：首部 TV + target 时 Sherpa 只看到 pre-roll + target 区间；start 只推进一次。
- [ ] **Step 2:** RED：device endpoint 在 target confirm 前到达时完整释放原 start→tail，不丢轮。
- [ ] **Step 3:** RED：fallback 立即释放 holdback；已经 yield 后不允许 rewind。
- [ ] **Step 4:** 实现最小 holdback/logical start；pre-roll 使用 Batch 12 实测值。
- [ ] **Step 5:** 跑 local session + integration + qwen regression。
- [ ] **Step 6:** 在真实 TV 场景重跑导致 Batch 12 判定需要 trim 的样本，确认收益而无固定新增等待。
- [ ] **Step 7:** 提交 `feat(tivoo): trim leading non-target command audio`。

**Stop after this commit.**

---

## Batch 14: V1 最终放行验收与文档收口

**本批目标：** 不再实现功能，只验证最新提交是否满足全部合同门禁，整理最终证据并给出可部署/不可部署结论。

**Files:**
- Create: `docs/superpowers/reports/2026-11-28-target-speaker-guard-v1-acceptance.md`
- Update only if necessary: docs map / plan checkboxes / contract status wording
- No production behavior changes.

- [ ] **Step 1:** 跑 Target Speaker 全部专项：
  `test_target_speaker_state.py`、backend、profile、runtime、integration、Control Center。
- [ ] **Step 2:** 跑现有 local audio/Assist/Qwen/Control Center 回归集合，记录精确 pass/fail；既有 baseline failure 必须与基线对照，不能直接声称全绿。
- [ ] **Step 3:** `git diff --check`、compile/import check、task leak/cleanup 检查。
- [ ] **Step 4:** 实机复核至少：安静 device endpoint、TV+target server_target、TV-only no-target、Guard degraded fallback。
- [ ] **Step 5:** 核对 V1 放行门禁逐项：model fingerprint、profile compatibility、target/TV 分离区间、normal EOF、late terminal、无固定安静延迟、local/Qwen 非回归、实时 inference、Control Center 隐私。
- [ ] **Step 6:** 报告 leading trim 是否执行/为何跳过，并确认未修改 S3 固件。
- [ ] **Step 7:** 更新计划执行状态和最终 acceptance 文档。
- [ ] **Step 8:** 只提交文档收口：`docs(tivoo): record target speaker guard v1 acceptance`。

**Stop after this commit.**

---

## Task Dependency Summary

```text
B1 pure state
 ├──────────────┐
B2 server EOF   │
B3 PCM observer │
 └──────┬───────┘
        v
B4 real backend/model empirical gate  -- NO-GO => STOP
        |
        v
B5 backend + worker
        |
B6 profile store
        |
        v
B7 Guard runtime
        |
        v
B8 server_target integration
        |
        v
B9 no-target lifecycle
        |
        v
B10 observability data
        |
        v
B11 minimal UI
        |
        v
B12 real live A/B
   | no trim needed
   |----------------------> B14 final acceptance
   |
   | trim required
   v
B13 conditional leading trim
   |
   v
B14 final acceptance
```

## Self-Review Notes

- **Spec coverage:** C01–C111 和 A01–A33 均有 owning Batch；S3 零变更由 Global Constraints + B12/B14 实机 hash 验证覆盖。
- **Single-session sizing:** backend/model 实测、生产 adapter、profile、runtime、endpoint integration、no-target、Control Center、live A/B、leading trim 均拆开；没有一个任务同时要求模型研究 + 生命周期重构 + UI + 实机验收。
- **Type/interface consistency:** B1 产出 state/models；B5 只实现稳定 backend interface；B7 组合而不重定义；B8/B9 只消费 runtime callback；B10/B11 只观察。
- **Optional scope:** leading trim 明确受 B12 数据门禁控制；不会因为计划里写了就默认实现。
- **Failure behavior:** backend/profile/worker failure 的唯一生产策略是 fail-open；no-target 是 cancel，不是 normal EOF；server_target 才扩展 normal EOF。
- **Review focus coverage:** stop ack 由 B2/B8；single consumer 由 B3/B7；no-target deadline 由 B9；endpoint race/stale 由 B2/B7/B8；backlog 由 B5/B7/B12。

## Execution Handoff

本计划的推荐执行方式是 **Subagent-driven / 每 Batch 独立上下文**：任务数量较多，且 B2/B8/B9 都涉及音频生命周期竞态，独立上下文 + 每批次独立审查比在一个长会话连续推进更稳。每个 Batch 完成并提交后停止，下一会话明确指定“仅完成 Batch N”，不得超额执行。
