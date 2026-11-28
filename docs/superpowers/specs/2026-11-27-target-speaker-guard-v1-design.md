# Wake-Anchored Target Activity Guard V1 设计

日期：2026-11-28
分支：`feature/target-speaker-guard-v1`

> 本文件重写原 `Target Speaker Guard V1` 上位设计。
> V1 不再使用“预先 enrollment 的固定目标用户 / 永久 speaker profile”作为核心条件，而改为：**由本轮真实唤醒词自动建立临时说话人锚点，只跟踪“刚刚唤醒设备的人”是否仍在讲话。**
>
> 当前分支名和文件名暂不改动，避免仅为文档重写扩大 Git 范围；后续合同矩阵重写时再统一命名。

## 1. 目标

解决当前真实故障：

- 电视对白、真人聊天等持续环境人声存在时，ESP32-S3 可以正常唤醒；
- 用户实际只说了很短的命令；
- 环境中的其它人声继续让现有 VAD 保持 speech；
- S3 无法及时发送 `speech_end`；
- HA 最终等待到约 15～17 s 的 speech timeout，本轮没有正常进入最终 STT。

V1 的目标不是识别“主人是谁”，也不是建立用户权限系统，而是回答两个与本轮会话直接相关的问题：

1. **当前命令是否由刚刚触发 WakeNet 的同一说话人开始。**
2. **这个说话人是否已经停止讲话，即使环境中仍然存在其它人声。**

目标行为：

```text
任意用户说出合法唤醒词
        |
        v
本轮 wake speaker 自动成为临时 target
        |
        v
命令期间只跟踪该 target 的 activity
        |
        +-- target 仍在讲话 -> 保持本轮
        |
        +-- target 已结束、电视仍讲话 -> SERVER_TARGET_ENDPOINT
```

不要求预先注册任何人的声音。

## 2. 已确认的真实基线

### 2.1 当前 S3 已经具有双麦空间前端

当前 S3 使用 ESP-SR 2.6.1，实际 AFE 配置为双麦 `MMNR`：

```text
2 x microphone
    |
    v
AEC
    |
    v
SE / BSS
    |
    v
VADNet
    |
    v
WakeNet
    |
    v
single enhanced fetch PCM
```

当前代码已确认：

- `AFE_TYPE_SR`
- `AFE_MODE_HIGH_PERF`
- `aec_init=true`
- `se_init=true`
- `ns_init=false`
- `vad_init=true`
- `wakenet_init=true`
- 2 mic + 1 playback reference
- fetch output 为 16 kHz mono S16LE

因此本问题不能归因于“系统完全没有 BSS / 双麦增强”。

### 2.2 ESP-SR 输出已经是动态选择后的 target-channel PCM

ESP-SR `afe_fetch_result_t.data` 明确定义为 target-channel audio。

当前库还提供：

- `WAKENET_DETECTED`
- `WAKENET_CHANNEL_VERIFIED`
- `trigger_channel_id`
- `fixed_output_channel`
- `vad_enable_channel_trigger`

但历史真实串口证据中，同一次或不同次 wake 的 `trigger_channel_id` 会出现 0 / 1 / 2，并且 `DETECTED` 与 `CHANNEL_VERIFIED` 之间也可能变化。

因此 V1 **不得把 `trigger_channel_id` 解释成稳定物理方位或固定麦克风编号**，也不得在 wake 后自行锁死某个 BSS channel。

空间前端仍由 ESP-SR 自己动态处理。

### 2.3 当前失败点是“目标说话人结束”不可见

2026-11-27 的真实现场证据已经确认：

- 电视播放持续人声时，S3 feed/fetch、Wi-Fi 上传均正常；
- 两轮命令最终进入 speech timeout；
- 暂停电视后，同一语音链可以在约 1～2 s 内正常结束并完成 STT。

当前最符合证据的机制是：

```text
BSS 已降低部分干扰
    |
    v
仍有电视人声残留
    |
    v
普通 VAD 继续判定“有人说话”
    |
    v
它不知道“刚才唤醒设备的人已经结束”
```

因此 V1 不再尝试用普通 VAD 阈值、固定超时或固定 BSS channel 解决该问题。

## 3. 核心设计：Wake-Anchored Target Activity

### 3.1 target 的定义

V1 的 target 不是某个预先登记的用户。

每次新的合法 wake 都动态定义：

```text
target speaker = 本轮触发合法 WakeNet 确认的说话人
```

例如：

```text
A: “唤醒词”
-> 本轮 target = A

下一轮

B: “唤醒词”
-> 本轮 target = B
```

A、B 都不需要提前 enrollment。

### 3.2 target 生命周期

target identity 只存在于当前会话生命周期：

```text
wake confirmed
-> create ephemeral wake anchor
-> command turn
-> optional follow-up turns
-> conversation/session terminal
-> destroy wake anchor and runtime features
```

如果在旧会话中又发生一次新的合法 wake：

```text
new wake
-> old target invalid
-> new wake speaker becomes new target
```

V1 不长期保存：

- wake 原始 PCM；
- speaker embedding；
- target profile；
- 用户身份记录。

### 3.3 不再存在 enrollment

原设计中的以下能力全部取消：

- 固定“主要目标用户”；
- enrollment 多句录音；
- 持久化 speaker profile；
- profile/model fingerprint 绑定；
- 针对单个用户校准 threshold；
- profile 缺失导致 Guard disabled。

V1 的产品能力必须天然支持“任何能够合法唤醒设备的人”。

## 4. Wake Reference

### 4.1 来源

S3 在常驻 AFE fetch 路径上维护一个很小的增强 PCM ring buffer。

缓存内容是：

```text
ESP-SR fetch result->data
16 kHz
mono
S16LE
```

不是未经 AFE 处理的双麦原始数据。

建议设计范围：

- 保留最近约 1.5～2.0 s；
- 约 48～64 KiB；
- 优先放 PSRAM；
- 不影响现有 AFE feed/fetch 的实时性。

第一版沿用 B5 已实现的 2000 ms bounded history 上限；若实际出现 wake 词被截断、TV 前史污染或不必要内存占用，再按诊断结果调整。

### 4.2 形成 anchor 的时机

多麦 WakeNet 只有在当前项目既有规则确认合法 wake 后，才形成本轮 wake reference。

WakeNet 提供的 `wake_word_length` 可作为 wake 区间的辅助信息，但 V1 不假设：

```text
verified_sample - wake_word_length
```

一定就是绝对精确的 wake 起点。

实际 reference 应保留必要的前后冗余，避免因为 WakeNet 的确认延迟或 BSS/VAD 缓存把 wake 语音裁坏。

### 4.3 传输

合法 wake 后，S3 只额外发送一次 bounded wake-reference 数据：

```text
session_id
wake reference sample range / metadata
wake_word_length
enhanced PCM
```

不得：

- 持续上传待机 PCM；
- 上传完整双麦 raw；
- 将 wake reference 写入长期日志；
- 因 reference 上传阻塞现有音频 ingress。

具体 wire message 是否新增或复用现有协议，由后续合同矩阵决定。

## 5. Target Activity Backend

### 5.1 Backend 只负责“本轮同一说话人 activity”

backend 输入：

```text
wake reference
+
command sliding PCM
```

backend 输出只允许表达：

```text
target
non_target
uncertain
insufficient_speech
degraded
```

它不负责：

- STT；
- intent；
- 用户授权；
- 权限判断；
- 多用户账户；
- 语音内容理解。

### 5.2 第一候选：现有 CAMPPlus 技术栈

当前 NAS 真实环境已经确认：

- `sherpa_onnx 2.0.1`
- 有 `SpeakerEmbeddingExtractor`
- 有 `SpeakerEmbeddingManager`
- CAMPPlus 在真实 NAS CPU 上可满足实时滑窗预算。

已测得的大致推理量级：

- 800 ms window：p95 `92.97 ms`；
- 1000 ms window：p95 `109.33 ms`；
- 1200 ms window：p95 `129.04 ms`。

以上为 B8 使用 exact retained CAMPPlus model 在真实 NAS / `sherpa_onnx 2.0.1` / CPU / 1 thread 上的结果。

因此 V1 第一候选可以是：

```text
wake reference
-> ephemeral speaker embedding

command PCM window
-> embedding
-> similarity(wake_anchor, current_window)
-> target / non_target / uncertain
```

但 **CAMPPlus 只是候选 backend，不是设计硬依赖。**

### 5.3 第一版采用行业经验 bootstrap，而不是把本地声学 A/B 设为实现前置

CAMPPlus/3D-Speaker 本身是成熟的 speaker-verification embedding 路线；sherpa-onnx 的公开 speaker-identification 示例同样使用 embedding + cosine threshold，并明确 threshold 需要按具体场景调整。公开实现的示例阈值并不一致，例如 sherpa-onnx 常见示例默认约 `0.6`，ModelScope CAMPPlus 示例约 `0.31～0.33`。因此应复用成熟方法，而不是把某个公开数字当作本项目的绝对真值。

V1 改为两阶段：

```text
Engineering bootstrap
-> CAMPPlus + cosine similarity + uncertain band + hysteresis
-> 使用当前真实 NAS 已验证的 window/step 性能范围
-> 参数统一、可配置、fail-open
-> 允许继续实现 B9+

实际使用
-> 观察 false target / missed target / endpoint latency
-> 出现可复现问题时再做针对性真人 + TV 采样
-> 调整统一 threshold/window/grace/tail
-> 若 CAMPPlus 短 wake 本身不适用，再替换 backend
```

第一版不要求先组织“两名真人 + TV”的完整实验才允许实现或部署。真实 A/B 从**前置硬门禁**改为**问题驱动的声学校准手段**。

Bootstrap 原则：

- backend/model 先固定为 `3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`，SHA-256 `e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25`；
- anchor slice、window/step 使用当前 probe 的保守默认值作为第一版起点，不宣称已由本房间统计最优；
- target/non_target 之间必须保留 `uncertain` 区间；
- target enter/end 使用多窗确认，不允许单窗驱动终态；
- backend/reference/queue/持续 uncertain 任一失去可靠性立即 fail-open；
- 所有人使用同一套配置，不引入 per-user threshold；
- `no-target` 继续关闭，除非以后有专门真实证据证明它不会把漏检短命令提前取消。

第一版直接给出可运行的 bootstrap 参数，避免 B9 再因为“没有冻结值”停住：`target_threshold=0.45`、`non_target_threshold=0.20`、`target_confirmations=2`、`end_confirmations=3`、`target_end_grace_ms=500`、`tail_ms=250`、`analysis_freshness_ms=500`、`persistent_uncertain_ms=2000`。这些值的设计取向是 **false target 优先保守，拿不准就 uncertain/fail-open**；实际使用出现问题时统一调整，不做 per-user tuning。

行业参考：

- sherpa-onnx Speaker Identification 文档/示例：threshold 控制 false accept / false reject，需要按 use case 调整；Python 示例常见默认 `0.6`：https://k2-fsa.github.io/sherpa/onnx/speaker-identification/
- ModelScope `iic/speech_campplus_sv_zh-cn_16k-common`：官方示例允许自定义 threshold，并示例 `thr=0.31`：https://www.modelscope.cn/models/iic/speech_campplus_sv_zh-cn_16k-common
- 3D-Speaker/CAM++：speaker verification / embedding 是成熟公开路线：https://github.com/modelscope/3D-Speaker

如果实际使用证明短 wake reference 的 embedding 在本场景中持续失效，正确路线仍是：

```text
CAMPPlus 实际问题被复现
-> 针对问题采样与复核
-> 统一参数无法修正
-> 换 wake-reference conditioned PVAD / target-activity backend
```

不得因为 CAMPPlus 不适合短 wake reference，就重新退回永久 enrollment。

## 6. Guard 状态机

V1 保留一个每 MIC session 独立的 target activity 状态机：

```text
WAIT_TARGET
TARGET_ACTIVE
TARGET_GRACE
TARGET_ENDED
FALLBACK
```

语义：

- `WAIT_TARGET`：wake anchor 已建立，命令窗口已打开，但 command PCM 尚未确认 wake speaker。
- `TARGET_ACTIVE`：当前窗口有连续可信证据属于本轮 wake speaker。
- `TARGET_GRACE`：最近窗口暂时不再确认 target，进入短暂结束确认期。
- `TARGET_ENDED`：target 持续消失达到要求，可触发 server endpoint。
- `FALLBACK`：backend / reference / 推理结果失去可靠性，本轮完全交回现有 device endpoint / timeout。

状态机不得按单个窗口的瞬时分数直接结束本轮。

## 7. 命令开始策略

S3 的 `speech_start` 继续保留，但其语义只是：

```text
AFE/VAD 认为 gate 后出现了 speech
```

它不再等价于：

```text
wake speaker 已开始说命令
```

命令窗口：

```text
wake anchor ready
        |
        v
S3 speech_start / PCM
        |
        v
WAIT_TARGET
        |
        +-- wake speaker confirmed -> TARGET_ACTIVE
        |
        +-- 只有其它人声 -> 保持 WAIT_TARGET
        |
        +-- 长时间无法可靠判断 -> fallback / no-target policy
```

`no_target_speaker` 第一版保持关闭；它不是 B9+ 的前置能力。只有以后真实使用证明“wake 后无 target command”可与漏检短命令稳定区分时，才单独启用并校准首轮/follow-up 预算。

## 8. 命令结束策略

只有本轮已经进入过 `TARGET_ACTIVE` 后，Target Activity Guard 才有资格产生：

```text
SERVER_TARGET_ENDPOINT
```

典型电视场景：

```text
用户: 唤醒词
-> wake anchor = 用户

用户: 命令命令命令
电视: ----------------持续对白----------------

target activity:
      T  T  T  T  N  N  N
                  |
                  v
             TARGET_GRACE
                  |
                  v
             TARGET_ENDED
                  |
                  v
        SERVER_TARGET_ENDPOINT
```

普通 VAD 此时即使仍然是 speech，也不阻止结束。

目标时间仍是：

- target 最后一次可信活动后约 1 s 级完成 server endpoint；
- 不因为一次短暂停顿就误封口；
- 第一版 grace / hysteresis / threshold 使用保守 bootstrap 配置并保持可调；只有实际出现误封口、漏检 target 或延迟不可接受时才触发针对性真人 + TV 校准。

## 9. Endpoint 合同

输入仍有两个合法 normal EOF 来源：

```text
DEVICE_ENDPOINT
SERVER_TARGET_ENDPOINT
```

### 9.1 DEVICE_ENDPOINT

现有 S3 `speech_end`：

```text
用户说完
-> ESP-SR VAD 正常结束
-> device endpoint
-> 旧链路
```

安静环境下始终优先走这一条。

V1 不允许为了等 target backend，给所有正常命令固定增加 0.8～1.2 s 延迟。

### 9.2 SERVER_TARGET_ENDPOINT

仅用于：

```text
target 已结束
+
环境中其它人声让 S3 VAD 继续 speech
```

服务端 endpoint 必须：

- atomically seal 当前 logical input；
- 产生 normal EOF；
- 让 Sherpa 正常 drain；
- 不表现为 STT error；
- 不通过 abort/clear 模拟 EOF；
- seal 后丢弃同 session 的 late PCM；
- best-effort 通知 S3 停止当前 capture。

当前分支已经实现的 server normal endpoint 方向继续作为该设计基础。

## 10. PCM 数据面

V1 只解决：

- target 命令开始边界；
- target 命令结束边界。

第一版明确**不做命令内部逐窗删音频**。

禁止：

```text
某一窗口 non_target
-> 直接删除该 200 ms / 300 ms PCM
```

原因是 speaker activity 判断存在抖动，误删命令内部音频会直接破坏音素和 STT。

第一版应保持：

```text
环境人声 | 目标命令连续 PCM | 环境人声
         ^                  ^
       logical start      logical end
```

只做首尾边界控制。

如果后续真实 A/B 证明“正确 endpoint 后，target 与电视同时讲话仍导致 transcript 明显污染”，那属于下一阶段 Target Speech Extraction / target-speaker ASR，不在 V1 内解决。

## 11. 与现有 HA / STT / Qwen 的关系

Target Activity Guard 不改变后半链：

```text
normal EOF
-> Sherpa Paraformer final transcript
-> HA local intent
-> local hit: existing local response
-> local miss: existing Qwen text path
```

Guard 不：

- 改 prompt；
- 修改 transcript；
- 提前执行 intent；
- 取代 Sherpa；
- 直接调用 Qwen。

V1 只改变“什么时候认为本轮输入已经正常结束”。

## 12. Backend 部署位置

重推理不得放进 HA event loop。

推荐结构：

```text
HA audio ingress
     |
     +----> existing Sherpa path
     |
     +----> bounded target-activity observer
                    |
                    v
            local NAS worker/service
```

要求：

- 单机内网；
- 本地 CPU；
- 有界队列；
- 不允许逐 20 ms 包触发一次重 HTTP / IPC 请求；
- 按分析 step 批量形成窗口；
- worker 处理不过来时丢弃 stale window / fallback；
- 不允许积压几秒后再用旧 score 触发 endpoint。

当前分支已经实现的 non-owning local PCM observer 可继续作为数据面入口。

## 13. Follow-up 与重新唤醒

### 13.1 Follow-up

同一次连续对话中，默认允许复用当前 wake anchor：

```text
wake
-> turn 1
-> follow-up turn 2
-> follow-up turn 3
```

每个 MIC session 的状态机仍独立 reset，但 anchor 可属于 conversation owner。

是否每个 follow-up 都要求重新确认 target，后续合同矩阵定义。

### 13.2 新 wake

任何新的合法 wake 都拥有更高优先级：

```text
old conversation
   |
new wake
   |
   v
old anchor invalid
new anchor created
new speaker becomes target
```

这样 TTS 打断和不同家庭成员接管设备都不需要永久用户 profile。

## 14. 失败与回退

Guard 必须 fail-open。

以下情况均不能破坏现有稳定路径：

- wake reference 缺失；
- reference 音质不足；
- backend 未加载；
- inference exception；
- similarity / classifier 长时间 uncertain；
- worker backlog；
- CPU 短时过载；
- IPC/service 断开。

处理：

```text
GuardState = FALLBACK
-> 禁止本轮 server target endpoint / target no-command 决策
-> 完整回退现有 S3 speech_end + timeout
```

不得：

- 因 Guard 故障取消正常命令；
- 把 uncertain 当 non_target；
- 用过期 score 封口；
- 静默执行错误 target endpoint。

## 15. 性能约束

V1 要求：

- S3 只增加很小的 enhanced PCM ring 和一次 wake-reference 发送；
- 不增加第二套 AFE；
- 不重做 BSS/AEC；
- 不在 S3 上跑 speaker embedding；
- NAS inference 与现有 PCM ingest 并行；
- 安静场景不得固定增加 speaker 判断等待；
- TV 场景 target end -> server endpoint 目标约为 1 s 级；
- worker 必须实时跟上所选分析 step，无持续 backlog。

B8 已在真实 NAS 上确认 CAMPPlus 800/1000/1200 ms 窗口推理 p95 均低于 250 ms step；第一版以此作为工程放行依据。集成后的 queue/memory/持续负载仍在最终验收中检查。

## 16. 可观测性

Control Center 后续只增加必要观测：

- wake anchor 是否成功建立；
- target 首次确认时间；
- target 最后活动时间；
- target decision 摘要；
- endpoint source：device / server_target / timeout / cancel；
- Guard fallback/degraded reason；
- server endpoint 节省的等待时间；
- worker queue/backlog 摘要。

默认禁止展示或长期保存：

- wake raw PCM；
- command raw PCM；
- 原始 embedding；
- 可用于持久识别某人的 speaker profile。

## 17. V1 明确不做

本阶段不做：

- 永久 speaker enrollment；
- 固定主人声纹；
- 多用户账户 / 权限认证；
- 根据声纹限制谁能控制 HA；
- 自行锁死 ESP-SR `trigger_channel_id`；
- 自己实现第二套 beamformer / BSS；
- 修改当前 SR AFE 为 FD；
- 同时开启 NSNet 与现有 BSS；
- 完整 speaker diarization；
- Target Speech Extraction；
- 两个人声真正重叠时的源分离；
- target-speaker ASR；
- 替换现有 Paraformer；
- 根据流式文字提前执行命令。

## 18. 已知不能由 V1 解决的边界

### 18.1 电视自己说出合法唤醒词

若电视节目本身清晰说出合法 wake word：

```text
TV says wake word
-> WakeNet legally wakes
-> TV becomes this session's wake anchor
```

这是 false wake / device-directed speech 判定问题。

V1 不应声称可以区分“真人对设备说”与“电视里的人说”。

### 18.2 真正重叠语音

如果 target 和电视在同一时间讲话：

```text
target + TV overlap
```

V1 可以尝试判断 target 是否仍然 active，但不能把 TV 波形从混合 PCM 中真正剥离。

如果 endpoint 修复后 STT 仍因 overlap 明显失败，下一阶段才评估：

- wake-conditioned Target Speech Extraction；
- target-speaker ASR；
- 更高阶多麦空间前端。

## 19. V1 验收方向

V1 验收分为两个层级。

**第一版工程放行（阻断项）**：

1. 无 enrollment/profile 依赖，任意合法 wake 都按相同流程建立 ephemeral anchor。
2. 安静环境仍优先由 device endpoint 完成，不出现固定新增等待。
3. CAMPPlus provider、window scheduler、状态机、server normal EOF 与现有 local-first/Qwen 链完整接通。
4. 单窗口不得直接进入/结束 target；uncertain、backend/reference/queue 故障全部 fail-open。
5. `no-target` 默认关闭。
6. NAS worker 在真实 CPU 上能持续跟上 bootstrap analysis step。
7. server endpoint 产生 Sherpa normal EOF，不表现为 pipeline/STT error。
8. local intent / Qwen / playback / follow-up 语义不因 Guard 引入而改变。
9. 生产参数集中配置并可回滚；不得把 bootstrap 参数写成“本房间已统计验证”。

**声学校准（非 B9+ 前置）**：

- 两个以上真人的 wake→command 泛化；
- wake(A) 与 TV/person B 的分离度；
- 不同距离/位置/电视音量；
- false target、missed target、自然停顿和 target-end 延迟。

这些场景优先在真实使用出现问题时再采样。若问题可通过参数调整解决，更新统一 bootstrap 配置；若短 wake CAMPPlus 本身无法形成可用分离，再切换 wake-conditioned PVAD。不得用永久 enrollment 补救。

## 20. 当前分支已有工作的处理原则

本设计重写后，对已完成批次的语义判断如下：

- 原 B1 target speaker 状态机：**状态核心可复用，但“固定 enrolled 用户”语义必须在后续合同中重写。**
- B2 server normal endpoint：**继续保留，是新设计的必要基础。**
- B3 non-owning PCM observer：**继续保留，是新设计的必要数据面 seam。**
- B4 CAMPPlus probe：**保留为 NAS 性能证据，但原 fixed-user separation NO-GO 不等于新 wake-anchor 路线的最终结论。**
- 原 B5 及以后：**不得按旧设计继续执行。**

## 21. 后续文档顺序

本设计修订后的执行顺序：

1. 合同矩阵把 B8 从“多真人声学硬门禁”改为“工程 bootstrap 门禁”；
2. B8 以模型 fingerprint、真实 NAS compute budget、成熟 speaker-verification 模式、保守可配置参数和 fail-open 作为 B9+ 放行依据；
3. B9～B12 继续实现 production provider、scheduler、conversation lifecycle 与 server_target normal EOF；
4. B13 `no-target` 默认跳过，除非以后有专门实证再开启；
5. B14～B16 完成可观测性、UI 与工程集成验收；
6. 真人 + TV 多条件 A/B 作为问题驱动 calibration，不再阻塞前述开发。

本文件只定义新的 V1 总体方向，不代表 wake-reference、ephemeral anchor 或新 backend 已经实现。
