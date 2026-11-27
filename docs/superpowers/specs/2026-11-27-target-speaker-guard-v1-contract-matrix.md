# Target Speaker Guard V1 合同矩阵

> **状态：仅合同设计，未实施。**
>
> 基线：`main@eb8b9de`；功能分支：`feature/target-speaker-guard-v1`。
>
> 上位设计：[Target Speaker Guard V1 设计](2026-11-27-target-speaker-guard-v1-design.md)。
>
> 本矩阵冻结 V1 的边界、身份、speaker profile、PCM 数据面、目标说话人状态机、服务端 endpoint、Sherpa EOF、失败回退、性能、可观测性与验收出口。后续实现计划必须从本矩阵拆分，不得借实现阶段扩大范围。

## 1. 目标与非目标

V1 只解决两个问题：

1. 在 S3 已经进入本地命令收音后，判断本轮是否真正出现过目标用户。
2. 当目标用户已经说完、但电视或其他环境人声仍让 S3 VAD 保持 speech 时，由 HA/NAS 合法结束本轮输入，不再被持续环境人声拖到当前长超时。

V1 明确不解决：

- 不修改 ESP32-S3 固件。
- 不切换 FD AFE。
- 不调整当前 SR AFE / AEC / WakeNet / S3 VAD 参数。
- 不替换 `Sherpa ONNX Paraformer Device Endpoint` 最终 STT。
- 不做完整 speaker diarization。
- 不做 TS-VAD 专用模型。
- 不做 Target Speaker Extraction / 声源分离。
- 不保证目标用户与电视**同时重叠讲话**时能把电视声音从 PCM 中剥离。
- 不根据流式文字提前执行 HA 命令。
- 不增加多用户权限/身份系统。
- 不改变 HA local-first → Qwen fallback 的现有语义。
- 不把 Control Center 变成 speaker 模型调参控制台。

## 2. 已核对的当前真实基线

| 证据 | 当前事实 |
|---|---|
| `audio_session.py::_MicSession` | local session 已有唯一 `session_id`、`tail`、`history`、consumer cursors、`input_finished`、`input_drained`、`aborted`。 |
| `AudioSessionManager.async_push_pcm()` | local PCM 固定 16 kHz / mono / S16LE；每次 payload 必须为完整 20 ms 帧倍数；只有 ready + gate + speech_start 后才接收。 |
| `HANDOFF_BYTES=480000` | 当前 persistent ingress 最多保留约 15 s 的 16 kHz mono S16LE 历史窗口，并由 cursor 防止未读数据被无声淘汰。 |
| `audio_subscription()` / `_iterate_ingress()` | persistent ingress 的数据结构支持 cursor，但 `local_mode` 当前明确只允许一个带 `on_pull` 的 STT consumer；第二个 local subscription 会因 `session.ready` / `on_pull` 约束失败。local STT consumer 首次 pull 发送 STT_READY，自然 drain 到 input tail 才设置 `input_drained=true`。Guard 因此不能直接冒充第二个 local STT consumer。 |
| `async_handle_activity(speech_end)` | 当前只有设备 speech_end 才设置 `input_finished=true`；设备 endpoint 要求 `pcm_samples * 2 == tail`。 |
| `_iterate_ingress()` | local 输入只有在 `input_finished && cursor==tail` 的自然耗尽路径才视作正常 EOF；abort/清理不是正常 STT EOF。 |
| `_finish_session()` | 对 local session 会设置 `aborted=true`；因此不能把现有 stop/finish 直接当作 server normal endpoint。 |
| `__init__.py` | 已有 `TYPE_MIC_CAPTURE_STOP (0x23)` 的 stop sender，可按 session_id + reason 通知 S3 停止当前 MIC capture，无需新增设备消息类型。 |
| S3 `s3_local_turn.c` + HA `transport.py` | local turn 收到 `MIC_CAPTURE_STOP` 后会置 `stop`，随后以 `MIC_SESSION_END(reason=ha_stop)` 收尾；HA 当前把该消息统一交给 `async_end_session()`，而 local `async_end_session()` 会走 `_finish_session()` 并 `aborted=true`/clear。因此 server seal 后的这个既有 stop 回包必须被识别为已封口 session 的迟到收尾，不能继续按当前 abort 路径处理。 |
| `assist_satellite.py::on_gate()/on_activity()` | gate 后当前 HA command timeout 为首轮 5 s、follow-up 6 s；任意 S3 `speech_start` 会取消该 timer 并 arm 17 s local speech timeout。Guard 的 no-target 预算若要抵抗电视误触发，必须独立保留 gate→target 的原 command-start 截止语义。`speech_end` 只更新观察状态，最终仍以 ingress EOF 驱动 STT。 |
| local Pipeline | 当前 local Pipeline 锁定 device-endpoint Sherpa；HA 自己出现 STT VAD 或 STT 在 local ingress 正常 drain 前结束会被视为错误。 |
| `STT_END` | 只有 command_started、无 error、非空最终文本才设置 `valid_stt=true` 并进入现有 local route / Qwen fallback。 |
| 当前诊断 | 已有真实现场证据：电视人声持续时 S3 可正常 ready/上传但长时间没有 speech_end，最终 speech_timeout；电视暂停后相同命令可正常在约 1～2 s 收音后完成。 |
| repo 搜索 | 当前项目尚无 speaker embedding / speaker verification 的生产实现，因此 V1 必须显式新增该能力，不能假设现有 Tivoo 代码已经具备。 |

## 3. 术语与规范化状态

### 3.1 EndpointSource

V1 统一定义本轮输入结束来源：

```text
device
server_target
timeout
cancel
```

语义：

- `device`：现有 S3 `speech_end`。
- `server_target`：Target Speaker Guard 已确认目标用户出现且结束，HA/NAS 主动封口。
- `timeout`：现有时间预算耗尽，未形成合法正常 endpoint。
- `cancel`：superseded、disconnect、unload、no-target 等受控取消，不构成有效 STT 输入完成。

只有 `device` 与 `server_target` 是 **normal EOF source**。

### 3.2 GuardDecision

每次 speaker analysis 只能产生：

```text
target
non_target
uncertain
insufficient_speech
degraded
```

- `target`：当前窗口有足够证据属于 enrollment 的目标用户。
- `non_target`：当前窗口有足够语音，且有足够证据不是目标用户。
- `uncertain`：有语音但身份不可可靠判断，例如混合人声/低 SNR/边界分数。
- `insufficient_speech`：不足以形成可靠 speaker embedding。
- `degraded`：模型、profile、推理或资源状态使本轮 Guard 不再可信。

禁止把 `uncertain` 或 `insufficient_speech` 自动等同于 `non_target`。

### 3.3 GuardState

每个 MIC session 独立维护：

```text
DISABLED
WAIT_TARGET
TARGET_ACTIVE
TARGET_GRACE
TARGET_ENDED
FALLBACK
```

- `DISABLED`：该 ConfigEntry 未启用或 profile 不可用。
- `WAIT_TARGET`：command gate 已打开，尚未确认目标用户。
- `TARGET_ACTIVE`：已通过连续证据确认目标用户。
- `TARGET_GRACE`：目标用户最近证据消失，处于结束确认期。
- `TARGET_ENDED`：满足 server endpoint 条件。
- `FALLBACK`：本轮 Guard 失去可靠性，后续完全交回原 device endpoint / timeout。

### 3.4 SpeakerProfile

V1 在尚未选定 speaker backend 前**不冻结单一 embedding 表示法**。持久化 profile 只冻结最小逻辑字段：

- `schema_version`、稳定 `profile_id`；
- backend / model 标识与可复现 fingerprint；
- backend 自己可验证版本的 speaker profile payload（可以是单向量、多 enrollment 向量或模型原生表示，但不得是原始音频）；
- enrollment 句数与有效语音时长摘要；
- 进入/保持 target 所需的校准参数；
- 创建时间。

合同：

- V1 每个 Tivoo ConfigEntry 最多绑定一个 active target profile。
- profile payload 的内部维度/聚合方式由最终选定 backend 决定，合同层不预设“必须是一条平均归一化 embedding”。
- 若采用 `accept_threshold` / `retain_threshold`，必须满足 `retain_threshold <= accept_threshold`；backend 使用等价滞回参数也可。
- profile 必须绑定 backend/model fingerprint 与 payload 版本；任一不兼容时旧 profile 不得静默继续使用。
- profile 不包含原始录音。

## 4. 合同状态标记

- **HARD BOUNDARY**：不得在实现阶段改变。
- **DECIDED**：当前产品/架构已决定。
- **REUSED**：必须复用现有能力/语义。
- **EMPIRICAL GATE**：语义已锁定，但具体数值必须由真实样本测量后才能冻结。
- **FAIL-OPEN**：失败时必须退回当前稳定链，不能阻断语音功能。
- **OUT OF SCOPE**：V1 不允许实现。

## 5. 项目级合同矩阵

### 5.1 范围与架构

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C01 | **S3 固件零变更** | V1 不修改 ESP32-S3 源码、模型、分区、AFE、WakeNet、VAD、音频播放、GPIO 或 wire protocol。 | HARD BOUNDARY |
| TSG-C02 | **现有 SR AFE 保持** | 不引入 FD AFE；不得用“改善 speaker verification”为理由调整当前 SR/AEC/播放调度。 | HARD BOUNDARY |
| TSG-C03 | **Guard 只在 HA/NAS 侧** | speaker profile、推理、状态机、server endpoint 均在 HA/NAS 完成。 | DECIDED |
| TSG-C04 | **Guard 是旁路增强层** | PCM 主数据面继续按当前 ingress 接收；Guard 不成为 STT_READY 或开始接收 PCM 的前置依赖。 | HARD BOUNDARY |
| TSG-C05 | **最终 ASR 不变** | 最终文本仍来自当前 Sherpa Paraformer Device Endpoint；Guard 不生成 transcript。 | REUSED |
| TSG-C06 | **后半路由不变** | Sherpa 最终文本之后仍是现有 sentence/local intent → 未命中 Qwen text；Guard 不参与 intent 决策。 | HARD BOUNDARY |
| TSG-C07 | **仅 local_mode 生效** | V1 只作用于 Tivoo 本地 wake/follow-up 的 local MIC session；不得影响旧 idle_vad/diagnostic/其它音频路径。 | DECIDED |
| TSG-C08 | **一个 active session 一个 Guard owner** | Guard 生命周期严格绑定当前 MIC session_id；新 session supersede 后旧 Guard callback 不得影响新轮。 | HARD BOUNDARY |

### 5.2 Speaker profile 与身份

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C09 | **V1 单目标用户** | 一个 ConfigEntry 同时只认一个 active target profile；不实现多 speaker 权限路由。 | DECIDED |
| TSG-C10 | **必须显式 enrollment** | 不从普通日常对话、电视声、历史 transcript 或随机命令自动学习目标用户。 | HARD BOUNDARY |
| TSG-C11 | **禁止在线自更新 profile** | V1 运行中不得因某轮高分就修改 enrollment profile payload；重新 enrollment 必须是显式动作。 | HARD BOUNDARY |
| TSG-C12 | **模型/profile 强绑定** | backend/model fingerprint、profile payload 版本或 backend 自身兼容性校验任一不通过时 profile 无效，Guard 进入 disabled/fallback。 | HARD BOUNDARY |
| TSG-C13 | **profile 缺失不阻塞语音** | 没有 profile 时功能等价当前基线，不等待、不报 STT 错、不禁止唤醒。 | FAIL-OPEN |
| TSG-C14 | **profile 本地保存** | speaker profile 只保存在本地 HA/NAS 持久化范围，不上传云端；具体文件/存储结构留给实现，不在合同层绑定。 | HARD BOUNDARY |
| TSG-C15 | **原始 enrollment 音频默认不持久化** | enrollment 生成 profile 后默认删除临时原始音频；若后续需要保留校准样本，必须另行显式设计。 | HARD BOUNDARY |
| TSG-C16 | **模型替换需重新核销 profile** | backend/model 变化后必须重新通过兼容性与校准检查；不能静默沿用旧 profile/阈值并宣称兼容。 | HARD BOUNDARY |

### 5.3 Speaker backend 与阈值

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C17 | **本地推理接口固定，部署形态不预绑** | backend 可来自 sherpa-onnx 现有技术栈、独立本地 worker 或 HA 可安全调用的本地 provider；对 HA 只要求暴露有界、可取消/超时的 target similarity/decision 能力，不强制某一种 embedding API。 | DECIDED |
| TSG-C18 | **禁止云端 speaker verification** | V1 不把命令 PCM 或 speaker profile/特征发给外部云服务做身份判断。 | HARD BOUNDARY |
| TSG-C19 | **运行输入格式复用现有 PCM** | speaker backend 接收与 HA ingress 同源的 16 kHz mono S16LE S3 SR-AFE 输出，不另取 raw microphone 通道。 | HARD BOUNDARY |
| TSG-C20 | **阈值不得拍脑袋写死** | `accept_threshold` / `retain_threshold` 或 backend 的等价判定参数必须由实际 Tivoo/S3 PCM 样本测量锁定。 | EMPIRICAL GATE |
| TSG-C21 | **阈值优先压低 false accept** | 校准选择优先避免电视/其他人被判为 target；目标用户低置信度允许回退原链，不用冒险强判。 | DECIDED |
| TSG-C22 | **必须有 hysteresis** | 进入 target 与维持 target 使用不同门槛或等价的滞回机制，禁止单阈值来回抖动直接驱动 endpoint。 | HARD BOUNDARY |
| TSG-C23 | **单窗口不得决定终态** | 至少需要连续/聚合证据才能进入 TARGET_ACTIVE 或 TARGET_ENDED；单个异常 score 不得封口。 | HARD BOUNDARY |
| TSG-C24 | **重叠人声允许 uncertain** | 目标用户与电视同时讲话而模型不能可靠区分时必须输出 uncertain/fallback，不得虚构 speaker separation 已成功。 | HARD BOUNDARY |

### 5.4 PCM 观察与资源边界

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C25 | **RX 路径禁止阻塞推理** | `async_push_pcm()`/transport RX 只做有界投递或状态更新；不得同步执行 speaker model。Guard 观察必须走非拥有型 side tap/observer seam，不能把当前 local `audio_subscription()` 当第二个 STT consumer。 | HARD BOUNDARY |
| TSG-C26 | **分析队列有界** | Guard 的 PCM/feature queue 必须有固定上限；推理落后时不得无限堆积。 | HARD BOUNDARY |
| TSG-C27 | **实时性优先于补算旧窗口** | Guard backlog 超过实时预算时应丢弃过旧分析任务并进入 degraded/fallback，不能数秒后补算旧 speaker 窗口再触发 endpoint。 | FAIL-OPEN |
| TSG-C28 | **不复制整轮 15 s PCM** | Guard 自己不得再保留一份完整 HANDOFF window；若 backend 需要额外 raw PCM ring，只允许覆盖当前 speaker window、必要 pre-roll 与少量步进余量。具体字节预算由最终 window/backend 决定，不在合同层虚构“2 s”硬值。 | HARD BOUNDARY |
| TSG-C29 | **保留现有 ingress / STT owner** | 全量短期 PCM 历史仍由当前 AudioSessionManager/history 管理；local STT consumer 继续是 STT_READY、正常 drain 与 `input_drained` 的唯一 owner。Guard 不建立第二套长期数据面，也不得改变这些 lifecycle 标志。 | REUSED |
| TSG-C30 | **offset 使用 ingress 字节坐标** | first/last target、logical start/end 必须使用当前 session 的 ingress byte offset；不得用 wall clock 猜 offset。 | HARD BOUNDARY |
| TSG-C31 | **offset 至少 sample 对齐** | 所有逻辑裁剪点必须是偶数字节；实现优先对齐现有 20 ms / 640-byte frame 边界。 | DECIDED |
| TSG-C32 | **Guard 只观察 prompt 后的新鲜命令 PCM** | 沿用当前 prompt 后 start offset；不得把 wake-word 尾巴或旧 session PCM 当 enrollment/target evidence。 | REUSED |

### 5.5 STT 前置 holdback 与可选首部裁剪

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C33 | **Pipeline/consumer 可立即建立** | local STT Pipeline 仍可按现有时序启动并触发 STT_READY；Guard 不允许先跑完整 speaker verification 再建立 Pipeline。 | HARD BOUNDARY |
| TSG-C34 | **首部裁剪是可选增强，不是 server endpoint 前置条件** | 若真实 A/B 证明 target 前电视对白会明显污染 STT，可在 HA 内部短暂 holdback 首批 PCM 后做 leading trim；若收益不足或引入固定等待，V1 允许只实现可靠的 server logical-end。无论是否启用首裁剪，ingress 都必须继续正常接收。 | DECIDED |
| TSG-C35 | **启用 holdback 时不得变成固定等待** | 仅在启用 leading trim 时适用；一旦 device endpoint 到达、Guard fallback，或 target 已确认，必须立即释放相应音频，禁止每轮固定等待一个完整 speaker window。 | HARD BOUNDARY |
| TSG-C36 | **device endpoint 优先保底** | 如果 S3 在 target 尚未确认前已正常 speech_end，则立即按原 start→device tail 全量送 Sherpa，不因 Guard 未完成而延迟或丢弃该轮。 | HARD BOUNDARY |
| TSG-C37 | **首部只裁一次** | 若启用 leading trim，只有在尚未向 Sherpa 发出任何命令 PCM、且 target 已可信确认时，才允许把逻辑 STT start 推进到 first_target-pre_roll。 | HARD BOUNDARY |
| TSG-C38 | **一旦已向 STT 发出 PCM 不回滚** | 不允许 rewind Sherpa、重复发送已消费 PCM 或中途重开 STT 来实现首部裁剪。 | HARD BOUNDARY |
| TSG-C39 | **leading trim 必须保留 pre-roll** | 若启用 leading trim，first_target 前必须保留少量 pre-roll，防止 speaker 检测窗口导致首音素被切；精确时长由实机语料锁定。 | EMPIRICAL GATE |
| TSG-C40 | **命令内部禁止按 speaker score 剪洞** | first_target 与 logical end 之间保持连续 PCM；non_target/uncertain 窗口不能在中间删除音频。 | HARD BOUNDARY |

### 5.6 Target Speaker 状态机

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C41 | **gate 打开进入 WAIT_TARGET** | local command gate 有效后创建/启用本轮 Guard；未启用 profile 时保持 DISABLED。 | DECIDED |
| TSG-C42 | **S3 speech_start 不等于 target** | speech_start 只证明环境中存在 S3 判定的人声，不得直接把 `command_started` 等价为目标用户身份成立。 | HARD BOUNDARY |
| TSG-C43 | **TARGET_ACTIVE 只由 speaker 证据建立** | 必须有连续可信 target decisions；具体窗口长度/步进/连续数在校准阶段锁定。 | EMPIRICAL GATE |
| TSG-C44 | **target start 记录最早可信 offset** | first_target_offset 应对应首个稳定 target run 的最早可支持音频边界，而不是简单使用“模型返回结果的当前时刻”。 | HARD BOUNDARY |
| TSG-C45 | **TARGET_GRACE 允许自然短停顿** | target 暂时消失时先进入 grace；不得一出现一个低分/静音窗口就 server endpoint。 | HARD BOUNDARY |
| TSG-C46 | **target end 基于最后可信活动** | last_target_offset 取最后可信 target activity 的音频边界；server endpoint 的逻辑尾部从该位置加有限 tail。 | HARD BOUNDARY |
| TSG-C47 | **只有已见 target 才能 server endpoint** | 本轮从未进入 TARGET_ACTIVE 时，Guard 绝不能产生正常 `server_target` EOF。 | HARD BOUNDARY |
| TSG-C48 | **TARGET_ENDED 需连续缺失证据** | 目标用户最后可信活动后需经过 grace + 多次一致的非 target/无 target 证据；产品目标为约 0.6～1.0 s 级，精确值实测锁定。 | EMPIRICAL GATE |
| TSG-C49 | **uncertain 不触发强制结束** | 如果 overlap/噪声使结果持续 uncertain，Guard 退回 device endpoint/timeout，而不是为了快而硬截断。 | FAIL-OPEN |
| TSG-C50 | **每轮状态完全重置** | 新 wake、new follow-up session 均从 WAIT_TARGET/DISABLED 开始；不得继承上一轮 TARGET_ACTIVE/score history。 | HARD BOUNDARY |

### 5.7 no-target 语义

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C51 | **no-target 是受控无命令终态** | 电视单独讲话且 Guard 有充分 non_target 证据时，可提前结束本轮为 `no_target_speaker`；不进入 Sherpa/local intent/Qwen。 | DECIDED |
| TSG-C52 | **no-target 不是 STT error** | 用户可观测结果应是“本轮没有可信目标命令/取消”，不是 Pipeline/STT failure。 | HARD BOUNDARY |
| TSG-C53 | **uncertain 不能冒充 no-target** | 如果只有低置信度/混合语音，不能提前 no-target；保持现有 timeout 作为安全回退。 | HARD BOUNDARY |
| TSG-C54 | **no-target deadline 独立保留现有 gate→command 预算** | 以 command gate 为起点，当前基线首轮最多 5 s、follow-up 最多 6 s 等待可信 target；电视触发的 `speech_start` 不得取消这条 Guard deadline。实现应复用同一组生命周期常量/语义，不再复制一套更长 magic number。 | HARD BOUNDARY |
| TSG-C55 | **device endpoint 抢先则保留原行为** | WAIT_TARGET 中若 S3 正常 speech_end 先发生，立即按现有 STT 路径处理，不因为没有 target confirmation 就丢弃这一轮。 | HARD BOUNDARY |
| TSG-C56 | **no-target 通过现有 MIC_CAPTURE_STOP 收尾设备** | 复用 0x23 定向停止匹配 session；不新增 S3 消息。 | REUSED |

### 5.8 Server Target Endpoint 与 ingress 生命周期

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C57 | **两种 normal endpoint** | `device` 与 `server_target` 都必须最终表现为 local consumer 的正常 EOF；不得让 Sherpa 看到异常取消来模拟 endpoint。 | HARD BOUNDARY |
| TSG-C58 | **server endpoint 不能调用现有 abort finish 语义** | 不能直接复用会设置 `aborted=true`、clear history 的 `_finish_session()` 作为正常 server endpoint。 | HARD BOUNDARY |
| TSG-C59 | **server endpoint 原子封口** | 在当前 active session 上原子记录 endpoint source、logical_end_offset、input_finished，并唤醒 consumer。 | DECIDED |
| TSG-C60 | **logical_end 可早于物理 tail** | 为裁掉 target 之后已收到的环境对白，server endpoint 允许把 STT logical end 设为 `<= current tail` 的已保留 offset。 | DECIDED |
| TSG-C61 | **consumer 只 drain 到 logical end** | server endpoint 后 Sherpa view 必须自然消费到 logical_end_offset 后 EOF；不得要求 consumer 继续吃到之后丢弃的物理 tail。 | HARD BOUNDARY |
| TSG-C62 | **input_drained 的含义扩展为 logical drain** | 对 server endpoint，只有匹配 consumer 自然耗尽到 logical end 才设置 local input drained；收到 server endpoint 本身不算 drained。 | HARD BOUNDARY |
| TSG-C63 | **STT_END 合法性跟随 normal logical EOF** | local Pipeline 的“STT 提前结束”保护要认可 server_target logical drain；其它提前 STT_END 仍是错误。 | HARD BOUNDARY |
| TSG-C64 | **first valid normal endpoint wins** | device/server_target 竞争时只允许一个终态；后到 normal endpoint 只能作为 stale/idempotent 事件处理。 | HARD BOUNDARY |
| TSG-C65 | **device endpoint 语义不改变** | device speech_end 的 `pcm_samples * 2 == physical tail` 校验继续保留；V1 不放宽现有设备 endpoint 合同。 | REUSED |
| TSG-C66 | **server endpoint 后复用现有 stop，且 seal 必须先成立** | 先完成 HA server seal，再发送现有 `MIC_CAPTURE_STOP 0x23`。真实 S3 local turn 随后会以 `MIC_SESSION_END(reason=ha_stop)` 收尾；这个回包对已 sealed session 只能作为迟到设备收尾/ack 处理，不能再进入现有 local `_finish_session()` 的 abort/clear 语义。stop 通知失败也不撤销已经合法形成的 HA EOF。 | REUSED |
| TSG-C67 | **server seal 后迟到 PCM 不得反杀正常 STT** | 同一已封口 session 后到的 MIC_PCM 必须丢弃/记 stale，不得走当前 `invalid_local_pcm -> abort/clear` 把正在 drain 的 Sherpa 变成失败。 | HARD BOUNDARY |
| TSG-C68 | **server seal 后迟到设备终态幂等** | 后到 `speech_end` 不得拿 server logical end 做原 device-tail 校验；后到 `MIC_SESSION_END`（包括 stop 导致的 `ha_stop`）也不得 abort/clear。两者都只能作为已 sealed session 的迟到设备终态忽略/记录，且不得改写 endpoint_source。 | HARD BOUNDARY |
| TSG-C69 | **server endpoint 不提前释放 session owner** | 在 Sherpa consumer 正常 drain、Pipeline 完成其 STT 交接前，session 生命周期仍由现有 turn owner 管理。 | HARD BOUNDARY |
| TSG-C70 | **timeout 仍是最后保险** | 如果 Guard fallback/uncertain 且设备也不 endpoint，现有 local speech timeout 继续负责有界收口。 | REUSED |

### 5.9 尾部裁剪

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C71 | **server logical end = last_target + tail** | server endpoint 不直接切在 speaker score 最后一个 sample；必须保留有限 tail，防止尾音被截。 | HARD BOUNDARY |
| TSG-C72 | **tail 时长实测锁定** | tail 应以真实中文短命令、轻声、远距离样本校准；不得仅凭模型窗口长度决定。 | EMPIRICAL GATE |
| TSG-C73 | **不越过当前已接收 tail** | logical_end_offset 必须 `<= current physical tail`；不能等待未来 PCM 才使当前 endpoint 生效。 | HARD BOUNDARY |
| TSG-C74 | **logical start < logical end** | 裁剪后必须仍有有效、非空、sample/frame 对齐的 STT PCM；否则本轮回退原 device path 或受控取消，不制造空 STT。 | HARD BOUNDARY |

### 5.10 Sherpa / HA 路由语义

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C75 | **Sherpa provider contract 不变** | 仍要求 device-endpoint provider、无 HA external VAD、无 transcript streaming；V1 不放宽 `local_pipeline.py` 的 provider 类型。 | HARD BOUNDARY |
| TSG-C76 | **Guard 不产生文本事实** | speaker score、target state 不能直接构造用户 transcript、intent、entity 或 Qwen prompt。 | HARD BOUNDARY |
| TSG-C77 | **valid_stt 规则不变** | 仍需 command 有效、STT 无 error、最终 text 非空才置 `valid_stt=true`。 | REUSED |
| TSG-C78 | **local-first 不变** | 有效 transcript 仍先 sentence/local intent；仅未命中才进入 Qwen text。 | REUSED |
| TSG-C79 | **不改变 Qwen 会话/播放/follow-up owner** | Target Speaker Guard 只影响输入边界，不接管 Qwen socket、playback_id、display generation 或 follow-up 授权。 | HARD BOUNDARY |
| TSG-C80 | **device endpoint 下必须可完全退化为旧行为** | profile 开启后，在普通安静且 S3 正常 endpoint 的场景，最终 PCM/文本/路由应与旧链语义等价。 | HARD BOUNDARY |

### 5.11 失败与降级

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C81 | **模型加载失败 fail-open** | Guard 禁用，本轮继续原 S3 endpoint + timeout；不得阻止 STT_READY。 | FAIL-OPEN |
| TSG-C82 | **profile 无效 fail-open** | schema/backend/model fingerprint/profile payload compatibility/calibration 参数缺失或错误时 Guard 禁用，不尝试猜默认阈值。 | FAIL-OPEN |
| TSG-C83 | **单次推理异常使本轮 fallback** | 不能在同一轮不断重试卡住音频；记录一次原因后交回原链。 | FAIL-OPEN |
| TSG-C84 | **推理过载使本轮 fallback** | 队列持续落后或实时预算无法满足时停止本轮 server endpoint 决策，禁止用过时 score。 | FAIL-OPEN |
| TSG-C85 | **服务端 endpoint stop-send 失败不破坏 HA EOF** | S3 stop 通知失败只记 degraded；HA 已封口并正常 drain 的 STT 继续完成，迟到 PCM 按 sealed 规则丢弃。 | HARD BOUNDARY |
| TSG-C86 | **disconnect/unload 仍按现有取消语义** | 连接断开、HA unload、turn superseded 不转换为 server_target EOF；仍走 cancel/abort/join。 | REUSED |
| TSG-C87 | **stale Guard callback 必须无副作用** | session_id/turn generation 不再 current 时，任何推理结果、timer、endpoint callback 都只能丢弃。 | HARD BOUNDARY |
| TSG-C88 | **Guard 失败不得触发 Qwen** | Guard degraded/no-target 本身不是用户文本，绝不能因此构造 fallback Qwen 请求。 | HARD BOUNDARY |

### 5.12 实时性能与资源

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C89 | **HA event loop 不跑重推理** | speaker inference 必须在 worker/executor/本地异步 provider 中运行，不能同步占用 HA 主事件循环。 | HARD BOUNDARY |
| TSG-C90 | **分析窗口约 0.8～1.2 s** | 具体 window 通过目标用户/电视样本校准，不能超出设计范围而不回写规格。 | EMPIRICAL GATE |
| TSG-C91 | **分析步进约 0.2～0.3 s** | 具体 step 通过 CPU 与 endpoint 延迟实测锁定。 | EMPIRICAL GATE |
| TSG-C92 | **推理必须跟得上实时 step** | 所选模型/设备上的持续 inference p95 必须低于选定 step 或有足够余量；达不到则该 backend 不可用于 V1 server endpoint。 | EMPIRICAL GATE |
| TSG-C93 | **安静正常链新增 endpoint 延迟接近 0** | device speech_end 到 Sherpa EOF 不应被 Guard 固定等待；验收目标新增调度延迟不超过 100 ms 级。 | HARD ACCEPTANCE |
| TSG-C94 | **复杂人声 server endpoint 目标** | 在已校准且 target 可可靠识别的电视持续讲话场景，目标用户结束到 server endpoint 的 p95 目标不高于约 1.2 s。 | EMPIRICAL GATE |
| TSG-C95 | **禁止无限任务积压** | 每 session inference task 数、PCM ring、timer 都必须有界；turn 结束后可 join/取消。 | HARD BOUNDARY |
| TSG-C96 | **不提高 S3 网络上传频率** | V1 复用现有 PCM 帧与 telemetry，不要求 S3 增加采样率、上报率或额外 raw channel。 | HARD BOUNDARY |

### 5.13 Enrollment 与校准

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C97 | **enrollment 必须来自目标用户本人明确录入** | 不允许把 Qwen/STT 猜测出的“当前是谁”作为 enrollment 来源。 | HARD BOUNDARY |
| TSG-C98 | **优先使用同一 Tivoo/S3 SR-AFE 链采样** | enrollment/calibration 应尽量经过实际双麦、当前 SR AFE 与真实摆位，避免用手机/电脑干净麦克风得出的阈值直接套生产。 | DECIDED |
| TSG-C99 | **enrollment 至少多句而非单句** | 必须覆盖多个发音内容和正常使用音量/距离；具体最小句数/总时长在模型选型实验中锁定。 | EMPIRICAL GATE |
| TSG-C100 | **正样本必须覆盖实际距离变化** | 至少包含常用近/中距离，避免 profile 只对 enrollment 固定位置有效。 | EMPIRICAL GATE |
| TSG-C101 | **负样本必须包含真实电视对白** | 阈值校准必须使用当前主要故障源：实际电视位置、常用音量的人声节目；有条件再加入其他真人负样本。 | HARD ACCEPTANCE |
| TSG-C102 | **身份判定参数由同一 backend 同一 PCM 链得到** | accept/retain threshold 或 backend 的等价校准参数必须来自当前模型与实际 S3 PCM 链；不允许从网上示例或其他设备直接复制。 | HARD BOUNDARY |
| TSG-C103 | **校准失败则不启用 server endpoint** | 如果目标与电视分数没有可接受分离区间，V1 必须保持 disabled/fallback，而不是降低阈值硬上线。 | FAIL-OPEN |
| TSG-C104 | **profile 写入原子化** | 新 enrollment 成功前旧有效 profile 保持；生成失败不得留下半个 profile。 | HARD BOUNDARY |

### 5.14 可观测性与隐私

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TSG-C105 | **Control Center 记录 endpoint_source** | 每轮至少可区分 `device/server_target/timeout/cancel`。 | DECIDED |
| TSG-C106 | **记录 target 里程碑** | 可观测 first_target、last_target、server endpoint/no-target/fallback 的相对时间；与当前 turn_id/session_id 关联。 | DECIDED |
| TSG-C107 | **记录判定摘要而非完整 speaker 特征** | 可记录 score 的 min/max/last 或判定摘要用于调试；不得把完整 embedding/profile payload/模型特征写入普通日志。 | HARD BOUNDARY |
| TSG-C108 | **不长期保存命令 PCM** | Control Center/Guard 默认不落盘 MIC 音频；测试录音必须是显式诊断行为并有单独范围。 | HARD BOUNDARY |
| TSG-C109 | **记录 server endpoint 节省时间** | 若存在可比较的原 timeout/deadline，可记录从 server endpoint 到原 deadline 的节省量；不能虚构“本来设备一定会在何时 endpoint”。 | DECIDED |
| TSG-C110 | **降级原因可见但不刷屏** | model/profile/overload/inference failure 记录一次结构化状态；禁止每 200 ms 打 warning。 | HARD BOUNDARY |
| TSG-C111 | **观察层不成为 Guard owner** | Control Center 只展示事件；不能从前端 websocket 直接驱动 endpoint 或 speaker state。 | HARD BOUNDARY |

## 6. 参数冻结规则

以下参数**本矩阵不填虚构固定值**，但后续实现前必须通过同一套真实 S3 PCM 样本冻结：

| 参数 | 允许范围/约束 | 锁定依据 |
|---|---|---|
| speaker backend/model | 必须能在 NAS 实时运行并稳定输出 target similarity/decision | 实际 NAS benchmark + 目标/电视分离度 |
| analysis_window_ms | 800～1200 ms | speaker 稳定性与端点延迟 |
| analysis_step_ms | 200～300 ms | CPU 与实时性 |
| accept/retain 参数 | 无通用默认值；若 backend 使用双阈值则 `retain_threshold <= accept_threshold` | 目标正样本 vs 电视/他人负样本 + hysteresis 实测 |
| target_enter_confirm | 不允许单窗口 | false accept/false reject A/B |
| target_end_grace_ms | 产品目标约 600～1000 ms | 中文自然停顿 + 电视持续声 |
| pre_roll_ms | 仅启用 leading trim 时需要；小量、保护首音素 | 真实命令首字完整率 |
| tail_ms | 小量、保护尾音素 | 真实命令尾字完整率 |
| no_target_deadline | 当前基线 gate 后首轮 5 s / follow-up 6 s；不得被 non-target `speech_start` 取消 | 复用现有 command-start 生命周期 |

这些参数冻结后必须写入后续实现/验收文档；不能散落成无来源 magic number。

## 7. 必须保留的事件时序

### 7.1 正常 device endpoint

```text
local wake/follow-up
-> prompt / command gate
-> Pipeline opens local audio subscription
-> first pull -> STT_READY
-> S3 speech_start
-> PCM ingress + Guard side analysis
-> S3 speech_end
-> DEVICE endpoint seals physical tail
-> if leading holdback is enabled, release/finalize it immediately
-> consumer drains normal EOF
-> Sherpa STT_END
-> existing local-first / Qwen fallback
```

该路径不得因为 Guard 增加固定 speaker-confirmation 等待。

### 7.2 电视持续人声 + 目标用户命令

```text
gate
-> S3 sees speech and uploads PCM
-> Guard: non-target / uncertain
-> target user appears
-> stable target evidence -> TARGET_ACTIVE
-> optional leading trim with pre-roll
-> target user finishes
-> TV continues, S3 stays speech
-> Guard grace expires with stable no-target evidence
-> SERVER_TARGET endpoint atomically seals logical_end
-> existing MIC_CAPTURE_STOP tells S3 to stop this session
-> late same-session PCM is ignored as sealed stale
-> S3 may answer MIC_SESSION_END(reason=ha_stop); HA treats it as sealed-session terminal ack, not abort
-> Sherpa consumer drains to logical_end
-> normal STT_END
-> existing local-first / Qwen fallback
```

### 7.3 只有电视，没有目标用户

```text
gate
-> S3 speech_start caused by TV
-> Guard repeatedly sees confident non-target
-> no target ever established
-> within gate budget (wake 5 s / follow-up 6 s) -> no_target_speaker
-> controlled cancel + existing MIC_CAPTURE_STOP
-> no Sherpa final intent / no Qwen request
```

如果身份一直 uncertain，则不得强判 no-target；回退现有 timeout。

### 7.4 Guard 失效

```text
model/profile/inference/CPU problem
-> GuardState=FALLBACK
-> if leading holdback is enabled, release it from original start
-> disable server/no-target decisions for this turn
-> existing S3 speech_end + timeout path continues
```

## 8. 竞态与幂等合同

| 场景 | 必须结果 |
|---|---|
| device speech_end 与 server target endpoint 同时发生 | 第一个成功 CAS/原子封口者成为 endpoint_source；另一个 stale no-op。 |
| server endpoint 后仍收到若干 MIC_PCM | 不追加到 logical STT view；不 abort/clear 当前正常 drain。 |
| server endpoint 后收到设备 speech_end | 记录迟到 device endpoint，可忽略；不得改写 endpoint_source。 |
| server endpoint 发出 MIC_CAPTURE_STOP 后收到 `MIC_SESSION_END(reason=ha_stop)` | 视为 sealed session 的预期设备收尾/ack；不得调用会 abort/clear 的 local finish 路径，不得改写 endpoint_source。 |
| device endpoint 后 Guard 推理才返回 target_end | Guard callback stale；不得再发 MIC_CAPTURE_STOP 或改 logical end。 |
| no-target cancel 后 target score 迟到 | stale；不得复活 session。 |
| follow-up 新 session 到达时旧 Guard 仍有 worker | 旧 worker 取消/join 或结果按 session_id 丢弃；不影响新 session。 |
| unload/disconnect 与 inference 同时发生 | unload/disconnect 的现有取消 owner 优先；不得转换成 normal server EOF。 |
| server endpoint 的 MIC_CAPTURE_STOP 发送失败 | HA logical EOF 仍有效；继续丢弃 sealed 后 PCM，并记录 degraded。 |

## 9. 验收矩阵

### 9.1 功能场景

| ID | 场景 | 输入条件 | 期望 endpoint/结果 |
|---|---|---|---|
| TSG-A01 | 安静短命令 | 目标用户单独讲话，S3 正常 speech_end | `device`；文本/本地路由与基线等价；无固定新增等待。 |
| TSG-A02 | 电视先讲话后用户命令 | TV 持续，目标用户随后讲话并结束，S3 不 endpoint | 目标用户确认后可首部裁剪；最终 `server_target` 正常 Sherpa EOF。 |
| TSG-A03 | 用户命令后电视继续 | 目标用户说完，TV 继续，S3 VAD 持续 speech | 约 0.6～1.0 s 级 target grace 后 `server_target`，不等 15～17 s。 |
| TSG-A04 | 只有电视 | TV 为连续人声，目标用户未讲话，negative score 清晰 | gate 后首轮 5 s / follow-up 6 s 预算内受控 `no_target_speaker`；TV 的 `speech_start` 不延长该预算；不进 Qwen。 |
| TSG-A05 | 只有电视但 speaker score uncertain | overlap/噪声导致无法可靠判别 | 不强制 no-target；回退原 device/timeout。 |
| TSG-A06 | target 与 TV 高度重叠 | 目标用户和 TV 同时讲话，模型不稳定 | 允许 uncertain/fallback；不得声称 V1 完成分离。 |
| TSG-A07 | 用户短暂停顿 | target 中间有短于 grace 的自然停顿 | 不得提前 server endpoint；整句保持连续。 |
| TSG-A08 | target 结束后短暂环境静音 | S3 正常 endpoint 更早到达 | device endpoint 优先，不额外等 Guard。 |
| TSG-A09 | Guard backend 不可用 | model load fail | 完整回退基线，可正常 device endpoint/STT。 |
| TSG-A10 | profile 缺失/模型版本不匹配 | 无有效 profile | Guard disabled；不影响当前语音链。 |
| TSG-A11 | follow-up | 上轮正常续聊，新 MIC session | 新 Guard 状态独立重置；同 profile 可复用，旧 score 不继承。 |
| TSG-A12 | 新 wake supersede | 旧 turn 未结束又来新合法 wake | 旧 Guard 失效，新 session 成为唯一 owner。 |

### 9.2 Endpoint / ingress 场景

| ID | 场景 | 必须断言 |
|---|---|---|
| TSG-A13 | server endpoint 正常 drain | `input_finished=true`；consumer 到 logical_end 自然 EOF；`input_drained=true`；无 STT pipeline error。 |
| TSG-A14 | server endpoint 后 late PCM | late PCM 被忽略，Sherpa 已发出的/待发的 logical audio 不被 clear。 |
| TSG-A15 | server endpoint 后 late device terminal | late `speech_end` 与 stop 触发的 `MIC_SESSION_END(ha_stop)` 都幂等收口；不改 endpoint_source，不做 invalid_local_endpoint，不 abort/clear 正在 drain 的 STT。 |
| TSG-A16 | device/server race | endpoint exactly-once。 |
| TSG-A17 | device endpoint 在 target confirm 前到达 | 立即 flush 原始命令区间并按旧 STT 处理，不丢该轮。 |
| TSG-A18 | stop sender 失败 | HA normal EOF 仍完成；状态标 degraded；无无限 PCM 增长。 |
| TSG-A19 | logical tail 裁剪 | Sherpa 只看到 logical_end 前数据，物理 tail 后段不进入 STT。 |
| TSG-A20 | leading trim（若启用） | 只在任何 PCM 尚未 yield 给 Sherpa 前推进 start；不得重复或 rewind。若 V1 经 A/B 决定不启用 leading trim，本项不作为 server endpoint 放行阻塞项。 |

### 9.3 路由非回归

| ID | 场景 | 必须断言 |
|---|---|---|
| TSG-A21 | HA 本地命中 | Guard 只改变 PCM 边界；local sentence/intent 仍按现有结果执行。 |
| TSG-A22 | HA 本地未命中 | 同一 Sherpa final transcript 按现有路径交 Qwen text；Guard 不改 prompt。 |
| TSG-A23 | empty STT | 仍按当前 empty/failed 语义收口，不因 target_seen 强行视为有效命令。 |
| TSG-A24 | Qwen/follow-up | socket、playback_id、问号续聊条件、物理 completed 规则均保持现有合同。 |

### 9.4 性能与资源

| ID | 场景 | 必须断言 |
|---|---|---|
| TSG-A25 | 安静 baseline A/B | Guard enabled 与 disabled 的 device-endpoint 总体延迟差异不出现固定 0.8～1.2 s 台阶；新增 endpoint 调度目标 <=100 ms 级。 |
| TSG-A26 | TV 持续 A/B | baseline 会长时间 speech；Guard 成功条件下 target end→server endpoint p95 目标 <=约1.2 s。 |
| TSG-A27 | speaker inference benchmark | NAS 持续推理 p95 能跟上选定 step；无逐窗任务堆积。 |
| TSG-A28 | 长时间 TV 无用户 | PCM/worker/task 内存保持有界，无 15 s 之外额外 full-copy。 |
| TSG-A29 | unload/supersede stress | 所有 Guard worker/timer 可清理，无 task leak/stale endpoint。 |

### 9.5 Speaker 校准

| ID | 场景 | 必须断言 |
|---|---|---|
| TSG-A30 | 目标正样本 | 实际 Tivoo/S3 链、不同正常距离下 score 分布可测。 |
| TSG-A31 | TV 负样本 | 实际电视常用人声节目与音量下 score 分布可测。 |
| TSG-A32 | 阈值分离度 | 存在能满足 false-accept 优先策略的可用区间；否则 TSG-C103 生效，不上线 server endpoint。 |
| TSG-A33 | 模型/profile 重启 | HA/NAS 重启后 model fingerprint、profile 与阈值一致，不能静默漂移。 |

## 10. 测试层级合同

后续执行计划必须把测试拆成至少四层：

1. **纯状态机单测**
   - target/non-target/uncertain 序列；
   - enter/grace/end hysteresis；
   - no-target；
   - fallback；
   - stale callback。

2. **AudioSessionManager / guarded stream 单测**
   - server logical end；
   - optional logical start/leading trim（若启用）；
   - normal drain；
   - late PCM；
   - endpoint race；
   - stop-send failure 与 stop 后 `MIC_SESSION_END(ha_stop)`；
   - no abort/clear regression。

3. **HA Pipeline 集成测试**
   - device endpoint；
   - server_target endpoint；
   - Sherpa normal STT_END；
   - local-first/Qwen fallback；
   - follow-up/new session ownership。

4. **NAS + 实际 S3/电视验收**
   - 真实 target enrollment；
   - 真实电视对白负样本；
   - CPU/延迟；
   - 电视持续说话下 endpoint；
   - 安静环境非回归。

模拟 speaker score 可以证明状态机；**不能替代真实 speaker model + 真实电视声的最终验收**。

## 11. 不得预写为既有能力的内容

| 项目 | 当前事实 | 后续允许 | 禁止 |
|---|---|---|---|
| speaker verification backend | repo 目前没有生产实现 | 选一个可在 NAS 实时运行的本地 backend，并记录模型版本/fingerprint | 写成“现有 Tivoo 已支持 speaker ID” |
| similarity threshold | 当前无实测 | 用实际 S3 PCM 正/负样本校准 | 复制网上阈值/模型示例阈值 |
| server normal endpoint API | 当前 AudioSessionManager 只有 device endpoint 与 abort/stop | 新增内部 normal-seal 语义并测试 | 直接拿 `async_stop_session()` 冒充正常 EOF |
| logical_end_offset | 当前只有 physical `tail` | 为 server endpoint 增加独立 logical boundary | 修改/伪造物理 tail 来骗现有校验 |
| no-target clean terminal | 当前 speech timeout/abort 会进入失败路径 | 新增受控 no-command 生命周期 | 把 no-target 伪装成空 transcript 或 Qwen 输入 |
| overlap separation | V1 不具备 | 未来另做 TS-VAD/TSE/target-speaker ASR | 将 speaker verification 说成已把电视声音分离 |

## 12. V1 放行门禁

只有下面条件全部满足，后续实现才可视为 V1 可部署：

- 有明确、可复现的本地 speaker backend 和 model fingerprint。
- enrollment profile 从实际 Tivoo/S3 SR-AFE 链生成或至少经同链校准。
- 目标用户与真实电视对白存在可用 similarity 分离区间。
- server endpoint 能在不调用 abort/clear 的情况下产生 Sherpa 正常 EOF。
- server endpoint 后 late PCM / late speech_end / stop 触发的 `MIC_SESSION_END(ha_stop)` 都不会反杀已形成的正常 STT。
- device endpoint 普通场景无固定额外 speaker 等待。
- Guard backend/profile/推理失败全部能完整回退当前稳定链。
- HA local intent、Qwen、播放、follow-up 合同全部通过非回归。
- 实际 NAS 上 inference 能跟上实时 step，无持续 backlog。
- Control Center 能明确区分 device/server_target/timeout/cancel，且不保存原始 MIC PCM 或完整 speaker profile/特征。

## 13. 后续文档边界

本合同矩阵完成后，下一步才允许编写**分批实现计划**。实现计划应从本矩阵拆成可单次上下文安全完成的批次，至少覆盖：

- speaker backend/profile/enrollment；
- Guard 状态机与校准；
- server logical-end / tail boundary；若真实 A/B 证明有必要，再加入 leading holdback/首部 logical boundary；
- AudioSessionManager server normal endpoint；
- late-frame/race/cleanup；
- Pipeline/Control Center 接入；
- NAS/S3/电视真实验收。

本文件不包含具体代码步骤，不代表任何 V1 功能已经实现或部署。
