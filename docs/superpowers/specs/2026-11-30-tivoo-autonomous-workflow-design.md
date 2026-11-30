# Tivoo Autonomous Workflow 自主工作流设计

> 日期：2026-11-30
> 基线：`main@e7e6cf5`
> 功能分支：`feature/tivoo-autonomous-workflows`
> 状态：设计基线，后续合同矩阵与实施计划尚未编写
>
> 本文只定义产品边界、权威数据模型、自然语言编排、执行与主动播报架构，以及 Control Center 的工作流管理交互。具体字段级合同、HA 版本相关 API、测试门禁和任务拆分由后续合同矩阵/实施计划冻结。

## 1. 目标与动机

Tivoo 当前已经具备 Sherpa STT、HA local-first、Qwen 文本回退、HA/MCP 工具调用、Qwen 流式语音输出，以及可观测的 Control Center。下一步不应只增加“七点关灯”这类定时器，而应建设一层可扩展的 **自主工作流系统**：

- 用户用自然语言描述结果，而不是手工编写 HA YAML/Python。
- Qwen 可以发现现有 HA 实体、服务、连接器和可复用工作流，自主编排结构化流程。
- 简单任务和复杂多实体协同任务使用同一套工作流模型。
- 当结构化能力不足时，允许后续扩展到 LLM 自动生成的受控代码步骤，而不是要求用户先手写脚本。
- 定时、状态变化、事件、立即运行只是工作流的不同触发方式。
- 执行结果可以静默记录、本地反馈，或使用当前 Qwen 模型的声音主动播报。

本功能最重要的产品约束是：**Control Center 必须成为 Tivoo 自主工作流的权威人工管理面，页面里的删、改、启停、手动运行不是 UI 假状态，而必须修改真实执行系统。页面显示的工作流、调度状态、最近运行和运行记录必须来自真实后端事实。**

## 2. 核心原则

### 2.1 三类权威

系统明确划分三类不可混淆的权威：

1. **Workflow Registry：定义权威**
   - 保存当前存在的工作流、版本、启停状态、触发器、步骤、输出策略和能力绑定。
   - 所有创建/修改/删除最终都必须提交到 Registry。
   - Registry 中不存在或已禁用的工作流不得因为旧调度回调、LLM 记忆或浏览器缓存继续启动。

2. **Control Center：权威人工管理入口**
   - 用户在 Control Center 做出的删改启停必须走 Registry 的事务式 mutation API。
   - mutation 成功响应必须携带已经提交的真实 revision；前端不得先乐观改 UI 再假定成功。
   - Voice/Qwen 也可以创建和修改工作流，但必须调用与 Control Center 相同的 Registry API，不能绕过它直接写 HA Automation、scripts.yaml 或其他旁路状态。
   - 因此 Control Center 可以完整看见语音创建的工作流，并可对其进行权威删改。

3. **Run Journal：运行事实权威**
   - 记录真正发生过的 trigger、run、step、结果和终态。
   - 不从用户自然语言、LLM 回复或普通文本日志推断“应该执行过什么”。
   - 历史记录与工作流当前定义分离：修改工作流后，旧运行仍绑定当时的 revision；删除工作流后，历史运行仍保留。

调度器、浏览器缓存、LLM 上下文、HA 普通日志、派生统计都不是权威数据源。

### 2.2 单一写路径

任何来源的 mutation 都必须经过：

```
Control Center / Voice / Qwen tool
        ↓
Workflow Command API
        ↓
validation + expected_revision + idempotency
        ↓
Workflow Registry durable commit
        ↓
runtime snapshot publish
        ↓
scheduler reconcile
```

禁止：

- Control Center 直接写 YAML。
- Qwen 直接创建 HA Automation 后再让 Control Center “扫描出来”。
- 多套数据库分别保存工作流。
- UI 删除只隐藏列表项。
- LLM 根据对话记忆认为某工作流存在或已删除。

### 2.3 定义与执行解耦

Registry 保存“用户想要什么以及已经编译好的执行定义”；调度器和执行器只消费指定 revision 的不可变快照。正在运行的旧 revision 不被中途编辑污染，新 revision 只影响后续启动。

## 3. 范围

### 3.1 本设计包含

- 自主工作流 Registry。
- 自然语言生成、修改和删除工作流。
- HA 实体/服务能力发现。
- 多步骤、条件、等待、循环、并行、变量和子工作流。
- 定时/周期/HA 状态与事件/手动触发。
- 外部连接器调用及凭证引用。
- 可扩展的生成代码步骤边界。
- 工作流版本与冲突控制。
- 真实运行记录。
- Control Center 工作流管理。
- Qwen 主动语音播报。
- HA 重启后的恢复与调度重建。

### 3.2 不包含

- 把所有现存 HA Automation/Script 都迁移到 Control Center 管理。
- 让 Control Center 接管整个 Home Assistant 的自动化 UI。
- 把 Docker socket、宿主 root shell 或 NAS 全文件系统直接交给 Qwen。
- 让 LLM 看见真实 Token/API Secret。
- 为工作流引入第二个通用编排平台，例如 Node-RED/Temporal。
- 在 S3 上运行调度、工作流解释器或新的持续后台模型。

“Control Center 权威”只针对 **Tivoo Autonomous Workflow 域**；用户原本在 HA 中手写的其他 Automation/Script 仍由 HA 自己管理。

## 4. 方案比较

### 4.1 方案 A：直接让 LLM 动态创建 HA Automation / Script

优点：

- 最大程度复用 HA 原生 UI 与 YAML/Storage。
- 简单定时任务实现快。

问题：

- 工作流可能被 HA UI、YAML、LLM 多处修改，Control Center 无法成为真正权威入口。
- 动态生成实体、reload、版本跟踪和运行事实关联复杂。
- 很难保证“Control Center 已删除”后不存在旧 automation/script 继续执行。
- 外部连接器和生成代码能力不自然。

结论：不采用为主架构。

### 4.2 方案 B：Tivoo Workflow Registry + HA 原生执行语义

Registry 自己保存 Tivoo 工作流定义，触发器和执行器运行于现有 Tivoo HA 集成；步骤尽量采用 HA Script/Service/Template 的既有语义，外部能力通过连接器扩展。

优点：

- Control Center 可以成为完整、唯一的人工管理面。
- 版本、审计、运行记录和语音创建天然统一。
- 不需要频繁写 HA YAML 或 reload。
- 可以逐步增加新的 step/trigger 类型，不破坏已保存工作流。
- 仍大量复用 HA 的服务、模板、事件和状态能力。

代价：

- 需要实现轻量 Registry、trigger compiler、runner 和 run journal。

**选择本方案。**

### 4.3 方案 C：独立工作流引擎/容器

例如自建完整 DAG 引擎或引入 Node-RED/Temporal。

问题：

- 出现第二套运行时、权限、状态和数据库。
- Control Center 需要跨系统同步，权威性反而更难保证。
- 对当前家庭场景属于明显扩大范围。

结论：不采用。

## 5. 总体架构

```
Tivoo voice / Control Center
          │
          ▼
  Natural-language Planner
  (Qwen, only when needed)
          │
          ▼
 Capability Discovery ────── Credential/Connector Registry
          │
          ▼
 Workflow IR + validation
          │
          ▼
  ┌──────────────────────────────┐
  │ Workflow Registry            │  ← 定义权威
  │ durable Store + revisions    │
  └──────────────┬───────────────┘
                 │ immutable revision
       ┌─────────┴──────────┐
       ▼                    ▼
 Trigger Runtime       Workflow Runner
 (time/state/event)    (HA/connector/code)
       │                    │
       └─────────┬──────────┘
                 ▼
        Append-only Run Journal  ← 运行事实权威
                 │
                 ├─────────────► Control Center
                 │
                 └─────────────► Qwen announce / local feedback
```

现有 Control Center observation layer 继续负责对话与设备运行状态；工作流是新的“可管理资源域”，不混进现有 TurnHistoryStore。

## 6. Workflow Registry

### 6.1 持久化

Registry 优先使用 Home Assistant 提供的轻量持久化机制（`Store` 或当前 HA 版本等价机制），保存一个受 schema version 管理的工作流集合。

不把工作流定义写入：

- `automations.yaml`
- `scripts.yaml`
- 对话 JSONL
- 浏览器 localStorage
- Qwen memory

Registry 载入完成后才允许 scheduler 恢复触发器。

### 6.2 Workflow 基本模型

建议高层字段：

```text
workflow_id          稳定 UUID，不因改名改变
revision             每次成功 mutation +1
schema_version       定义 schema 版本
name / description
enabled
lifecycle            active / completed / degraded / invalid
created_at / updated_at
created_by           control_center / voice / qwen / migration
source_text          创建时用户自然语言（可选，非执行权威）
trigger              结构化 TriggerSpec
steps                结构化 Workflow IR
output_policy        静默/本地/Qwen 主动播报
capability_bindings  已解析实体、服务、连接器、子工作流
missing_requirements 当前无法满足的能力/凭证
```

运行时展示字段如 `next_run`、`running_count` 不写回 Registry 作为事实，而由真实 scheduler/runner 状态派生。

### 6.3 实体与服务绑定

LLM 创建工作流时可以使用自然语言查找设备，但保存时必须解析到稳定标识，例如真实 `entity_id`、service domain/name、connector operation id。

UI 可以显示友好名称，但执行不能每次重新用“客厅灯”模糊搜索。

如果目标实体被删除或服务 schema 变化：

- 工作流定义继续存在。
- 状态变为 `degraded` 或 `invalid`。
- 不静默改绑到另一个相似实体。
- Control Center 明确显示缺失依赖。

## 7. Mutation 一致性与权威删改

### 7.1 revision 与并发

所有更新/删除带 `expected_revision`。

如果用户手机页面停留较久，同时语音已经改过同一工作流，旧页面提交必须收到 conflict，而不能覆盖新 revision。

### 7.2 idempotency

create/run/mutation 接受请求级 idempotency key，防止 WebSocket 重试、Qwen tool retry 或网络重连造成重复创建/重复运行。

### 7.3 删除语义

Control Center 点击删除后：

1. 后端锁定该 workflow mutation。
2. 校验 revision。
3. Registry 提交删除/tombstone。
4. 新启动请求立即不可通过 Registry runnable check。
5. scheduler 撤销已注册 trigger。
6. 已经存在的 stale timer 即使后来触发，也必须在真正启动前再次检查 workflow_id + revision；删除/旧 revision 直接 no-op。
7. 当前 active run 默认收到 cancel request；runner 在下一个可取消边界停止后续步骤。
8. 已经发出的单次 HA/HTTP/connector 调用不能假装“撤回”；如果删除发生在调用进行中，该调用的真实终态仍写入 Run Journal，随后步骤不再启动。
9. 历史 Run Journal 不删除，仍能看到“已删除工作流”的旧运行记录。

因此即使 scheduler reconcile 在极端情况下延迟，也不能出现“页面已删、旧 timer 又启动一轮新设备动作”。删除不能逆转已经真实发生的外部副作用，Control Center 必须如实显示这种边界。

### 7.4 启停与编辑

- Disable：立即禁止新 run；已运行实例默认继续完成，除非用户明确“停止当前运行”。
- Edit：创建新 revision；旧 revision 的 active run 不变。
- Enable：只有 validation 通过且 trigger 注册成功后显示 ready；注册失败时显示 degraded，不伪装成正常。
- 一次性任务执行完成后保留在 Registry，状态变为 completed，而不是静默消失；用户可在 Control Center 删除或再次修改/启用。

## 8. Workflow IR：先结构化，后代码

为了让 LLM 能够自由编排，同时避免“每个任务都生成一坨 Python”，第一优先级是可组合的结构化 IR。

首批 step 类型建议：

- `ha_service`：调用 HA service。
- `read_state`：读取 HA entity/state/attribute。
- `set_variable` / `template`：变量与模板运算。
- `condition` / `choose`：条件分支。
- `delay` / `wait_state` / `wait_template`：等待。
- `repeat`：有限循环。
- `parallel`：并行分支。
- `connector_call`：外部 API/账户/服务。
- `subworkflow`：调用另一工作流。
- `announce`：主动播报结果。
- `return`：形成结构化结果。

这已经覆盖绝大多数“复杂 HA 脚本类任务”，底层尽量复用当前 HA 版本的 Script/Template/Service 语义，而不是重新发明完整 DSL 执行器。后续合同矩阵需基于 NAS 实际 HA 版本冻结采用的具体 API。

## 9. 生成代码步骤：作为扩展能力，不作为默认路径

用户明确希望“没有现成脚本时，LLM 能自己创建”。本设计保留 `code_task` 扩展，但只在结构化 IR 和已有 connector 都无法满足时使用。

### 9.1 设计边界

- LLM 可以生成版本化代码资产和 manifest。
- 代码资产归属于某个 capability/workflow revision，可被后续工作流复用。
- 代码不直接获得 HA 宿主 root、Docker socket、任意宿主路径。
- 运行于独立低权限 runner；只开放必要工作目录、超时和受控网络。
- 工作流定义只引用 `code_asset_id + revision`，不把大段源码内嵌进 Registry。
- Control Center 必须能看到该工作流“包含生成代码步骤”、代码资产版本、最近运行结果和失败原因。

### 9.2 凭证

LLM prompt、生成代码和 Run Journal 中都不保存真实 secret。

外部服务使用 Credential/Connector Registry：

```
connector_id: aliyun_billing
operation: query_account_balance
credential_ref: aliyun_readonly
```

工作流和生成代码拿到的是逻辑引用或临时受限句柄，而不是 Token 本文。

如果系统从未配置过某服务所需凭证，LLM 不能“自动创造权限”；工作流应进入 `blocked_missing_credential` / degraded，并明确告诉用户缺什么。已经配置过的凭证以后无需用户在每条自然语言任务中重复提供。

### 9.3 自动生成新能力的生命周期

当用户提出的任务没有现成 connector/HA service 时，不要求用户先去写脚本。Planner 按以下顺序处理：

1. Capability Catalog 明确返回“没有现成能力”，避免重复造轮子。
2. Capability Builder 根据已知接口文档/返回 schema 生成 `code asset + manifest`；manifest 定义输入、输出、所需网络域、credential_ref 和副作用类型。
3. 在低权限 runner 中先做语法/导入/接口 schema 验证；能做无副作用 probe 时再做最小 probe，不能安全 probe 的能力标记为未在线验证，而不是伪造通过。
4. 验证后的 code asset 注册进 Capability Catalog，获得稳定 `capability_id + revision`。
5. Workflow IR 引用该 capability；后续相同需求优先复用，不再重复生成脚本。
6. code asset 更新时产生新 revision，旧 workflow/run 仍保持原绑定，除非显式升级。

例如系统还没有 `aliyun_billing.query_account_balance`，但已经有可用的阿里云只读凭证引用和接口定义时，LLM 可以自动生成并验证这一 capability，再创建“查询余额”工作流；如果缺少真实授权，则只生成到 blocked/degraded 边界，不能凭空返回余额。

## 10. Capability Discovery 与自然语言编排

### 10.1 Capability Catalog

Planner 不应每轮把整个 HA 暴露给模型，而是按需查询：

- entity registry / 当前 state。
- HA service schema。
- Tivoo services。
- MPD-Server HA integration 提供的实体与服务。
- 已注册 connector operations。
- 已保存可复用 workflow。
- 未来的 code assets。

Catalog 返回真实标识、简洁描述、参数 schema、只读/写入性质、可验证 postcondition 等信息。

### 10.2 创建流程

示例用户：

> 每天晚上十一点，如果客厅灯还亮着，而且音乐没停，就等音乐停了再关；最晚等到凌晨一点。

处理流程：

1. Sherpa 得到最终文本。
2. Local intent 若无法直接完成，交给 Qwen Planner。
3. Planner 查询相关灯、MPD state 和可用 action。
4. 生成 Workflow IR。
5. validator 检查：
   - trigger 合法。
   - entity/service/connector 存在。
   - 参数符合 schema。
   - subworkflow 无循环依赖。
   - wait/repeat 有边界。
   - 需要的 credential 可用。
6. 生成面向用户的简短摘要。
7. 通过 Workflow Command API 提交 Registry。
8. durable commit 成功后才回复“已创建”。
9. Control Center 立即通过订阅收到真实 workflow revision。

不允许 Qwen 先说“创建好了”，后台保存失败后页面却没有任务。

### 10.3 修改流程

用户说：

> 把刚才那个改成十二点开始。

Qwen 必须先从 Registry 查询候选工作流和当前 revision，再提交 update；不能仅凭对话上下文重建一个“差不多”的工作流。

当候选不唯一时再询问用户。

### 10.4 临时任务与保存任务

- “你兜里还有多少钱”：可以编译为临时 workflow/run，立即执行，不一定保存为长期工作流。
- “以后每天晚上九点查，低于十块提醒我”：在同一能力基础上保存周期工作流。
- 临时 run 同样进入 Run Journal，只是 `workflow_id` 可以指向 ephemeral definition snapshot 或专用临时 ID。

## 11. Trigger 模型

首批 trigger 类型建议：

- `manual`
- `once_at`
- `time_daily`
- `time_weekly`
- `interval`
- `state`
- `event`

后续可扩展 sun/calendar/webhook，但不需要首版全部实现。

每个 trigger 编译后产生 runtime registration。registration 不是权威定义，只是 Registry 当前 revision 的派生物。

### 11.1 missed trigger

默认策略：**skip，不在 HA 恢复后补执行已经过时的动作。**

工作流可以显式指定有限的 `catch_up_window`，例如“断网恢复后五分钟内补做”。没有显式要求时，晚上七点关灯不能在凌晨重启 HA 后突然补关。

### 11.2 stale callback guard

每个回调启动前必须再次读取当前 Registry snapshot，并校验：

- workflow 仍存在。
- enabled。
- revision 与 callback 注册 revision 相同。
- runtime capability dependencies 未失效。

不满足则 no-op，并可写一条轻量技术记录，不创建伪 run。

## 12. Workflow Runner

### 12.1 revision pinning

每个 run 在启动时冻结：

- workflow_id。
- workflow_revision。
- trigger snapshot。
- step definition snapshot。
- capability bindings。

运行途中即使 Control Center 编辑工作流，当前 run 仍按旧 revision 完成或被明确取消。

### 12.2 结果语义

“服务调用返回”不能一律显示“设备已经成功完成”。

至少区分：

- `verified_success`：动作执行后有真实状态/postcondition 证据。
- `accepted_unverified`：目标接口成功接受，但没有可靠的可验证终态。
- `partial`：部分步骤成功。
- `failed`：明确失败。
- `cancelled`：用户/删除/系统取消。
- `interrupted`：HA/runner 异常中断。
- `missed`：触发点错过且策略为 skip。

例如：

- `light.turn_off` 后观察目标 entity 为 off，可以标为 verified。
- 发送一次 notify 或无法读取终态的红外动作，只能标为 accepted_unverified，除非后续有真实反馈。
- Connector 查询余额必须使用实际 API 返回值，不能把 LLM 预计值写成运行结果。

### 12.3 子工作流

subworkflow 调用形成 parent_run_id / child_run_id 关系。

创建/更新时做静态循环检测；运行时再有最大嵌套深度保护，避免 A→B→A 因并发修改形成无限递归。

## 13. Run Journal：真实运行调用记录

### 13.1 为什么不能复用对话 TurnHistory

工作流可以在无人说话时运行，且一次 run 可能跨越数分钟或数小时。它与“对话一轮”生命周期不同，因此必须独立保存。

### 13.2 append-only 事实日志

建议目录：

```
/config/tivoo/control-center/workflows/
  registry storage     # HA Store 管理
  runs-YYYY-MM-DD.jsonl
```

Run Journal 不是一轮结束才写一个“想象总结”，而是在低频生命周期点追加真实事件：

- `run_started`
- `step_completed` / `step_failed`
- `run_completed` / `run_failed` / `run_cancelled`
- 必要时 `announcement_completed`

工作流频率远低于 PCM 热路径，因此这种低频追加不会触碰现有语音性能约束。

如果 HA 在 run 中途崩溃，启动恢复时发现只有 start/step facts 没有 terminal，可以将该 run 归档为 `interrupted`，而不是让记录消失或假装成功。

### 13.3 RunSummary

Control Center 默认读取聚合后的 RunSummary：

```text
run_id
workflow_id
workflow_revision
workflow_name_snapshot
trigger_type / trigger_source
scheduled_at
started_at
finished_at
status
duration_ms
step_count / completed_count
result_summary
output_values (经过裁剪)
error
parent_run_id
announcement_status
```

展开后才读取 step facts。

### 13.4 保留策略

设计默认：

- 运行记录保留 30 个本地日。
- 同时设置总量/文件大小上限，避免高频工作流无限增长。
- 历史清理只删除 Run Journal，不删除当前 Workflow Registry。
- 运行记录不可由“编辑工作流”重写。
- Control Center 可以提供“清理历史记录”作为独立维护动作，但不能把删除工作流等同于删除审计历史。

具体条数/大小上限由合同矩阵结合 NAS 实际负载冻结。

## 14. 主动音频：复用当前 Qwen 声音

当前项目已经有 `QwenRealtimeBridge.async_run_text()`，可以从文本输入直接走现有 Qwen Audio Agent → 24 kHz PCM → HA SRC → S3 output owner 的真实播放链。

因此主动播报不需要：

- 伪造 MIC PCM。
- 真的“喊一遍用户命令”。
- 用本地 TTS 再喂给 Qwen。

新增的是一个 **system announcement mode**：

```
Workflow result
   ↓
Announcement request
   ↓
Qwen text input (独立 system/announce owner)
   ↓
现有 Qwen voice / persona
   ↓
现有 PCM playback
```

### 14.1 announcement 与正常对话隔离

- 默认不携带上一轮用户会话历史。
- 默认禁止 MCP/tool call，避免“播报关灯成功”时模型再次执行关灯。
- 只允许表达提供给它的结构化事实。
- 默认播报结束后不进入 follow-up。
- 与正常语音输出共用现有 output owner；普通低优先级通知默认排队，不抢占用户正在进行的对话。
- announcement run/result 同样写入工作流运行记录。

### 14.2 两种播报模式

1. `natural`：给 Qwen 结构化事实，让它保持当前人格自然表达。
2. `verbatim`：要求尽量逐字播报；若未来发现 Omni 对精确数字/文本改写不可接受，可单独接 Qwen TTS 模型，不改变工作流上层接口。

第一版优先复用现有 Omni text-input 路径，因为项目已验证该链路可以直接产出 Qwen 语音。

## 15. Control Center 信息架构

现有底部导航为“状态 / 日志 / Tivoo”。新增工作流后调整为：

```
状态 | 日志 | 工作流 | Tivoo
```

仍然手机竖屏优先，不增加独立 SPA 或第二个后端。

### 15.1 工作流页默认视图

页面顶部保持高信息密度，避免大面积空白卡片。

建议：

```text
工作流                         ＋新建
运行 5   停用 1   异常 1   执行中 1
[搜索................] [筛选]

余额不足提醒                    ●运行
每天 21:00 · 下次 6h42m
最近 11/29 21:00  ✓ 1.28s · rev 4
──────────────────────────────
客厅夜间关闭                    ●运行
每天 23:00 · MPD停止/最晚01:00
最近 今天 00:18  ✓ 17m · rev 2
──────────────────────────────
一次性：今晚关灯                已完成
11/30 19:00 · 下次 —
最近 19:00  ✓ 0.64s · rev 1
```

每条主列表尽量控制在 3 行核心信息：

- 名称 + lifecycle/status。
- 触发摘要 + next run。
- 最近真实 run + duration + revision。

不在列表铺满 YAML、完整步骤或长描述。

### 15.2 工作流页二级切换

在同一页面提供紧凑 segmented control：

```
[工作流] [运行记录]
```

“运行记录”是所有工作流的全局 Run Journal 视图：

```text
14:03  余额不足提醒      ✓ 1.28s  定时
13:51  关闭客厅灯        ✓ 0.64s  手动
13:22  夜间模式          ! 2.10s  Voice
```

筛选支持：

- 工作流。
- 状态。
- trigger 来源。
- 时间范围。
- 文本搜索。

### 15.3 详情页

点击工作流进入详情：

**顶部紧凑摘要**

- enabled toggle。
- ready/degraded/invalid/completed。
- revision。
- next run。
- 最近运行状态/耗时。
- 创建/更新时间。

**触发器**

自然语言摘要 + 结构化真实值。

**步骤**

按顺序显示用户可读步骤，每步同时保留真实 binding：

```text
1  查询 千问账户余额
   connector: aliyun_billing.query_account_balance

2  如果 available_balance < 10

3  主动播报余额
   voice: qwen / natural
```

默认不显示 secret，不把内部大 JSON 全展开。

**运行**

显示最近几次 run；点击进入 step facts。

**管理动作**

- 立即运行。
- 启用/停用。
- 修改。
- 复制。
- 删除。

### 15.4 修改方式

Control Center 必须能完成权威管理，但不要求用户手改 YAML。

支持两条路径：

1. **自然语言修改**：例如“改成每天十点，而且低于二十块提醒”。Qwen 基于 Registry 当前 revision 生成 patch，普通可逆任务可直接提交并展示已提交的变更摘要；是否需要额外确认由 capability policy 决定，不给所有修改强加二次确认。
2. **直接字段修改**：名称、启停、常见时间 trigger、输出策略等高频字段直接编辑。

高级结构化定义可以提供只读检查视图；首版不需要做一个完整可视化 DAG 编辑器。

### 15.5 新建

“＋新建”默认是自然语言输入：

```text
描述你想让 Tivoo 做什么
[................................]
[生成工作流]
```

生成后先显示：

- 触发条件。
- 关键步骤。
- 会用到的实体/连接器。
- 主动反馈方式。
- 缺失依赖。

只有后端 validation 通过并成功 durable commit 后，才进入正式列表。

### 15.6 手机密度约束

- 360–430 px 宽度为主要验收尺寸。
- 保留约 44 px 可点击目标，但卡片内部 padding/纵向空白明显小于当前状态卡。
- 状态优先使用短 badge、两列小指标和单行 meta，不使用大号空卡。
- 列表优先，图表从简；不引入重量级 chart library。
- 详情信息分区使用紧凑标题和折叠，不使用“每个字段一张卡”。
- 底部导航保持固定，工作流页内部不再增加第二层占屏导航栏。

## 16. Control Center / Voice 共用 Command API

当前 Control Center WebSocket 是只读接口；新功能需要增加工作流专用读写命令，而不是把现有对话接口改成通用 CRUD。

建议高层命令：

```text
tivoo/control_center/workflows
tivoo/control_center/workflow
tivoo/control_center/workflow_create
tivoo/control_center/workflow_update
tivoo/control_center/workflow_delete
tivoo/control_center/workflow_enable
tivoo/control_center/workflow_run
tivoo/control_center/workflow_runs
tivoo/control_center/workflow_run_detail
tivoo/control_center/workflow_compile
tivoo/control_center/subscribe
```

Qwen/MCP 不必直接调用 WebSocket，但应走同一个后端 `WorkflowCommandService`，与 WebSocket handler 共用业务入口。Control Center 的 mutation WebSocket 必须沿用 HA 身份认证，并要求具备管理该集成所需的写权限；只读列表/运行记录可以继续按现有面板权限模型提供。具体 admin/permission check 由合同矩阵按当前 HA API 冻结。

因此：

```
Control Center ─┐
Voice/Qwen ─────┼─> WorkflowCommandService ─> Registry
HA internal ────┘
```

不允许为 Qwen 再实现一套“几乎一样”的 mutation 逻辑。

### 16.1 WebSocket mutation 返回

每次成功 mutation 至少返回：

- workflow_id。
- committed revision。
- committed workflow snapshot。
- runtime reconcile status。
- validation warnings（若有）。

前端收到成功结果后再更新列表。

### 16.2 subscribe

沿用现有 Control Center subscribe 思路，增加事件：

- `workflow_created/updated/deleted`
- `workflow_runtime_changed`
- `run_started/updated/finished`

事件只用于 UI 实时刷新；断线重连后仍必须重新 query Registry/Run Journal，不能依赖事件流补齐事实。

## 17. 数据真实可靠的具体约束

### 17.1 “有哪些工作流”

唯一来源：Registry 当前 snapshot。

不得：

- 扫描自然语言日志。
- 扫描 Qwen memory。
- 仅看 scheduler callback 数量。
- 把 HA 中所有 scripts/automations 混进来。

### 17.2 “下次什么时候运行”

来源：Registry trigger + 当前 runtime registration。

如果 trigger 定义合法但 runtime 注册失败，应显示：

```text
异常 · 未成功调度
定义：每天 21:00
下次：未知
```

不能只根据 cron/时间表达式计算一个漂亮的“21:00”就假装 scheduler 正常。

### 17.3 “最近运行成功吗”

来源：Run Journal terminal facts。

如果只能确认服务调用被接受，显示“已接受/未验证”；只有真实 postcondition 才显示 verified success。

### 17.4 “当前是否正在运行”

来源：Runner 当前 active run registry，并通过 run_id 与 Run Journal 对应。

浏览器刷新不能让 running 消失；HA 重启后的未完成 run 应恢复为 interrupted 历史，而不是继续显示 running。

### 17.5 “谁修改了”

每次 revision 保存 mutation metadata：

- origin：control_center / voice / qwen / internal。
- request_id。
- timestamp。
- previous_revision。
- 可选 source turn_id。

不保存敏感 prompt 内的 secret。

## 18. 凭证与外部能力

用户体验目标是：**已经授权过的服务，不需要每次自然语言任务重新提供 Token。**

为此连接器层只暴露 operation schema 和 credential availability：

```text
aliyun_billing
  query_account_balance
  credential: ready
```

Qwen 看到“ready”，但看不到 secret 值。

若需要新增一个从未授权的外部账号：

- Planner 可以生成工作流框架。
- Registry 将其保存为 degraded/blocked，或在创建前要求完成 connector setup。
- Control Center 明确显示“缺少 aliyun_billing 凭证”。
- 用户完成一次授权后，validator/reconcile 可以使相关工作流恢复 ready。

不得把“百炼模型 API Key 已存在”自动等同于“拥有阿里云账户余额查询权限”。

## 19. 示例

### 19.1 “你兜里还有多少钱”

若 `aliyun_billing.query_account_balance` 已可用：

```text
manual/ephemeral run
  1. connector_call aliyun_billing.query_account_balance
  2. return available_balance
  3. qwen announce "余额是 {{available_balance}}"
```

真实 API 返回值进入 run output，再用于 Qwen 表达。Qwen 不自己猜余额。

### 19.2 “以后每天九点查，低于十块告诉我”

```text
trigger: daily 21:00
steps:
  1. query_account_balance -> balance
  2. if balance.available < 10
  3. announce via qwen
output_policy: only_when_condition_matches
```

创建后在 Control Center 中作为普通工作流出现，可删、改、停、立即运行。

### 19.3 多实体协调

> 每晚十一点，如果客厅灯还开着且音乐在播放，就等音乐停；最晚等到一点，然后关灯和功放。

IR 应能表达：

- time trigger。
- read light state。
- read MPD state。
- bounded wait。
- timeout branch。
- parallel/ordered actions。
- real postcondition verification。
- 失败时按 policy 主动播报。

不要求用户手工创建 HA Script。

## 20. 重启与恢复

HA/Tivoo 集成启动：

1. 加载 Registry。
2. 校验 schema/migration。
3. 恢复 active run journal 中没有 terminal 的记录为 interrupted。
4. 重新校验 enabled workflow dependencies。
5. 为 ready workflow 注册 trigger。
6. 计算/读取真实 runtime next-run。
7. Control Center 才将 workflow runtime 标为 ready。

Registry 读取失败时：

- 不启动任何工作流 trigger。
- Control Center 明确显示 Workflow subsystem unavailable。
- 不从 scheduler/旧浏览器缓存反向“恢复”工作流。

Run Journal 单个坏行应像当前 conversation JSONL 一样局部容错，不能毒死整个历史。

## 21. 性能与 S3 边界

### 21.1 S3

工作流系统不在 S3：

- 常驻 CPU 开销近似为零。
- 不增加 MIC/AFE/WakeNet 工作。
- 不增加定时轮询。
- 仅在主动播报时复用现有 PCM 播放路径。

### 21.2 HA/NAS

- trigger 使用事件/定时回调，不做秒级轮询。
- Registry 是小型内存 snapshot + 低频 durable save。
- Run Journal 只在 workflow 生命周期/step 终态写低频记录。
- Capability discovery 做按需查询和短 TTL/cache，不把整个 HA schema 每轮塞给 Qwen。
- 不在 audio delta、PCM、STT chunk 热路径写工作流日志。
- Control Center 工作流列表通过订阅更新，重连时做全量小 snapshot 校准。

## 22. 错误与降级

工作流 subsystem 失败不能拖垮现有语音主链。

- Registry/runner 初始化失败：工作流功能 unavailable，普通 Tivoo 语音继续。
- Run Journal 写失败：当前 run 可以继续，但 Control Center 显示 audit degraded，并写技术日志；不能假装历史完整。
- Qwen Planner 不可用：已有工作流继续本地运行；只影响自然语言创建/修改与 Qwen announcement。
- Qwen announcement 失败：run 的业务动作结果不因此改写为“设备动作失败”；announcement_status 单独记录。
- connector 不可用：对应 step/workflow 明确失败或 degraded。
- Control Center 断开：后台工作流继续；重新连接后从权威后端重建 UI。

## 23. 版本迁移

Workflow schema 必须有 `schema_version`，每个工作流有 `revision`。

升级代码时：

- 先对 Registry 做可回滚 migration。
- migration 不改变 workflow_id。
- 不能把无法迁移的定义静默删除；标为 invalid 并保留原始定义/错误。
- Run Journal 永远记录当时 workflow_revision，不回写成新版本。

## 24. 安全边界与不过度设计

本项目不需要为了极小概率事件引入分布式事务系统。

需要保留的最小边界：

- Registry mutation 单锁/串行化。
- revision conflict。
- idempotency key。
- stale callback runnable check。
- 低权限 code runner。
- secret 不进入 LLM/日志。
- bounded wait/repeat。
- 删除/停用即时阻止新 run。

这些边界直接决定“Control Center 删改是否真的权威”，不能省略。

不需要：

- Kafka。
- Redis。
- Temporal。
- 多节点 leader election。
- 完整 RBAC 重建。
- 为单机 NAS 引入通用分布式锁。

## 25. 与现有 Control Center 的关系

保留现有：

- 对话 TurnSummary。
- health snapshot。
- technical log。
- Tivoo 控制。
- 单一 HA panel。
- authenticated WebSocket。
- 手机优先布局。

新增独立模块方向：

```text
control_center/
  workflows/
    models.py
    registry.py
    commands.py
    validator.py
    scheduler.py
    runner.py
    journal.py
    capabilities.py
    announcements.py
```

具体文件拆分可在实施计划中根据代码量调整，不把本文目录视为强制合同。

现有 `storage.py` 继续只负责 conversation history，不把两种生命周期硬塞到同一个 Store 类。

## 26. 后续合同矩阵必须冻结的问题

后续合同矩阵重点冻结：

- Workflow / Trigger / Step schema。
- Registry durable commit 与 in-memory publish 顺序。
- mutation lock、revision conflict、idempotency 行为。
- delete/disable/edit 对 active run 的精确语义。
- stale callback guard。
- scheduler registration 与 next_run 的真实来源。
- Run Journal event/schema/恢复规则。
- verified vs accepted_unverified 的判定边界。
- Capability Catalog 与 connector schema。
- secret_ref 数据边界。
- Qwen planner 的 create/update 查询流程。
- system announcement owner、排队、取消与 tool-disable 合同。
- Control Center WebSocket read/write schema。
- 手机工作流列表、详情、运行记录的数据字段。
- HA 重启恢复顺序。
- schema migration。
- 性能门禁。

## 27. 设计验收标准

只有满足以下条件，才算本设计被正确实现：

1. Control Center 删除一个工作流后，没有任何旧 trigger 能再次启动它。
2. Control Center 修改后立即显示 committed revision；语音/Qwen 后续查询得到同一个 revision。
3. Voice/Qwen 创建的工作流无需额外同步即可出现在 Control Center。
4. 工作流列表来自 Registry，而不是从 HA/日志猜测。
5. 运行记录来自真实 runner events；未验证动作不会显示成 verified success。
6. 修改工作流不会篡改旧 run 的 revision/步骤历史。
7. HA 重启后工作流定义恢复，未完成 run 被正确标为 interrupted，调度按当前 Registry 重建。
8. 没有凭证时不会伪造外部查询结果；已有凭证无需每次自然语言任务重新输入。
9. 复杂多实体工作流无需用户先手写 HA Script。
10. Qwen 主动播报复用现有 text-input/PCM 链路，不伪造用户 MIC 输入，且不会二次执行工具。
11. S3 不增加工作流常驻计算负担。
12. 手机 360–430 px 下能在一屏看到多条工作流的名称、状态、触发、下次运行和最近结果，而不是被大卡片空白占满。

## 28. 后续开发顺序建议

设计批准后再进入合同矩阵和实施计划。建议依赖顺序：

1. Registry + model + revision/mutation。
2. Run Journal + runner 基础。
3. manual/once/daily trigger + scheduler。
4. Control Center 权威工作流列表/详情/CRUD/run history。
5. Capability discovery + Qwen create/update。
6. HA 复杂 IR（condition/wait/repeat/parallel/subworkflow）。
7. Qwen system announcement。
8. connectors/credential refs。
9. code_task runner。
10. 更复杂 trigger 与 UI 增强。

这里的顺序不是实施分批合同，后续仍需根据真实代码依赖重新拆分。

## 29. 设计结论

Tivoo 的“自动化”不应实现成一个只能保存定时开关灯的任务表，也不应让 Qwen 在 HA 里到处生成不可追踪的 YAML。

正确边界是：

- **Registry 管定义。**
- **Control Center 管人工权威操作。**
- **Planner 把自然语言变成可验证工作流。**
- **Runner 执行固定 revision。**
- **Run Journal 管真实运行事实。**
- **Qwen 主动播报只负责表达真实结果。**

这样既能从“七点关灯”扩展到余额查询、多实体协调、条件/等待/循环和未来的生成代码任务，又能确保用户在手机 Control Center 看到并操作的，正是后台真正会执行的工作流系统。
