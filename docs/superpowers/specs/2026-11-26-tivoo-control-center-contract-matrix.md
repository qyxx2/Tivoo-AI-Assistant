# Tivoo Control Center 合同矩阵

> **状态：仅合同设计，未实施。**
>
> 基线：`main@06ac14b`；功能分支：`feature/tivoo-control-center`。
>
> 上位设计：[Tivoo Control Center 高层设计](2026-11-26-tivoo-control-center-design.md)。
>
> 本矩阵冻结 Control Center 的身份、事件、耗时、工具记录、健康状态、持久化、前端暴露和性能边界。它**不包含具体实施批次或代码步骤**；后续执行计划必须从本矩阵拆分，不得反向扩大产品范围。

## 1. 目标与非目标

Control Center 只承担：

1. 当前项目关键能力健康状态。
2. 每轮独立的对话流水账。
3. 每轮总耗时与可展开的分链路耗时。
4. 本地 HA / Qwen 工具调用的简洁结果记录。
5. 少量项目技术日志。
6. 复用现有 HA Tivoo services 的基础控制。

明确不做：

- Docker/NAS/容器启停、重启、Shell、Terminal。
- Docker socket。
- Prometheus/Grafana/Loki/完整日志平台。
- 容器 stdout/stderr 全量 tail。
- 新数据库服务、全文搜索引擎。
- 音频录音留存。
- 新的 Tivoo 控制协议。
- 为监控提高 ESP32 上报频率。
- 修改 STT、local intent、Qwen、MCP、音频输出或 follow-up 的业务决策。

## 2. 已核对的真实基线

| 证据 | 当前事实 |
|---|---|
| `assist_satellite.py::_Turn` | 每轮已有新的 HA `Context`、S3 `session_id`、本地/Qwen/播放生命周期状态；follow-up 会建立新的 turn/Context。 |
| `AudioSessionCoordinator.on_activity()` | 当前 local 模式已有明确的 `speech_start` / `speech_end` 设备活动边界；`speech_start` 设置 `command_started=true`。 |
| Pipeline `STT_END` | 只有有效、非空最终文本才设置 `valid_stt=true`；当前 local 模式同时写入 `turn.transcript`。 |
| `_async_route_local_transcript()` | 当前顺序为 sentence trigger → HA local intent；返回 `handled/speech/response_type`，未命中才进入 Qwen。 |
| HA Core `IntentResponse` | 有 `response_type`、`success_results`、`failed_results`、`matched_states`、`unmatched_states`，可作为本地动作结果事实来源。 |
| HA Core `ServiceRegistry.async_call()` | 每次真实 service call 在执行前发送 `EVENT_CALL_SERVICE`，事件含 domain/service/service_data，并沿用调用 `Context`。 |
| HA Core intent service helper | local intent 调用 service 时使用 `context=intent_obj.context` 且 `blocking=True`；当前 `ConversationInput` 使用本轮 `turn.context`。 |
| `QwenTurnOwner` | 已使用 `monotonic()`，已有 `voice_ready/input_eof/first_output/tts_play/playback_playing/playback_completed` 等 timing mark。 |
| Qwen GCP 7.0 | `tool.call` 有同一 `callId` 的 received/running/completed/failed 生命周期；锁定运行时还公开 name、surface、args/result、durationMs、responseId、turnId。 |
| Qwen `transcript.final` | 当前 bridge 已获取 assistant 最终文本并关联 response/turn。 |
| 设备播放终态 | 当前仍以匹配 playback_id 的 S3 `AUDIO_STATE=completed` 为真实用户可感知播放完成。 |
| ESP32 transport | 当前内存已有 channel state、`device_status`、firmware、uptime、Wi-Fi、SPP、diagnostic heartbeat。 |
| Qwen 生产 health | 已有 `/api/health`，生产证据确认可返回 Gateway ready、Frontend MCP ok/initialized、homeassistant ready、tool count。 |
| Sherpa | 当前仍使用 `Sherpa ONNX Paraformer Device Endpoint`；现有 Wyoming Describe/healthcheck 已能验证 provider 能力，而非只做 TCP connect。 |

## 3. 规范化数据模型

### 3.1 TurnSummary

持久化的一行只代表**一个已经终止的用户发言轮次**。

逻辑 schema 固定为：

```json
{
  "schema_version": 1,
  "turn_id": "<HA Context.id>",
  "session_id": "<ESP32 MIC session UUID>",
  "parent_turn_id": null,
  "is_followup": false,
  "started_at": "<UTC ISO-8601>",
  "route": "local",
  "response_kind": "action",
  "status": "success",
  "user_text": "打开饮水机",
  "assistant_text": null,
  "total_ms": 1240,
  "segments": {},
  "milestones": {},
  "events": [],
  "tools": [],
  "failure": null
}
```

字段合同：

- `turn_id`：本轮 HA `Context.id`，是 Control Center 的唯一 turn 主键。
- `session_id`：本轮 S3 MIC session UUID，仅作关联，不替代 `turn_id`。
- `parent_turn_id`：仅 immediate follow-up 指向上一轮 `turn_id`；独立新 wake 为 null。
- `is_followup`：由当前 HA follow-up 生命周期事实设置，不根据文本问号反推。
- `started_at`：在总耗时起点同时捕获的 UTC wall clock，只用于显示/排序，不参与时长计算。
- `route`：`local | qwen | unresolved`。
- `response_kind`：`action | query | sentence | conversation | none`。
- `status`：`success | failed | cancelled | interrupted`。
- `total_ms`：本轮总耗时；无法形成合法起止点时为 null，UI 显示“—”，禁止猜算。
- `segments`：主时间线可加和区间。
- `milestones`：辅助里程碑或重叠区间，不要求与 total 相加。
- `events`：用户可读流水。
- `tools`：规范化工具调用。
- `failure`：失败时的简洁结构化原因；成功时 null。

### 3.2 ConversationEvent

```json
{
  "offset_ms": 820,
  "kind": "tool",
  "source": "local",
  "text": "打开 饮水机插座",
  "result": "success",
  "tool_call_id": "local:1"
}
```

合同：

- `offset_ms` 从本轮 monotonic 起点计算；不保存每个事件独立 wall clock。
- `kind`：`user | local | assistant | tool | error`。
- `source`：`sherpa | local | qwen | ha | s3`。
- `result`：`success | failed | partial | unknown | null`。
- UI 事件时间 = `started_at + offset_ms`；wall clock 中途跳变不改变同轮顺序。

### 3.3 ToolRecord

```json
{
  "tool_call_id": "qwen:c1",
  "source": "qwen",
  "internal_name": "mcp__homeassistant__HassTurnOn",
  "display_text": "打开 客厅灯",
  "result": "success",
  "targets": ["light.living_room"],
  "duration_ms": 342,
  "result_summary": null
}
```

合同：

- `source` 仅 `local | qwen`。
- `result`：`success | failed | partial | unknown`。
- `internal_name` 保留真实名称供技术展开。
- `display_text` 只能由已知工具映射 + 真实 args/target/result 构造；无法可靠映射时直接回退 `internal_name`。
- 不允许根据用户 transcript 推断工具名、目标或结果。
- 未获得权威 start+terminal 时 `duration_ms=null`。

### 3.4 HealthItem

```json
{
  "id": "qwen",
  "status": "ready",
  "summary": "Qwen 正常",
  "checked_at": "<UTC ISO-8601>",
  "details": {}
}
```

`status` 固定为：

- `ready`：所需能力已明确通过。
- `degraded`：依赖可达，但本项目所需子能力不完整。
- `offline`：明确连接失败/超时/协议失败。
- `unknown`：尚未检查、未配置或没有足够证据。

## 4. 项目级合同矩阵

### 4.1 范围与架构

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C01 | **HA 是唯一 Control Center 后端** | 运行状态、turn observer、健康聚合、持久化与前端 API 全部归属现有 `custom_components/tivoo`；不得新增常驻容器/sidecar/独立管理进程。 | DECIDED |
| TCC-C02 | **观察层不得成为业务 owner** | Control Center 只能旁路读/记现有事件；不得决定 STT 是否成功、local/Qwen 路由、tool 是否重试、playback 是否完成或是否开启 follow-up。 | HARD BOUNDARY |
| TCC-C03 | **不管理依赖容器** | Qwen/Sherpa 只做能力 health；无 Docker API、无 container name 操作、无启停重启入口。 | HARD SCOPE |
| TCC-C04 | **Tivoo 控制只复用现有 service** | 页面控制必须调用已注册 `tivoo.*` services；不得新增平行设备控制 wire/API。 | REUSED |
| TCC-C05 | **无新音频数据面** | 不复制 MIC/Qwen/TTS PCM，不保存音频，不为 UI 创建新的 PCM consumer。 | HARD BOUNDARY |
| TCC-C06 | **当前语音主链零语义变化** | Control Center 引入后，原有 STT→local-first→Qwen fallback→playback→follow-up 的输入、输出、owner 和终态判定不变。 | HARD BOUNDARY |

### 4.2 Turn 身份与轮次边界

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C07 | **一轮一个 Context** | `turn_id = turn.context.id`；不得另造业务 generation 作为主键。 | REUSED |
| TCC-C08 | **每次用户发言独立成轮** | 首次命令与每次 immediate follow-up 均产生新的 TurnSummary；即使复用 Qwen WebSocket/session，也不得合并总耗时或流水。 | DECIDED |
| TCC-C09 | **follow-up 只保存父子观察关系** | follow-up 新轮保存上一轮 `parent_turn_id`，但该字段不参与 Qwen socket retention 或 follow-up 授权。 | DECIDED |
| TCC-C10 | **独立新 wake 无父轮** | 新 wake 即使历史 Qwen sessionId 相同，也必须 `parent_turn_id=null`、`is_followup=false`。 | DECIDED |
| TCC-C11 | **迟到事件不可污染新轮** | 所有 observer 更新必须先用现有 Context/generation、session、response/playback identity 校验；旧轮迟到事件不能写入当前轮。 | REUSED |
| TCC-C12 | **只持久化终止轮** | active turn 仅驻内存；到 success/failed/cancelled/interrupted 之一后冻结并生成 TurnSummary。 | DECIDED |

### 4.3 用户可读流水

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C13 | **用户文本权威仍是 Sherpa final** | 只有当前有效 `STT_END.stt_output.text` / `turn.transcript` 形成“你：…”事件；Qwen role=user 回显不得创建第二条用户输入。 | REUSED |
| TCC-C14 | **本地 miss 显式可见** | local 未命中且进入 Qwen 时写一条“本地：未匹配，交给 Qwen”类规范化事件；不是 ERROR。 | DECIDED |
| TCC-C15 | **本地 query 保存实际 speech** | local `query_answer` / sentence trigger 的用户可读回复来自实际 `LocalRouteResult.speech`，不得重新生成摘要代替原回答。 | DECIDED |
| TCC-C16 | **Qwen 回答只收 final assistant 文本** | 只保存当前最终 response 的 assistant `transcript.final`；不持久化 transcript.delta、中间 tool response transcript 或 stale response。 | DECIDED |
| TCC-C17 | **本地 action 使用规范化结果文本** | action 不伪造不存在的 assistant transcript；流水显示“本地：已完成/部分完成/操作失败”等由真实 typed result 归一化的结果。 | DECIDED |
| TCC-C18 | **失败信息面向用户简化** | 日常对话页只存简洁原因，不展示 traceback、responseId、generation、PCM byte 数；完整技术标识只在技术详情保留。 | DECIDED |

### 4.4 本地工具调用事实来源

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C19 | **本地工具不得由文本猜测** | 禁止从“打开饮水机”推断 `switch.turn_on`；只有真实 service/intent 事实才能产生 ToolRecord。 | HARD BOUNDARY |
| TCC-C20 | **直接 service call 用 Context 精确关联** | observer 只采集 `EVENT_CALL_SERVICE` 且 `event.context.id == turn.context.id` 的直接调用；不得把仅 parent_id 相关的自动化级联全部算成本轮工具。 | DECIDED |
| TCC-C21 | **service call 保存最小真实字段** | 采集 domain、service 及 service_data 中目标相关字段；未知/大对象参数不整包持久化。 | DECIDED |
| TCC-C22 | **IntentResponse 是本地动作结果事实** | typed local intent 用 `success_results/failed_results/response_type` 判定 HA 侧总体与 target 结果；`partial_action_done` 必须能显示部分成功/失败。这里的 `success` 表示 HA intent/service 执行语义成功，**不宣称物理设备状态已被额外二次确认**；除非现有业务链本身提供这样的确认事件，否则 Control Center 不新增状态回读来“验证成功”。 | CONFIRMED / DECIDED |
| TCC-C23 | **sentence trigger 不伪造终态** | sentence trigger 没有 IntentResponse typed target result；若只有 direct service call 而没有权威 per-target terminal，工具结果记 `unknown`/“已调用”，不能显示 ✓ 成功。 | DECIDED |
| TCC-C24 | **本地单工具耗时默认不伪造** | `EVENT_CALL_SERVICE` 只有调用开始事实，而 local intent 返回可能受 HA service timeout/background 语义影响；没有真实 start+terminal 对时，不生成 per-tool duration。 | DECIDED |
| TCC-C25 | **local route 耗时覆盖真实本地处理** | 对本地 action/query，主时间线 `local_route_ms` 覆盖 STT final 后到 `_async_route_local_transcript()` 返回，包括当前 blocking local handling；它是用户需要的本地链耗时权威。 | DECIDED |

### 4.5 Qwen 工具调用

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C26 | **callId 聚合同一工具生命周期** | 同一 `callId` 的 received/running/completed/failed 聚合为一个 ToolRecord，不按状态生成多条工具。 | REUSED |
| TCC-C27 | **Qwen 工具终态固定** | `completed→success`、`failed→failed`；只有 received/running 而 turn 已终止时为 `unknown`。 | DECIDED |
| TCC-C28 | **优先使用 Gateway durationMs** | terminal `tool.call.durationMs` 为合法非负数时优先作为工具耗时；否则用本轮 monotonic 首个 received/running 到 completed/failed 计算。 | DECIDED |
| TCC-C29 | **工具参数只做安全最小预览** | friendly text 可读取锁定 GCP event 的 args，但只保留已知、短小、可显示 scalar/target 参数；不把未知完整 args JSON 写入对话历史。 | DECIDED |
| TCC-C30 | **工具 result 只保存短摘要** | failed result 可保存有界简短摘要；成功的大型 MCP 返回不得整包持久化。 | DECIDED |
| TCC-C31 | **工具显示映射 fail-safe** | 已知 HA/Tivoo 工具可映射“打开 客厅灯”“Tivoo 亮度设为 30%”；映射条件不足时显示真实 `internal_name`，禁止猜目标。 | DECIDED |
| TCC-C32 | **多工具保持独立记录** | 同一 turn 可有多个 ToolRecord；对话页逐条显示，各自结果不被最后一个工具覆盖。 | DECIDED |

### 4.6 总耗时口径

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C33 | **总耗时起点固定为本轮命令 speech_start** | 对当前 local-first 架构，起点是匹配 active turn 的 `MIC_ACTIVITY speech_start` / `on_activity(...,"speech_start")`。ready prompt、wake 检测、follow-up 等待不计入本轮对话总耗时。 | DECIDED |
| TCC-C34 | **总耗时使用 HA 单调时钟** | 起点、阶段、终点统一使用 `hass.loop.time()` 或同一 HA 进程 monotonic clock；禁止用 wall clock、浏览器接收时间或跨设备日志时间做减法。 | HARD BOUNDARY |
| TCC-C35 | **成功终点固定为真实播放 completed** | local ACK、local TTS、Qwen 均以本轮匹配 playback_id 的 S3 `AUDIO_STATE=completed` 为成功终点。模型生成完成、HTTP EOF、TTS_END 都不是总耗时终点。 | DECIDED |
| TCC-C36 | **失败轮到真实失败收口为止** | failed/cancelled/interrupted 轮以当前业务生命周期实际确定终止/retire 的 monotonic 时刻为 end；不得为了凑完整 timing 等待额外事件。 | DECIDED |
| TCC-C37 | **总耗时包含用户说话时长** | `total_ms = terminal - speech_start`，即“从本轮开始说话到本轮用户可感知结束”；UI 不把它误标成纯模型延迟。 | DECIDED |
| TCC-C38 | **缺失合法起点时不造数据** | 未形成 command `speech_start` 的 wake timeout/空轮不进入普通“对话”列表；如需技术记录只进入技术/异常视图。 | DECIDED |
| TCC-C39 | **毫秒内部、友好外显** | 持久化整数 ms；列表按 <10 s 显示 2 位以内秒值，技术详情可显示 ms。显示格式不改变原始值。 | DECIDED |

### 4.7 主时间线分段

主分段必须是**不重叠、按时间连续、可近似相加为 total** 的区间；辅助 milestone/tool duration 单独显示，不与主分段求和。

| ID | 合同 | 区间 |
|---|---|---|
| TCC-C40 | `speech_capture_ms` | `speech_start → speech_end`。 |
| TCC-C41 | `stt_finalize_ms` | `speech_end → 接受有效 STT_END final transcript`；包括尾部 drain + Sherpa final decode。 |
| TCC-C42 | `local_route_ms` | `STT final → LocalRouteResult 返回`；local hit 时含本地判断/执行，Qwen 路径时含本地 miss 判定。 |
| TCC-C43 | local action `response_prepare_ms` | `LocalRouteResult → matching ACK AUDIO_STATE=playing`。 |
| TCC-C44 | local query/sentence `response_prepare_ms` | `LocalRouteResult → matching dynamic TTS AUDIO_STATE=playing`。 |
| TCC-C45 | Qwen `qwen_prepare_ms` | `local miss result → matching Qwen AUDIO_STATE=playing`；包括连接/模型/tool/首音频/HTTP-SRC/缓冲等真实等待。 |
| TCC-C46 | `playback_ms` | matching `AUDIO_STATE=playing → completed`。 |

规则：

- UI 根据 `route/response_kind` 给 `response_prepare_ms` 显示“ACK 准备”“TTS 准备”或“Qwen 响应到开始播放”。
- 如果某个真实阶段没有发生，不显示该行，不填 0。
- 若正常成功轮的主阶段标记缺失，保留 total，同时把 breakdown 标记为 partial；禁止用 total 减其他段反推缺失段。
- 各段四舍五入造成的 1–数 ms 误差可接受；原始 mark 顺序必须单调不逆序。

### 4.8 辅助耗时与 Qwen 里程碑

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C47 | **Qwen 自身起点复用现有 owner clock** | local miss 后创建的 `QwenTurnOwner.started_at` 作为 Qwen 自身起点；不再额外打一套 Qwen 起始时钟，也不把 STT/local 判断时间算进 Qwen 自身里程碑。 | REUSED / DECIDED |
| TCC-C48 | **首音频复用 existing first_output** | 直接使用现有 `owner.timings["first_output"]` 作为 Qwen 首音频耗时；它是 owner-relative milestone，不与主分段求和。 | REUSED |
| TCC-C49 | **开始播放 milestone** | 直接使用现有 `owner.timings["playback_playing"]`；与 `first_output` 的差值可用于判断首音频后到设备真实开播的附加等待。 | REUSED / DECIDED |
| TCC-C50 | **工具总览使用跨度而非求和冒充墙钟** | 多工具并行/交叠时，页面“工具阶段”总览用首个工具开始→最后一个工具 terminal 的 wall-span；每工具各自 duration 单独列。不得简单把各 duration 相加称为链路耗时。 | DECIDED |
| TCC-C51 | **辅助项明确非加和** | UI 将“Qwen 首音频”“工具调用 2 次/xxx ms”等放在“里程碑/内部细节”，不得与主分段共同显示成相加等于 total。 | DECIDED |

### 4.9 Turn 结果分类

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C52 | **success** | 有有效用户文本，本轮路由完成，并且对应反馈/回答达到匹配 `AUDIO_STATE=completed`。 | DECIDED |
| TCC-C53 | **failed** | STT/local/Qwen/tool/playback 等产生明确业务/协议/播放失败并由当前生命周期收口。 | DECIDED |
| TCC-C54 | **cancelled** | HA unload、显式 session stop、正常 owner 撤销等非用户打断型取消，且未成功完成。 | DECIDED |
| TCC-C55 | **interrupted** | 新 wake/用户打断使旧轮 response/playback 被 supersede/interrupted。 | DECIDED |
| TCC-C56 | **partial action 归 failed 过滤维度** | `partial_action_done` 的 TurnSummary `status=failed`，但事件/工具细项明确显示“部分完成”，避免“成功”筛选把部分失败隐藏。 | DECIDED |
| TCC-C57 | **failure summary 有界** | `failure` 保存稳定类别 + 最多一条简洁摘要；不保存 traceback、大型 provider payload 或 token。 | DECIDED |

### 4.10 项目健康状态

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C58 | **HA integration 状态来自本地 runtime** | loaded 且当前 config entry runtime 存在 → ready；未加载 → offline/unknown 按配置事实。无需自发 HTTP 探测自身。 | DECIDED |
| TCC-C59 | **S3 健康来自现有 diagnostic** | diagnostic 已握手、连接未关闭且已有合法 device status/heartbeat → ready；TCP 尚连但握手/status 不完整 → degraded；明确断开 → offline。 | DECIDED |
| TCC-C60 | **Tivoo/SPP 不冒充 Classic 独立心跳** | 页面显示“Tivoo / SPP”能力，依据 `device_status.spp.state`；当前协议没有 Classic 独立 heartbeat 时不得声称“Classic 主板在线”。 | DECIDED |
| TCC-C61 | **Sherpa 用真实 Wyoming 能力探针** | 对当前 local pipeline 的 device STT provider 做 Wyoming Describe/等价现有 health；必须确认目标 ASR provider 可用，不能只 TCP connect。 | DECIDED |
| TCC-C62 | **Qwen 用现有 /api/health** | 从配置 Gateway origin 派生 health URL；HTTP 200 且 `status=ready` 才可判 Gateway ready。 | DECIDED |
| TCC-C63 | **Qwen→HA MCP 单独判定** | 依赖 Qwen health 中 Frontend MCP ok/initialized 且 homeassistant server ready；tool count 仅辅助展示，非单独成功条件。 | DECIDED |
| TCC-C64 | **依赖 reachable 但子能力失败为 degraded** | 例如 Qwen HTTP 可达但 Frontend MCP homeassistant 非 ready：Qwen Gateway 可 ready，MCP item 必须 degraded，不把整页统一标绿。 | DECIDED |
| TCC-C65 | **health 不访问 Docker Engine** | 所有状态均来自业务接口/内存状态；不以容器 Up 代替能力 ready。 | HARD BOUNDARY |

### 4.11 Health 刷新与缓存

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C66 | **外部 health TTL 固定 15 秒** | Qwen/Sherpa probe 成功或失败结果均缓存 15 s；TTL 内重复页面请求复用缓存。 | DECIDED |
| TCC-C67 | **并发刷新合并** | 同一依赖缓存过期后，多个前端请求只允许一个 in-flight probe，其余 await 同一结果，不并发轰炸依赖。 | DECIDED |
| TCC-C68 | **无人查看无 Control Center 专属轮询** | 没有状态页请求/订阅时，不建立为了本功能存在的 15 s 后台 timer。 | DECIDED |
| TCC-C69 | **前端仅状态页可见时 15 秒刷新** | 状态 tab 活跃且页面可见时最多每 15 s 请求一次；tab 切走或 document hidden 后暂停周期刷新。 | DECIDED |
| TCC-C70 | **health 超时有界** | 单个 Qwen/Sherpa probe 采用短有界 timeout；失败只改变 health item，不阻塞主语音链。具体实现 timeout 可在计划中按现有网络 API 选 2–5 s，但不得超过 UI 一次刷新周期。 | CONTRACT RANGE |

### 4.12 对话持久化

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C71 | **目录固定** | 使用 HA config 下 `tivoo/control-center/`；不写 repo、不写容器临时 root。 | DECIDED |
| TCC-C72 | **一轮一行 JSONL** | 每个终止 TurnSummary 只追加一次；不得为每个 delta/PCM/tool 状态逐条落盘。 | DECIDED |
| TCC-C73 | **按 HA 本地日历日分文件** | 文件名 `turns-YYYY-MM-DD.jsonl` 使用 HA 配置时区的日历日期；记录内部 `started_at` 仍保存 UTC。 | DECIDED |
| TCC-C74 | **保留 7 天** | 默认保留当前日 + 前 6 个本地日历日；更旧 turn 文件惰性清理。 | DECIDED |
| TCC-C75 | **无每轮 fsync/WAL** | 一轮最多一次普通 append；不为极低概率 HA/主机瞬断引入 SQLite/WAL/fsync-per-turn。最后一轮异常退出丢失可接受。 | DECIDED |
| TCC-C76 | **文件 IO 不占实时事件循环** | JSON 编码/append/历史文件读取与清理不得在 PCM/播放热 callback 同步阻塞；用 HA 合适的 executor/异步文件边界。 | DECIDED |
| TCC-C77 | **持久化失败 fail-open** | append/读取/清理异常只记录技术 warning；不得改变当前 turn 业务结果、停止 Qwen/播放或阻止 follow-up。 | HARD BOUNDARY |
| TCC-C78 | **内存最近轮上限 200** | 仅保留最近 200 个 frozen TurnSummary 的快速索引；更早历史从最多 7 天 JSONL 按需读取。 | DECIDED |
| TCC-C79 | **损坏尾行容错** | 单个 JSONL 尾行损坏时跳过该行并生成技术 warning；不得让整个历史页不可用。 | DECIDED |

### 4.13 历史查询与筛选

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C80 | **默认页 50 轮** | 对话列表默认 page size 50，单请求最大 100；按 started_at 新→旧。 | DECIDED |
| TCC-C81 | **筛选只用结构化字段** | route/result/type/source/time 过滤不得靠字符串匹配原始日志；文本搜索才对 user/assistant/display_text 做 case-insensitive substring。 | DECIDED |
| TCC-C82 | **时间范围固定入口** | UI 首版提供最近 1 小时、今天、7 天；不得默认一次加载 7 天全部 DOM。 | DECIDED |
| TCC-C83 | **“对话”默认隐藏技术事件** | 默认列表只展示 turn summary + 用户可读 event/tool；技术 warning/error 只有切换“技术”或展开技术详情时出现。 | DECIDED |
| TCC-C84 | **内部标识默认隐藏** | Context/session/Qwen turnId/responseId/callId/playback_id 默认不在日常视图显示；技术详情允许查看。 | DECIDED |

### 4.14 技术日志

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C85 | **技术日志是小型结构化 ring** | 只收 Tivoo HA、S3 diagnostic、Sherpa STT、Qwen bridge、audio/playback、health 的关键项目事件；每条至少有 timestamp/source/level/message，可选 turn_id；支持 source、INFO/WARNING/ERROR、turn、时间和文本筛选。不上 root logger 全量 handler。 | DECIDED |
| TCC-C86 | **ring 上限 500 条** | 超过即覆盖最旧；不持久化。 | DECIDED |
| TCC-C87 | **不解析现有字符串日志反推状态** | Conversation/health/timing 均来自结构化事件；技术 ring 可以记录文字，但它不是业务事实来源。 | HARD BOUNDARY |
| TCC-C88 | **不拉容器日志** | Qwen/Sherpa 的技术视图只显示 HA 侧协议/health/错误观测；不通过 SSH/Docker/API tail 容器 stdout。 | DECIDED |

### 4.15 前端与 API

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C89 | **内嵌 HA panel** | 手机优先的 HA custom panel/Web Component；复用 HA 登录态、主题和 WebSocket connection。 | DECIDED |
| TCC-C90 | **只有三个一级页面** | 状态 / 日志 / Tivoo；不新增“容器管理”“NAS”“终端”等页面。 | DECIDED |
| TCC-C91 | **读取 API 必须鉴权** | status、turn history、technical logs 只经 HA 已认证用户连接暴露，不开匿名 LAN HTTP endpoint。 | DECIDED |
| TCC-C92 | **关闭轮最多推送一次 live 更新** | 有前端订阅时，TurnSummary frozen 后可发一次轻量通知；不得把 PCM/delta/tool 每状态都实时广播给 UI。 | DECIDED |
| TCC-C93 | **无订阅者不做 UI 序列化** | 没有 Control Center 客户端时，除必要的内存 observer/单轮持久化外，不构造前端 payload。 | DECIDED |
| TCC-C94 | **Tivoo 控制直接调用 service** | 前端通过 HA service call 使用现有音量、亮度、屏幕、mood/表情、文字、倒计时；Control Center 后端不做代理重放层。 | REUSED |
| TCC-C95 | **低频功能折叠** | 其它已有 Tivoo service 可放“更多”折叠区；是否展示不改变其服务合同。 | DECIDED |

### 4.16 性能与故障隔离

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| TCC-C96 | **PCM 热路径零 observer IO** | MIC_PCM、Qwen audio.delta PCM、SRC chunk、HTTP PCM write 中不得增加 JSON 编码、文件写、WebSocket UI 推送或逐 chunk timing。 | HARD PERFORMANCE |
| TCC-C97 | **关键事件打点 O(1)** | 单个生命周期事件最多做一次 monotonic 读取、少量 dict/list 更新和有界字符串复制；不得扫描历史。 | HARD PERFORMANCE |
| TCC-C98 | **transcript.delta 不落盘** | 只保 final assistant/user 文本；delta 不进入 turn persistence。 | HARD PERFORMANCE |
| TCC-C99 | **tool 状态只更新内存聚合** | Qwen received/running 只更新当前 ToolRecord；仅 turn frozen 时随 summary 一次落盘。 | HARD PERFORMANCE |
| TCC-C100 | **旧日志清理惰性低频** | 最多每日触发一次 retention cleanup；禁止每轮遍历目录全部文件。 | DECIDED |
| TCC-C101 | **observer 异常不得反抛主链** | 除初始化阶段不可恢复的 schema/programming error 外，记录/health/UI 异常必须被隔离，不能让 STT/local/Qwen/audio/follow-up 失败。 | HARD BOUNDARY |
| TCC-C102 | **不增加设备协议流量** | 状态页不得新增 ESP32 高频 GET_STATUS/PING；优先复用当前 heartbeat/device_status。只有既有状态明确过期时才允许沿用当前协议的低频单次状态请求，且不得形成新轮询。 | HARD PERFORMANCE |
| TCC-C103 | **不为了观测改变并发关系** | 工具耗时、Qwen milestone、playback timing 都只能观察现有顺序/并行；不得串行化工具或等待额外终态来“让图更完整”。 | HARD BOUNDARY |

## 5. 每条路径的时间线合同

### 5.1 Local action

```text
speech_start
   │ speech_capture_ms
speech_end
   │ stt_finalize_ms
STT final
   │ local_route_ms  ← 含 local intent + 当前 blocking service handling
LocalRouteResult(action_done/partial/error)
   │ response_prepare_ms
ACK AUDIO_STATE=playing
   │ playback_ms
ACK AUDIO_STATE=completed
```

- success：`action_done + ACK completed`。
- failed：`partial_action_done/error` 或 ACK/链路失败。
- ToolRecord 来自 Context 精确关联的 service event + IntentResponse 结果。
- 单个 local service 的独立 duration 默认不展示；不拿 `local_route_ms` 假装某个 service 的独占耗时。

### 5.2 Local query / sentence

```text
speech_start
   │ speech_capture_ms
speech_end
   │ stt_finalize_ms
STT final
   │ local_route_ms
LocalRouteResult(query/sentence speech)
   │ response_prepare_ms
dynamic TTS AUDIO_STATE=playing
   │ playback_ms
AUDIO_STATE=completed
```

- `assistant_text` 使用真实 local speech。
- sentence trigger 如产生 direct service event可记录工具调用，但没有 typed terminal 时结果保持 unknown。

### 5.3 Qwen

```text
speech_start
   │ speech_capture_ms
speech_end
   │ stt_finalize_ms
STT final
   │ local_route_ms
local miss
   │ qwen_prepare_ms
   │  ├─ qwen_start
   │  ├─ tool.call ...（辅助/重叠）
   │  ├─ first_output（辅助 milestone）
   │  └─ HTTP/SRC/device prepare
Qwen AUDIO_STATE=playing
   │ playback_ms
Qwen AUDIO_STATE=completed
```

- `assistant_text` 为最终 assistant `transcript.final`。
- `qwen_first_audio_ms`、per-tool duration 和 tool span 都是辅助细节。
- 主段 `qwen_prepare_ms` 与 `playback_ms` 用于解释“本地 miss 后为什么用了这么久”。

## 6. UI 展示合同

### 6.1 默认对话列表

每轮至少显示：

```text
18:37:08  「关闭客厅灯」     1.86 s   成功 >
```

续聊仍单独一行，可用轻量“续聊”标记，不与上一轮折叠成一个总耗时。

### 6.2 展开内容

用户可读层：

```text
你：关闭客厅灯
本地：未匹配，交给 Qwen
工具：关闭 客厅灯 ✓
Qwen：已经关闭了。

总耗时 1.86 s
说话采集        0.72 s
STT 最终识别    0.31 s
本地判断        0.02 s
Qwen→开始播放   0.47 s
实际播放        0.34 s

内部细节
Qwen 首音频      0.29 s
工具调用         0.18 s / 1 次
```

“内部细节”不参与上方主分段求和。

### 6.3 筛选合同

一级类型：

- 对话（默认）
- 工具
- 异常
- 技术

筛选：

- 来源：全部 / 本地 / Qwen / S3 / Sherpa
- 路径：全部 / 本地处理 / Qwen处理
- 结果：全部 / 成功 / 失败
- 时间：最近 1 小时 / 今天 / 7 天
- 搜索：user_text、assistant_text、tool display_text 的简单 substring

`cancelled/interrupted` 在“结果=失败”筛选中一并出现，但详情保留真实 status。

## 7. 后续计划的必要验收门禁

以下是合同验收类别，不是实施步骤：

| 门禁 | 后续必须证明 |
|---|---|
| IDENTITY | 首轮和 follow-up 每次发言都新 Context/TurnSummary；父子关系正确，迟到旧事件不污染。 |
| TIMING | 同一 HA monotonic clock；总耗时起止准确；三条路径主分段无重叠且顺序合法；辅助 milestone 不伪装成可加和阶段。 |
| LOCAL-TOOLS | EVENT_CALL_SERVICE Context 精确关联；IntentResponse success/failed target 结果正确；sentence trigger 未知结果不伪造成功。 |
| QWEN-TOOLS | callId 聚合 received/running/terminal；args/result 有界；多工具独立；durationMs/fallback timing 正确。 |
| TURN-RESULT | success/failed/cancelled/interrupted/partial 的归类符合实际 playback/业务终态。 |
| HEALTH | S3/SPP/Sherpa/Qwen/MCP 独立状态；15 s TTL；并发 coalesce；无人查看无后台轮询；无 Docker 依赖。 |
| PERSISTENCE | 每轮一次 JSONL、7 天、200 内存索引、损坏尾行容错、IO 失败 fail-open。 |
| FILTERS | 对话/工具/异常/技术及来源/路径/结果/时间/搜索均基于结构化字段。 |
| PERFORMANCE | PCM/audio/SRC 热路径无新增 IO/序列化/UI 推送；tool delta 不落盘；observer 失败不影响主链。 |
| CONTROL | 常用 Tivoo 控制仅复用现有 service，未新增设备协议或通用运维能力。 |

## 8. 结论

Control Center 的权威关系固定为：

```text
现有语音/设备生命周期
        │
        ├─ 结构化 turn observer ──> 一轮一个 TurnSummary ──> 轻量 JSONL
        │                              │
        │                              └─ 对话 / 工具 / 耗时
        │
        ├─ 现有内存状态 + 按需 health ────────────────> 状态页
        │
        └─ 现有 tivoo.* services <─────────────────── Tivoo 控制页
```

观察层任何失败都不能反向影响左侧现有主链。

后续合同执行计划应围绕这些合同拆分小批次，不需要再引入额外监控基础设施。
