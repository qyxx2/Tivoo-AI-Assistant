# Tivoo HA-Native Natural-Language Workflow 设计

> 日期：2026-12-02
> 分支：`feature/tivoo-autonomous-workflows`
> 状态：**当前活动设计**
> 取代：`2026-11-30-tivoo-autonomous-workflow-design.md`
> 原则：优先整合稳定项目，不重复实现 Home Assistant 已经提供的工作流、调度、持久化与 Trace 能力。

## 1. 背景与重新定界

原 Autonomous Workflow 设计把目标扩展成了通用自主 Agent 平台：Tivoo 自建 Registry、Compiler、Scheduler、Runner、Run Journal、Builder、Tool Broker、Code Asset、Connector、Voice Journal 等。B0-B11.1 已经实现/验证了其中一部分，这些实现保留为历史和可复用代码参考，但不再继续按原 B12-B21 扩张。

用户实际目标更窄：

- 用自然语言创建一般家庭自动化。
- 支持时间、状态、事件等触发。
- 支持条件、if/choose、delay/wait、repeat、parallel、variables。
- 支持多实体联动和调用已有 HA Script/Service。
- 能自然语言查询、修改、启停、删除、手动运行。
- Control Center 能看到并管理真实工作流。
- 模型必须可替换为提供 OpenAI 标准兼容接口的模型。
- 普通 local-first / Qwen 实时对话不得等待深度 Planner；复杂编排延迟必须与语音首响延迟解耦。
- Qwen 快速模型不承担“是否升级到深度模型”的路由权威；路由由 Tivoo 本地确定性代码负责，模糊区才允许使用可选的本地轻量分类器。
- 不要求 Tivoo 自己成为通用代码 Agent、连接器平台或第二套工作流引擎。

因此新设计的核心变化是：**Home Assistant 原生 Automation/Script 是唯一工作流事实与执行权威；HA-MCP 是配置/查询/Trace 工具层；Tivoo 只保留自然语言交互、确认和展示。**

## 2. 外部项目复用决策

### 2.1 HA-MCP：直接依赖，不 fork

项目：`homeassistant-ai/ha-mcp`

截至 2026-12-02 的公开能力包括：

- 创建、读取、修改、删除 Home Assistant Automation。
- 创建、读取、修改 Script/Scene/Helper。
- Automation 启停和 Run actions。
- Home Assistant 原生配置校验、`config_hash` 乐观锁。
- Automation/Script Trace。
- Entity/Device/Area/Label 搜索与管理。
- 内置 Home Assistant Agent Skills / `ha_get_skill_guide`。
- MCP Streamable HTTP/本地连接和工具搜索模式。
- 当前 integration 技术下限为 Home Assistant 2026.11.0。

**决策：** Tivoo 不复制这些实现。真实 HA 上安装官方/上游 HA-MCP integration，并通过其 MCP 接口使用。

### 2.2 Home Assistant Agent Skills：直接消费

HA-MCP 已捆绑 `homeassistant-ai/skills` 的 HA 自动化知识，包括 native trigger/condition/action、choose、wait、repeat、template guideline 等。

**决策：** 不再维护 Tivoo 自己的 HA 编排 Skill Resolver。Planner 在需要生成 Automation 配置前读取 HA-MCP 的 skill guide。

### 2.3 OpenAI Agents SDK：作为薄 Agent/MCP 编排层

OpenAI Agents SDK 已提供：

- MCP Streamable HTTP client。
- MCP tool filter。
- MCP approval/guardrail 能力。
- `AsyncOpenAI(base_url=..., api_key=...)`。
- OpenAI-compatible Chat Completions。
- 支持 Responses 的 provider 可按资格切换 Responses；不支持时使用 Chat Completions。

**决策：** 新增一个小型独立 `workflow_agent` 服务使用 Agents SDK。Tivoo 不自己实现通用 MCP tool loop。

### 2.4 不采用的项目

- `Extended OpenAI Conversation`：可作为实现参考，但它与 Tivoo 已有 Qwen/Sherpa/local-first Conversation 栈重叠，不作为主运行时。
- Node-RED / n8n / Temporal：都会引入第二套工作流事实、调度与 UI，不符合本次简化目标。
- 原 Builder/Code Asset/Connector 平台：V1 停止扩展。未来真实需求出现时再单独立项。

## 3. 核心权威模型

### 3.1 Home Assistant 是唯一工作流权威

新架构不再维护第二份 Tivoo Workflow Registry。

正式工作流就是 Home Assistant storage-mode Automation；可复用动作块优先使用 HA Script。

权威关系：

```text
HA Automation/Script config  -> 定义权威
HA Automation enabled state  -> 启停权威
HA scheduler/runtime         -> 触发与执行权威
HA automation traces         -> 近期执行事实
HA Recorder/Logbook          -> 更长时间的 HA 事实（需要时查询）
Control Center               -> 人工管理入口，不是第二份数据库
LLM/Draft                    -> 候选意图，不是正式事实
```

不得从旧 Tivoo Registry、LLM memory、浏览器缓存推断工作流当前状态。

### 3.2 Tivoo 工作流归属

只管理 Tivoo 创建/接管的 Automation，不接管用户所有 HA Automation。

V1 使用一个固定 HA Label 标识 Tivoo 归属：

- display name：`Tivoo Workflow`
- stable logical key：`tivoo_workflow`
- 真实 label_id 在 B0 资格/初始化时读取或创建，不硬编码猜测 ID。

创建 Automation 后使用 HA-MCP `ha_set_entity(..., labels=[...])` 赋予该 Label。列表读取通过 `ha_config_get_label(label_id)` 的 related 集合获得归属 Automation，再逐个读取配置。

若新建 Automation 成功但 Label 赋值失败，commit 必须报告部分失败，并对“本次刚创建、尚未对外确认成功”的 Automation 做一次有界清理；不得留下用户看不到的孤儿工作流。

### 3.3 Control Center 的新语义

Control Center 仍然是 Tivoo 工作流的主要人工管理入口，但“权威”改成：

> Control Center 的每一个显示和操作都直接基于 HA 的真实 Automation/Trace；它不维护独立工作流状态。

这保留了“页面删改必须真实生效”的要求，同时去掉第二套 Registry。

## 4. 总体架构

```text
Tivoo voice final text
        |
        v
local whole-utterance check: future/workflow/draft reference --> capability router
        | ordinary/immediate
        v
existing local HA matcher
   | hit                  | miss
   v                      v
LOCAL action      deterministic capability router
                         |          |               |
                         |          |               +--> ordinary --> existing Qwen realtime
                         |          |
                         |          +--> workflow read/manage --> deterministic workflow_agent gateway
                         |
                         +--> clear create/revise workflow intent
                                      |
                                      v
                              Draft = PLANNING
                              short immediate ACK
                                      |
                              background async task
                                      v
                               workflow_agent
                         +-------------------------+
                         | OpenAI-compatible model |
                         | OpenAI Agents SDK       |
                         | read-only HA-MCP tools  |
                         +------------+------------+
                                      |
                                WorkflowProposalV2
                                      |
                           ambiguity / confirmation
                                      |
                                      v
                           deterministic commit path
                                      |
                                   HA-MCP
                                      |
                                      v
                        Home Assistant Automation/Script
                        scheduler / runtime / traces

Control Center ------------------> deterministic gateway / same Draft+Planner path
```

重要边界：

1. **模型规划阶段没有 HA write/delete tool。**
2. 模型只使用 HA-MCP read tools、entity discovery、skill guide 来生成候选配置。
3. 用户确认后，由 `workflow_agent` 的确定性代码直接调用 HA-MCP 写工具。
4. 删除、启停、手动运行也走确定性 HA-MCP 调用；不需要模型“自由决定工具调用”。
5. 成功必须由 HA-MCP read-back/HA state 证明，不能仅以模型文本判断。
6. **Qwen 与 Deep Planner 是 Tivoo Orchestrator 管理的平级 worker，不形成 `Qwen -> Deep Model -> Qwen` 的套娃调用。**
7. **Deep Planner 不在语音首响关键路径。** Workflow create/revise 一旦被本地 router 接受，就先建立 Draft/foreground task 并短反馈，再由后台任务等待 Planner。
8. 音频 barge-in 只停止当前播报；除非用户明确取消/修改任务，否则不得隐式取消后台 Planner。

### 4.1 路由不是“任务复杂度评分”，而是能力路由

V1 不再维护一个抽象的 `complexity score` 来猜“这句话难不难”。Router 只判断**这句话应该交给哪种能力**：

1. 当前 endpoint 有未完成 Draft/选择/确认时，只有明确的确认/选择/取消/修改/“刚才那个任务”等 workflow-reference utterance 才回到当前 Draft；**不得因为存在 foreground Draft 就劫持所有后续话题**。
2. 在任何会执行设备动作的本地匹配之前，先识别整句中的未来/重复意图与明确的草稿引用；有歧义先澄清。其余即时指令继续交给现有 matcher。 即时指令已命中：`LOCAL`，直接执行，不进入 Qwen/Planner。
3. 明确 workflow read/manage：`WORKFLOW_READ/MANAGE`，走确定性 HA facts/gateway，不调用模型。
4. 明确 create/revise workflow：`WORKFLOW_PLAN`，创建 Draft 后后台调用 Deep Planner。
5. 其它请求：`FAST`，继续现有 Qwen 实时对话。

明确 workflow 特征是“能力需求”，例如：持久/重复触发、状态/时间条件与未来动作组合、对已有自动化的创建/修改引用、wait/多步骤联动。文本长短、知识问题本身是否“复杂”不构成进入 Planner 的理由。

当前 `router.py` 的确定性实现继续复用，但 V1 应把 `ComplexityFeatureV1` 收敛为 routing features，并移除旧平台遗留的 `capability_build` / 通用 `COMPLEX_REASONING` 生产路由。未来如确有通用深度分析需求，可新增独立 `DEEP_GENERAL` lane，不和 Workflow Planner 混为一体。

**模糊区策略：**

- 第一版先使用确定性规则 + 直接澄清，避免为了路由再部署一套模型。
- B3 必须用真实/构造模糊语料测路由；只有规则+澄清无法满足误路由门禁时，才启用本地轻量 classifier 插件。
- classifier 若启用，只输出极小枚举（例如 `FAST | WORKFLOW` + confidence），必须本地运行、无外部 API/token 成本，不接触 HA write tools。
- 低置信度时优先澄清，不允许让 Qwen 或 Deep Planner“猜一个路由”。

### 4.2 实时语音与后台 Planner 的时序

Workflow create/revise 被路由后，语音线程只做有界工作：创建/绑定 Draft、启动后台 planning task、通过现有 voice owner 给出短 ACK。**不得 await Planner 完成后才产生首个语音反馈。**

推荐状态语义复用现有 Draft 状态，不新增 Job 平台：

```text
editing -> validating -> awaiting_user | ready -> committed
                    -> failed / discarded
```

其中 V1 复用现有 `validating` 表示后台 planning + deterministic validation，不为“planning”再新增一个持久状态。

后台 task 返回 Proposal 时，只有当 Draft 的 `interaction_revision` / request identity 仍是当前版本才可写入 Draft；用户在 Planner 运行期间修改要求时，新一轮请求 supersede 旧结果，旧结果到达后必须丢弃。

语音中断和任务生命周期必须分离：

- barge-in：停止当前 TTS/播放，不自动取消后台 Planner。
- “取消刚才那个任务”：显式 discard/cancel 当前 Draft，并忽略后续 stale Planner result。
- “改成 25 度”：视为对当前 Draft 的 revise/supersede，启动新 planning revision。
- 用户在 Planner 后台运行时仍可进行普通 Qwen 对话或本地 HA 控制；Planner 不持有全局语音锁。

若新版对话正在播放，保留当前 Draft 的待确认摘要，待播放权空闲且 revision 仍有效再提示一次；期间也可主动查询草稿。已取消、过期或被替换的摘要不得播报。

Planner 完成后的反馈只需要模板化事实/现有 TTS，例如“规则整理好了，需要我创建吗？”；不要求再次调用 Qwen 才能进入确认。

## 5. workflow_agent 服务

### 5.1 为什么独立服务

不把 Agents SDK/MCP 第三方依赖直接塞进 HA custom component：

- 避免污染 Home Assistant Python 依赖与事件循环。
- Provider/MCP SDK 版本可以独立升级。
- OpenAI-compatible endpoint、model、API mode 可独立配置。
- 仅规划 provider 不可用时，HA 查询、启停、手动运行和已确认 Proposal 的提交仍可用；workflow_agent 整体或 HA-MCP 不可用时，工作流管理入口明确显示暂不可用。已有 HA 自动化及普通 local/Qwen 对话独立运行。

服务保持薄，不承担工作流执行。

### 5.2 配置

固定配置语义：

```text
WORKFLOW_MODEL_BASE_URL
WORKFLOW_MODEL_API_KEY
WORKFLOW_MODEL_NAME
WORKFLOW_MODEL_API_MODE=chat_completions|responses
HA_MCP_URL
HA_MCP_AUTH...
```

默认优先兼容性：

- provider 只支持 OpenAI Chat Completions：使用 `OpenAIChatCompletionsModel`。
- provider 已通过 Responses 资格：可切换 Responses。
- Provider 切换只改配置，不修改业务层。

API key 只存在于 workflow_agent trusted environment，不进入 Draft、Control Center、HA Automation description、日志或模型输出。

### 5.3 API 边界

V1 只需要少量接口：

- `POST /v1/plan`：自然语言 + 可选目标 Automation 上下文 -> `WorkflowProposalV2`。该 HTTP 调用可以是普通 async request，但 Tivoo voice handler 只能在后台 task 中等待它，不能把 request latency 放进首响关键路径。
- `POST /v1/commit`：提交已确认 proposal；**不调用模型**。
- `GET /v1/workflows`：列出 Tivoo Label 下真实 Automations。
- `GET /v1/workflows/{entity_id}`：真实 config + enabled + validation。
- `GET /v1/workflows/{entity_id}/traces`：HA 最近 traces。
- `POST /v1/workflows/{entity_id}/enable|disable|run`：确定性操作。
- `DELETE /v1/workflows/{entity_id}`：确定性删除，必须携带已经确认的目标身份/版本事实。

不设计通用 shell、代码执行、任意 HTTP connector 或文件 API。

## 6. WorkflowProposalV2

Proposal 是短生命周期候选，不是工作流数据库。

建议字段：

```text
proposal_id
request_id
operation            create | update | delete | query
target_entity_id     update/delete 时存在
source_config_hash   update 时来自 HA-MCP read
automation_config    create/update 时为 HA 原生 Automation config
summary              给用户确认的简短自然语言摘要
ambiguities[]        需要澄清时列出
warnings[]           HA skill/best-practice 风险
requires_confirmation
created_at
```

不再设计 TriggerSpec/StepSpec/BindingSpec 第二套 IR。Planner 直接生成 **HA 原生 Automation config**。

原因：HA-MCP 已经知道并校验 HA 原生 schema；再造一层 IR 会重新引入 compiler、schema drift 和双重语义。

## 7. Planner 行为

### 7.1 允许的 V1 编排能力

以 Home Assistant 原生能力为上限，至少覆盖：

- time / sun / state / event / numeric_state 等常用 trigger。
- condition。
- if / choose。
- delay / wait_for_trigger / wait_template。
- repeat。
- parallel。
- variables。
- HA service/action。
- 调用已有 Script。
- 合理使用 Helper/Scene；由 HA Agent Skills 指导选择。

不额外实现这些语义。

### 7.2 规划步骤

```text
用户文本
  -> 本地 capability router 已确定 create/revise 才进入 Planner
  -> 读取 HA skill guide
  -> 搜索真实 entity/device/area
  -> update 时读取原 Automation + config_hash
  -> 生成 HA Automation config candidate（structured output）
  -> 服务端做 schema/字段/引用的确定性检查
  -> 返回 summary + candidate
  -> 只有仍匹配当前 Draft revision 的结果才进入等待确认
```

如果实体候选不唯一，不允许模型自行猜一个；返回 ambiguities，复用现有 CandidateResolver/ForegroundTaskState 完成选择。

### 7.3 写入与确认

- create/update/delete：默认需要用户确认。
- enable/disable/run：用户明确指令且唯一命中时可直接执行。语音和页面的普通 run 均要求 HA 检查原顶层条件。条件为假时动作次数为零。仅有调用受理事实时反馈“已请求运行”；有本次执行证据才报告条件未满足、完成或失败。
- query：只读，无需确认。
- update 使用 HA-MCP `config_hash` 做 optimistic lock；确认期间 Automation 被外部改动则返回 conflict，重新读取后再规划。
- create/update 后必须读取真实 config/validation。
- delete 后必须证明 Automation 不再存在。
- 不向模型开放 `ha_config_set_automation`、`ha_config_remove_automation`、`ha_set_entity` 等写工具。

## 8. Tivoo 现有代码复用

### 8.1 继续复用

- `workflows/router.py`：保留纯本地、可解释、无 provider 调用的快速路由；把旧 `ComplexityFeatureV1`/通用复杂度语义改成 capability routing features，删除 V1 不再支持的 `capability_build` / 通用 `COMPLEX_REASONING` 路由。
- `workflows/drafts.py`：保留短生命周期 Draft、TTL、确认状态；把 payload 从 WorkflowDefinitionV1 改为 WorkflowProposalV2。
- `workflows/interaction.py`：保留多候选选择、确认、endpoint foreground ownership。
- 现有 Sherpa STT、local-first、Qwen Realtime、TTS/播放状态。
- Control Center 现有 WebSocket/前端框架。

### 8.2 暂停并最终退出活动运行时

以下 B1-B11.1 实现保留在 Git 历史/归档文档作为参考，不再继续扩展成生产权威：

- `registry.py`
- `command.py`
- `persistence.py` 的 Registry 部分
- `compiler.py`
- `journal.py`
- `runner.py`
- `scheduler.py`
- `runtime.py` 的自建 WorkflowRuntime
- `catalog.py` / `validation.py` 的自建 capability schema
- `builder.py` 与 `services/workflow_builder/`

新路径验收前不急于删除，避免一次迁移同时重构太多。最终验收通过后再清理无消费者的代码和 Builder 部署；Git 历史保留全部参考实现。

### 8.3 不再实现原计划 B12-B21

原计划以下方向被新设计取代：

- Reasoning Tool Broker / Skill Resolver。
- Tivoo Deep Reasoning Trace Store。
- Tivoo Workflow WebSocket authority API。
- Connector/Credential 平台。
- Code Asset / Code Runner。
- 独立 Announcement/Voice Event Journal。
- 自建 recovery/migration/scheduler acceptance。

其中真正仍需要的用户能力改由 HA-MCP、HA native、现有 Tivoo voice/Control Center 更薄地实现。

## 9. Control Center

V1 工作流页只显示有用事实：

列表：

- alias/name
- enabled
- 简短 trigger 摘要
- 最近 trace 时间/结果（有则显示）
- validation error（有则显示）

详情：

- HA 原生 trigger / condition / actions 的可读摘要
- 当前 config hash
- references
- 最近 traces

操作：

- natural-language create（与语音共用 Draft、澄清、确认与提交）
- enable / disable
- run
- natural-language revise
- delete（确认）
- 查看 HA 原生配置（高级折叠区，可选）

不建设 DAG editor、Reasoning Trace UI、Builder UI、Code Asset UI。

## 10. 运行事实与历史

V1 不再维护 Run Journal。

- 最近执行：`ha_get_automation_traces`。
- 长期状态/实体变化：HA Recorder/History。
- 工作流当前定义：`ha_config_get_automation`。
- Control Center 不从模型回复推断“成功”。

HA trace 有保留数量上限，这是 V1 接受的边界。只有真实使用证明需要长期逐步审计，才另立轻量历史需求；不提前重建事件日志平台。

## 11. 扩展边界

### 11.1 外部 API

V1 不建 Connector/Credential Broker。

优先级：

1. 已有 HA Integration。
2. 已有 HA Service/Script。
3. HA REST/command_line 等成熟机制，由用户/后续专门任务配置。
4. 只有重复出现且无法合理落到 HA 的需求，才重新评估专用 connector。

### 11.2 代码能力

V1 不允许 LLM 自动写 Python 并发布生产 Code Asset。

已有 HA Script/Integration 可作为扩展点。本期只约定调用已有能力，不指定具体业务脚本。

## 12. 故障语义

- 仅规划 provider 不可用时，HA 查询、启停、手动运行和已确认 Proposal 的提交仍可用；workflow_agent 整体或 HA-MCP 不可用时，工作流管理入口明确显示暂不可用。已有 HA 自动化及普通 local/Qwen 对话独立运行。
- 模型输出不合法：Draft 保持未提交，不改变 HA。
- entity 不唯一：返回候选，不猜。
- update conflict：不覆盖外部修改。
- create 写入成功但 ownership Label 失败：明确部分失败并对本次新建对象执行有界清理。
- Trace 不存在：显示“HA 当前没有可用 Trace”，不伪造历史。
- Qwen/TTS 失败：不改变 HA mutation 的真实结果。

## 13. 性能与资源

- 不在 PCM、VAD、STT、audio.delta 热路径增加 MCP 或磁盘 IO。
- Workflow Agent 仅在明确工作流规划请求时调用。
- WORKFLOW_READ / enable / disable / run / delete-target-resolution 优先确定性处理，不调用深度模型。
- 已有 HA Automation 的实际运行完全不依赖 workflow_agent。
- HA-MCP tool search 模式在 B0 资格通过后优先启用，避免 OpenAI-compatible 模型一次看到完整工具目录。
- Router 必须是本地 CPU 路径；普通 FAST/LOCAL turn 不允许为了判断路由调用 Qwen、Planner 或外部分类 API。
- Planner latency 与 voice latency 分开观测，至少记录：`route_ms`、工作流 ACK 首响、`planner_ms`、`ha_commit_ms`。不得只记录一个把各阶段混在一起的“总耗时”。
- B3 修改路由前用现有短反馈测量语音结束至 S3 开始播放的基线，记录样本、环境和可复测的 ACK 预算；预算不得超过 5 秒。B4 在相同条件下注入 5 秒 Planner 延迟，逐次验证实际播放首响满足预算且早于规划完成，另记 STT final 至播放的耗时。
- B3 先记录当前 local/Qwen 基线，再证明新 router/background planner 没有给普通路径增加可感知常驻延迟；不为了追求极小概率/几百毫秒收益引入 speculative generation。

## 14. 迁移策略

迁移按“先并行验证，后停旧运行时”执行：

1. 原 B0-B21 设计/合同/计划标记归档，不删除。
2. 新路径先完成 HA-MCP + workflow_agent 资格。
3. 在不关闭旧代码的情况下完成自然语言创建/修改 smoke。
4. 检查真实旧 Registry，使用独立 Helper 完成切换前功能验收。
5. 若为空：直接停止自建 WorkflowRuntime 初始化。
6. 若非空：逐条迁移。保持旧定义可恢复，确保切换期间同一规则只有一侧可触发，核对归属、配置和原启停状态后切换；失败则恢复旧侧；不静默批量猜测转换。
7. 停旧后验证重启、故障隔离及无重复触发。通过后，删除无消费者的 legacy runtime/Builder 活动部署；源码删除由独立清理提交完成。

## 15. 验收标准

V1 完成至少证明：

1. OpenAI-compatible provider 通过配置切换，不绑定单一厂商。
2. 模型通过 read-only HA-MCP 获取真实实体和 HA Skills。
3. 语音创建一个时间触发 + 条件 + 多动作 Automation。
4. 语音创建一个 state trigger + choose/wait Automation。
5. 修改使用 config_hash，外部并发修改不会被静默覆盖。
6. 删除前确认，删除后 HA read-back 不存在。
7. enable/disable/run 不调用深度模型。
8. Control Center 只显示 Tivoo Label 下真实 Automation。
9. 最近运行展示来自 HA traces。
10. HA 重启后工作流仍由 HA 原生机制恢复。
11. workflow_agent / 模型宕机时已有 Automation 不受影响。
12. 普通 Tivoo local/Qwen 语音路径无新增常驻延迟。
13. Qwen 不承担 workflow/deep 路由判定；明确工作流请求由本地 capability router 直接送 Planner。
14. 人为让 Planner 延迟数秒时，工作流请求仍先产生短 ACK；同时普通 local/Qwen turn 可继续处理。
15. Planner 运行中发生 barge-in 不自动取消 Draft；显式取消会 discard，修改会 supersede，旧 Planner result 不得覆盖新 revision。
16. 模糊语料不会被静默误送：规则能判则路由，判不稳则澄清；若启用本地 classifier，必须有独立资格证据且无外部 token/API 成本。
17. Control Center/日志能区分 route/ACK/planner/commit 各阶段耗时。

## 16. 设计结论

新 V1 的目标不是“让 Tivoo 自己拥有一个工作流平台”，而是：

> **让 Tivoo 成为 Home Assistant 原生 Automation 的自然语言入口。**

复用层级固定为：

```text
Home Assistant native Automation/Script/runtime/trace
        ^
      HA-MCP + bundled HA Agent Skills
        ^
OpenAI Agents SDK + OpenAI-compatible Deep Planner
        ^
Tivoo deterministic capability Router / Draft / confirmation / voice / Control Center
        |
        +--> existing local HA matcher / Qwen realtime (parallel fast lanes)
```

只有 Tivoo 产品特有的交互层由我们维护；通用 HA 编排、执行、调度、持久化、Trace、MCP tool loop 都交给成熟项目。
