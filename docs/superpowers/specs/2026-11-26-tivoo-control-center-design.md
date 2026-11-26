# Tivoo Control Center 高层设计与规划

> 基线：`main@06ac14b`
>
> 功能分支：`feature/tivoo-control-center`
>
> 本文只定义产品边界、总体架构、数据模型方向和性能约束。具体接口字段、状态机合同、测试门禁和分批实施步骤由后续合同矩阵与执行计划单独定义。

## 1. 目标

新增一个以内嵌 Home Assistant 页面为主的 **Tivoo Control Center**，作为当前 Tivoo AI Assistant 项目的统一观察入口。

它只解决四类需求：

1. **项目运行状态**：快速确认 S3、Classic/Tivoo、Sherpa STT、Qwen、Qwen→HA MCP 等关键能力当前是否可用。
2. **对话流水账**：用非专业化、可直接阅读的方式记录每一轮用户输入、本地处理、Qwen 回复和工具执行结果。
3. **耗时观测**：每一轮对话直接展示总耗时；展开后查看本轮实际经过的各链路分段耗时。
4. **Tivoo 基础控制**：复用当前 HA Tivoo services，提供常用音量、亮度、屏幕、表情、文字、倒计时等控制。

该页面不是 NAS 管理器、Docker 管理器、通用监控平台或完整日志基础设施。

## 2. 宿主与总体架构

继续以 `homeassistant/custom_components/tivoo` 作为唯一管理后端。

原因：

- Tivoo 集成已经持有 ESP32-S3 诊断连接和 `device_status`。
- Sherpa STT、本地 HA intent、Qwen fallback、播放 owner 和续聊生命周期均经过 HA。
- Qwen Bridge 已能观察最终 transcript、tool.call 生命周期、PCM/播放终态和现有 timing mark。
- Tivoo 控制已经全部通过 HA service 暴露。
- 不需要再引入独立容器、独立进程或第二套控制 API。

高层结构：

```
Home Assistant
└─ custom_components/tivoo
   ├─ 现有语音与设备运行时
   ├─ Control Center observation layer
   │  ├─ conversation event / turn summary
   │  ├─ timing summary
   │  ├─ health snapshot
   │  └─ small technical log buffer
   └─ 内嵌前端 panel
      ├─ 状态
      ├─ 日志
      └─ Tivoo
```

观察层只能读取或旁路记录现有生命周期事件，不成为语音、播放、控制或续聊的决策者。

## 3. 页面信息架构

只保留三个主页面，手机优先。

### 3.1 状态

首页只回答“项目当前是否正常工作、哪里不可用”。

建议展示：

- ESP32-S3：在线/离线、Wi-Fi、7777/7778、固件、uptime。
- Classic ESP32 / Tivoo SPP：连接状态。
- Sherpa STT：device endpoint 能力是否可用。
- Qwen：Realtime/Gateway health 是否正常。
- Qwen→HA MCP：Frontend MCP / Home Assistant server 是否 ready。
- HA Tivoo integration：运行时是否 loaded。
- 最近一次对话：成功/失败、用户文本、路径、本轮总耗时。
- 最近一次异常：极简摘要。

这里显示的是 **能力健康**，不是 Docker 容器是否 Up。

不提供容器启动、停止、重启、Shell 或 NAS 管理能力。

### 3.2 日志

日志页默认进入“对话”视图，而不是技术日志。

核心筛选建议：

- 类型：全部 / 对话 / 工具 / 异常 / 技术。
- 来源：全部 / 本地 / Qwen / S3 / Sherpa。
- 路径：全部 / 本地处理 / Qwen处理。
- 结果：全部 / 成功 / 失败。
- 时间：最近 1 小时 / 今天 / 7 天。
- 文本搜索。

INFO / WARNING / ERROR 只作为“技术”视图中的次级筛选，不作为日常对话日志的主要组织方式。

### 3.3 Tivoo

直接复用现有 HA services，不建立第二套控制协议。

首页只放常用能力：

- 音量。
- 亮度。
- 屏幕开关。
- 常用表情/心情。
- 显示文字。
- 倒计时开始/停止。

低频能力可折叠到“更多 Tivoo 功能”，避免把历史所有 service 全铺在手机页面上。

## 4. 对话流水账是第一等数据

不从原始 INFO 日志再解析出对话，而是在实际运行路径上产生结构化的“本轮记录”。

每一轮对话都独立建立一份 turn record。

**续聊也必须按轮拆开。** 即使复用同一 Qwen socket 或 parent session，每次新的用户发言都形成新的 turn record、独立总耗时和独立分段耗时。

默认列表形态：

```
18:35:21  「现在几点了」                 1.32 s  成功 >
18:37:08  「关闭客厅灯」                 1.86 s  成功 >
18:38:42  「那明天呢？」                 2.11 s  成功 >
```

展开一轮后显示最简洁的可读流水：

```
18:37:08  你：关闭客厅灯
18:37:09  本地：未匹配，交给 Qwen
18:37:09  工具：关闭 客厅灯 ✓
18:37:10  Qwen：已经关闭了。
```

本地命中示例：

```
18:40:12  你：打开饮水机
18:40:13  工具：打开 饮水机插座 ✓
18:40:13  本地：已完成
```

查询示例：

```
18:42:31  你：饮水机开着吗
18:42:32  本地：饮水机插座目前已开启
```

日常视图中不显示 generation、responseId、turnId、PCM bytes 等内部字段。

## 5. 对话与工具事件来源

数据必须来自实际执行位置，不从自然语言猜测。

### 5.1 用户文本

当前 Sherpa STT 最终文本已经进入 `turn.transcript`，直接作为本轮用户文本。

### 5.2 HA 本地路径

当前 `LocalRouteResult` 已能区分：

- `action_done`
- `partial_action_done`
- `query_answer`
- `error`
- local miss

流水账记录本地处理结果和实际返回 speech。

对于本地动作的具体工具/实体记录，后续合同矩阵应规定在 **真实动作执行结果产生的位置** 生成规范化 action event，不能根据用户文本推断“可能调用了哪个实体”。

### 5.3 Qwen 路径

当前 Qwen Bridge 已能直接观察：

- `transcript.final` 的 assistant 最终文本。
- `tool.call` 的 name、callId、status。
- tool failure result。
- Qwen response terminal。
- 实际播放终态。

这些事件转换为面向用户的简洁记录，不修改 Qwen 原有生命周期。

### 5.4 工具名称展示

内部工具名可以保留用于技术详情，但对话流水账默认应经过简单映射，例如：

```
mcp__homeassistant__HassTurnOn
→ 打开 客厅灯

SetBrightness
→ Tivoo 亮度设为 30%
```

映射失败时再回退到原工具名，不能伪造自然语言含义。

## 6. 每轮总耗时

每个 turn 在列表中直接展示 **本轮总耗时**。

总耗时必须以 HA 运行时的单调时钟为依据，不使用：

- 浏览器收到数据的时间差。
- 不同机器 wall clock 的直接相减。
- 日志文本时间戳反推。

### 6.1 总耗时定义方向

首轮和续聊都使用同一原则：

**从本轮实际开始接收/处理用户命令的既有生命周期起点，到本轮用户可感知响应真正完成的终点。**

不同路径的终点不同：

- 本地 action：真实 action 结果 + 本地 ACK 播放完成。
- 本地 query：动态 TTS 实际播放完成。
- Qwen：最终回答对应的实际 playback completed。
- 无播放失败：在本轮明确失败/终止时结束，并标记失败。

后续合同矩阵需要冻结精确起点/终点事件，避免实现阶段出现多个“总耗时”口径。

## 7. 分链路耗时

点击某轮总耗时可展开本轮实际经过的耗时细项。

只展示本轮真正走过的链路，不为了固定表格填充大量 0 ms / N/A。

### 7.1 本地 action 路径示意

```
总耗时                         1.24 s
├─ 语音识别 STT               530 ms
├─ HA 本地识别/执行            42 ms
├─ ACK 开始等待               110 ms
└─ ACK 实际播放               558 ms
```

### 7.2 本地 query 路径示意

```
总耗时                         1.91 s
├─ 语音识别 STT               510 ms
├─ HA 本地查询                 36 ms
├─ TTS 首音频                  410 ms
└─ 实际播放至完成             954 ms
```

### 7.3 Qwen 路径示意

```
总耗时                         2.48 s
├─ 语音识别 STT               520 ms
├─ HA 本地判断                  18 ms
├─ Qwen 首响应                 690 ms
├─ 工具调用（若有）            340 ms
├─ Qwen 首音频                 180 ms
└─ 实际播放至完成             732 ms
```

具体分段边界以后由合同矩阵按真实现有事件冻结。

同一轮出现多个工具调用时，可以：

- 总览显示“工具调用 640 ms / 2 次”。
- 展开二级详情后再显示每个工具各自结果与耗时。

不要为了展示耗时而改变现有串并行关系。

## 8. 耗时采集原则

性能优先。

优先复用当前已经存在的：

- turn/context 创建时间。
- Qwen owner `mark()`。
- STT/pipeline 生命周期事件。
- tool.call 生命周期。
- AUDIO_STATE / playback completed。
- retire/cleanup 时机。

只在关键事件发生时调用一次单调时钟并写入小型 dict。

禁止：

- 高频定时采样。
- 为计时额外创建网络请求。
- 为每个 PCM chunk 打点。
- 为每个 transcript.delta 持久化。
- 为 UI 单独复制音频数据。
- 从完整日志文本重新解析 timing。

最终在本轮结束时一次性计算 summary。

## 9. 状态聚合

状态页尽量采用“现有状态 + 按需健康检查”，不持续制造后台负载。

### 9.1 本地已有状态

直接读内存：

- ESP32 connection adapter states。
- `device_status`。
- SPP/Tivoo 状态。
- integration runtime 状态。

### 9.2 Qwen

复用现有 Gateway `/api/health`。

只提取项目需要的信息，例如：

- Gateway ready。
- Frontend MCP initialized/ok。
- Home Assistant MCP server ready。
- tool 数量（仅作为状态辅助，不作为正确性唯一判断）。

### 9.3 Sherpa

使用轻量的现有 Wyoming Describe / device endpoint 可用性检查。

不启动额外 sidecar，不检查 Docker Engine。

### 9.4 刷新策略

不设置常驻高频轮询任务。

建议：

- 页面请求状态时即时返回 HA 内存状态。
- Qwen/Sherpa 外部 health 结果做短 TTL 缓存。
- 前端打开状态页时低频刷新，例如约 10–15 秒。
- 页面无人访问时不为了 Control Center 单独持续探测。

最终间隔由后续合同矩阵冻结。

## 10. 技术日志

技术日志保留，但不是主产品。

来源只覆盖与本项目直接相关的少量类别：

- Tivoo HA integration。
- ESP32 diagnostic。
- Sherpa STT。
- Qwen Bridge。
- Audio/playback。
- 必要的 network/health 异常。

实现为小型内存 ring buffer 即可。

不复制整份 Home Assistant 日志，不采集无关 HA integrations，不拉取 Docker 容器 stdout 全量日志。

技术日志可以按：

- 来源。
- INFO/WARNING/ERROR。
- session/turn。
- 时间。
- 搜索。

筛选。

## 11. 持久化

### 11.1 对话记录

对话流水账需要跨 HA 重启保留一段时间。

优先采用轻量文件持久化，不引入数据库服务。

建议方向：

- `/config/tivoo/control-center/`
- 按天 JSONL 或等价的顺序追加格式。
- 默认只保留有限天数，例如 7 天。
- 每轮结束后写一条完整的 structured turn summary，而不是每个细粒度事件都 fsync 一次。

单条记录包含：

- turn/session 标识。
- 首轮/续聊类型。
- 用户文本。
- 路径（local/qwen）。
- 简洁事件列表。
- 工具调用摘要。
- 成功/失败。
- 总耗时。
- 分段耗时。
- 必要的失败摘要。

内部 correlation 字段可以保存用于技术展开，但默认 UI 隐藏。

### 11.2 进行中的一轮

进行中的 turn 只保存在内存。

本轮结束时一次性固化。

HA 异常退出导致当前正在进行的一轮没有完整落盘可以接受，不为这一极小边界增加 WAL/数据库复杂度。

### 11.3 技术日志

只保存在 ring buffer，不额外长期持久化。

需要深度故障调查时继续使用 HA/Qwen/S3 原始日志和现有 evidence 工作流。

## 12. 前端

以前端轻量为原则。

建议使用 HA custom panel + Lit/Web Component 或同等级轻量实现。

要求：

- 复用 HA 当前登录态和连接。
- 手机竖屏优先。
- 不引入完整独立 SPA 服务端。
- 不引入重量级图表库。
- 状态和耗时以数字/简单进度结构展示，不做高频动画曲线。
- 对话列表采用分页/虚拟化或有限窗口，避免一次载入 7 天全部 DOM。

## 13. 性能约束

Control Center 不得明显影响当前实时语音链。

设计预算原则：

### 13.1 热路径

每个关键事件只允许：

- 一次 monotonic timestamp。
- 少量 dict/list append。
- 极少量字符串元数据复制。

不得在 MIC PCM、Qwen PCM 或 SRC chunk 热路径增加日志序列化、文件 IO 或 UI 推送。

### 13.2 文件 IO

- 正常情况每轮最多一次结构化记录追加。
- 不对 transcript delta / audio delta / PCM chunk 落盘。
- 清理旧日志按低频惰性触发，不做高频目录扫描。

### 13.3 网络

- 不新增持续网络链路。
- Qwen/Sherpa health 使用已有接口且带 TTL。
- UI 状态刷新低频。
- 对话事件优先通过 HA 已有 WebSocket/轻量 API 更新，不做毫秒级 polling。

### 13.4 内存

- 只维护有限数量最近 turn 的内存索引。
- 技术日志 ring buffer 有固定上限。
- 历史记录按需从文件分页读取。

### 13.5 主链隔离

观察/记录异常不得让语音主链失败。

除无法避免的核心对象初始化错误外，Control Center 的写日志、health 检查、前端连接异常都应 fail-open，不改变：

- STT。
- local intent。
- Qwen fallback。
- MCP。
- 音频输出。
- follow-up。

## 14. 明确不做

本功能不包含：

- Docker socket。
- 容器启停/重启。
- NAS 管理。
- Shell/Terminal。
- 通用 Portainer 类能力。
- Grafana/Prometheus/Loki。
- 完整 HA 日志替代。
- 音频录音留存。
- 对话全文搜索引擎。
- 用户/权限体系重建。
- 修改 Qwen/Sherpa 核心职责来服务 UI。
- 为监控而提高 ESP32 上报频率。

## 15. 后续合同矩阵需要冻结的核心问题

后续正式合同矩阵重点定义以下边界即可：

- 一轮 turn 的唯一标识、首轮/续聊关系。
- 每轮总耗时的精确起点与精确终点。
- local action / local query / Qwen 三条路径的 timing segment 边界。
- 工具调用统一事件格式以及 local action 的真实执行来源。
- turn 成功、失败、取消、中断的归类。
- 续聊新一轮与 parent session 的关系。
- Qwen/Sherpa health 判定字段与 TTL。
- 对话持久化 schema、保留周期和分页边界。
- 前端可见字段与内部技术字段的隔离。
- observation failure 不影响主链的 fail-open 规则。
- 性能预算和禁止打点的 PCM 热路径。

在这些合同冻结前，不需要先写具体实现步骤。

## 16. 预期结果

功能完成后，用户打开手机上的 Tivoo Control Center，应该能在很短时间内完成三件事：

1. 看出项目关键能力是否都在线。
2. 直接看到“刚才我说了什么、系统如何处理、调用了什么、结果如何、这一轮用了多久”，并能展开查看各链路耗时。
3. 直接完成少量常用 Tivoo 控制。

其余复杂运维和深度调试继续走现有专用工具，不塞进这个页面。
