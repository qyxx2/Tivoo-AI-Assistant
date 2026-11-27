# Target Speaker Guard V1 设计

日期：2026-11-27  
分支：`feature/target-speaker-guard-v1`

## 1. 目标

在**不改变当前 ESP32-S3 固件人声识别链路**的前提下，提高电视、人声聊天等持续环境人声存在时的命令可用性。

当前稳定基线保持不变：

- S3 继续使用现有 SR AFE / AEC / WakeNet / VAD 路径。
- 不切换 FD AFE，不调整现有麦克风采集与播放调度。
- S3 继续发送现有 PCM、`speech_start`、`speech_end`。
- HA 继续使用现有 Sherpa ONNX Paraformer Device Endpoint 做最终 STT。
- HA 本地 intent、未命中后转 Qwen 的路由保持不变。

V1 只在 HA/NAS 侧增加一个旁路 Target Speaker Guard，用来回答两个问题：

1. 本轮命令窗口内是否真正出现过目标用户。
2. 目标用户是否已经停止讲话，即使环境中仍有其他人在说话。

## 2. 当前问题

现有本地命令链把 S3 的 `speech_end` 作为正常输入 EOF 的唯一来源。

当电视对白或其他持续人声进入麦克风时：

1. S3 可以正常唤醒并进入 command gate。
2. 环境人声持续使 VAD 保持 speech。
3. S3 长时间不给 `speech_end`。
4. HA 继续等待输入，最终触发当前约 15～17 秒的 speech timeout。
5. 即使用户实际只说了 1～2 秒命令，也无法及时进入 Sherpa 最终识别。

这不是普通静音 VAD 能解决的问题，因为电视对白本身也是有效人声。

## 3. V1 核心原则

### 3.1 Target Speaker Guard 是旁路，不串行阻塞主链

PCM 到达 HA 后同时进入：

```text
S3 SR AFE PCM
      |
      +----> 当前 HA ingress / Sherpa 最终识别
      |
      +----> Target Speaker Guard
```

Target Speaker Guard 不作为“开始上传 PCM”或“开始 Sherpa”的前置条件。

因此安静环境下仍优先由现有 S3 `speech_end` 正常结束输入，V1 不应给正常路径增加可感知延迟。

### 3.2 增加第二种合法 endpoint 来源

输入结束来源从单一：

```text
DEVICE_ENDPOINT
```

扩展为：

```text
DEVICE_ENDPOINT
SERVER_TARGET_ENDPOINT
```

- `DEVICE_ENDPOINT`：现有 S3 `speech_end`，保持原行为。
- `SERVER_TARGET_ENDPOINT`：HA/NAS 判断目标用户已结束讲话后，在当前已接收 PCM tail 处封口。

服务端 endpoint 必须是**正常 EOF**，不是取消 STT、异常中止或直接抛弃当前 Pipeline。

Sherpa 仍应正常 drain 已封口的输入并完成最终识别。

### 3.3 S3 endpoint 优先，服务端 endpoint 只做增强兜底

正常环境：

```text
用户说完
-> S3 speech_end
-> DEVICE_ENDPOINT
-> 现有路径
```

持续人声环境：

```text
用户说完
-> 环境人声仍持续
-> S3 仍保持 speech
-> Target Speaker Guard 判断目标用户已停止
-> SERVER_TARGET_ENDPOINT
-> Sherpa finalize
```

V1 不取消现有 S3 endpoint，也不改变它的判断参数。

## 4. Target Speaker Guard

### 4.1 身份基线

V1 使用目标用户的 speaker embedding 作为身份参考。

优先复用 NAS 侧现有语音技术栈中可用的 speaker embedding / speaker verification 能力；具体模型与阈值在后续合同和实现阶段通过实测确定，不在本设计中写死。

目标用户需要一次 enrollment：

- 录入多句不同内容；
- 覆盖正常使用距离和音量；
- 生成一个稳定的目标 speaker profile；
- 运行时只需要 profile/embedding，不要求长期保存 enrollment 原始录音。

V1 先只支持一个主要目标用户。

### 4.2 在线分析方式

对 HA 已收到的同一份 PCM 做滑动窗口 speaker similarity 分析。

初始设计范围：

- 分析窗口约 0.8～1.2 s；
- 步进约 0.2～0.3 s；
- 结果做短时间平滑，不能按单个窗口直接切换状态。

具体参数必须通过真实电视人声、安静环境、不同说话距离测试后锁定。

### 4.3 状态

Target Speaker Guard 至少维护：

```text
WAIT_TARGET
TARGET_ACTIVE
TARGET_GRACE
TARGET_ENDED
```

语义：

- `WAIT_TARGET`：command gate 已打开，但尚未确认目标用户。
- `TARGET_ACTIVE`：已确认目标用户正在讲话。
- `TARGET_GRACE`：最近窗口不再确认目标用户，进入短暂结束确认期。
- `TARGET_ENDED`：目标用户持续消失达到阈值，可触发 SERVER_TARGET_ENDPOINT。

环境里是否仍存在其他人声，不影响 `TARGET_ENDED` 的成立。

## 5. 命令开始策略

S3 的 `speech_start` 继续保留，但不再等价于“目标用户已经开始说命令”。

command gate 打开后：

```text
S3 speech_start / PCM arrival
        |
        v
Target Speaker Guard 等待目标用户
        |
        +-- 目标用户出现 -> TARGET_ACTIVE
        |
        +-- 在限定时间内始终未出现 -> no_target_speaker
```

这样电视自己持续讲话时，不应仅凭环境 speech 把整轮命令维持到 15～17 秒超时。

V1 的 no-target 等待时间应沿用当前首轮/续聊窗口思路，最终数值在实现前通过合同锁定。

## 6. 命令结束策略

只有在本轮已经进入过 `TARGET_ACTIVE` 后，Target Speaker Guard 才有权产生 SERVER_TARGET_ENDPOINT。

推荐初始目标：

- 目标用户最后一次可信活动后约 0.6～1.0 s 内结束；
- 不因单个低分窗口立刻封口；
- 低置信度或判断不稳定时回退给现有 S3 endpoint / timeout。

预期结果：

- 安静环境：新增延迟接近 0。
- 持续环境人声：用户说完后约 0.7～1.0 s 进入最终识别，而不是等待 15～17 s 超时。

## 7. PCM 边界处理

V1 只做**首尾边界裁剪**，不做内部语音分离。

记录：

- `first_target_time`
- `last_target_time`

最终送给 STT 的有效范围可保留小量 pre-roll / tail，避免切掉首尾音素。

示意：

```text
环境人声 | 目标命令 | 环境人声
         ^          ^
      first       last
```

只裁掉目标命令前后明显无关部分。

V1 不在命令内部按 speaker score 分段删音频，因为这样会破坏连续语音时间轴和音素。

是否需要对当前 HA ingress 增加可回看 ring buffer，应在后续实现设计中结合现有 `audio_subscription` / cursor 模型确定。

## 8. 与当前 HA 生命周期的结合点

当前代码要求：

- local STT 必须等 local input 正常 drain；
- 提前 `STT_END` 会被视作错误；
- `local_input_drained()` 当前本质上依赖设备 endpoint 后的 EOF。

V1 需要扩展这里的合同，而不是绕过它。

目标语义：

```text
S3 endpoint
   OR
HA server target endpoint
        |
        v
session.input_finished = true
        |
        v
consumer drain 到当前 tail
        |
        v
normal EOF
        |
        v
Sherpa STT_END
```

服务端封口后，应再通知/收尾 S3 当前 session，避免设备继续上传的数据重新进入已结束的本轮。

具体消息是否复用现有 stop-session 协议，留到合同矩阵阶段确认。

## 9. 与现有识别/路由的关系

Target Speaker Guard **不负责文本识别和意图判断**。

后半链保持：

```text
正常 EOF
-> Sherpa Paraformer 最终文本
-> HA 本地 sentence / intent
-> 本地命中：现有本地反馈
-> 未命中：现有 Qwen text 路径
```

因此 V1 的成功标准首先是：

- 能在持续其他人声下正确结束命令；
- 能降低命令前后环境人声污染；
- 不改变现有 STT / intent / Qwen 语义。

## 10. 失败与回退

Target Speaker Guard 必须是 fail-open 的增强层。

以下情况不得破坏现有链路：

- speaker model 未加载；
- enrollment profile 不存在；
- 推理异常；
- similarity 长时间不确定；
- CPU 临时过载。

出现上述情况时：

```text
Target Speaker Guard disabled/degraded
-> 完全回退现有 S3 speech_end + timeout 行为
```

不能因为 Guard 自身失败导致命令链不可用。

## 11. 性能约束

V1 主要运行在 HA/NAS，不增加 S3 AFE 负担。

要求：

- speaker inference 与现有 PCM ingestion 并行；
- 不在音频 ingress 回调中做阻塞推理；
- 不要求等待完整命令后再做 speaker 判断；
- 安静环境不能固定增加一个 speaker-verification 等待窗；
- Guard 的 CPU/内存预算后续用实机指标确定。

## 12. 可观测性

后续实现应在现有 Tivoo Control Center 中增加最小必要观测项：

- target speaker 首次确认时间；
- target speaker 最后活动时间；
- endpoint 来源：device / server_target / timeout；
- speaker similarity 的摘要值或判定，不记录原始 embedding；
- no_target_speaker；
- Guard degraded / fallback；
- 由 server endpoint 节省的等待时间。

默认不长期保存原始麦克风音频。

## 13. V1 明确不做

本阶段不做：

- 修改 ESP32-S3 固件；
- FD AFE；
- 调整当前 SR AFE / AEC / WakeNet / VAD；
- 完整 speaker diarization；
- TS-VAD 专用模型；
- Target Speaker Extraction；
- 两个人声重叠时的源分离；
- 流式 ASR 替换现有 Paraformer；
- 根据实时 ASR 文本提前执行命令；
- 多用户权限/身份系统。

其中“目标用户与电视同时讲话时把电视声真正分离掉”属于后续阶段，不作为 V1 成功条件。

## 14. V1 验收方向

后续合同和测试至少覆盖：

1. 安静环境原链路不退化，仍由 device endpoint 正常结束。
2. 电视持续讲话、用户说一个短命令时，用户说完后能够由 server target endpoint 正常 finalize。
3. 只有电视讲话、目标用户未出现时，不应一直维持到当前长 speech timeout。
4. 用户说话结束后电视继续讲话，不应阻止本轮结束。
5. Guard 不确定或故障时完整回退原路径。
6. 服务端 endpoint 必须产生正常 Sherpa EOF，不得表现为 Pipeline/STT error。
7. 原 HA 本地 intent / Qwen 路由结果不因 Guard 引入而改变。
8. 正常安静场景新增可感知延迟应接近 0。

## 15. 后续文档顺序

本设计确认后，再分别补：

1. Target Speaker Guard V1 合同矩阵；
2. 模型/阈值与 enrollment 的实测合同；
3. server endpoint 与现有 ingress 生命周期合同；
4. 分批实现计划。

本文件只定义第一版总体方向，不开始具体实现。
