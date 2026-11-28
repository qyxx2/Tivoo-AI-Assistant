# Wake-Anchored Target Activity Guard V1 合同矩阵

> **状态：上位合同重写；以 2026-11-28 重写后的设计文档为唯一方向依据。**
>
> 分支：`feature/target-speaker-guard-v1`
>
> 上位设计：[Wake-Anchored Target Activity Guard V1 设计](2026-11-27-target-speaker-guard-v1-design.md)。
>
> 本矩阵取代原“固定目标用户 + enrollment + 持久 speaker profile”合同。旧实现计划中的 B5+ 在重新拆分前不得继续执行。
>
> 当前分支已经存在的 B1～B4 代码/报告不因本矩阵自动视为符合新语义；其中可复用部分必须按本矩阵重新核销。

## 1. V1 产品目标

V1 只解决一个核心问题：

> **在本轮合法 wake 已经发生后，识别“刚刚唤醒设备的说话人”是否仍在讲话，从而在电视/真人环境人声持续存在时及时结束命令输入。**

目标场景：

```text
任意真人 A 说出合法 wake word
        |
        v
A 自动成为本轮临时 target
        |
        v
A 说命令，电视持续讲话
        |
        v
A 结束，电视仍继续
        |
        v
Guard 判定 wake speaker 已结束
        |
        v
SERVER_TARGET_ENDPOINT
        |
        v
Sherpa normal EOF
```

V1 不要求用户预注册声纹，不建立“主人身份”，不做权限认证。

## 2. V1 非目标

V1 明确不负责：

- 永久 speaker enrollment；
- 固定 owner / 主人声纹；
- 多用户身份、账户或权限系统；
- speaker authorization；
- 修改 transcript 或直接做 intent；
- 替换现有 Sherpa Paraformer 最终 STT；
- 修改 local-first → Qwen text 的路由语义；
- 自己实现第二套 AEC/BSS/beamformer；
- 将 `trigger_channel_id` 固定解释成物理方位；
- Target Speech Extraction；
- target-speaker ASR；
- 两个人声真正重叠时的波形分离；
- 用电视/他人声音训练负样本分类器作为唯一主方案；
- 解决“电视自己说出合法 wake word”这一 false-wake/device-directed-speech 问题；
- 通过固定缩短命令窗口或抬高普通 VAD 阈值冒充 target-aware endpoint。

## 3. 已确认的真实基线

| 证据/模块 | 当前事实 |
|---|---|
| ESP-SR | 当前锁定 ESP-SR 2.6.1。 |
| S3 AFE | 当前生产路径为双麦 `MMNR`、`AFE_TYPE_SR`、`AFE_MODE_HIGH_PERF`。 |
| S3 前端 | `aec_init=true`、`se_init=true`、`ns_init=false`、`vad_init=true`、`wakenet_init=true`。 |
| AFE fetch | 输出为 16 kHz / mono / S16LE enhanced PCM；ESP-SR header 把 `result->data` 定义为 target-channel audio。 |
| WakeNet | 多麦路径存在 `WAKENET_DETECTED` / `WAKENET_CHANNEL_VERIFIED` / `trigger_channel_id` / `wake_word_length`。 |
| 历史实机日志 | `trigger_channel_id` 在真实运行中出现 0/1/2，且 DETECTED 与 CHANNEL_VERIFIED 之间可变化；不能当稳定物理麦克风/固定方向。 |
| 电视故障证据 | 电视持续对白时 S3 feed/fetch、上传正常，但 VAD 长时间 speech，最终约 15～17 s speech timeout；电视暂停后同一链可约 1～2 s 正常结束。 |
| S3 command PCM | 当前上传给 HA 的已经是 ESP-SR enhanced mono PCM，而不是未经处理的双麦 raw。 |
| `AudioSessionManager` | local session 已有唯一 session_id、persistent ingress history/cursor、input_finished/input_drained/aborted 等生命周期。 |
| local STT consumer | 当前只允许一个 local STT consumer；首次 pull 负责 STT_READY，自然 drain 才形成正常 EOF。 |
| B2 已完成能力 | 当前分支已增加 server normal endpoint 方向；其语义可作为新设计基础，但仍需按新矩阵核销。 |
| B3 已完成能力 | 当前分支已有 non-owning local PCM observer seam，可作为 target-activity side tap。 |
| NAS | 真实 NAS 上 `sherpa_onnx 2.0.1` 可用，且有 SpeakerEmbeddingExtractor / SpeakerEmbeddingManager / VAD 能力。 |
| CAMPPlus probe | 真实 NAS 上 0.8～1.2 s window 的推理 p95 已证明可落在约 86～127 ms 量级；这只证明实时预算，不证明短 wake anchor 的跨用户判别可用性。 |

## 4. 规范术语

### 4.1 WakeAnchor

`WakeAnchor` 是由**本轮合法 WakeNet wake reference**建立的临时 target reference。

它不是：

- 用户账号；
- 永久 speaker profile；
- 权限凭据；
- 长期身份。

其生命周期最大不超过当前 conversation。

### 4.2 TargetActivityDecision

每个分析窗口只能产生：

```text
target
non_target
uncertain
insufficient_speech
degraded
```

语义：

- `target`：当前窗口有足够证据属于本轮 WakeAnchor 对应说话人。
- `non_target`：当前窗口存在足够语音，但有足够证据不是本轮 target。
- `uncertain`：存在语音，但无法可靠区分。
- `insufficient_speech`：没有足够有效语音形成可靠判断。
- `degraded`：backend/reference/资源/运行状态使本轮判定不再可信。

`uncertain` 与 `insufficient_speech` **不得自动转换为 `non_target`**。

### 4.3 GuardState

每个 MIC session 独立维护：

```text
WAIT_ANCHOR
WAIT_TARGET
TARGET_ACTIVE
TARGET_GRACE
TARGET_ENDED
FALLBACK
```

语义：

- `WAIT_ANCHOR`：合法 wake 已发生，但 wake reference 尚未形成/送达可用 anchor。
- `WAIT_TARGET`：anchor 已可用，等待命令阶段确认同一说话人。
- `TARGET_ACTIVE`：已连续确认 wake speaker 正在讲话。
- `TARGET_GRACE`：最近窗口不再确认 target，进入短暂停顿/结束确认期。
- `TARGET_ENDED`：满足 server endpoint 条件。
- `FALLBACK`：本轮 Guard 失去可靠性，完全交回现有 device endpoint / timeout。

### 4.4 EndpointSource

统一定义：

```text
device
server_target
timeout
cancel
```

只有：

```text
device
server_target
```

属于正常 STT EOF 来源。

### 4.5 ConversationAnchorOwner

`ConversationAnchorOwner` 表示当前连续对话持有的临时 WakeAnchor。

- 首轮合法 wake 创建。
- follow-up 可以复用。
- 新合法 wake 必须 supersede 旧 anchor。
- conversation terminal 后销毁。

它不是持久存储对象。

## 5. 合同状态标记

- **HARD BOUNDARY**：实现阶段不得改写。
- **DECIDED**：产品/架构方向已决定。
- **REUSED**：必须复用现有能力/语义。
- **EMPIRICAL GATE**：语义确定，具体参数/模型需真实 A/B 后冻结。
- **FAIL-OPEN**：失败时必须回退现有稳定链。
- **HARD ACCEPTANCE**：未通过不得宣布 V1 可部署。
- **OUT OF SCOPE**：V1 禁止实现。

## 6. 项目级合同矩阵

### 6.1 总体架构与范围

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C001 | **target 由本轮 wake 动态定义** | 本轮合法 WakeNet 确认对应的说话人自动成为临时 target；不得依赖预先登记用户。 | HARD BOUNDARY |
| WTAG-C002 | **无 enrollment** | V1 不要求用户提前录制多句语音，不存在首次使用前的 speaker enrollment 门槛。 | HARD BOUNDARY |
| WTAG-C003 | **无永久 speaker profile** | 不持久化可跨会话识别某人的 target profile；conversation terminal 后 anchor/runtime feature 必须释放。 | HARD BOUNDARY |
| WTAG-C004 | **Guard 只决定 target activity / 输入边界** | Guard 不产生 transcript、intent、entity、Qwen prompt 或权限判断。 | HARD BOUNDARY |
| WTAG-C005 | **最终 STT 不变** | 最终文本仍由现有 Sherpa Paraformer device-endpoint provider 在 device/server_target normal EOF 后产生。 | REUSED |
| WTAG-C006 | **后半路由不变** | 最终文本后仍走现有 local intent → Qwen text fallback。 | REUSED |
| WTAG-C007 | **local MIC session 专用** | V1 只作用于本地 wake/follow-up 的 local MIC session，不影响其它音频/诊断路径。 | DECIDED |
| WTAG-C008 | **每个 MIC session 单一 Guard owner** | 状态、timer、inference result、endpoint callback 必须以当前 session_id/generation 校验；旧轮无副作用。 | HARD BOUNDARY |
| WTAG-C009 | **ESP-SR 继续承担空间前端** | AEC/BSS/VADNet/WakeNet 仍由当前单一 ESP-SR AFE 实例负责；V1 不创建第二套空间前端。 | HARD BOUNDARY |
| WTAG-C010 | **不锁 BSS channel** | 不得把 `trigger_channel_id` 或当前 fetch channel 固定成 conversation 期间的物理目标通道。 | HARD BOUNDARY |

### 6.2 S3 AFE 与 Wake Reference

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C011 | **保留当前 SR AFE 主路径** | V1 不以本功能为理由切 FD、不叠 NSNet、不改 AEC/BSS/VADNet/WakeNet 主图。 | HARD BOUNDARY |
| WTAG-C012 | **允许最小 S3 固件扩展** | 仅允许增加 wake-reference 所需 ring、metadata、一次性传输与必要诊断；不得借机重构其它音频路径。 | DECIDED |
| WTAG-C013 | **reference 来源只能是 enhanced fetch PCM** | Wake reference 使用当前 ESP-SR `result->data` 的 16 kHz mono S16LE；V1 不上传双麦 raw 作为主方案。 | HARD BOUNDARY |
| WTAG-C014 | **reference ring 常驻但有界** | S3 只保存覆盖 wake 所需的最近短窗口；初始设计约 1.5～2.0 s，最终值实测冻结。 | EMPIRICAL GATE |
| WTAG-C015 | **ring 优先 PSRAM 且不得影响实时 AFE** | ring 写入必须 O(1)/bounded；不得阻塞 feed/fetch 或造成新增 drop/overrun。 | HARD ACCEPTANCE |
| WTAG-C016 | **只有合法 wake 才快照 reference** | 普通 VAD speech、电视对白、未确认 WakeNet candidate 均不得创建 anchor。 | HARD BOUNDARY |
| WTAG-C017 | **多麦 wake 仍遵守现有 confirmed 规则** | 沿用当前 AFE flow 接受的合法 wake（含 rearm/抑制条件），不能仅凭 vendor DETECTED 或 VERIFIED 原始事件创建 anchor；以实际获准创建的 local_wake session 为归属。 | REUSED |
| WTAG-C018 | **`wake_word_length` 仅作为辅助** | 可用于估算 wake 区间，但不得假设 verified sample - wake_word_length 是绝对精确起点。 | HARD BOUNDARY |
| WTAG-C019 | **reference 必须包含边界冗余** | 保留有限 margin；在下一次 vendor fetch 前复制所需 PCM，AFE reset/discontinuity 时清除旧 ring，不能拼接不连续音频或把提示音纳入 anchor；具体窗口实测冻结。 | EMPIRICAL GATE |
| WTAG-C020 | **每个 wake 最多一个 authoritative reference** | 一次逻辑 reference 可由有限分片组成；同一 wake session UUID 只允许完成一次 anchor，不需要额外重传机制。 | HARD BOUNDARY |
| WTAG-C021 | **禁止持续上传 idle PCM** | 新能力不得把待机常驻采集变成持续网络上传；只在合法 wake 后发送 bounded reference。 | HARD BOUNDARY |
| WTAG-C022 | **reference 发送不能阻塞 command PCM** | 当前 TVIO 单消息上限 16 KiB、MIC_PCM 4 KiB；约 48～64 KiB reference 必须使用独立语义的有界分片，不混入 MIC_PCM/STT，不扩大全局帧上限。复用既有连接与能力协商，低优先级发送，不阻塞 AFE/command PCM；不支持、缺片或未及时完成即 fallback。 | HARD BOUNDARY |
| WTAG-C023 | **reference 有明确 session/conversation 归属** | 以已接受的 local_wake MIC session UUID 作为 wake anchor key，复用现有 parent_session_id/followup grant 传递归属；分片需明确所属 UUID、总长度及 offset，旧轮或无归属 reference 不接纳。 | HARD BOUNDARY |
| WTAG-C024 | **S3 不跑 speaker embedding** | V1 的 speaker-conditioned inference 放 NAS/HA 侧，本期不把 CAMPPlus/PVAD 部署到 S3。 | HARD BOUNDARY |

### 6.3 WakeAnchor 生命周期与身份边界

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C025 | **WakeAnchor 是 ephemeral** | anchor 只为当前 conversation 服务；不得跨重启/跨 conversation 自动复用。 | HARD BOUNDARY |
| WTAG-C026 | **不写持久 profile storage** | 不新增 profile_id、owner_id、用户向量数据库或 enrollment store。 | HARD BOUNDARY |
| WTAG-C027 | **conversation terminal 必须销毁 anchor** | 正常结束、取消、unload、disconnect、最终超时后销毁；现有 on_end(reason=followup) 是合法交接而非 conversation terminal，按 parent grant 保留 anchor 至后继轮或最终结束。 | HARD BOUNDARY |
| WTAG-C028 | **follow-up 可复用同一 anchor** | 同一连续对话的 follow-up 默认复用当前 WakeAnchor，以避免每轮重新唤醒。 | DECIDED |
| WTAG-C029 | **每个 follow-up GuardState 独立 reset** | 可复用 anchor，但 target active/grace/end、score history、timer 不得跨 MIC session 继承。 | HARD BOUNDARY |
| WTAG-C030 | **新合法 wake 必须替换旧 anchor** | 任意新 wake supersede 旧 conversation anchor；旧 inference/reference/result 全部 stale。 | HARD BOUNDARY |
| WTAG-C031 | **不同真人天然可轮流使用** | A、B 分别 wake 时无需配置切换；每轮 target 都由各自 wake 自动建立。 | HARD ACCEPTANCE |
| WTAG-C032 | **anchor 不等于 authorization** | 即使 target 判定可靠，也不能据此限制 HA 服务、敏感实体或用户权限。 | HARD BOUNDARY |

### 6.4 Target Activity Backend

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C033 | **backend 输入固定为 reference + command window** | backend 必须以本轮 WakeAnchor 作为 condition/reference，对命令滑窗输出 target activity decision。 | HARD BOUNDARY |
| WTAG-C034 | **backend API 不绑定单一模型** | 对上层只暴露 target/non_target/uncertain/insufficient/degraded；实现可用 CAMPPlus 或专用 wake-conditioned PVAD。 | DECIDED |
| WTAG-C035 | **CAMPPlus 只是第一候选** | B4 已证明其 NAS 实时预算，但未证明短 wake anchor 泛化效果；不得直接标 PASS。 | EMPIRICAL GATE |
| WTAG-C036 | **不得用固定用户 enrollment 弥补短 anchor 失败** | 如果 CAMPPlus 对短 wake reference 不稳定，应判该 backend NO-GO 并换 backend，不得恢复永久 profile 主路线。 | HARD BOUNDARY |
| WTAG-C037 | **本地推理** | reference、embedding、command PCM 不得发外部云服务做 target identity/activity 判定。 | HARD BOUNDARY |
| WTAG-C038 | **backend 必须允许 uncertain** | overlap、低 SNR、短语音、边界分数时允许 uncertain；不得强制二分类。 | HARD BOUNDARY |
| WTAG-C039 | **单窗口不得驱动终态** | target enter/end 均需要连续/聚合证据或模型等价 hysteresis。 | HARD BOUNDARY |
| WTAG-C040 | **阈值/decision 参数必须跨用户校准** | 参数必须由多个真人的 wake→command、wake→TV、wake→other-person 实测得到，不得针对单个用户调参。 | EMPIRICAL GATE |
| WTAG-C041 | **优先抑制 false target** | 在 target 与 non-target 不能兼得时，优先 uncertain/fallback，禁止把电视/他人误认为 target 来获得更快 endpoint。 | DECIDED |
| WTAG-C042 | **backend 切换必须重新 empirical gate** | 模型/feature/decision 逻辑变化后，旧阈值和验收结果不得默认沿用。 | HARD BOUNDARY |

### 6.5 NAS Worker 与 PCM Side Tap

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C043 | **重推理不得运行在 HA event loop** | inference 必须在独立 worker/executor/local service 中执行。 | HARD BOUNDARY |
| WTAG-C044 | **复用 non-owning local PCM observer** | 通过 B3 set_local_pcm_observer 观察已接收 ingress PCM；同步 callback 只做有界轻量投递，异常在 observer 边界隔离并使 Guard fallback，不能传播至 ingress/transport。不得另开 STT consumer。 | REUSED |
| WTAG-C045 | **STT consumer ownership 不变** | STT_READY、consumer cursor、input_drained 仍由现有 local STT consumer 负责。 | REUSED |
| WTAG-C046 | **不按 20 ms 帧做重 IPC/inference** | side tap 可接 20 ms PCM，但必须在本地聚合成分析 step/window，不能每帧启动重请求。 | HARD BOUNDARY |
| WTAG-C047 | **analysis queue 有界** | 每 session inference queue/task 数必须有固定上限。 | HARD BOUNDARY |
| WTAG-C048 | **过期窗口直接丢弃/fallback** | backlog 超过实时预算时不得补算几秒前窗口后再触发 endpoint。 | FAIL-OPEN |
| WTAG-C049 | **Guard 不复制完整 HANDOFF history** | Guard 只保留 backend 当前 window、step overlap 和有限状态；不得额外复制完整约 15 s session PCM。 | HARD BOUNDARY |
| WTAG-C050 | **offset 使用 ingress 坐标** | command 分析使用 MIC session ingress S16LE byte offset；wake ring 的 AFE sample index 属于独立坐标，不参与 command 裁剪。grace/活动边界基于音频进度，结果返回时间仅用于新鲜度与性能统计。 | HARD BOUNDARY |
| WTAG-C051 | **worker crash 不影响主链** | worker/service unavailable 时当前 session 进入 FALLBACK，existing device endpoint/STT 继续。 | FAIL-OPEN |

### 6.6 Guard 状态机

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C052 | **合法 wake 后进入 WAIT_ANCHOR** | anchor 尚未完成时不得假设 target identity 已可用。 | DECIDED |
| WTAG-C053 | **anchor ready 后进入 WAIT_TARGET** | 仅在 reference/backend 成功且当前 MIC session 有效时启用判定；anchor 初始化不阻塞 STT_READY 或 PCM；初始化赶不上短命令时按基线完成，不补发过期决策。 | HARD BOUNDARY |
| WTAG-C054 | **S3 speech_start 不等于 target** | 普通 VAD speech 只能表示存在人声；不得直接进入 TARGET_ACTIVE。 | HARD BOUNDARY |
| WTAG-C055 | **TARGET_ACTIVE 需稳定 target 证据** | 连续数/聚合窗/模型 posterior 规则由 empirical gate 锁定；不得单窗激活。 | EMPIRICAL GATE |
| WTAG-C056 | **TARGET_GRACE 保护自然停顿** | target 暂时缺失先进入 grace，不得立即 endpoint。 | HARD BOUNDARY |
| WTAG-C057 | **TARGET_ENDED 仅在已见 target 后成立** | 本轮从未进入 TARGET_ACTIVE 时不得产生 server_target normal EOF。 | HARD BOUNDARY |
| WTAG-C058 | **uncertain/insufficient_speech 不冒充 non_target** | uncertain 中断连续结束证据（含 grace 计时），持续不确定则 fallback；insufficient_speech 仅表示缺少有效语音，不能单独作为 TV/non_target 证据或触发 no-target，结束判定需经验门禁确认其适用性。 | FAIL-OPEN |
| WTAG-C059 | **last_target_offset 来自可信活动窗口** | 若 backend 仅提供整窗 embedding score，last_target_offset 是最后可信窗口的音频末端（非精确音素边界）；采用经实测验证的保守 tail，不得宣称具有帧级源分离精度。 | HARD BOUNDARY |
| WTAG-C060 | **状态机参数不得写死在领域核心** | window/step/threshold/grace/tail 等由配置/冻结参数提供，状态核心只消费 decision/offset。 | HARD BOUNDARY |
| WTAG-C061 | **每个 MIC session reset** | new session 必须清空 target state、grace timer、pending analysis 与 stale decision。 | HARD BOUNDARY |

### 6.7 命令开始与 no-target

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C062 | **wake anchor 与 command target 必须再次关联** | wake 本身建立 anchor，但命令阶段仍需确认同一 speaker 出现后才进入 TARGET_ACTIVE。 | HARD BOUNDARY |
| WTAG-C063 | **no-target 为可选优化** | V1 先完成已确认 target 的正常 EOF。仅当 empirical gate 证明持续 confident non_target 可可靠区分真正无命令与漏检短命令，才启用 no-target clean terminal；否则保留现有 device/timeout，不作为 V1 放行前提。 | EMPIRICAL GATE |
| WTAG-C064 | **uncertain 不得 no-target** | 混合/低信噪/短语音时回退现有 timeout，而不是提前取消。 | FAIL-OPEN |
| WTAG-C065 | **device endpoint 抢先时保留旧行为** | WAIT_ANCHOR/WAIT_TARGET 中若 S3 已正常 speech_end，不能因 target 尚未确认而丢掉该轮；按旧 device endpoint/STT 处理。 | HARD BOUNDARY |
| WTAG-C066 | **启用时 no-target 不进入 STT intent/Qwen** | 已开启的 STT consumer 通过现有生命周期取消收尾（非 normal EOF），不可生成空 transcript 或进入 intent/Qwen；未启用时不增加该终态。 | HARD BOUNDARY |
| WTAG-C067 | **no-target 预算复用现有 gate 生命周期语义** | 若启用，以 COMMAND_GATE 为起点；当前 S3 speech_start 校验为首轮 3 s/follow-up 4 s，HA command_timeout 为 5 s/6 s，普通 speech_start 会取消该 timer 并开启 17 s speech timeout。不得将 5/6 s 当成 S3 gate 常量，也不得改动现有 timer 来强制提前终止；可选 target-wait 预算由实测冻结。 | EMPIRICAL GATE |
| WTAG-C068 | **no-target 设备收尾复用现有 stop 能力** | 若需要提前取消设备 capture，优先复用现有 MIC_CAPTURE_STOP；不得新增不必要协议。 | REUSED |

### 6.8 Server Target Endpoint

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C069 | **device/server_target 都是 normal EOF** | 两者最终都必须让 local STT consumer 自然 drain 后结束，不能用 abort 模拟 normal EOF。 | HARD BOUNDARY |
| WTAG-C070 | **server endpoint 只能由 TARGET_ENDED 触发** | backend 单次 non_target、worker timeout、no-target、cancel 均不能伪装 server_target。 | HARD BOUNDARY |
| WTAG-C071 | **server seal 原子化** | 记录 endpoint source、logical_end、input_finished 必须 exactly-once。 | HARD BOUNDARY |
| WTAG-C072 | **first valid endpoint wins** | device 与 server_target race 时第一个成功 seal 者成为 authoritative source；另一个 stale no-op。 | HARD BOUNDARY |
| WTAG-C073 | **logical_end 可早于 physical tail，但不可早于已交付 cursor** | server seal 时只允许裁剪尚未交付 STT 的尾部；effective_end = max(已交付 cursor, min(requested_end, current tail))，sample 对齐。若 STT 已读到 physical tail，则直接 normal EOF，不声称已去除 TV 尾部。 | DECIDED |
| WTAG-C074 | **logical_end 不得超过 current tail** | endpoint 形成时只能 seal 已经接收的数据；不得依赖未来 PCM。 | HARD BOUNDARY |
| WTAG-C075 | **consumer drain 到 effective logical_end** | 保留已交付 PCM；未读部分自然消费到 effective_end 后 EOF，不 rewind、不重复发送、不为保证事后 trim 引入固定 holdback。 | HARD BOUNDARY |
| WTAG-C076 | **input_drained = logical drain 完成** | server seal 本身不代表 drained；consumer 实际耗尽 logical view 后才成立。 | HARD BOUNDARY |
| WTAG-C077 | **现有 abort finish 不得冒充 server endpoint** | 不能调用会设置 aborted/clear history 的路径模拟正常结束。 | HARD BOUNDARY |
| WTAG-C078 | **seal 后再 best-effort stop S3** | HA normal seal 必须先成立，再通知 S3 停止当前 capture；stop 失败不能撤销已成立 EOF。 | HARD BOUNDARY |
| WTAG-C079 | **server seal 后 late PCM 不得反杀 STT** | 同 session late PCM 丢弃/记 stale，不走 invalid_local_pcm abort/clear。 | HARD BOUNDARY |
| WTAG-C080 | **late speech_end 幂等** | server seal 后迟到 device speech_end 不重做 physical-tail 校验、不改 endpoint source。 | HARD BOUNDARY |
| WTAG-C081 | **late MIC_SESSION_END(ha_stop) 幂等** | stop 触发的设备终态只作为 sealed-session 收尾/ack，不进入 abort/clear。 | HARD BOUNDARY |
| WTAG-C082 | **server endpoint 不提前释放 owner** | seal 后复用 coordinator 的正常 speech-ended 观测/显示收口与自然 drain 回调（取消 local_speech_timeout、启动 STT finalize 预算）；不得触发 on_end 取消 owner。B2 尚未发出该 speech-ended 通知，接生产前补齐。 | HARD BOUNDARY |
| WTAG-C083 | **timeout 继续作为最终保险** | Guard fallback 且 device 无 endpoint 时，现有有界 timeout 仍负责收口。 | REUSED |

### 6.9 PCM 边界策略

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C084 | **V1 第一版不在命令内部剪洞** | first target 到 logical end 之间保持连续 PCM，即使某些中间窗口 non_target/uncertain。 | HARD BOUNDARY |
| WTAG-C085 | **requested_end = last target + bounded tail** | 尾部必须保护中文尾音；tail 由实测冻结，实际 seal 使用 C073 effective_end。 | EMPIRICAL GATE |
| WTAG-C086 | **logical boundary 必须 sample 对齐** | 所有裁剪 offset 至少为 S16 sample 对齐，优先保持现有 20 ms frame 对齐。 | HARD BOUNDARY |
| WTAG-C087 | **leading trim 不是 V1 必选项** | 若真实 A/B 证明 TV 前导污染明显，可在后续合同修订后启用有限 leading holdback；当前 V1 放行不依赖它。 | DECIDED |
| WTAG-C088 | **不得 rewind 已送 Sherpa 的 PCM** | 无论是否将来启用 leading trim，都不能回滚/重复发送已消费音频。 | HARD BOUNDARY |
| WTAG-C089 | **target end 不能按 score 返回时刻截断** | 先映射回最后可信 target window 的音频 offset 加 tail，再按 C073 计算可实现的 EOF 边界；不能追回已交付 Sherpa 的音频。 | HARD BOUNDARY |

### 6.10 Follow-up 与新 Wake

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C090 | **follow-up 复用 conversation anchor** | 连续对话无需重新说 wake word，默认继续使用首轮 anchor。 | DECIDED |
| WTAG-C091 | **follow-up 每轮重新确认 target activity** | 复用 anchor 不等于自动 TARGET_ACTIVE；每轮命令仍需独立确认。 | HARD BOUNDARY |
| WTAG-C092 | **新 wake 高于旧 conversation** | TTS/思考/follow-up 中出现新的合法 wake 时，新 wake 创建新 anchor 并 supersede 旧 owner。 | HARD BOUNDARY |
| WTAG-C093 | **旧 anchor/inference 全部 stale** | 新 wake 后旧 worker 结果、timer、endpoint callback、late reference 均不得作用到新 session。 | HARD BOUNDARY |
| WTAG-C094 | **新 speaker 可立即接管** | 不要求新 wake speaker 与旧 anchor 相似；不同家庭成员接管是正常行为。 | HARD ACCEPTANCE |

### 6.11 失败、降级与恢复

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C095 | **reference 缺失 fail-open** | reference 未收到/损坏/过短时本轮 FALLBACK，现有 device endpoint/STT 保持。 | FAIL-OPEN |
| WTAG-C096 | **backend load fail-open** | model/service 不可用不得阻止 STT_READY 或命令上传。 | FAIL-OPEN |
| WTAG-C097 | **单次 inference exception 使本轮 fallback** | 不在同一轮无限重试阻塞数据面。 | FAIL-OPEN |
| WTAG-C098 | **backlog/CPU 过载 fail-open** | 超实时预算后停止 authoritative server endpoint 决策，不使用 stale result。 | FAIL-OPEN |
| WTAG-C099 | **持续 uncertain fail-open** | 不能为了快强行结束；交回 device endpoint/timeout。 | FAIL-OPEN |
| WTAG-C100 | **disconnect/unload/supersede 仍是 cancel** | 这些终态不得转换成 server_target normal EOF。 | REUSED |
| WTAG-C101 | **Guard failure 本身不得触发 Qwen** | degraded/fallback/no-target 都不是用户文本；fallback 后正常 STT 获得有效 transcript 时仍按现有 local-first/Qwen 路由，不因 Guard 降级而拦截。 | HARD BOUNDARY |
| WTAG-C102 | **恢复只从新 session 开始 authoritative** | 一旦本轮进入 FALLBACK 不恢复 authoritative 决策；新 MIC session 若仍有有效 conversation anchor 可复用，否则等下次合法 wake，禁止补算旧 backlog。 | HARD BOUNDARY |

### 6.12 Sherpa、HA 与后半链非回归

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C103 | **Sherpa provider contract 不变** | 继续使用现有 device-endpoint provider，不引入第二套 HA external VAD 作为最终 STT owner。 | REUSED |
| WTAG-C104 | **valid_stt 规则不变** | 仍需正常 command、STT 无 error、final text 非空才进入有效文本路由。 | REUSED |
| WTAG-C105 | **local-first 不变** | 有效 transcript 仍先走 local intent，未命中才 Qwen。 | REUSED |
| WTAG-C106 | **Guard 不修改 transcript** | 不做 speaker 标签插入、文本删除、prompt 注释。 | HARD BOUNDARY |
| WTAG-C107 | **不接管 Qwen/playback/display owner** | Guard 只影响输入边界，不拥有 Qwen socket、TTS playback_id、表情 generation、follow-up policy。 | HARD BOUNDARY |
| WTAG-C108 | **安静场景等价旧行为** | 当 device speech_end 正常到达时，Guard 不应改变最终文本/路由，也不增加固定 speaker-window 等待。 | HARD ACCEPTANCE |

### 6.13 性能与资源

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C109 | **安静场景无固定新增延迟** | device endpoint 到 normal EOF 不等待 target backend 完成；新增调度不得形成 0.8～1.2 s 固定台阶。 | HARD ACCEPTANCE |
| WTAG-C110 | **TV 场景目标约 1 s 级 endpoint** | p95 初始目标约 <=1.2 s；真实 A/B 从人工标注的 target 最后发声到 HA seal 计时，包含滑窗、grace、排队、推理及调度；不能仅从最后一次 score 返回计时，具体门槛实测冻结。 | EMPIRICAL GATE |
| WTAG-C111 | **analysis window 初始约 0.8～1.2 s** | CAMPPlus 候选范围；换专用 PVAD 时允许依据模型特性修订并回写合同。 | EMPIRICAL GATE |
| WTAG-C112 | **analysis step 初始约 0.2～0.3 s** | 必须由 NAS CPU 与 endpoint latency A/B 锁定。 | EMPIRICAL GATE |
| WTAG-C113 | **持续 inference p95 必须低于 step** | 留有实时余量；不能只看平均值。 | HARD ACCEPTANCE |
| WTAG-C114 | **S3 reference 内存有界** | ring + metadata 不得造成 AFE 内存危险、DMA block 枯竭或 PSRAM 持续增长。 | HARD ACCEPTANCE |
| WTAG-C115 | **不提高常驻网络带宽数量级** | 只增加每次 wake 的一次 bounded reference；不得持续上传 idle/raw multichannel。 | HARD BOUNDARY |
| WTAG-C116 | **worker/session 资源可清理** | conversation/session 终止后 worker task、queue、timer、anchor feature 均可释放，无 leak。 | HARD ACCEPTANCE |

### 6.14 可观测性与隐私

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| WTAG-C117 | **记录 endpoint_source** | 每轮至少可区分 device/server_target/timeout/cancel。 | DECIDED |
| WTAG-C118 | **记录 anchor 生命周期摘要** | 记录 anchor ready/fail/replaced/destroyed 的时间与 generation，不记录完整 embedding。 | DECIDED |
| WTAG-C119 | **记录 target 里程碑** | first_target、last_target、TARGET_GRACE、TARGET_ENDED、fallback reason 可关联 turn/session。 | DECIDED |
| WTAG-C120 | **记录 backend 摘要而非特征本体** | 可记录 decision/有限 score 摘要/latency；不得在普通日志写完整 embedding/reference feature。 | HARD BOUNDARY |
| WTAG-C121 | **默认不落盘 wake/command PCM** | 生产 Guard/Control Center 不长期保存原始麦克风 PCM。 | HARD BOUNDARY |
| WTAG-C122 | **显式诊断采集才允许临时音频** | empirical gate 可用明确开启的一次性诊断采样；默认关闭，结束后按测试约定清理。 | HARD BOUNDARY |
| WTAG-C123 | **Control Center 只观察不拥有状态** | 前端/technical log 不得直接触发 target endpoint。 | HARD BOUNDARY |
| WTAG-C124 | **降级不刷屏** | backend/reference/backlog 同类错误按 turn/状态边界记录，不每 step 重复 warning。 | HARD BOUNDARY |

### 6.15 V1 明确禁止实现

| ID | 禁止项 | 状态 |
|---|---|---|
| WTAG-C125 | 持久 owner speaker profile / enrollment 数据库 | OUT OF SCOPE |
| WTAG-C126 | 用 target speaker 判断 HA 权限 | OUT OF SCOPE |
| WTAG-C127 | 固定 `trigger_channel_id` / BSS output channel 作为 conversation target | OUT OF SCOPE |
| WTAG-C128 | 第二套 beamformer / AEC / BSS | OUT OF SCOPE |
| WTAG-C129 | 因本功能切换 FD AFE | OUT OF SCOPE |
| WTAG-C130 | Target Speech Extraction / overlap source separation | OUT OF SCOPE |
| WTAG-C131 | target-speaker ASR | OUT OF SCOPE |
| WTAG-C132 | 电视说出合法 wake word后的真实性识别 | OUT OF SCOPE |
| WTAG-C133 | 内部按 speaker score 删除零散 PCM 窗口 | OUT OF SCOPE |
| WTAG-C134 | 云端 speaker activity 判定 | OUT OF SCOPE |

## 7. 参数冻结规则

以下参数在本矩阵中**禁止拍脑袋写死**：

| 参数 | 当前设计范围 | 冻结依据 |
|---|---|---|
| wake_reference_history_ms | 初始约 1500～2000 ms | 真实 WakeNet `wake_word_length`、确认延迟、anchor 稳定性 |
| wake_reference_pre_margin_ms | 小量 | wake 词首部完整率 |
| wake_reference_post_margin_ms | 小量 | confirmed 延迟与尾部完整率 |
| target backend/model | CAMPPlus 第一候选；失败则 wake-conditioned PVAD | 多真人 + TV empirical gate |
| analysis_window_ms | CAMPPlus 初始约 800～1200 ms | target 稳定性与 endpoint latency |
| analysis_step_ms | 初始约 200～300 ms | NAS p95 + backlog |
| target enter rule | 禁止单窗口 | false target / missed target A/B |
| target retain/end rule | 必须有 hysteresis | 自然停顿 + TV 持续对白 |
| target_end_grace_ms | 不预设为 1 s；与窗口/step/推理共同满足整体约 1 s 级 endpoint | 中文命令自然停顿、尾音完整率、真实端到端延迟 |
| tail_ms | bounded 小量 | 最后词尾完整率 |
| no-target deadline（可选） | 见 C063/C067，未通过门禁则不启用 | 当前首轮/follow-up 行为 + TV A/B |
| worker queue limit | 必须有界 | 最坏 CPU/IPC 实测 |

参数冻结必须记录：

- backend/model fingerprint；
- S3 app/model version；
- 实际 PCM 链；
- 真人数量与测试条件；
- TV 声源条件；
- score/decision 分布；
- latency p50/p95；
- PASS / NO-GO。

## 8. 必须保留的事件时序

### 8.1 正常安静命令

```text
WakeNet confirmed
-> S3 snapshot wake reference（独立有界发送，不等待完成）
-> existing command gate
-> Pipeline/local subscription
-> STT_READY
-> speech_start
-> command PCM
-> Guard may build anchor/analyze in parallel
-> S3 speech_end
-> DEVICE endpoint wins
-> normal consumer drain
-> Sherpa STT_END
-> existing local-first / Qwen fallback
```

要求：

- 不等 Guard。
- 不等完整 speaker window。
- 不因为 anchor 未完成延迟 device EOF。

### 8.2 电视持续对白 + target 命令

```text
WakeNet confirmed by user A
-> wake reference A
-> WakeAnchor ready
-> TV/command PCM continue
-> same-speaker evidence -> TARGET_ACTIVE
-> A finishes
-> TV remains speech
-> target evidence disappears
-> TARGET_GRACE
-> stable target-ended evidence
-> TARGET_ENDED
-> SERVER_TARGET endpoint atomically seals effective logical end（C073）
-> best-effort MIC_CAPTURE_STOP
-> late PCM / device terminal become stale/idempotent
-> Sherpa drains to effective logical end
-> normal STT_END
-> existing routing
```

### 8.3 Follow-up

```text
conversation anchor A exists
-> follow-up MIC session starts
-> new GuardState WAIT_TARGET
-> command speech from A
-> TARGET_ACTIVE
-> normal device/server endpoint
-> anchor A remains only while conversation remains active
```

不得继承上一轮 TARGET_ACTIVE。

### 8.4 新真人重新唤醒

```text
conversation anchor A active
-> B says legal wake word
-> new wake generation B
-> old anchor A invalid
-> old worker/timers/results stale
-> create anchor B
-> B becomes target
```

不需要 A/B 预注册。

### 8.5 Guard 失败

```text
reference/backend/inference/backlog problem
-> GuardState FALLBACK
-> disable authoritative server_target/no-target for this MIC session
-> existing S3 speech_end + timeout continue
```

## 9. 竞态与幂等合同

| 场景 | 必须结果 |
|---|---|
| DETECTED 与 CHANNEL_VERIFIED 多帧出现 | 归并成同一合法 wake；只产生一个 authoritative wake reference/anchor generation。 |
| wake reference 晚于新 wake 到达 HA | 旧 generation 丢弃，不得覆盖新 anchor。 |
| device endpoint 与 server_target 同时发生 | first valid atomic seal wins；另一个 stale no-op。 |
| server_target 后继续收到 MIC_PCM | 丢弃 sealed tail，不 abort/clear 正常 STT drain。 |
| server_target 后收到 speech_end | stale/idempotent；不得改 endpoint_source。 |
| server_target stop 后收到 MIC_SESSION_END(ha_stop) | 只做 sealed-session terminal ack，不 abort/clear。 |
| device endpoint 后 inference 才返回 TARGET_ENDED | stale；不得发送新的 endpoint/stop。 |
| no-target/cancel 后 target result 晚到 | stale；不得复活 session。 |
| follow-up 新 MIC session 与上一轮 inference 并行 | 旧 result 依 session_id 丢弃；anchor 可按 conversation owner 合法复用。 |
| 新 wake 与旧 follow-up inference 并行 | 新 wake owner 优先；旧 anchor/result/timer 全 stale。 |
| unload/disconnect 与 target endpoint 同时发生 | 现有 cancel owner 优先；不得把取消伪装 normal server EOF。 |
| worker backlog 恢复 | 不补发过期 endpoint；只从当前新鲜窗口继续或本轮 fallback。 |

## 10. 验收矩阵

### 10.1 泛化身份与 anchor

| ID | 场景 | 必须断言 |
|---|---|---|
| WTAG-A001 | 真人 A 首轮 | 无 enrollment；A wake 后可建立 anchor，并识别 A 的 command activity。 |
| WTAG-A002 | 真人 B 首轮 | 无任何配置切换；B wake 后独立建立 anchor，并识别 B。 |
| WTAG-A003 | A/B 连续轮换 | A 与 B 各自 wake 后 target 随当前 wake 变化，不粘住上一真人。 |
| WTAG-A004 | follow-up | 同一 conversation 可复用 anchor，但新 MIC session 状态独立 reset。 |
| WTAG-A005 | 新 wake supersede | B 新 wake 后 A 的 anchor/result 全 stale。 |
| WTAG-A006 | 重启/新 conversation | 不从持久 profile 恢复某个 owner；必须重新由合法 wake 建 anchor。 |

### 10.2 Wake reference

| ID | 场景 | 必须断言 |
|---|---|---|
| WTAG-A007 | 正常 wake | 只在 authoritative wake 后形成一次 reference。 |
| WTAG-A008 | WakeNet candidate 未 verified | 不建立最终 anchor。 |
| WTAG-A009 | 连续两个真实 wake | 两个 generation 各自只有一个 reference，互不混用。 |
| WTAG-A010 | reference ring 边界 | wake 词首尾完整，无明显被 ring/confirmed 时点截断。 |
| WTAG-A011 | reference transport failure / 不支持 | 超帧、缺片、不支持或未及时完成时 command PCM/STT 仍按基线工作，本轮 Guard fallback；reference 不混入 STT。 |
| WTAG-A012 | 长时间待机 | 不出现新增持续 idle PCM 上传或内存增长。 |

### 10.3 Backend empirical gate

| ID | 场景 | 必须断言 |
|---|---|---|
| WTAG-A013 | wake(A) vs command(A) | 多内容/近中距离下 target decision 稳定。 |
| WTAG-A014 | wake(A) vs TV | 常用电视对白不能频繁被判 target。 |
| WTAG-A015 | wake(A) vs person B | B 的普通讲话不能频繁被判 target。 |
| WTAG-A016 | wake(B) vs command(B) | 参数不依赖 A，B 同样成立。 |
| WTAG-A017 | 多真人统一参数 | 存在不按单用户单独调参的可用 decision 区间。 |
| WTAG-A018 | CAMPPlus 短 wake 失败 | 必须标 CAMPPlus NO-GO，不得改回永久 enrollment；进入专用 PVAD backend 评估。 |
| WTAG-A019 | inference benchmark | 真实 NAS 持续 p95 能跟上 chosen step，无持续 backlog。 |

### 10.4 Endpoint 功能

| ID | 场景 | 必须断言 |
|---|---|---|
| WTAG-A020 | 安静短命令 | device endpoint；无固定 target-window 新增延迟。 |
| WTAG-A021 | TV 持续 + 用户短命令 | target 结束后可 server_target 正常 EOF，不等 15～17 s。 |
| WTAG-A022 | 用户自然短停顿 | 不误 server endpoint。 |
| WTAG-A023 | target 结束、TV 继续 | TV 不阻止 TARGET_ENDED。 |
| WTAG-A024 | 持续 uncertain | 不强判 target_end，回退 device/timeout。 |
| WTAG-A025 | 只有 TV、anchor 后无 target command | 仅在 C063 empirical gate 通过且启用 no-target 时验证 confident non_target + 合法 deadline 的干净取消；未启用或 uncertain 按基线收口。 |
| WTAG-A026 | device endpoint 抢先 | 立即按基线 finalize，不因 Guard 未完成延迟。 |

### 10.5 Server endpoint / ingress

| ID | 场景 | 必须断言 |
|---|---|---|
| WTAG-A027 | server normal drain | consumer 到 effective_end 自然 EOF，input_drained 正确，无 STT error；正常 speech-ended 显示/观测与 finalize timer 收口。 |
| WTAG-A028 | logical tail trim / 实时 consumer | 验证尚未读取的 TV 尾部可裁；consumer 已读过 requested_end 时保留已交付数据并正常 EOF，不回滚、不为裁剪固定延迟。 |
| WTAG-A029 | late PCM | 不 abort/clear 已形成的 normal STT。 |
| WTAG-A030 | late speech_end | 幂等，不改 endpoint source。 |
| WTAG-A031 | late MIC_SESSION_END(ha_stop) | 幂等 terminal ack，不反杀 STT。 |
| WTAG-A032 | device/server race | endpoint exactly-once。 |
| WTAG-A033 | stop send failure | HA logical EOF 仍成立，记录 degraded。 |

### 10.6 路由非回归

| ID | 场景 | 必须断言 |
|---|---|---|
| WTAG-A034 | local intent hit | Guard 只影响输入边界，原 local intent 行为不变。 |
| WTAG-A035 | local intent miss | 原 transcript 继续交 Qwen text；Guard 不改 prompt。 |
| WTAG-A036 | empty/failed STT | 不因 target_seen 强行视为有效命令。 |
| WTAG-A037 | follow-up / playback | Qwen、TTS、playback、display、follow-up owner 不被 Guard 接管。 |

### 10.7 资源与稳定性

| ID | 场景 | 必须断言 |
|---|---|---|
| WTAG-A038 | S3 AFE 并发 | reference ring/send 不导致新增 feed/fetch error、RX gap、capture overrun 或播放链回归。 |
| WTAG-A039 | NAS 持续 TV / observer failure | worker/queue/memory 有界，无逐窗积压；observer 异常或过载隔离，现有 PCM/STT 继续。 |
| WTAG-A040 | unload/supersede stress | worker/timer/anchor 全部可清理，无 stale endpoint。 |
| WTAG-A041 | 安静 A/B | Guard enabled 与 baseline 不出现固定 0.8～1.2 s 延迟台阶。 |
| WTAG-A042 | TV A/B | 真实 target 最后发声到 HA seal 的 p95 达到冻结目标，验证短命令也能在 TV 持续时确认 target 并正常结束。 |

## 11. Backend 放行门禁

### 11.1 CAMPPlus PASS 条件

CAMPPlus 只有同时满足以下条件才可作为 V1 production backend：

- 至少两个不同真人参与 wake→command；
- 无真人需要 enrollment；
- 同一套 threshold/decision rule 跨真人工作；
- `wake(A) -> command(A)` 与 `wake(A) -> TV/person B` 有可用分离度；
- 常用距离和音量均可用；
- 电视持续对白场景 false target 可接受；
- target end latency 达到约 1 s 级目标；
- 真实 NAS p95 跟得上 analysis step；
- uncertain/fallback 路径稳定。

任何一项不成立，都不能通过“给每个人单独录 profile/单独调阈值”补救。

### 11.2 CAMPPlus NO-GO 后路线

若主要失败来自：

- wake word 过短导致 embedding 不稳定；
- 同 speaker 的 wake/command 差异大；
- 跨用户无法共享可用阈值；
- TV/他人 false target 无法接受；

则下一 backend 方向固定为：

```text
wake-reference conditioned PVAD / target-activity model
```

其上层 API、状态机、server endpoint、生命周期合同保持不变。

## 12. 测试层级合同

后续实现计划至少拆成以下层级：

1. **纯领域状态机**
   - WAIT_ANCHOR / WAIT_TARGET / ACTIVE / GRACE / ENDED / FALLBACK；
   - target/non_target/uncertain/insufficient_speech/degraded；
   - hysteresis；
   - stale result；
   - session reset。

2. **Wake reference 单测 / host test**
   - ring wrap；
   - authoritative wake exactly-once；
   - wake_word_length + margin；
   - generation；
   - bounded payload/分片归属、组装与缺片 fallback；
   - reference failure 不阻塞 command PCM。

3. **AudioSessionManager / ingress**
   - side observer；
   - server logical end；
   - logical drain（含实时 consumer 已越过 requested_end）；
   - endpoint race；
   - late PCM；
   - late speech_end；
   - late MIC_SESSION_END；
   - stop-send failure。

4. **HA Pipeline 集成**
   - device endpoint；
   - server_target endpoint；
   - Sherpa normal STT_END；
   - local-first/Qwen；
   - follow-up anchor ownership；
   - new wake supersede。

5. **NAS backend**
   - CAMPPlus/PVAD benchmark；
   - bounded queue；
   - stale-drop；
   - failure/recovery；
   - multi-person empirical gate。

6. **真实 S3 + 真人 + TV**
   - 至少两真人；
   - 常用距离；
   - 电视常用音量对白；
   - 安静非回归；
   - TV 持续 endpoint；
   - CPU/内存/AFE 连续性；
   - 不允许通过 S3 播放测试污染本轮声学结果，除非对应验收步骤明确需要且用户允许。

模拟 decision 可以验证状态机，**不能替代多真人 + 真实 TV 的 backend 最终放行证据**。

## 13. 当前分支已有 B1～B4 的核销规则

| 已有批次 | 新矩阵裁决 |
|---|---|
| B1 Guard 状态机 | **部分复用。** 现有 state.py 从 WAIT_TARGET/DISABLED 开始，缺 WAIT_ANCHOR；grace 使用 now_ms 且 INSUFFICIENT_SPEECH 计入 missing_run。保留领域核心思路，按 C050/C052/C058 改 anchor 初始化与结束证据，不把旧 B1 测试当新合同通过。 |
| B2 server normal endpoint | **部分复用。** 已有 normal seal/drain/late-frame 处理；现有 test_server_target_endpoint_truncates_tail_and_survives_late_device_messages 仅覆盖未读尾部。需按 C073/C075/C082 补齐 cursor 边界及 coordinator speech-ended 收口，再核销 C069～C083。 |
| B3 non-owning PCM observer | **复用 seam。** 现有 observer 是同步直接调用且无异常隔离；接 worker 时按 C044 隔离异常，保持唯一 STT consumer 与 bounded/non-blocking side tap。 |
| B4 CAMPPlus probe | **只保留性能证据。** 原“缺固定用户 enrollment 样本所以 NO-GO”不再是新路线放行结论；需要新的 wake-anchor empirical gate。 |
| 原 B5+ | **停止。** 在新的实现计划生成前不得继续按旧计划实施。 |

## 14. 不得预写成既有能力的内容

| 项目 | 当前事实 | 后续允许 | 禁止 |
|---|---|---|---|
| Wake reference ring/transport | 当前生产 S3 尚未实现新设计所需 authoritative wake-reference payload | 最小扩展 S3 | 声称“现有 S3 已完整提供 wake anchor” |
| ephemeral anchor backend | 当前没有 production wake-conditioned target activity service | CAMPPlus probe 后接 adapter，或专用 PVAD | 把旧固定-user probe 直接当 PASS |
| 通用 threshold | 当前没有跨真人 wake-anchor 实测 | 多真人 + TV 冻结 | 用单用户阈值/网上阈值 |
| server normal endpoint | B2 已有实现 | 按新合同重新核销 | 因已提交就跳过 race/late-frame 验证 |
| overlap separation | 当前不具备 | 后续 TSE/TS-ASR 单独项目 | 把 speaker activity 说成已经分离电视声 |
| TV false wake | 当前 WakeNet 仍可能被 TV 合法词触发 | 后续 device-directed-speech 研究 | 在本 V1 宣称解决 |

## 15. V1 总放行门禁

只有以下条件全部满足，才可宣布 Wake-Anchored Target Activity Guard V1 可部署：

- 不存在固定 speaker enrollment/profile 依赖；
- 至少两个不同真人无需配置即可分别 wake 并成为本轮 target；
- authoritative wake reference 在 S3 上形成可靠、bounded、exactly-once；
- reference 传输不阻塞现有 command PCM；
- backend 在多真人 + TV 条件下存在统一可用 decision 区间；
- 若 CAMPPlus 不适合短 wake，已明确 NO-GO 并切换正确 backend，而不是恢复永久 enrollment；
- target activity worker 在真实 NAS 上实时、无持续 backlog；
- target end 在 TV 持续对白下能形成 server_target normal EOF；
- device endpoint 安静场景无固定新增等待；
- server seal 后 late PCM / late speech_end / late MIC_SESSION_END 不反杀 STT；
- uncertain/backend/reference/CPU 故障全部 fail-open；
- follow-up 可复用 anchor，新 wake 可安全 supersede；
- local intent / Qwen / playback / display / follow-up 非回归；
- S3 reference ring/send 不破坏现有 AFE 连续性；
- 生产默认不长期保存 wake/command PCM 或完整 speaker feature。

## 16. 后续文档边界

本合同矩阵重写完成后，下一步才允许：

1. 基于本矩阵重新拆分实现计划；
2. 明确哪些旧 B1～B4 commit 可直接复用、哪些需语义修订；
3. 先完成 wake-reference 数据面；
4. 再做新的多真人 + TV empirical backend gate；
5. backend PASS 后才接 production target-activity worker 与完整生命周期；
6. 最后做真实 S3/HA/NAS 端到端验收。

本矩阵不包含具体实现批次，不代表 wake-reference、ephemeral anchor 或新的 production backend 已经完成。

审查依据（e8e5966）：`esp32/firmware/main/s3_afe.c`、`p68_afe_flow.c`、`diagnostics.c`；`homeassistant/custom_components/tivoo/audio_session.py`、`assist_satellite.py`、`diagnostics.py`、`transport.py`、`target_speaker/state.py`；`tests/homeassistant/custom_components/tivoo/test_p68_local_session.py`。上述必要缺口在后续实现计划中核销，本次不改生产代码或增加功能边界。
