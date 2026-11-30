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
- 工作流创建、复杂修改、能力生成和代码任务由独立深度模型承担；Qwen Realtime 不生成 Workflow IR，不负责工作流规划。
- Qwen Realtime 保留现有人格、用户记忆、快速对话与语音表达职责，并可通过权威只读接口查询已有工作流及真实运行记录。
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
   - 语音可以发起创建、修改、删除和运行请求，但 Qwen Realtime 不直接规划或写工作流；Conversation Orchestrator 将创建/复杂修改交给深度模型，将最终 mutation 统一提交到 Registry。
   - 深度模型只能提出 candidate/patch，不能绕过 `WorkflowCommandService` 直接写 Registry、HA Automation、`scripts.yaml` 或其他旁路状态。
   - 因此 Control Center 可以完整看见所有语音发起、深度模型生成的正式工作流，并可对其进行权威删改。

3. **Run Journal：运行事实权威**
   - 记录真正发生过的 trigger、run、step、结果和终态。
   - 不从用户自然语言、LLM 回复或普通文本日志推断“应该执行过什么”。
   - 历史记录与工作流当前定义分离：修改工作流后，旧运行仍绑定当时的 revision；删除工作流后，历史运行仍保留。

调度器、浏览器缓存、LLM 上下文、HA 普通日志、派生统计都不是权威数据源。

### 2.2 单一写路径

任何来源的 mutation 都必须经过：

```
Control Center / Voice Orchestrator / Deep-Reasoner proposal
        ↓
WorkflowCommandService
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
- Qwen 或深度模型直接创建 HA Automation/Script 后再让 Control Center “扫描出来”。
- 多套数据库分别保存工作流。
- UI 删除只隐藏列表项。
- LLM 根据对话记忆认为某工作流存在或已删除。

### 2.3 定义与执行解耦

Registry 保存“用户想要什么以及已经编译好的执行定义”；调度器和执行器只消费指定 revision 的不可变快照。正在运行的旧 revision 不被中途编辑污染，新 revision 只影响后续启动。

### 2.4 模型不持有工作流上下文权威

- Qwen 的会话上下文、人格和用户记忆继续保留在现有 Qwen 容器；这些内容可以影响表达和用户偏好，但不能决定工作流是否存在、当前 revision 或运行结果。
- 深度模型的 provider session 也不是工作流上下文权威。多轮完善依赖后端 `Workflow Draft Session`，每轮都把当前 draft、必要历史和权威检索结果重新组成任务包交给深度模型。
- 即使 Qwen 新开会话、深度模型换 provider 或 provider session 丢失，只要 Registry/Draft/Journal 仍在，工作流创建、修改、查询和审计都必须可继续。
- 所有模型读取到的工作流事实都来自 Registry/Run Journal；模型记忆只能作为非权威上下文。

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

### 4.4 模型编排方案比较

**方案 1：所有请求先给 Qwen Realtime，由 Qwen 决定是否调用深度模型。**

优点是改动小；缺点是每个复杂工作流都先支付一次 Qwen 理解/工具回合延迟，而且“思考深度不够的模型负责判断自己是否需要更深思考”本身会产生漏路由。

**方案 2：所有非本地请求都先给深度模型，再由 Qwen 负责语音。**

复杂任务一致，但普通聊天、工作流状态查询也额外增加一次云端文本推理，违背当前项目的延迟优先目标。

**方案 3：Python Orchestrator 本地粗路由，Qwen 走 FAST/WORKFLOW_READ，Deep Reasoner 只处理复杂任务；Qwen 保留少量误路由 handoff。**

本地路由开销近似可忽略，普通请求不增加深度模型调用；创建/复杂修改直接进入深度模型，避免 Qwen→Deep→Qwen 的正常链路。Qwen 的 handoff 只作为误路由兜底。

**选择方案 3。** Router 使用硬规则 + active task state + 可解释多维 complexity features，不以命令长度或单一关键词决定模型。

## 5. 总体架构

```
Tivoo voice
    │ Sherpa final text
    ▼
Conversation Orchestrator / Python Router
    │
    ├─ LOCAL ───────────────► HA / MPD deterministic path
    │
    ├─ WORKFLOW_READ ───────► Registry + Run Journal read model
    │                           │
    │                           └────► Qwen Realtime 只做人格化语音回答
    │
    ├─ FAST ────────────────► Qwen Realtime
    │                           │
    │                           └─ 非工作流复杂问题可请求 reasoning fallback
    │
    └─ WORKFLOW_REASONING ──► Workflow Draft Session
                                │
                                ▼
                         Deep Reasoning Gateway
                    (OpenAI-compatible provider)
                                │
                   Capability / Tool / Skill Broker
                                │
                                ▼
                       candidate / patch / code asset
                                │
                                ▼
                         Validator + CommandService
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
                 └─────────────► Announcement Service → Qwen voice

Deep model visible output/tool trace ─────► Reasoning Trace Store
All proactive/system speech facts ───────► Voice Event Journal
```

现有 Control Center observation layer 继续负责对话与设备运行状态；工作流是新的“可管理资源域”，不混进现有 TurnHistoryStore。Qwen 保持现有人格、用户记忆和自然语音优势，但工作流规划从 Qwen 中移出；深度模型只做需要深度推理的规划/编程，不参与日常快速查询，从而避免所有请求都多一次云端推理延迟。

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
created_by           control_center / voice / deep_reasoner / migration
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

create/run/mutation 接受请求级 idempotency key，防止 WebSocket/Voice Orchestrator 重试、Reasoning proposal 重放或网络重连造成重复创建/重复运行。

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

当用户提出的任务没有现成 connector/HA service 时，不要求用户先去写脚本。Deep Reasoner / Capability Builder 按以下顺序处理：

1. Capability Catalog 明确返回“没有现成能力”，避免重复造轮子。
2. Capability Builder 根据已知接口文档/返回 schema 生成 `code asset + manifest`；manifest 定义输入、输出、所需网络域、credential_ref 和副作用类型。
3. 在低权限 runner 中先做语法/导入/接口 schema 验证；能做无副作用 probe 时再做最小 probe，不能安全 probe 的能力标记为未在线验证，而不是伪造通过。
4. 验证后的 code asset 注册进 Capability Catalog，获得稳定 `capability_id + revision`。
5. Workflow IR 引用该 capability；后续相同需求优先复用，不再重复生成脚本。
6. code asset 更新时产生新 revision，旧 workflow/run 仍保持原绑定，除非显式升级。

例如系统还没有 `aliyun_billing.query_account_balance`，但已经有可用的阿里云只读凭证引用和接口定义时，LLM 可以自动生成并验证这一 capability，再创建“查询余额”工作流；如果缺少真实授权，则只生成到 blocked/degraded 边界，不能凭空返回余额。

### 9.4 深度模型工作模式合同

深度模型不是另一个“聊天机器人”，而是受 Orchestrator 约束的任务处理器。第一版至少区分四种 mode：

- `workflow_create`：从用户目标生成新的 Workflow Draft。
- `workflow_revise`：基于已有 draft 或指定 `workflow_id@revision` 产生 patch，不从零重建。
- `capability_build`：在 Catalog 确认无现成能力后生成/修订 code asset、manifest 和验证步骤。
- `complex_analysis`：非工作流的复杂分析；可以给 Qwen 提供结论，但不得借此写 Registry。

每次调用都由后端构造 `ReasoningRequest`，至少包含：

```text
request_id / turn_id / task_session_id
mode
latest_user_text
current_draft_id + current_draft_snapshot（如有）
base_workflow_id + base_revision（修改现有工作流时）
authoritative_context_refs
capability/tool allowlist
skill_refs
output_schema_version
```

#### 工具调用逻辑

1. 深度模型只能通过 `Reasoning Tool Broker` 使用本轮 allowlist 中的工具。
2. 读取工作流只能通过 Registry read API；读取运行结果只能通过 Run Journal read API。
3. Capability discovery 返回真实 schema/binding，模型不能凭名称猜实体、接口或返回值。
4. 搜索得到多个候选对象时，模型**没有自动选择权**；必须返回 `needs_user_selection` 和候选引用，由 Orchestrator/Qwen 向用户复述并等待选择。
5. 深度模型没有 `workflow_create/update/delete` 的最终 mutation 权限；它只能返回 candidate/patch，随后由 validator + `WorkflowCommandService` 提交。
6. 工具失败、数据缺失或凭证不可用时必须显式返回 blocked/failed，禁止补造结果。

#### 编程与 capability_build 必须遵循 skill

`capability_build`/代码修复不是自由生成代码。Reasoning Gateway 必须在调用前加载适合本任务的本地 skill/policy bundle，并把实际 `skill_refs` 写入 Reasoning Trace。设计目标是复用类似 Superpowers 的“先检查现状、遵循现有实现、最小改动、测试/验证后再宣称完成”的流程，而不是把整套开发纪律写死在某个模型 prompt 中。

最低要求：

- 先检查已有 capability、项目代码和已采用的开源/官方实现，确认确实需要新代码。
- 优先复用现有库/接口和项目模式，不为极小概率冲突设计大套框架。
- 生成代码前明确输入/输出、依赖、credential refs、副作用和验证方法。
- 代码变更必须经过对应 skill 要求的测试/验证；无法在线验证时明确标记 `unverified`，不能写成已验证。
- skill 是 provider-agnostic 的本地约束；以后更换 DeepSeek、Qwen 文本模型或其他 OpenAI-compatible provider 不改变这一合同。

#### 结构化输出规范

深度模型最终必须返回符合版本化 schema 的结构化结果，不允许让后端从长篇自然语言中猜最终动作。高层形态：

```json
{
  "status": "ready | needs_user_input | needs_user_selection | blocked | failed",
  "mode": "workflow_create | workflow_revise | capability_build | complex_analysis",
  "draft": {},
  "patch": {},
  "code_assets": [],
  "candidate_refs": [],
  "required_inputs": [],
  "validation_requests": [],
  "result_summary": "供日志和 Control Center 展示的完整结论摘要"
}
```

`draft/patch/code_assets` 按 mode 互斥或为空，具体 schema 在合同矩阵冻结。面向用户的最终语音文本不由深度模型直接决定；Orchestrator 根据真实 commit/run/read-back 结果生成一个极短的 `voice_payload` 再交给 Qwen。

#### 完整输出留档

Reasoning Gateway 必须保存 provider **实际返回且可见**的内容：文本输出、provider 暴露的 reasoning content/summary（如有）、tool calls、tool results、结构化最终结果、validation 结果、使用的 model/provider/skill_refs 与耗时。不存在或 API 不暴露的 hidden chain-of-thought 不虚构。

这些内容进入 Reasoning Trace Store，并关联 `turn_id / draft_id / workflow_id / revision`，在 Control Center 对话详情或工作流变更详情中可展开查看。它们不是 Run Journal 的运行事实，也不会整段送给 Qwen 语音模型。

### 9.5 Builder / Runtime 环境与能力资格验证门

本设计现在只规定目标边界和候选能力，**不把任何具体工具、skill、HA service、connector、代码运行方式或容器能力直接视为“已经可用”**。在真正允许 Deep Reasoner 创建工作流之前，必须有一个独立的资格验证阶段，针对真实 NAS、真实 HA 版本、真实 Builder Container、实际模型 provider 以及当前安装的 skill/tool 环境做探测和最小实测。

这个阶段不是每次创建工作流都重复执行，而是环境初始化、版本升级、工具/skill/capability 变更后重新运行并更新资格结果。具体实施步骤留给后续设计落地阶段；本文只冻结其产物和使用规则。

资格验证必须形成至少两份独立、版本化的权威清单：

#### A. Builder Capability Manifest

描述“Deep Reasoner 在创建/修改工作流时，实际能够使用什么”。

至少覆盖：

- Builder Container 的实际镜像/版本与工作目录能力。
- 可用 shell、Python、git、依赖管理、测试工具、网络访问等构建能力。
- Reasoning provider 实际支持的 tool calling / structured output / context 能力。
- 实际安装、能够成功读取并执行约束的 skill。
- Workflow/Capability/文档查询类 Builder Tools。
- 每项能力的 schema、版本、验证时间、验证证据、状态。

状态至少区分：

```text
verified        已在真实 Builder 环境完成最小实测，可提供给 Deep Reasoner
unverified      已发现但尚未实测，不得默认发给模型使用
unavailable     当前环境不可用
degraded        可用但存在已知限制
```

Deep Reasoner 的 Tool Broker 和 Skill Resolver **只允许从该 Manifest 中选择 verified/degraded 且符合当前 mode 的项目**。文档中的 Python、git、pytest、Superpowers 等名称在资格验证完成前只是候选，不是运行事实。

#### B. Runtime Capability Manifest

描述“最终保存的 Workflow IR 在真实 Runner 中，实际能够调用什么”。

它与 Builder Capability Manifest 完全分开，至少覆盖：

- 真实 HA entity/state/service 及其 schema。
- MPD/Tivoo 等现有集成真正暴露的服务与实体。
- 已配置 connector 的真实 operation、输入/输出和 credential availability。
- 已发布 code asset 的 runtime executor 与依赖。
- announce、subworkflow、template、condition、wait、repeat、parallel 等运行语义是否实际支持。
- 每项能力的副作用类别、真实最小测试结果、postcondition/verification 方法。
- 当前 revision、验证时间、证据和状态。

只有 Runtime Capability Manifest 中 verified/degraded 且满足当前 workflow policy 的 capability，才能进入 Capability Catalog 并被写入正式 Workflow IR。

#### C. Skill Qualification 作为 Builder Manifest 的独立分区

Skill 不能因为“名字存在”就视为可用。资格验证至少要确认：

- 当前环境真实安装了该 skill。
- Skill 内容可以被 Skill Loader 正确读取。
- Deep Reasoner 能按 skill 约束完成一次最小模拟任务。
- skill 与当前工具模型、用户确认协议、结构化输出合同不冲突。
- 版本/URI 可以记录并在 Reasoning Trace 中追溯。

Superpowers 是本设计的**首选基础 skill 体系**，但具体哪些 Superpowers skill 在当前 Builder 环境实际可用，仍以 Skill Qualification 结果为准；其它 domain skill 同样先验证再加入可选集合。

#### D. 资格结果的权威性

- Builder Capability Manifest 是 Deep Reasoner 构建阶段的可用能力权威。
- Runtime Capability Manifest 是 Workflow Runner 执行阶段的可用能力权威。
- Capability Catalog 只能从 Runtime Capability Manifest 派生，不能反过来靠模型猜测。
- Reasoning Tool Broker / Skill Resolver 只能从 Builder Capability Manifest 派生 allowlist。
- 环境升级、HA 升级、skill/tool 更新后，受影响条目必须重新验证；旧验证不能自动沿用。
- 如果资格结果与设计候选不一致，以真实资格结果为准，设计实现应收缩到已验证能力，而不是为了符合文档伪造工具。

这样后续在“深度模型到底能用哪些工具/skill”和“工作流本身到底能调用哪些能力”上，都先经过真实环境资格验证，而不是靠设计阶段猜测。

### 9.6 Workflow Builder Container 与任务工作区

深度模型本身可以运行在云端或外部 provider；真正用于“编写工作流、生成 code asset、运行测试和保存中间产物”的环境必须是 Tivoo 侧受控的 **Workflow Builder Container**。它与 Workflow Runner 分离，不能把构建环境直接当成生产执行环境。

第一版采用 **一个常驻低开销 Builder Container + 每个 task/draft 独立工作目录**，而不是每一轮语音都启动一个新容器，避免额外启动延迟。

建议逻辑结构：

    tivoo-workflow-builder
      /workspace/
        <task_session_id>/
          request.json
          current-draft.json
          plan/
          src/
          tests/
          artifacts/
          logs/
      /skills/                 # 只读 skill bundle
      /templates/              # 只读 capability/workflow 模板

工作区生命周期：

1. Router 第一次进入 WORKFLOW_REASONING 时创建 task_session_id；需要深度处理时为它分配 workspace。
2. 普通 Workflow IR 创建也使用同一个 workspace 保存当前 draft、计划和验证产物；不要求一定生成代码。
3. 如果过程中进入 capability_build，继续复用同一个 task workspace，避免下一轮重新丢上下文。
4. 用户续聊修改时，Orchestrator 重新装载同一个 draft_id + workspace_id，再调用 Deep Reasoner。
5. 成功 commit 后，把需要长期保存的 Workflow IR、manifest、code asset、测试结果和 trace 引用发布到正式 Registry/Capability Store。
6. workspace 本身不是正式事实源；完成/取消后按 TTL 清理。需要审计的内容已经进入 Registry / Reasoning Trace / code asset revision。
7. HA/Builder 重启后可以重新 materialize current draft 和已发布 code asset；正确性不能依赖容器里尚未发布的临时文件。

Builder Container 的**候选基础能力**包括以下内容；只有通过 9.5 资格验证并进入 Builder Capability Manifest 后才算真实可用：

- Python、bash、git、curl/jq 等基础工具。
- 独立 task 目录和可选 per-task Python venv。
- 项目所需的测试工具，例如 pytest。
- Skill Loader 读取的 /skills 只读目录。
- 通过 Tool Broker 暴露的 capability/workflow/doc 查询接口。

资格验证发现某项缺失时，不为了满足本文强行伪造；应调整 Builder 镜像/工具接入后重新验证，或把对应能力标记 unavailable/degraded。

明确禁止：

- 挂载宿主 Docker socket。
- 直接挂载整个 NAS/HA /config 为可写。
- 把真实 API secret 作为普通环境变量暴露给模型或生成代码。
- 把 Builder shell 直接暴露成永久工作流 runtime step。

如果生成的新 capability 需要依赖包，依赖声明写入 manifest，并安装到该 code asset 自己的环境/构建产物；不污染 Builder Container 的全局 Python 环境。具体镜像、资源上限、网络访问和依赖缓存由合同矩阵按 NAS 实际环境冻结。

### 9.7 三层工具模型：Builder Tools、Runtime Capabilities、Control Plane

“深度模型能调用什么工具”和“最终工作流能调用什么工具”必须是两套独立目录，不能混为一个 MCP/tool list。

#### A. Builder Tools：只给 Deep Reasoner 构建阶段使用

由 Reasoning Tool Broker 按 mode 从 **Builder Capability Manifest** 动态发放 allowlist。以下只是待验证候选 Builder Tools：

    skill_list / skill_read
    workspace_read / workspace_write / workspace_patch
    workspace_exec / workspace_test
    workspace_git_status / diff / commit（仅需要 git 时）
    workflow_search / workflow_get / workflow_runs
    capability_search / capability_get_schema
    ha_entity_search / ha_service_schema
    connector_schema / credential_availability
    docs_search / docs_read
    validation_run

这些工具帮助模型理解现状、写代码、测试、读取权威对象；**它们本身不是可保存到 Workflow IR 的执行能力**。

不同 mode 使用不同 allowlist：

- workflow_create：read-only discovery + workspace + validation；没有 Registry mutation。
- workflow_revise：额外读取指定 workflow_id@revision；仍没有 mutation。
- capability_build：增加 workspace exec/test/git、依赖安装和 code asset build 工具。
- complex_analysis：只开放分析所需的 read-only tools，不开放 workflow/code mutation。
- systematic_debugging 子流程：开放目标 code asset workspace、测试和日志读取，不默认扩大其它权限。

#### B. Runtime Capabilities：正式工作流运行时可以调用的能力

工作流只能引用由 **Runtime Capability Manifest** 验证后进入 Capability Catalog、且具有稳定 schema 的 runtime capability。以下只是候选类别示例：

    ha_service:<domain.service>
    ha_state:<entity/attribute>
    connector:<connector_id.operation>
    code_asset:<capability_id@revision>
    subworkflow:<workflow_id@revision-policy>
    announce:qwen
    template / condition / wait / repeat / parallel

每个 capability 至少具有：

    capability_id
    revision
    kind
    input_schema
    output_schema
    side_effect_class
    credential_refs
    verification/postcondition
    runtime_executor
    status

Deep Reasoner 创建 Workflow IR 时必须：

1. 先 capability_search。
2. 对候选能力读取 capability_get_schema。
3. 只有 schema 满足任务要求后才能把 capability ref 写入 draft。
4. 找不到现成 runtime capability 时，**不能把 Builder shell/tool 直接塞进工作流**；必须切换到 capability_build，生成并验证新的 code asset，注册成正式 capability 后再引用。
5. 运行时 Runner 只根据保存的 capability ID/revision 执行，不重新让模型搜索“差不多的工具”。

#### C. Control Plane：最终写入权威状态

WorkflowCommandService、Capability publish/registration、delete/enable 等属于 Control Plane。

- Qwen 没有 Control Plane mutation 权限。
- Deep Reasoner 没有 Control Plane mutation 权限。
- Builder Container shell 没有 Control Plane mutation 权限。
- 它们只能产生 candidate/patch/build artifact。
- Orchestrator/Control Center 在 validation、用户确认和 revision check 之后调用 Control Plane。

因此“模型构建时能做什么”“工作流以后能做什么”“谁有权正式写入系统”三者不会混淆。

### 9.8 深度模型 Skill Resolver 与必选 Superpowers

深度模型每次进入 Reasoning Gateway 前先运行 Skill Resolver。Skill 是**工作方法约束**，Tool 是**实际能力**，二者不能混为一物。Skill Resolver 的可选集合只能来自 Builder Capability Manifest 中已经通过 Skill Qualification 的 skill。

#### 基础必选

Superpowers 是本项目要求的基础工作方法体系。上线 Deep Reasoner 工作流创建能力前，至少必须先在真实 Builder 环境验证 `superpowers/using-superpowers` 能被正确加载和执行约束；如果该基础 skill 未通过资格验证，Deep Reasoner Builder 不应标记 ready。

验证通过后，所有 Deep Reasoner 任务首先加载：

- superpowers/using-superpowers

它负责要求模型检查本轮**已验证可用**的 skill，再按任务选择后续 skill。

#### Workflow 创建/修改

对于 workflow_create / workflow_revise，当前设计的首选候选 skill 是：

- superpowers/brainstorming：理解用户目标、约束、边界，避免直接生成第一个想到的方案。
- superpowers/verification-before-completion：在 draft 宣称 ready/可提交前检查权威 capability、validator 和测试证据。

它们必须先通过 Skill Qualification；没有通过验证的 skill 不会因为文档写了名字就发给模型。

如果只是一个非常简单、完全结构化的修改，例如“唯一匹配工作流 10 元改为 5 元”，Skill Resolver 可以把 brainstorming 作为简化流程使用，不应为了 skill 机械增加无意义的多轮提问；用户已有明确要求时直接基于现有 draft/revision 工作。

#### Capability / 编程任务

对于 capability_build、新脚本、新 connector 或需要写代码的 workflow step，当前设计的**候选 Superpowers 流程**如下；实际启用集合以 Skill Qualification 的实测结果为准：

1. superpowers/using-superpowers
2. superpowers/brainstorming
3. superpowers/writing-plans —— 非微小代码变更先形成可执行计划。
4. superpowers/test-driven-development —— 新行为/bugfix 先定义验证，再实现。
5. superpowers/executing-plans —— 在当前 Builder Workspace 执行已确定的计划。
6. superpowers/verification-before-completion —— 只有新鲜测试/验证证据才能标记 capability ready。
7. superpowers/requesting-code-review —— 对明显非微小、会长期复用的 capability 在 publish 前做一次独立复核。

按场景追加：

- superpowers/systematic-debugging：测试失败、现有 code asset 行为异常、未知错误。
- superpowers/using-git-worktrees：只有当任务确实要修改一个现有 Git 仓库且需要隔离时使用；普通独立 code asset 不强制制造 worktree。
- superpowers/receiving-code-review：处理 reviewer 的技术反馈。
- superpowers/finishing-a-development-branch：只有实际存在分支且要结束该分支工作时使用。
- superpowers/dispatching-parallel-agents / subagent-driven-development：仅当 provider/runtime 真正支持独立子代理且任务有多个互不依赖子问题时使用，不作为首版强依赖。
- superpowers/writing-skills：只有任务本身是在创建/修改 skill 时使用。

#### 其它合适 skill

Skill Resolver 每轮还可以从**已经完成资格验证的 skill catalog** 中选择与任务精确匹配的其它 skill；**不得写死一个虚构的 skill 名称，也不得把“已安装但未实测”当成可用**。发现新的合适 domain skill 时，应先进入独立 Skill Qualification，再加入 Builder Capability Manifest；普通用户工作流创建过程中不临时猜测其可用性。

实际加载结果写入：

    skill_refs
    skill_versions/uris
    selection_reason

并进入 Reasoning Trace。这样以后安装新的 API、数据库、Home Assistant 或其它专业 skill 后，不需要修改 Deep Reasoner 主 prompt 就能按任务采用。

#### Skill 与用户确认的关系

Skill 不能越过本设计的交互协议：

- brainstorming 不能替模型自动选择多个候选 workflow。
- writing-plans 不能替用户确认删除。
- executing-plans 不能绕过 WorkflowCommandService。
- verification-before-completion 只能验证 candidate/capability，不代表已经成功 commit。
- 需要用户选择/确认的节点永远回到 Orchestrator → Qwen voice → 用户。

## 10. Capability Discovery、路由与自然语言编排

### 10.1 Capability Catalog

深度模型不应每轮拿到整个 HA，也不能根据名字臆测能力。Capability Catalog 按需提供：

- entity registry / 当前 state。
- HA service schema。
- Tivoo services。
- MPD-Server HA integration 提供的实体与服务。
- 已注册 connector operations。
- 已保存可复用 workflow。
- 已注册 code assets。
- 对应 capability 的读/写性质、副作用类型和可验证 postcondition。

Catalog 返回真实稳定标识、简洁描述、参数 schema、credential availability 和 capability revision。搜索结果只是“候选集合”，不是模型可以自行消歧的授权。

### 10.2 Conversation Orchestrator / Python Router

路由器是本地 Python 状态机，不再让 Qwen 先处理所有请求后决定是否调用深度模型。目标是让普通对话和只读查询保持接近现有延迟，只把真正需要深度推理的任务交给 Reasoning Gateway。

首批路由：

```text
LOCAL               已被 HA/MPD 等确定性意图明确命中
WORKFLOW_READ       查询已有工作流、运行状态、最近完成记录
FAST                普通聊天、简单问答 → Qwen Realtime
WORKFLOW_REASONING  创建工作流、复杂修改、能力生成/编程
COMPLEX_REASONING   非工作流复杂分析
```

判断顺序：

1. **硬规则优先**：local intent 明确命中直接 LOCAL；创建工作流、生成代码、复杂 workflow revise 直接 WORKFLOW_REASONING；“最近完成哪些工作流/刚刚那个完成了吗”等直接 WORKFLOW_READ。
2. **会话状态优先于关键词**：存在 active draft/pending selection/pending confirmation 时，“改成十点”“第二个”“删除”等短句按当前 task session 解释。
3. **多维特征只处理剩余模糊请求**：任务类型、条件数量、等待/超时、动作数量、能力域数量、工具依赖、是否要求深度分析、是否需要生成新 capability 等可以形成可解释 complexity score。
4. **命令长度不是主要特征**：长句可能只是一个简单设备控制，短句也可能是复杂架构分析。
5. 第一版不增加额外“路由 LLM”，避免为每次语音再增加一次网络推理延迟。

Router 每次决定都应记录 route、命中特征和耗时到 Turn/Reasoning 详情，便于以后根据真实误路由数据调阈值。

### 10.3 Qwen Realtime 的职责与低延迟只读工作流查询

Qwen Realtime **不参与 Workflow IR 创建/修改**。它保留：

- 当前人格、语气、用户记忆和用户信息。
- 普通 FAST 对话。
- 用户可听到的进度、澄清、确认和最终结果表达。
- 对 Registry / Run Journal 的权威只读查询能力。

为避免“所有问题都先绕深度模型”，提供低延迟 read model：

```text
workflow_search
workflow_get
workflow_list
workflow_recent_runs
workflow_run_get
workflow_recent_voice_links
```

对于 Router 已经能明确识别的 WORKFLOW_READ，请求由 Python **先直接读取权威后端**，把结构化 facts 交给 Qwen 表达，不需要 Deep Reasoner。

例如：

> 你最近完成了哪些工作流？

路径：

```
STT
 → Router: WORKFLOW_READ
 → Run Journal query
 → structured facts
 → Qwen Realtime（使用现有人格简短回答）
```

例如：

> 我刚刚交代你的工作流完成了吗？

不依赖 Qwen 是否还保留上轮上下文。Orchestrator 通过 `source_turn_id / task_session_id / workflow_id / run_id` 的关联记录查最近语音发起的 workflow/run；唯一匹配时直接查询真实 Run Journal，多项匹配时进入用户消歧。

Qwen 自己在 FAST 对话中发现需要工作流事实时，也只能调用上述 read-only 工具。它可以自然表达结果，但不能把 memory 中的旧印象替代 Registry/Journal 的当前值。

#### Qwen 用户记忆与深度模型的协调

人格和长期用户记忆仍留在 Qwen 容器，不复制成第二套“深度模型记忆”。新增一个只读 **User Context Bridge**：

- 由本地 Orchestrator 按任务需要请求与当前 workflow 相关的最小用户约束/偏好快照。
- 读取已有 Qwen 容器侧记忆/用户信息，不触发一次 Qwen 云端生成，因此不为每个深度任务增加语音模型推理延迟。
- 深度模型只得到本任务需要的 user-context facts，不得到整套人格 prompt，也不能修改用户记忆。
- 如果现有 Qwen 容器没有可直接读取的相关事实，深度模型不得猜测“用户习惯”，而应通过 Orchestrator/Qwen 向用户询问。

具体 Context Bridge 能读取哪些现有字段，需要后续合同矩阵结合 Qwen 容器真实实现冻结。

### 10.4 Qwen 作为路由兜底的边界

Python 路由器不可能零误判，因此 Qwen FAST 路径可以保留一个兜底 handoff：

- 普通复杂分析：Qwen 可调用 `delegate_reasoning`，把当前问题升级为 COMPLEX_REASONING。
- 如果 Qwen 发现用户实际上在要求创建/修改工作流，它只能调用 `handoff_workflow_request` 把原始请求退回 Orchestrator；**不得自己生成 draft、选择 workflow 或执行 mutation**。
- 兜底只解决误路由，不作为工作流正常创建路径。

这样正常工作流不会经历“Qwen 思考 → 深度模型 → Qwen 再思考”的高延迟链；Qwen 的二级判断只在少数误路由时发生。

### 10.5 Workflow Draft Session：深度模型多轮完善的真实上下文

普通工作流可能需要在一个语音交流里经过 2–3 次完善。该上下文由后端保存，而不是依赖 Qwen 或 Deep Reasoner provider session。

Draft 至少保存：

```text
draft_id
task_session_id
source_turn_id
status = editing / awaiting_user / validating / committed / discarded
base_workflow_id + base_revision（修改现有工作流时）
current_candidate
pending_selection
pending_confirmation
reasoning_trace_ids[]
created_at / updated_at
```

调用深度模型时总是传：

```
当前 draft snapshot
+ latest user text
+ 本轮权威查询结果
+ 需要的 user-context facts
+ mode/tool/skill contract
```

因此：

- 第一次“每天九点查余额，低于十块提醒我”产生 Draft v1。
- 用户续聊“改成十点”时，Orchestrator 根据 active `task_session_id` 找到同一 draft，以 `workflow_revise` 模式生成 Draft v2。
- 用户说“取消”时丢弃 draft；如果尚未 commit，不得误删 Registry 中其他工作流。
- provider 支持 session/cache 时可以作为性能优化复用，但正确性绝不能依赖 provider session。
- 一个新的 Qwen 会话仍可以在后端允许的短期 resume 窗口内恢复明确的 active/paused draft；若存在多个候选 draft，必须让用户选择。

精确 TTL 和 resume 规则由合同矩阵冻结。

### 10.6 工作流创建：先反馈、后深度处理、完成再通知

用户提出明确工作流创建请求后：

1. STT final text → Router 命中 WORKFLOW_REASONING。
2. Orchestrator 创建 `task_session_id + draft_id`，并立即产生全局语音进度反馈，例如：
   > 收到，目前正在创建余额提醒工作流，完成后我会通知你。
3. 深度模型按 `workflow_create` 合同查询 capability、生成 draft、必要时构建 capability。
4. 所有 provider-visible 详细输出、tool calls、tool results、validator 信息进入 Reasoning Trace；**不把这些详细内容送给 Qwen 朗读**。
5. 如果深度模型返回 `needs_user_input/needs_user_selection`，Orchestrator 生成明确问题，由 Qwen 说出并等待用户；回答继续更新同一个 draft。
6. draft ready 后经过 validator，再由 `WorkflowCommandService` durable commit。
7. commit 后重新读取 Registry/runtime，确认真实 revision 和调度状态。
8. Orchestrator 根据真实结果生成极短 `voice_payload`，例如：
   > 已帮你设置好查询余额的工作流，你可以试试。
9. Qwen 只负责把 `voice_payload` 以当前人格/音色表达；详细设计留在 Control Center 的对话/工作流详情。

如果创建失败，语音必须明确失败或缺失条件，不能因为前面已经说“正在创建”而最终静默。

### 10.7 工作流修改：先权威检索，再消歧，再让深度模型改

例如：

> 帮我把余额提醒改为 5 元。

先由 Registry 做真实搜索。搜索结果**不交给任一模型自行选择**。后端 `CandidateResolver` 持有完整候选集合和稳定 ID，只把用于复述的 `candidate_presentations` 给 Qwen；Deep Reasoner 在用户完成选择前拿不到任何“已选目标”。

规则：

- 0 个：Qwen 根据结构化结果说“没有找到对应工作流”，不创建新的替代品。
- 1 个：把明确的 workflow_id/revision 绑定到 edit draft；如果修改语义仍有缺口，再向用户提问。
- 多个：Orchestrator 保存 `pending_selection`，Qwen 必须复述后端提供的候选摘要，例如：
  > 找到 2 个余额提醒：每天晚上 9 点的“千问余额提醒”，以及每周一的“备用余额检查”。你要修改哪一个？
  在用户选择前，不调用深度模型修改任何一个候选。

用户回答“第一个”时，后端根据 pending candidate list 映射为稳定 `workflow_id@revision`，不是让模型重新猜名称。随后才创建 edit draft，把选中的权威 revision 交给 Deep Reasoner。

对于普通可逆且目标唯一的修改，不强制额外确认；对于存在多候选、语义缺口或 capability policy 要求确认的情况，确认步骤不能省略。

### 10.8 删除工作流：固定的权威确认协议

语音必须可以直接删除工作流，但删除不使用深度模型规划，避免额外延迟和错误选择。

固定流程：

```
RESOLVE natural-language target
 → Registry SEARCH
 → PRESENT authoritative candidate(s)
 → USER SELECT（多候选时）
 → READ exact workflow_id@revision
 → USER CONFIRM delete
 → REVALIDATE revision
 → WorkflowCommandService.delete
 → Registry/runtime READ BACK
 → Qwen REPORT actual result
```

即使只找到一个目标，删除也必须二次确认。Qwen 复述至少包含名称、触发摘要和关键动作，例如：

> 找到了“千问余额不足提醒”，每天晚上 9 点检查，低于 10 元时提醒你。要删除它吗？

pending confirmation 绑定：

```text
operation = delete
workflow_id
expected_revision
candidate_snapshot
expires_at
```

用户确认后再次校验 revision。如果 Control Center 在确认期间把 rev4 改成 rev5，则旧确认失效，Qwen 必须复述新的权威内容并重新确认。

删除完成后必须重新读取 Registry 和 runtime registration。只有 read-back 证明目标已 tombstone/not-found 且不能再启动，Qwen 才能说“已经删除了”。

### 10.9 “最近/刚刚”工作流的关联索引

为解决 Qwen 单次新会话没有历史上下文的问题，Orchestrator 维护一个轻量 **Interaction Link Index**，只记录引用关系，不保存另一份工作流事实：

```text
turn_id
task_session_id
draft_id
workflow_id
workflow_revision
run_id(s)
operation
created_at
```

它用于解释“刚刚那个工作流”“我刚交代的任务”等指代。真正状态仍实时读取 Registry/Run Journal。

如果“刚刚”对应多个可能对象，不按时间最近自动猜，转入候选复述和用户选择。

### 10.10 临时任务与保存任务

- “你兜里还有多少钱”：如果现成 connector 已可用，可以作为临时 read/tool run 立即执行，不一定创建长期工作流。
- “以后每天晚上九点查，低于十块提醒我”：进入 Workflow Draft，完成后保存周期工作流。
- 临时 run 同样进入真实执行记录；如果它不是正式 workflow，使用 ephemeral definition snapshot / task id 关联，而不是伪造一个永久 Registry 对象。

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

建议逻辑目录（具体 Store 文件名由实现冻结）：

```
/config/tivoo/control-center/workflows/
  registry storage          # HA Store 管理
  drafts storage            # 短生命周期草稿/待确认
  runs-YYYY-MM-DD.jsonl
  reasoning-YYYY-MM-DD.jsonl
  voice-events-YYYY-MM-DD.jsonl
```

这些是同一 HA 集成内的轻量逻辑数据域，不代表新增数据库或常驻服务。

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

### 13.5 Reasoning Trace：保留深度模型真正做过什么

Run Journal 只记录“工作流实际运行”的事实，不能拿它塞规划过程；因此新增独立的 Reasoning Trace Store。每一次深度模型调用至少保存：

```text
trace_id
request_id / turn_id / task_session_id / draft_id
workflow_id / base_revision / committed_revision（若有）
mode
provider / model
skill_refs
tool calls + tool results
provider-visible detailed output
structured final output
validator result
started_at / finished_at / duration_ms
status / error
```

Reasoning Trace 必须保留深度模型 API 实际返回的详细内容和工具往返结果，经过 secret redaction 后可在 Control Center 的“对话详情 → 深度处理”或“工作流详情 → 变更记录”展开。不能为了语音简短而丢掉这些信息。

同一个 draft 的多轮完善通过 `reasoning_trace_ids[]` 串联；正式 commit 的 workflow revision 记录产生它的 trace_id。这样以后可以回答“这版工作流为什么这么设计”，同时又不会把规划内容冒充实际运行事实。

## 14. 全局语音反馈与主动音频：复用当前 Qwen 声音

当前项目已经有 `QwenRealtimeBridge.async_run_text()`，可以从文本输入直接走现有 Qwen Audio Agent → 24 kHz PCM → HA SRC → S3 output owner 的真实播放链。主动播报不伪造 MIC PCM，也不需要让 Qwen 再次执行用户命令。

工作流相关语音反馈分三类：

1. **即时受理反馈**：用户刚发起创建/复杂修改后马上说“收到，目前正在创建……，完成后我会通知你。”
2. **交互反馈**：候选消歧、缺失参数、删除确认等需要用户回答的问题。
3. **主动完成/失败通知**：后台 deep reasoning、commit 或 workflow run 到达终态后，即使原 Qwen 会话已经结束也要主动播报结果。

所有这三类最终都通过统一 `AnnouncementService`/Qwen voice path 输出，不能各模块自己直接向 S3 写 PCM。

### 14.1 Qwen 只接收最小语音载荷

深度模型详细输出、tool trace、Workflow IR、validator 细节不送给 Qwen。Orchestrator 只给它一个由权威结果生成的短 `voice_payload`，例如：

```text
已帮你设置好查询余额的工作流，你可以试试。
```

Qwen 的职责是使用现有人格和音色自然表达这句结果，不重新分析工作流。对于精确数值/名称，payload 中的事实不得被 Qwen 自行改写。

### 14.2 announcement 与正常对话隔离

- system announcement 默认不依赖上一轮用户会话历史。
- 默认禁止 MCP/tool call，避免“播报关灯成功”时模型再次执行关灯。
- 只允许表达提供给它的 `voice_payload`/结构化 speech facts。
- 默认播报结束后不进入 follow-up；只有明确的“请选择/确认吗？”类交互反馈才打开续聊。
- 与正常语音输出共用现有 output owner；低优先级通知排队，不抢占正在进行的用户对话。
- 创建工作流时 deep reasoning 可以与“正在创建”语音生成并行开始；如果结果很快返回，最终通知也必须排在受理反馈之后，不能乱序。

### 14.3 Voice Event Journal：任何主动语音必须有记录

任何 system/proactive speech 在真正送入音频链前先分配 `voice_event_id`，并追加事实记录。至少保存：

```text
voice_event_id
event_type = progress / clarification / confirmation / completion / failure / workflow_run_notification
source_turn_id / task_session_id / draft_id
workflow_id / revision / run_id（有则记录）
requested_text / speech_facts
provider / voice mode
requested_at / playback_started_at / playback_finished_at
playback_id
status = queued / playing / completed / failed / cancelled
error
```

记录规则：

- “正在创建……”这类即时受理反馈也必须记录，不能因为它不是 workflow run 就丢失。
- workflow run 触发的主动播报同时在 Run Journal 中保存 `announcement_status/voice_event_id`，而 Voice Event Journal 保存完整音频生命周期，两边用 ID 关联而不是复制事实。
- 创建/修改过程产生的主动语音则关联 Reasoning Trace / draft / turn，在 Control Center 对话详情中可见。
- 如果请求了主动语音但播放失败，必须有 `failed` 记录；不能只有成功播报才记。
- 浏览器或 Qwen 文本回复不能反推“应该播过”；只有 Voice Event Journal 的播放事实可以证明实际播报状态。

### 14.4 两种播报模式

1. `natural`：给 Qwen 极短、已核实的 speech facts，让它保持当前人格自然表达。
2. `verbatim`：要求尽量逐字播报；对于 workflow 名称、金额、时间、确认候选等优先使用此模式或等价的严格文本约束。

若未来 Omni 对精确文字改写不可接受，可以在 AnnouncementService 后替换成 Qwen TTS，而不改变 Router、Registry、Run Journal 或 Voice Event Journal 合同。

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

1. **自然语言修改**：例如“改成每天十点，而且低于二十块提醒”。Control Center 先绑定当前 Registry revision，再调用 Deep Reasoner 的 `workflow_revise` 生成 patch；Qwen 不参与 IR 修改。普通可逆且目标唯一的修改可直接提交并展示已提交摘要；需要消歧/确认时必须停在用户确认点。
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

### 15.7 深度处理与主动语音审计

工作流详情与对话详情增加紧凑可折叠区域，不占主列表空间：

- **深度处理**：显示 model/provider、mode、skill_refs、耗时、trace 状态；展开后读取 Reasoning Trace 的详细输出、工具调用、验证结果和结构化 candidate/patch。
- **变更记录**：按 workflow revision 显示来源（voice/control center）、base revision、trace_id、commit 时间和 validator 结果。
- **主动语音**：显示 progress/confirmation/completion/failure 等 Voice Event，包含实际文本、播放状态、时间和关联 workflow/run。

主列表仍只显示最关键三行，详细审计只在用户主动展开时加载，避免手机页面信息过载。

## 16. Control Center / Voice 共用 Command API

当前 Control Center WebSocket 是只读接口；新功能需要增加工作流专用读写命令，而不是把现有对话接口改成通用 CRUD。

建议高层命令：

```text
tivoo/control_center/workflows
tivoo/control_center/workflow
tivoo/control_center/workflow_search
tivoo/control_center/workflow_create
tivoo/control_center/workflow_update
tivoo/control_center/workflow_delete
tivoo/control_center/workflow_enable
tivoo/control_center/workflow_run
tivoo/control_center/workflow_runs
tivoo/control_center/workflow_run_detail
tivoo/control_center/workflow_draft
tivoo/control_center/workflow_drafts
tivoo/control_center/reasoning_trace
tivoo/control_center/voice_events
tivoo/control_center/subscribe
```

Control Center 的 mutation WebSocket 必须沿用 HA 身份认证，并要求具备管理该集成所需的写权限；只读列表/运行记录可以继续按现有面板权限模型提供。具体 admin/permission check 由合同矩阵按当前 HA API 冻结。

后端分成两个入口但共用同一事实层：

```
Qwen / Router read-only ────────> WorkflowReadService ──> Registry / Run Journal

Control Center mutation ─┐
Voice Orchestrator ──────┼─────> WorkflowCommandService ──> Registry
Deep Reasoner candidate ─┘           ↑
                                  validator
```

Qwen 只拥有 `WorkflowReadService` 和 confirmation/handoff 能力，不拥有 create/update/delete mutation。Deep Reasoner 只返回 candidate/patch，也不直接调用 mutation。真正写入只发生在 `WorkflowCommandService`，从而保证 Control Center 与语音入口永远操作同一个权威 Registry。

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
- `draft_created/updated/committed/discarded`
- `reasoning_trace_started/finished`
- `voice_event_queued/playing/completed/failed`

事件只用于 UI 实时刷新；断线重连后仍必须重新 query Registry/Run Journal/Draft/Trace/VoiceEvent 权威存储，不能依赖事件流补齐事实。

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

- origin：control_center / voice / deep_reasoner / internal。
- request_id。
- timestamp。
- previous_revision。
- 可选 source turn_id。

不保存敏感 prompt 内的 secret。

### 17.6 语音查询得到的工作流事实

“有哪些工作流”“最近完成了什么”“刚刚那个完成了吗”这类问题必须从 `WorkflowReadService` 的 Registry/Run Journal 读模型得到答案。Qwen 可以负责自然语言表达，但不得自己补全缺失状态、根据 memory 猜 workflow_id，或把搜索排序第一项当成用户目标。

### 17.7 检索候选与用户确认

Registry/search 返回 0/1/N 个候选是后端事实。N>1 时必须生成 `pending_selection` 并让用户选择；删除即使 N=1 也必须生成 `pending_confirmation`。用户确认后 mutation 前再次读取 revision，mutation 后再次 read-back。模型只负责复述后端生成的候选摘要和确认问题，不拥有最终消歧权。

## 18. 凭证与外部能力

用户体验目标是：**已经授权过的服务，不需要每次自然语言任务重新提供 Token。**

为此连接器层只暴露 operation schema 和 credential availability：

```text
aliyun_billing
  query_account_balance
  credential: ready
```

Reasoning Tool Broker/深度模型只看到“ready”和逻辑 `credential_ref`，看不到 secret 值；Qwen 的只读工作流查询也不暴露 secret。

若需要新增一个从未授权的外部账号：

- Deep Reasoner 可以生成工作流 draft/capability 框架。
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

Router 直接进入 WORKFLOW_REASONING，先通过 Qwen voice 给出受理反馈：

> 收到，目前正在创建余额提醒工作流，完成后我会通知你。

Deep Reasoner 产生并验证类似：

```text
trigger: daily 21:00
steps:
  1. query_account_balance -> balance
  2. if balance.available < 10
  3. announce via qwen
output_policy: only_when_condition_matches
```

完整 Reasoning Trace 保存到对话/工作流详情；Registry commit + runtime read-back 成功后只给 Qwen 极短 payload：

> 已帮你设置好查询余额的工作流，你可以试试。

创建后在 Control Center 中作为普通工作流出现，可删、改、停、立即运行；两次语音反馈都在 Voice Event Journal 有记录。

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

### 19.4 多候选修改不能让模型猜

用户：

> 把余额提醒改成 5 元。

Registry 返回两个候选时，后端先保存 pending selection，Qwen 只复述：

> 找到两个余额提醒：每天晚上 9 点的“千问余额提醒”，以及每周一的“备用余额检查”。你要修改哪一个？

用户选择后，后端把该选择映射到稳定 `workflow_id@revision`，Deep Reasoner 才进入 `workflow_revise`。任何模型都不能因为第一个候选相关度更高就自行修改它。

### 19.5 语音删除

用户：

> 删除每天晚上查余额的工作流。

找到唯一对象也先复述权威内容并确认：

> 找到了“千问余额不足提醒”，每天晚上 9 点检查，低于 10 元时提醒你。要删除它吗？

用户确认后 revision revalidate → delete → Registry/runtime read-back，最后才播报：

> 已经删除了。

如果确认期间 revision 变化，旧确认失效并重新复述确认。

### 19.6 查询最近执行情况不经过深度模型

用户：

> 我刚刚交代你的工作流完成了吗？

Orchestrator 通过 Interaction Link Index 找到对应 workflow/run，再从 Run Journal 读取真实终态。唯一匹配时直接把结构化事实给 Qwen；Qwen 使用现有人格回答，例如：

> 完成了，刚才的余额提醒工作流已经创建并开始生效。

如果实际只是 `accepted_unverified`、失败或仍在运行，必须按真实状态表达，不能统一说“完成了”。如果 Link Index 对应多个候选，先让用户选择。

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

Draft/Trace/Voice 状态恢复规则：

- 未 commit 的 active draft 在重启后变为 `paused`，绝不自动提交；用户明确继续时再恢复。
- pending selection/confirmation 默认失效，恢复后必须重新查询权威对象并重新确认，避免拿旧 revision 做 mutation。
- 已落盘 Reasoning Trace 保留；正在进行但没有 terminal 的 trace 标记 `interrupted`。
- queued/playing 但 HA 重启时没有完成事实的 Voice Event 标记 `interrupted/failed`，不能伪装成已播报。
- Interaction Link Index 若采用派生索引，必须能从 mutation metadata、draft 和 run links 重建；不能成为第二份工作流状态权威。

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
- Capability discovery 做按需查询和短 TTL/cache，不把整个 HA schema 每轮塞给 Deep Reasoner；WORKFLOW_READ 只读取必要 Registry/Journal 字段。
- 不在 audio delta、PCM、STT chunk 热路径写工作流日志。
- Control Center 工作流列表通过订阅更新，重连时做全量小 snapshot 校准。

## 22. 错误与降级

工作流 subsystem 失败不能拖垮现有语音主链。

- Registry/runner 初始化失败：工作流功能 unavailable，普通 Tivoo 语音继续。
- Run Journal 写失败：当前 run 可以继续，但 Control Center 显示 audit degraded，并写技术日志；不能假装历史完整。
- Deep Reasoning provider 不可用：已有工作流继续本地运行；WORKFLOW_READ 和普通 Qwen FAST 对话继续，工作流创建/复杂修改进入明确失败/稍后重试状态。
- Qwen voice/announcement 不可用：workflow create/commit/run 的业务结果不因此改写为失败；Voice Event Journal 记录 `failed`，Control Center 仍显示真实结果。
- User Context Bridge 不可用：不阻塞不依赖用户记忆的工作流；需要记忆事实时向用户询问，不让深度模型猜测。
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

Draft Store、Reasoning Trace Store、Voice Event Journal、Interaction Link Index 都是逻辑边界，可以复用现有 HA Store/JSONL 与内存索引；不要因为它们名字不同就各部署一个数据库或服务。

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
    read_service.py
    commands.py
    drafts.py
    validator.py
    scheduler.py
    runner.py
    journal.py
    reasoning_trace.py
    capabilities.py
    announcements.py
    voice_events.py

conversation/
  orchestrator.py
  router.py
  interaction_links.py
  context_bridge.py

reasoning/
  gateway.py
  tool_broker.py
  skill_loader.py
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
- Run Journal event/schema/恢复规则，以及 verified vs accepted_unverified 判定边界。
- Conversation Router 的 LOCAL / WORKFLOW_READ / FAST / WORKFLOW_REASONING / COMPLEX_REASONING 路由合同、硬规则与 complexity score 字段。
- Qwen `WorkflowReadService` read-only 工具 schema，以及 `handoff_workflow_request/delegate_reasoning` 的权限边界。
- Workflow Draft Session schema、active task 绑定、TTL/resume、pending selection/confirmation 状态机。
- Interaction Link Index 的持久化/重建和“刚刚/最近”解析边界。
- Deep Reasoning Gateway provider 抽象、mode、ReasoningRequest、Tool Broker allowlist 和结构化输出 schema。
- `skill_refs` 发现/加载、编程模式必须遵循的 skill 合同及验证结果记录。
- Reasoning Trace schema、secret redaction、保留期限和 Control Center 展示字段。
- Capability Catalog、connector/code asset schema 与 secret_ref 数据边界。
- User Context Bridge 能读取的 Qwen 容器用户信息范围、只读约束和失败降级。
- 候选搜索 0/1/N 结果、用户选择、删除二次确认、revision revalidate、read-back 的精确协议。
- AnnouncementService owner、排队、顺序、follow-up、tool-disable 合同。
- Voice Event Journal schema，以及 progress/confirmation/completion/failure 的播放事实定义。
- Control Center WebSocket read/write/trace/voice-event schema。
- 手机工作流列表、详情、运行记录、深度处理与主动语音审计的数据字段。
- HA 重启对 Registry/Run/Draft/Trace/VoiceEvent/pending confirmation 的恢复顺序。
- schema migration 与性能门禁。

## 27. 设计验收标准

只有满足以下条件，才算本设计被正确实现：

1. Control Center 删除一个工作流后，没有任何旧 trigger 能再次启动它。
2. Control Center 修改后立即显示 committed revision；语音查询随后读取到同一个 Registry revision。
3. 语音创建/复杂修改由 Deep Reasoner 生成 draft/patch，Qwen 不生成 Workflow IR，也没有 Registry mutation 权限。
4. 语音创建的正式工作流无需额外同步即可出现在 Control Center。
5. “有哪些工作流/最近完成了什么/刚刚那个完成了吗”走 WORKFLOW_READ 快路径，不经过深度模型，答案来自 Registry/Run Journal。
6. 工作流列表来自 Registry，而不是从 HA/日志/Qwen memory 猜测。
7. 多候选检索时任一模型都不能自行选目标；用户必须先听到候选摘要并选择。
8. 删除即使唯一候选也必须二次确认；确认后 revision revalidate，删除后 Registry/runtime read-back 才能播报成功。
9. Workflow Draft Session 能跨 Qwen 新会话/Deep Reasoner provider session 维持同一个普通工作流的多轮完善。
10. 深度模型每次调用遵守 mode/tool/skill/structured-output 合同；编程任务记录实际 skill_refs 和验证结果。
11. 深度模型 API 的 provider-visible 详细输出、工具调用、工具结果和 validator 信息完整进入 Reasoning Trace，不因语音简短而丢失。
12. 运行记录来自真实 runner events；未验证动作不会显示成 verified success。
13. 修改工作流不会篡改旧 run 的 revision/步骤历史。
14. 创建/复杂修改先立即语音反馈“正在处理”，完成/失败后再主动通知；详细推理不交给 Qwen，只给极短 voice_payload。
15. 所有主动/system 语音都有 Voice Event Journal 记录，包含 queued/playing/completed/failed 等真实播放状态。
16. HA 重启后工作流定义恢复，未完成 run/trace/voice event 正确标记 interrupted，未 commit draft 不自动提交，旧 pending confirmation 失效。
17. 没有凭证时不会伪造外部查询结果；已有凭证无需每次自然语言任务重新输入。
18. 复杂多实体工作流无需用户先手写 HA Script；确需代码时由受 skill 约束的 capability_build 生成并验证。
19. Qwen 主动播报复用现有 text-input/PCM 链路，不伪造用户 MIC 输入，且不会二次执行工具。
20. S3 不增加工作流常驻计算负担，普通 FAST/WORKFLOW_READ 不额外调用深度模型。
21. Deep Reasoner Builder 上线前必须存在基于真实环境实测产生的 Builder Capability Manifest；未验证的工具/skill 不得进入 Tool Broker / Skill Resolver allowlist，且 `superpowers/using-superpowers` 未通过资格验证时 Builder 不得标记 ready。
22. Workflow Runner 只能执行 Runtime Capability Manifest 已验证的 capability；设计文档里的 HA service、connector、announce、code asset 等候选项不能因为“理论支持”直接进入正式 Workflow IR。
23. 手机 360–430 px 下能在一屏看到多条工作流的名称、状态、触发、下次运行和最近结果，并可在详情展开 Reasoning Trace 与 Voice Event。

## 28. 后续开发顺序建议

设计批准后再进入合同矩阵和实施计划。建议依赖顺序：

1. Registry + WorkflowReadService + revision/mutation。
2. Run Journal + runner 基础 + Interaction Link Index。
3. Conversation Orchestrator/Router + WORKFLOW_READ 快路径。
4. Workflow Draft Session + pending selection/confirmation 状态机。
5. Deep Reasoning Gateway + provider abstraction + Tool Broker + structured output + Reasoning Trace。
6. Control Center 权威工作流列表/详情/CRUD/run history/trace 展示。
7. Capability discovery + HA 复杂 IR（condition/wait/repeat/parallel/subworkflow）。
8. AnnouncementService + Qwen minimal voice_payload + Voice Event Journal + 全局进度/完成反馈。
9. User Context Bridge + connectors/credential refs。
10. skill loader + capability_build/code_task runner。
11. 更复杂 trigger 与 UI 增强。

这里的顺序不是实施分批合同，后续仍需根据真实代码依赖重新拆分。

## 29. 设计结论

Tivoo 的“自动化”不应实现成一个只能保存定时开关灯的任务表，也不应让任何聊天模型在 HA 中直接生成不可追踪的 YAML/脚本并成为事实源。

正确边界是：

- **Python Orchestrator 管请求路由与当前任务状态。**
- **Qwen 管人格、用户记忆、快速对话、权威只读工作流问答和语音表达；不创建 Workflow IR。**
- **Deep Reasoner 按 mode/tool/skill/structured-output 合同生成 draft/patch/capability，并留下完整 Reasoning Trace。**
- **Workflow Draft Session 管普通工作流的多轮完善，不依赖任一模型 session。**
- **Registry 管工作流定义，Control Center 管人工权威操作。**
- **任何歧义候选由用户消歧，删除固定二次确认；模型没有自动选择权。**
- **Runner 执行固定 revision，Run Journal 管真实运行事实。**
- **AnnouncementService 只把极短权威结果交给 Qwen 播报，所有主动语音进入 Voice Event Journal。**

这样既能让普通查询保持低延迟，又能把需要编程/深度推理的工作流交给更强模型；同时模型上下文丢失、模型更换、语音会话结束都不会破坏 Registry、Draft、Reasoning Trace、Run Journal 和 Control Center 的真实权威链路。
