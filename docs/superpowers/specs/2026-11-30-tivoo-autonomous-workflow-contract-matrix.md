# Tivoo Autonomous Workflow 自主工作流合同矩阵

> **ARCHIVED / SUPERSEDED — 2026-12-02**
> 本合同矩阵只用于解释 B0-B11.1 历史实现与测试；不再约束后续开发，原 B12-B21 合同不再构成 backlog。
> 当前合同：`docs/superpowers/specs/2026-12-02-tivoo-ha-native-workflow-contract-matrix.md`。

日期：2026-11-30
分支：feature/tivoo-autonomous-workflows
上位设计：docs/superpowers/specs/2026-11-30-tivoo-autonomous-workflow-design.md
状态：V1 规范合同；本文只冻结字段、状态机、调用边界、资格门禁与验收语义，不实施代码、不部署、不编写实施计划。

## 1. 适用范围、真实基线与状态标记

本矩阵把上位设计中已经批准的架构冻结为后续实现可以直接执行的合同。凡是依赖真实 HA 版本、真实 NAS、真实 Builder Container、真实 Qwen Gateway 或真实 skill/tool 安装状态的能力，本文只冻结“必须如何证明、证明后如何使用”，不把尚未完成的资格探测伪装成已存在接口。

### 1.1 已核对的当前代码事实

| 编号 | 当前事实 | 结论 |
|---|---|---|
| AW-F01 | homeassistant/custom_components/tivoo/__init__.py 当前为每个 Tivoo ConfigEntry 分别创建 QwenRealtimeBridge 与 ControlCenterRuntime。 | VERIFIED CURRENT CODE |
| AW-F02 | 当前 Control Center WebSocket 的 _runtime() 会遍历 hass.data[DOMAIN] 并返回第一个存在的 control_center runtime。 | VERIFIED CURRENT CODE |
| AW-F03 | 当前 Control Center WebSocket 只注册 status、turns、turn、technical_logs、subscribe；文件头也明确为 read-only。 | VERIFIED CURRENT CODE |
| AW-F04 | QwenRealtimeBridge.async_run_text(owner, text, on_event, on_result=...) 已真实存在，可把文本输入送入当前 Qwen Gateway。 | VERIFIED CURRENT CODE |
| AW-F05 | QwenRealtimeBridge 当前 self._owner 同一时刻只允许一个 owner；已有 owner 未 retire 时新 run 会失败。 | VERIFIED CURRENT CODE |
| AW-F06 | 当前 conversation history 使用 TurnHistoryStore，目录为 HA config 下 tivoo/control-center，7 个本地日 JSONL + 最近 200 内存索引。 | VERIFIED CURRENT CODE |
| AW-F07 | 当前代码尚不存在 Workflow Registry、Workflow Runner、Run Journal、Draft Store、Reasoning Trace、Voice Event Journal、Builder Manifest 或 Runtime Executor Manifest。 | VERIFIED CURRENT CODE |
| AW-F08 | 上位设计已经把控制流内核定为 Home Assistant Script，而不是 Tivoo 自写 choose/repeat/wait/parallel 解释器。 | HARD BOUNDARY |
| AW-F09 | 当前开发基线文档记录 HA 2026.11.0 中存在 Script.async_run() / Script.async_stop()；其具体行为、构造方式、response variable 与 trace hook 仍必须资格实测。 | QUALIFICATION REQUIRED |

### 1.2 合同状态

- HARD BOUNDARY：实现阶段不得改变该边界。
- DECIDED：V1 已冻结的行为或字段。
- VERIFIED CURRENT CODE：已由当前分支真实代码核对。
- DERIVED FACT：只能由权威事实实时派生，不能单独持久化成第二份权威。
- QUALIFICATION GATE：必须在真实环境完成最小实测并记录证据后才能标记 ready。
- V1 SCOPE：首版必须实现的范围。
- DEFERRED：本版不要求，后续可扩展。
- POLICY DEFAULT：首版默认值；未来可在不破坏上层合同的前提下配置化。

## 2. 三类权威、全局归属与单一写路径

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C001 | Workflow Registry 是定义权威 | 当前存在的 Tivoo workflow、revision、enabled、定义 lifecycle、trigger、steps、output policy、binding snapshot 只认 Registry。 | HARD BOUNDARY |
| AW-C002 | Run Journal 是运行事实权威 | 真正发生的 trigger/run/step/result/terminal 只认 Run Journal + 当前 Runner active registry。 | HARD BOUNDARY |
| AW-C003 | Control Center 是权威人工管理入口 | 页面上的创建、直接字段修改、启停、删除、立即运行必须调用真实 WorkflowCommandService / Runner，不允许 UI-only 状态。 | HARD BOUNDARY |
| AW-C004 | 模型不是权威 | Qwen memory、Deep Reasoner provider session、模型回复、普通日志、浏览器缓存都不能决定 workflow 是否存在、revision 或运行终态。 | HARD BOUNDARY |
| AW-C005 | 单一写路径 | Control Center、Voice Orchestrator、Deep Reasoner candidate 最终 mutation 全部进入 WorkflowCommandService；无旁路写 Registry/HA YAML/scripts.yaml。 | HARD BOUNDARY |
| AW-C006 | Deep Reasoner 只产 candidate/patch/artifact | Deep Reasoner、Builder shell、Qwen 均无 Registry create/update/delete/enable 权限。 | HARD BOUNDARY |
| AW-C007 | Workflow runtime 是 HA 全局单例 | Registry、PersistenceAdapter、Scheduler、Runner、Run Journal、Draft Store、Reasoning Trace、Capability Catalog 与 Voice Event Journal 在一个 HA 进程中只有一套。 | HARD BOUNDARY |
| AW-C008 | ConfigEntry 只代表 endpoint | 每个 Tivoo entry 只注册/注销 EndpointRegistry 端点以及设备级 Qwen/transport 对象；workflow 定义不得保存 Python ConfigEntry/adapter 对象。 | HARD BOUNDARY |
| AW-C009 | 第一个 entry 启动全局 runtime | 第一个 Tivoo entry setup 时初始化全局 workflow runtime；后续 entry 复用。 | DECIDED |
| AW-C010 | 最后一个 entry 才关闭全局 runtime | 任意单个 entry reload/unload 不能销毁全局 workflow Registry/Runner；最后一个 Tivoo entry 卸载时才执行全局 close。 | DECIDED |
| AW-C011 | Workflow WebSocket 不取“第一个 entry” | 新工作流 API 必须显式解析 HA 全局 workflow runtime；不得复用当前 _runtime() 的 first-entry 语义。 | HARD BOUNDARY |
| AW-C012 | Conversation observation 可继续 entry-local | 现有 TurnHistory/设备 health 可以保持当前生命周期；不得为了 workflow 强行合并成第二套对话权威。 | DECIDED |

### 2.1 全局 runtime 最小状态

全局 runtime 至少持有以下逻辑组件引用；具体 Python 文件拆分不属于合同：

| 字段/组件 | 语义 |
|---|---|
| registry | 当前 immutable Registry snapshot |
| persistence | RegistryPersistenceAdapter |
| command_service | 唯一 mutation 入口 |
| read_service | Registry / Run Journal 只读入口 |
| scheduler | trigger registration 与 next-run 事实 |
| runner | active run admission、Script owner、取消与结果归一化 |
| run_journal | append-only 运行事实 |
| drafts | Draft / pending 状态 |
| reasoning_gateway | Deep Reasoner provider abstraction |
| reasoning_trace | provider-visible 过程事实 |
| capability_catalog | Executor Manifest + Binding Catalog 合成只读视图 |
| endpoint_registry | Tivoo output endpoint 实时状态 |
| announcement_service | 主动语音单一仲裁入口 |
| voice_events | 主动语音事实 |
| interaction_links | “刚刚/最近”引用索引 |

## 3. 通用身份、时间与版本合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C013 | 稳定资源 ID | workflow_id、run_id、draft_id、task_session_id、trace_id、voice_event_id、code_asset_id、request_id 使用全局唯一 opaque string；首版生成 UUID4。 | DECIDED |
| AW-C014 | revision 从 1 开始 | workflow 首次 durable create 后 revision=1；每次成功修改定义或 enabled 状态 revision +1。失败 mutation 不消耗 revision。 | DECIDED |
| AW-C015 | run pin exact revision | 每个 run 开始前固定 workflow_id + workflow_revision；运行途中 edit 不改变该 run。 | HARD BOUNDARY |
| AW-C016 | schema_version 与 revision 分离 | schema_version 表示数据格式版本；revision 表示用户/系统对该 workflow 定义的版本，两者不得混用。 | HARD BOUNDARY |
| AW-C017 | 持久化时间使用 UTC ISO-8601 | 所有 persisted *_at 为带时区 UTC 时间；UI 按 HA 配置时区显示。 | DECIDED |
| AW-C018 | 调度时区必须落为 IANA 时区 | daily/weekly 创建时若用户未明确时区，validator 把当前 HA config timezone 解析后写入 TriggerSpec；以后 HA 默认时区变化不静默改旧 workflow。 | DECIDED |
| AW-C019 | duration 使用整数毫秒 | Run/Reasoning/Voice 的 duration_ms 保存非负整数；单调耗时使用 hass.loop.time() 或同一进程 monotonic。 | DECIDED |
| AW-C020 | request_id 是逻辑请求身份 | WebSocket/Voice/Reasoner handoff 的同一次逻辑请求重试必须复用 request_id；新用户动作生成新 request_id。 | HARD BOUNDARY |
| AW-C021 | 所有 ID 不承载秘密 | ID 不编码 token、账号、用户文本或 endpoint secret。 | HARD BOUNDARY |

## 4. WorkflowDefinition V1 schema

Registry 当前 snapshot 中每个 workflow 使用以下逻辑字段。实现可用 dataclass/TypedDict/model，但对外语义不得漂移。

| 字段 | 类型/约束 | 语义 |
|---|---|---|
| schema_version | int，V1 固定 1 | Workflow schema 版本 |
| workflow_id | UUID string | 稳定身份 |
| revision | int >=1 | 当前 committed revision |
| name | string 1..120 | 用户可读名称 |
| description | string 0..1000 | 可选说明 |
| enabled | bool | 是否允许新 run |
| lifecycle | active / completed / invalid | 定义生命周期；不包含动态 scheduler/依赖状态 |
| created_at / updated_at | UTC timestamp | durable commit 时间 |
| created_by | control_center / voice / deep_reasoner / migration | 初始来源；deep_reasoner 仅表示 candidate provenance，不代表其拥有 Registry 写权限 |
| source_text | nullable string，最多 4000 | 初始自然语言，仅审计，不参与执行 |
| trigger | TriggerSpecV1 | 单一 V1 trigger |
| steps | StepSpecV1[]，1..128 | 有序顶层步骤 |
| output_policy | OutputPolicyV1 | terminal/语音策略 |
| capability_bindings | CapabilityBindingV1[] | 已解析稳定 binding snapshot |
| missing_requirements | RequirementV1[] | commit 时已知缺失项；不是运行时唯一事实 |
| mutation | MutationMetaV1 | 本 revision 的来源与 request metadata |

### 4.1 定义 lifecycle 与运行时状态必须分离

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C022 | lifecycle 不承载动态在线状态 | lifecycle 只允许 active/completed/invalid。executor 临时掉线、实体被删除、trigger 注册失败不自动写新 workflow revision。 | DECIDED |
| AW-C023 | runtime_status 由事实层派生 | UI 的 ready/degraded/unavailable/running 等状态来自 Registry + Validator + Scheduler + Runner + Binding Catalog。 | DERIVED FACT |
| AW-C024 | completed 仅表示一次性定义已消费 | once_at 的计划 occurrence 一旦被实际 admission 并到达任一真实 terminal，或因 catch-up 过期/busy 被明确记为 missed，该 occurrence 即消费；随后通过 internal WorkflowCommandService mutation durable commit 新 revision 为 lifecycle=completed。不得自动重试或重新武装；历史仍保留。 | DECIDED |
| AW-C025 | invalid 表示定义本身无法编译/迁移 | schema/IR 本身无效才持久化 invalid；动态 binding 缺失优先显示 runtime degraded。 | DECIDED |
| AW-C026 | missing_requirements 可被运行时刷新展示 | Registry 保存最近 commit 时的缺失项，Control Center 展示时必须与当前 Binding/Credential revalidate 合并，不把旧字段当永久事实。 | DECIDED |

### 4.2 MutationMetaV1

| 字段 | 类型 | 约束 |
|---|---|---|
| origin | control_center / voice / migration / internal | deep_reasoner 不能作为最终写入主体；其 trace_id 可被引用 |
| request_id | string | 必填 |
| previous_revision | int/null | create 为 null |
| source_turn_id | string/null | 语音来源可填 |
| task_session_id | string/null | reasoning/draft 来源可填 |
| trace_id | string/null | candidate 由 reasoning 产生时填 |
| committed_at | UTC timestamp | 与 revision commit 对齐 |

## 5. TriggerSpec V1

V1 一个 workflow 保存一个 trigger；多 trigger OR 组合留待后续，不用首版引入额外 DAG。

### 5.1 公共字段

| 字段 | 类型/默认 | 语义 |
|---|---|---|
| type | required enum | manual / once_at / time_daily / time_weekly / interval / state / event |
| catch_up_window_seconds | int，默认 0 | 0 表示 missed trigger 不补执行；允许 0..3600 |
| timezone | IANA string/null | 时间型 trigger 必填；state/event/manual 为 null |

### 5.2 各 trigger 形状

| type | 必填字段 | 约束 |
|---|---|---|
| manual | 无 | 不自动注册定时 callback；next_run=null，reason=manual |
| once_at | at | 带时区 ISO timestamp；过去时间不允许新建 ready workflow，除非显式保存为 completed |
| time_daily | local_time | HH:MM[:SS]；保存 timezone |
| time_weekly | local_time, weekdays | weekdays 使用 ISO 1..7，去重且至少 1 个 |
| interval | every_seconds | V1 为 60..2592000；不用秒级轮询实现 |
| state | entity_binding_id, attribute?, from?, to?, for_seconds? | from/to 至少一个存在；for_seconds 0..86400 |
| event | event_type, event_data_match? | event_type 非空；event_data_match 仅做结构化等值子集匹配，不执行模板代码 |

### 5.3 Trigger 合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C027 | scheduler registration 不是定义权威 | registration 只由 workflow_id@revision 派生；重启可重建。 | HARD BOUNDARY |
| AW-C028 | callback 捕获 revision | 每个注册回调至少携带 workflow_id、revision、registration_id。 | HARD BOUNDARY |
| AW-C029 | 回调启动前再次 runnable check | workflow 存在、enabled、revision 相同、runtime dependencies 可用才可创建 run。 | HARD BOUNDARY |
| AW-C030 | stale callback no-op | 删除/编辑/停用后的旧 callback 不创建 run_id、不执行设备动作；仅允许写技术诊断。 | HARD BOUNDARY |
| AW-C031 | missed 默认 skip | HA 恢复时超过 trigger 时点且 catch_up_window_seconds=0，不补执行。 | DECIDED |
| AW-C032 | catch-up 有界 | 只有原 scheduled_at 距恢复时间不超过显式窗口才允许补一次；同一 missed occurrence 不重复补。 | DECIDED |
| AW-C033 | state/event 无伪造 next_run | 事件驱动 trigger 的 next_run_at=null，next_run_reason=event_driven，而不是猜未来时间。 | HARD BOUNDARY |
| AW-C034 | registration 失败必须暴露 | 定义合法但注册失败：runtime_status=degraded、registration_status=failed、next_run_at=null。 | HARD BOUNDARY |

## 6. Workflow IR / StepSpec V1

V1 允许的顶层/嵌套 step 类型固定为：ha_service、read_state、set_variable、template、condition、choose、delay、wait_state、wait_template、repeat、parallel、connector_call、code_asset、subworkflow、announce、return。任何未列出的 type 必须 validation 失败，不允许“当成 Python 执行”。

### 6.1 所有 step 的公共字段

| 字段 | 类型/约束 | 语义 |
|---|---|---|
| step_id | string 1..64，workflow 内唯一 | 稳定 step identity；修改未涉及该 step 时应尽量保留 |
| type | enum | 上述 V1 类型 |
| alias | nullable string 0..120 | UI 可读标签 |
| timeout_seconds | nullable int 1..86400 | 叶子能力可选；wait/delay 使用自己的专用字段 |
| continue_on_error | bool，默认 false | 显式 opt-in；默认任一未处理异常终止当前 sequence |
| metadata | object，最多 16 个小字段 | 只允许 UI/trace 注释，不参与业务控制流 |

任何 step 的用户模板都使用 HA Template 语义并在 commit 前 compile/validate；不得在模板中暴露 credential secret。

### 6.2 叶子与变量 step

| type | 字段 | 合同 |
|---|---|---|
| ha_service | service_binding_id, target_binding_ids[], data | service/target 必须来自 CapabilityBinding；data 可含受支持 HA template |
| read_state | entity_binding_id, attribute?, result_var | 读取当前 HA state/attribute，结果进入局部变量 |
| set_variable | values | key 为合法变量名；value 为常量或已验证 template |
| template | template, result_var | 只求值并保存，不产生副作用 |
| connector_call | capability_binding_id, args, result_var? | 只能调用已注册 connector operation |
| code_asset | capability_binding_id, args, result_var? | 只能调用已发布 code asset revision |
| subworkflow | capability_binding_id, args?, result_var? | binding 必须 pin exact child workflow revision |
| announce | message, mode | mode=natural/verbatim；实际 provider 由 AnnouncementService 资格状态决定 |
| return | values | 形成当前 run/subworkflow 的结构化 output |

### 6.3 控制流 step

| type | 字段 | V1 约束 |
|---|---|---|
| condition | template | false 使当前 sequence 按 HA Script condition 语义停止；不是错误 |
| choose | choices[], default_steps[] | choice 含 condition + steps；choices 1..16 |
| delay | seconds | 常量或 template；求值后 0..86400 |
| wait_state | entity_binding_id, attribute?, to, timeout_seconds, continue_on_timeout | timeout 必填且 1..86400 |
| wait_template | template, timeout_seconds, continue_on_timeout | timeout 必填且 1..86400 |
| repeat | mode, body, limit/count/items | 只允许 count / for_each / while / until，且必须存在硬上限 |
| parallel | branches[] | 2..8 个分支；每分支是 StepSpec[] |

### 6.4 bounded repeat 精确规则

| mode | 必须满足 |
|---|---|
| count | count 可为常量/template，求值后 0..100 |
| for_each | items 求值后最多 100 项 |
| while | condition + max_iterations，max_iterations 1..100 |
| until | condition + max_iterations，max_iterations 1..100 |

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C035 | repeat 必须有硬上限 | 没有 max bound 时 validation 失败，不允许依赖“模型应该会停”。 | HARD BOUNDARY |
| AW-C036 | 静态 step 数有界 | 一个 workflow 所有嵌套 steps 展开后的静态节点数上限 256；超过直接 validation 失败。 | DECIDED |
| AW-C037 | 控制流嵌套深度有界 | 最大控制流嵌套深度 16；subworkflow 深度另按 AW-C121 处理。 | DECIDED |
| AW-C038 | 单 run 生命周期有界 | 单个 run 默认硬生命周期上限 24 小时；超过由 Runner 请求 cancel，最终记录 failed 且 error.category=timeout，不无限占 owner。 | DECIDED |
| AW-C039 | parallel 不等于多 run 并发 | parallel 只是一个 run 内的 HA Script 并行控制流；V1 仍执行 per-workflow single-run policy。 | HARD BOUNDARY |

### 6.5 模板与变量命名

| ID | 合同 | 状态 |
|---|---|---|
| AW-C040 | 保留变量前缀 | tivoo_run、tivoo_workflow、tivoo_trigger、tivoo_parent 由系统保留；用户/模型不得覆盖。 | DECIDED |
| AW-C041 | step result 变量显式命名 | result_var 必须符合 [A-Za-z_][A-Za-z0-9_]{0,63}，workflow 内不允许与保留变量冲突。 | DECIDED |
| AW-C042 | 模板只拿 run context | 模板可读取本 run vars、trigger snapshot 和公开 HA template context；不得获得 Registry 对象、credential broker 或 Python runtime。 | HARD BOUNDARY |
| AW-C043 | 编译失败不降级 | 任一模板、Script sequence 或 response-variable 映射无法被当前 verified HA Script executor 接受时，workflow 不得 ready。 | HARD BOUNDARY |

## 7. OutputPolicyV1 与播报步骤

OutputPolicy 只定义 run 终态默认反馈；显式 announce step 仍可在条件分支中主动播报。

| 字段 | 类型/默认 | 语义 |
|---|---|---|
| terminal_notification | none / failure_only / success_and_failure，默认 failure_only | run terminal 是否主动语音 |
| speech_mode | natural / verbatim，默认 natural | 需要精确事实时 validator 可提升为 verbatim |
| endpoint_policy | default，V1 固定 | 后台 workflow 只解析当前默认 endpoint |
| include_result_fields | string[]，最多 16 | 允许进入 speech facts 的结构化 output key |
| max_spoken_chars | int，默认 180，范围 20..500 | Orchestrator 生成短 payload 的上限 |

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C044 | 业务成功与播报成功分离 | workflow/run 已成功时，即使播报失败也不把业务终态改成 failed。 | HARD BOUNDARY |
| AW-C045 | announce 只使用已产生事实 | message/template 只能引用当前 run 的已确认 vars/result；不得让 Qwen 再查询或重新执行工具。 | HARD BOUNDARY |
| AW-C046 | 关键名称/数字走精确模式 | 金额、时间、workflow 名称、删除确认等 speech facts 需要 verbatim；若 Qwen verbatim 未资格通过则 deterministic TTS。 | HARD BOUNDARY |
| AW-C047 | terminal policy 不隐式创建 follow-up | 只有 clarification/selection/confirmation 打开后续聆听；普通 completion/failure 播报结束即结束。 | DECIDED |

## 8. CapabilityBindingV1

每个 committed workflow 保存“当时解析到什么”，run 再做轻量 revalidate。step 不直接把自然语言名称当执行目标。

| 字段 | 类型 | 语义 |
|---|---|---|
| binding_id | workflow 内唯一 string | step 引用键 |
| capability_id | stable string | 例如 ha_service:light.turn_off、connector:aliyun_billing.query_account_balance |
| capability_revision | string/int | executor/capability 的可追踪 revision |
| kind | ha_service / ha_state / connector / code_asset / subworkflow / announce | capability 类型 |
| executor_id | stable string | Runtime Executor Manifest 中的执行器 |
| binding_key | stable string | entity_id、service name、connector operation、asset/workflow revision 等 |
| input_schema_hash | string | commit 时 schema 指纹 |
| output_schema_hash | string/null | 无输出则 null |
| credential_refs | string[] | 逻辑引用；不含 secret |
| side_effect_class | read_only / reversible_device / external_write / destructive | 风险语义 |
| verification | VerificationSpec/null | postcondition 合同 |
| bound_at | UTC timestamp | 本次绑定时间 |

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C048 | 保存稳定 ID 不保存友好名 | friendly name 只用于 UI；执行使用 binding_key/capability_id。 | HARD BOUNDARY |
| AW-C049 | schema drift 必须 revalidate | 当前 binding schema hash 变化时，run 前重新验证；不能默认旧参数仍合法。 | HARD BOUNDARY |
| AW-C050 | binding 丢失不自动重绑 | 实体/服务/connector 被删除后 workflow degraded；不得搜索相似名称静默替换。 | HARD BOUNDARY |
| AW-C051 | subworkflow pin exact revision | V1 不提供 latest 自动跟随；父 workflow 只有显式修改才升级 child revision。 | DECIDED |
| AW-C052 | credential_ref 不是 secret | Registry、Reasoning Trace、Run Journal、Builder workspace 只存逻辑 ref。 | HARD BOUNDARY |

## 9. RegistryPersistenceAdapter 与 durable commit

### 9.1 Registry 文件逻辑结构

V1 采用单文件 snapshot，建议逻辑路径：
    /config/tivoo/control-center/workflows/registry.json

文件至少包含：
    registry_schema_version
    generation
    workflows
    tombstones
    recent_mutation_receipts
    written_at

具体 Python 序列化库不是合同；JSON 必须可人工检查且不包含 secret。

### 9.2 原子写合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C053 | 同目录临时文件 | commit 写到 registry.json.tmp.<opaque>，必须与目标同文件系统。 | DECIDED |
| AW-C054 | 完整 close 后 os.replace | JSON 编码、write、flush、close 全部成功后才原子 replace；不要求 fsync。 | HARD BOUNDARY |
| AW-C055 | 文件 IO 不阻塞 HA event loop | encode/write/replace 通过 executor/异步文件边界执行。 | HARD PERFORMANCE |
| AW-C056 | persistence 错误向上抛 | 不允许像未经适配的 HA Store 那样吞掉最终写错误并向上报告成功。 | HARD BOUNDARY |
| AW-C057 | commit 成功前不 publish memory | next snapshot 只有 PersistenceAdapter 明确成功后才能替换内存当前 snapshot。 | HARD BOUNDARY |
| AW-C058 | commit 成功前不发事件/调 scheduler | workflow_created/updated/deleted、trigger reconcile 都在 durable commit 之后。 | HARD BOUNDARY |
| AW-C059 | commit 失败保持旧世界 | 内存 snapshot、revision、scheduler registration 均保持旧状态；前端收到明确失败。 | HARD BOUNDARY |
| AW-C060 | 启动 load 先校验再启动 scheduler | registry JSON、schema/migration 失败时 workflow subsystem unavailable，禁止从旧 scheduler/浏览器反推恢复。 | HARD BOUNDARY |
| AW-C061 | snapshot generation 单调递增 | 每次成功 registry commit generation +1，用于诊断/订阅校准；不替代 per-workflow revision。 | DECIDED |

### 9.3 Tombstone 与 mutation receipt

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C062 | delete 从 active workflows 移除 | 正常 list/get 默认不返回 tombstone；read-back 必须能证明该 workflow 已不可 runnable。 | DECIDED |
| AW-C063 | tombstone 只保存最小审计 | workflow_id、deleted_revision、deleted_at、request_id、name snapshot；不复制完整旧 definition。 | DECIDED |
| AW-C064 | tombstone 保留 30 天 | 用于冲突/read-back/idempotency；过期可随 registry commit 惰性清理。 | POLICY DEFAULT |
| AW-C065 | mutation receipt 持久化 | 最近成功 create/update/delete/enable 的 request_id → result receipt 与 Registry 同文件提交。 | DECIDED |
| AW-C066 | receipt 界限 | 最多 512 条且最多保留 24 小时；同 request_id + 同 operation/payload hash 重试返回原结果，不产生新 revision。 | POLICY DEFAULT |
| AW-C067 | request_id payload 冲突 | 同 request_id 若 operation/target/payload hash 不同，返回 idempotency_conflict，不执行。 | HARD BOUNDARY |

## 10. WorkflowCommandService mutation 合同

所有 mutation 在 HA 全局一个 asyncio lock 下串行执行。V1 不引入 per-workflow 分布式锁。

### 10.1 create

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C068 | create 输入必须是 validated candidate | candidate 需 schema、capability、Script compile、policy validation 通过到允许的状态。 |
| AW-C069 | workflow_id 由后端生成 | 浏览器/模型不得指定一个已有 ID 覆盖对象。 |
| AW-C070 | create revision=1 | durable commit 后返回 committed snapshot；失败不暴露半成品。 |
| AW-C071 | degraded candidate 的保存边界 | 仅缺 credential/动态 binding 且用户明确允许保存待补条件时可以 commit 为 enabled=false；无法编译的 invalid candidate 不允许普通 create。 |

### 10.2 update/edit

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C072 | expected_revision 必填 | 任何更新以当前 workflow_id + expected_revision 为 compare-and-swap。 |
| AW-C073 | conflict 不覆盖 | current revision != expected_revision 返回 conflict；不自动 merge。 |
| AW-C074 | edit 新 revision | 新定义 durable commit 后 revision+1；旧 active run 继续旧 snapshot。 |
| AW-C075 | direct patch 白名单 | Control Center 直接字段只允许 name、description、常见 time trigger 字段、output_policy；steps/bindings 不接受浏览器任意 JSON 改写。 |
| AW-C076 | natural-language revise 走 Draft/Reasoner | 结构化 steps、capabilities、复杂 trigger 修改必须产 candidate patch，再由 validator + CommandService commit。 |

### 10.3 enable / disable

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C077 | enabled 变化也是 revision | enable/disable 成功都 revision+1，便于所有入口看到一致 committed state。 |
| AW-C078 | disable 立即阻止新 run | commit 后任何新 trigger/manual start 的 runnable check 都失败；当前 active run 默认继续。 |
| AW-C079 | disable 不默认取消 active run | 只有显式 run cancel 或 delete 才请求中止现有 run。 |
| AW-C080 | enable 先 validation 后注册 | 定义/binding/executor validation 通过才能 enabled=true；commit 后 scheduler reconcile。 |
| AW-C081 | enable 注册失败不回滚 definition | committed enabled=true 保留，但 runtime_status=degraded、registration_status=failed；UI 不能显示 ready。 |

### 10.4 delete

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C082 | delete expected_revision 必填 | 旧页面/旧确认不得删除新 revision。 |
| AW-C083 | durable delete 在前 | tombstone/remove active definition durable commit 后立即使 runnable check 失败，再做 scheduler cleanup。 |
| AW-C084 | scheduler cleanup 不是安全边界 | 即使 unregister 延迟/失败，旧 callback 因 Registry check 也不得启动新 run。 |
| AW-C085 | active run 收到 cancel request | delete 默认对该 workflow 所有 active run 请求 cancel；已发出的外部副作用不伪装撤回。 |
| AW-C086 | delete 不删历史 | Run Journal、Reasoning Trace、Voice Event 依旧可通过 snapshot/name 查历史。 |
| AW-C087 | delete read-back | 成功回复前至少确认 Registry active get 为 not_found/tombstoned，runtime no-new-start guard 生效；不能只看 UI mutation 返回。 |

### 10.5 手动运行与取消

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C088 | manual run 必须读取当前 committed revision | 前端不得提交旧完整 definition 让 Runner 执行。 |
| AW-C089 | disabled 不可手动 run | disabled 明确返回 workflow_disabled；不提供 force 绕过。 |
| AW-C090 | completed once workflow 可显式手动 run | 手动运行不重新武装 once_at，不改变 completed lifecycle。 |
| AW-C091 | V1 每 workflow 单 active run | 同 workflow 已有 active run 时新 trigger/manual start 不并发启动。 |
| AW-C092 | busy trigger 记录 missed fact | 合法 trigger 到点但因 single-run policy 被跳过，写 trigger_missed reason=busy；不创建假的 run_started。 |
| AW-C093 | run cancel 只影响当前 run | 需要 run_id；调用 Script owner cancel，最终以真实 terminal event 收口。 |

## 11. Scheduler、registration 与 next_run 事实

### 11.1 RuntimeRegistrationV1

每个自动 trigger 当前 revision 最多有一个 registration record：

| 字段 | 语义 |
|---|---|
| registration_id | 当前注册实例 opaque ID |
| workflow_id / revision | 捕获的定义版本 |
| trigger_type | 当前 trigger |
| status | registered / failed / unregistered |
| registered_at | 最近成功/失败尝试时间 |
| next_run_at | 只有时间型且真实 registration 可计算时存在 |
| next_run_reason | scheduled / manual / event_driven / completed / registration_failed / disabled |
| error | 有界错误摘要 |

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C094 | next_run 不能只算 cron | next_run_at 必须建立在当前 Registry revision 仍 enabled 且 scheduler registration 成功的事实之上。 | HARD BOUNDARY |
| AW-C095 | scheduler reconcile 幂等 | 同一 workflow_id@revision 重复 reconcile 不创建重复 callback。 | HARD BOUNDARY |
| AW-C096 | 新 revision 先注册新事实再退休旧 callback | Registry 已提交新 revision 后 reconcile；旧 callback 即使短暂残留也有 stale guard。 | DECIDED |
| AW-C097 | disable/delete 后立即 runtime gate | 不依赖 unregister 完成才阻止启动。 | HARD BOUNDARY |
| AW-C098 | HA restart 重建 registration | registration 不持久化为权威；启动按 Registry 当前 snapshot 重建。 | HARD BOUNDARY |
| AW-C099 | 定时 DST 遵循 HA timezone 语义 | Compiler/Scheduler 使用当前 verified HA 本地时间 API；重复/缺失小时的精确行为必须在 qualification 中记录，不自行实现时区算法。 | QUALIFICATION GATE |

## 12. HA Script Compiler / Runtime Executor Qualification

### 12.1 Compiler 输入输出

Compiler 输入：
    immutable WorkflowDefinition@revision
    resolved CapabilityBinding snapshot
    Runtime Executor Manifest revision
    validated runtime variables schema

Compiler 输出：
    HA Script sequence
    step_id ↔ compiled action mapping
    leaf action response-variable mapping
    instrumentation plan
    compiled_definition_hash

Compiler 不写 Registry、不启动 run、不调用任何副作用。

### 12.2 HA Script 资格必须实测的最小行为

| Gate ID | 必须证明 | 通过后才能依赖 |
|---|---|---|
| HA-SCRIPT-01 | 当前 HA 版本能构造并 async_run 一个最小 sequence | Script 基础 executor |
| HA-SCRIPT-02 | async_stop/等价 API 可停止 delay/wait 中的 owner 且不会继续后续 action | cancel/delete 语义 |
| HA-SCRIPT-03 | variables/template/condition/choose 行为符合 compiler 预期 | 结构化控制流 |
| HA-SCRIPT-04 | delay/wait_template/wait_state 可被取消，timeout 结果可归一化 | bounded wait |
| HA-SCRIPT-05 | repeat count/for_each/有界 while/until 可映射 | repeat executor |
| HA-SCRIPT-06 | parallel 可映射，任一 branch 异常传播行为已记录 | parallel executor |
| HA-SCRIPT-07 | HA service target/data schema 调用与错误传播可观察 | ha_service executor |
| HA-SCRIPT-08 | Tivoo 叶子 action 可将结构化 response 写入 Script variable，或存在等价 verified 回传机制 | connector/code/subworkflow/read_state |
| HA-SCRIPT-09 | 能获得稳定 step identity/result 的 trace hook，或 instrumentation service 可可靠补足 | Run Journal step facts |
| HA-SCRIPT-10 | Script owner 完成/失败/取消的终态可区分 | Runner terminal normalization |

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C100 | 未通过的 Script 语义不得进入 ready IR | Manifest status unverified/unavailable 时 Capability Catalog 不暴露为可执行 capability。 | HARD BOUNDARY |
| AW-C101 | 不写第二套控制流解释器 | 某 Script 语义不可靠时先缩小 IR capability，不用 Python fallback 复制 choose/repeat/wait/parallel。 | HARD BOUNDARY |
| AW-C102 | trace 只做采集来源 | HA trace 不能成为 Run Journal 权威；最终事实仍由 Runner 写 Run Journal。 | HARD BOUNDARY |
| AW-C103 | compiler deterministic | 同一 definition + binding manifest revision 必须得到等价 sequence/hash；不得每次调用 LLM 动态编译。 | HARD BOUNDARY |
| AW-C104 | 编译产物不作为独立权威定义 | 可缓存，但 Registry IR 才是定义权威；cache 丢失可重建。 | HARD BOUNDARY |

## 13. Runtime Executor Manifest

### 13.1 RuntimeExecutorRecordV1

| 字段 | 类型/语义 |
|---|---|
| executor_id | stable string |
| kind | ha_script / ha_service / ha_state / connector / code_asset / subworkflow / announcement |
| version | executor/HA/integration 版本 |
| status | verified / degraded / unverified / unavailable |
| input_schema / output_schema | 机器可校验 schema |
| cancellation | supported / boundary_only / unsupported |
| side_effect_classes | 允许类别 |
| postcondition_modes | 支持的验证方法 |
| evidence_refs | 实测报告/测试 ID |
| limitations | 有界文本/结构化 flags |
| validated_at | UTC timestamp |
| environment_fingerprint | 影响资格的版本指纹 |

### 13.2 Manifest 失效规则

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C105 | HA 版本改变使 HA Script 相关 executor 重新 unverified | 不沿用旧版本 probe 当永久事实。 |
| AW-C106 | Tivoo integration executor 行为版本改变需重验对应项 | 不要求无关 executor 全量重验。 |
| AW-C107 | Builder/skill 变化不使 Runtime Executor 无条件失效 | Builder 与 Runtime 两套 manifest 独立。 |
| AW-C108 | degraded 必须有机器可判断 limitation | validator 只有在 limitation 不影响当前 workflow 所需语义时才能允许 ready-with-warning。 |
| AW-C109 | unverified/unavailable 绝不能被模型当可用 | Capability Catalog 过滤或显式返回不可用状态，不能仅靠 prompt 提醒。 |

## 14. Runtime Binding Catalog 与 Capability Catalog

### 14.1 BindingRecordV1

| 字段 | 语义 |
|---|---|
| binding_key | 当前环境稳定对象，例如 entity_id/service/connector operation |
| kind | ha_entity / ha_service / connector / code_asset / workflow |
| display_name | UI/模型可读名 |
| schema | 当前输入输出/attributes schema |
| schema_hash | 当前指纹 |
| status | available / degraded / unavailable |
| executor_id | 对应 Runtime Executor |
| credential_availability | not_required / ready / missing |
| revision | 动态对象可为空；code asset/workflow 必须有 |
| observed_at | 最近权威刷新时间 |

### 14.2 刷新与 revalidate

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C110 | Binding Catalog 是动态事实 | entity/service/connector/code asset/workflow 当前存在性从真实 HA/注册表读取。 | HARD BOUNDARY |
| AW-C111 | 不为每个实体做有副作用 qualification | executor 资格验证执行方式，binding 只证明“对象真实存在且 schema 匹配”。 | HARD BOUNDARY |
| AW-C112 | create/revise 时刷新所需 bindings | capability_search 命中候选后 capability_get_schema 必须基于当前 Binding Catalog。 | DECIDED |
| AW-C113 | run admission 再轻量 revalidate | 至少检查 executor 状态、binding 存在、schema/revision、credential availability。 | HARD BOUNDARY |
| AW-C114 | 无后台秒级全量扫描 | Binding Catalog 使用 HA registry/service 事件、显式 refresh 与按需读取；不新增秒级轮询。 | HARD PERFORMANCE |
| AW-C115 | Capability Catalog 只做合成视图 | capability ready = executor policy 允许 + binding available + credential/revision 满足；模型不能注册假 capability。 | HARD BOUNDARY |

### 14.3 CapabilityRecordV1 暴露给 Reasoner 的字段

    capability_id
    revision
    kind
    display_name
    input_schema
    output_schema
    side_effect_class
    credential_availability
    verification/postcondition
    executor_status
    binding_status
    limitations

不得暴露 secret、本地绝对凭证路径、整个 HA state dump。

## 15. Workflow Runner

### 15.1 Run admission 顺序

1. 读取当前 Registry workflow。
2. 校验存在、enabled、请求 revision/trigger revision 一致。
3. 检查 per-workflow single-run gate。
4. revalidate runtime executor/bindings/credentials。
5. 编译或读取等价 compiler cache。
6. 分配 run_id。
7. 写 run_started 成功或把 audit 状态标记 degraded。
8. 创建并持有 HA Script owner。
9. 执行并收集事实。
10. postcondition verification。
11. 写唯一 terminal fact。
12. 触发 output policy/announcement（业务 terminal 已确定后）。

### 15.2 ActiveRunRecordV1

| 字段 | 语义 |
|---|---|
| run_id | 当前实例 |
| workflow_id / revision | pinned definition |
| trigger_snapshot | 启动时 trigger/source/scheduled_at |
| definition_hash | immutable snapshot hash |
| started_at / started_mono | 时间 |
| script_owner | 仅内存，不持久化 |
| current_step_id | 最佳可观察值，可为空 |
| cancel_requested | bool |
| parent_run_id | subworkflow 时存在 |
| request_id | manual/ephemeral run 关联 |
| endpoint/task links | 仅引用 ID，不保存 entry 对象 |

### 15.3 Run terminal status

| status | 精确定义 |
|---|---|
| verified_success | 所有必须成功步骤完成，且要求 postcondition 的动作已有真实证据 |
| accepted_unverified | 所有必须步骤被真实 executor 接受/完成，但至少一个关键副作用没有可靠终态可验证 |
| partial | 一个或多个副作用已经发生，随后必要步骤失败/取消 |
| failed | 未达到 workflow 成功条件且没有需要特别标记的部分成功；硬超时也归此状态，并以 error.category=timeout 区分 |
| cancelled | 明确用户/删除/管理动作请求取消，并在可取消边界收口 |
| interrupted | HA/runner/runtime 异常导致无法正常收口，含重启恢复 |
| missed | 仅用于 trigger_missed summary；不存在 run_started |

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C116 | service accepted ≠ verified | 只有 VerificationSpec/postcondition 成功才可 verified_success。 |
| AW-C117 | 无法验证的红外/通知保持 accepted_unverified | 不因“没报错”显示 verified。 |
| AW-C118 | partial 优先于 generic failed | 已有不可撤销/真实副作用后续失败时标 partial，并列出 completed step facts。 |
| AW-C119 | cancel 不能伪造撤回 | 已发出 connector/HA/HTTP 调用继续记录真实终态，随后不再启动新 step。 |
| AW-C120 | terminal 只写一次 | 同一 run_id 第一条合法 terminal 成为终态；迟到重复 terminal 只技术记录。 |
| AW-C121 | subworkflow 最大深度 8 | compile 做静态循环检测；run admission 再检查 ancestry，超过/循环失败。 |
| AW-C122 | 子 workflow 产生独立 run | parent_run_id / child_run_id 双向可查；parent 等待 child 结构化 terminal/result。 |

## 16. Run Journal

### 16.1 存储与事件

建议逻辑路径：
    /config/tivoo/control-center/workflows/runs-YYYY-MM-DD.jsonl

V1 事件：

| event_type | 必需内容 |
|---|---|
| run_started | run/workflow/revision/name snapshot/trigger/request/definition hash/started_at |
| step_completed | step_id/type/started_at/finished_at/status/result summary/verification |
| step_failed | step_id/type/started_at/finished_at/error/partial output |
| run_terminal | final status/result_summary/output_values/error/finished_at |
| trigger_missed | workflow/revision/scheduled_at/reason=restart_window_expired或busy |
| announcement_linked | run_id/voice_event_id/requested policy |

不要求每个 step_started 单独落盘；step terminal event 自带 started_at，减少低价值写入。

### 16.2 RunJournalEventV1 公共字段

    schema_version = 1
    event_id
    event_type
    occurred_at
    run_id nullable only for trigger_missed
    workflow_id nullable only for ephemeral run
    workflow_revision nullable only for ephemeral run
    ephemeral_definition_id nullable；ephemeral run 时必填
    parent_run_id nullable
    step_id nullable
    payload

### 16.3 运行记录合同

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C123 | append-only | edit workflow 不回写旧 run 文件；删除 workflow 不删历史。 | HARD BOUNDARY |
| AW-C124 | 每行独立解析 | 单个损坏/截断尾行跳过并 warning，不毒死整日历史。 | DECIDED |
| AW-C125 | Journal IO fail-open 但必须显式 degraded | run 可继续；workflow runtime health 标 audit_degraded，技术日志记录；不能声称审计完整。 | HARD BOUNDARY |
| AW-C126 | output 有界且脱敏 | RunSummary 默认只保需要展示/后续变量的结构化 output；secret/token/header 不写入。 | HARD BOUNDARY |
| AW-C127 | 原始 workflow snapshot 不全量复制每个 event | run_started 保存必要 name/trigger/definition hash，详细 revision 从 Registry history/trace/code asset 引用；旧历史不得依赖当前 friendly name。 | DECIDED |
| AW-C128 | 重启发现无 terminal 的 run | 启动恢复追加 interrupted terminal，reason=ha_restart；不从中间 step 继续 Script。 | HARD BOUNDARY |

### 16.4 RunSummaryV1

Control Center 默认列表读取聚合结果：

    run_id
    workflow_id
    workflow_revision
    workflow_name_snapshot
    parent_run_id
    trigger_type
    trigger_source
    scheduled_at
    started_at
    finished_at
    status
    duration_ms
    step_count
    completed_count
    result_summary
    output_values
    error
    announcement_status
    voice_event_id

Run detail 才读取 step facts。

### 16.5 保留与容量

| 项 | V1 默认 |
|---|---|
| 本地日保留 | 当前日 + 前 29 个本地日 |
| runs 总软上限 | 64 MiB |
| 清理方式 | 最多每日一次惰性清理，先删最旧整日文件 |
| 内存最近 RunSummary | 500 |
| 默认查询页 | 50 |
| 单次最大页 | 100 |

若 30 日尚未到但超过 64 MiB，允许按最旧整日文件先清理；当前 workflow Registry 永不因此清理。

## 17. Manual/Ephemeral execution

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C129 | 临时 read/tool task 不强制造永久 workflow | “查一次余额”可创建 ephemeral definition snapshot/task。 |
| AW-C130 | ephemeral 也必须写真实 run facts | workflow_id 可为空，使用 ephemeral_definition_id + task_session_id，绝不能只留下 Qwen 文本。 |
| AW-C131 | ephemeral capability 仍受 Catalog/Executor/credential 合同 | 不能因为“不保存”绕过 binding 和 secret 边界。 |
| AW-C132 | 临时任务不出现在 workflow list | 只出现在相关 turn/recent run/interaction link；除非用户明确“保存为工作流”。 |

### 17.1 Run request 幂等性

手动/ephemeral run 的 idempotency 不复用 Registry mutation receipt，因为 run_id 属于 Run Journal/Runner 事实域。Runner 维护有界 `recent_run_request_index`：

- key=`request_id`，value 至少包含 operation、workflow_id/ephemeral_definition_id、payload_hash、run_id、created_at；
- active run 与最近 24 小时 `run_started` 均可用于命中；内存索引上限 2048，超过按最旧淘汰；
- 同 request_id + 相同 operation/target/payload_hash 的 transport retry 返回原 run_id，不再 admission 第二次；
- 同 request_id 对应不同 payload 返回 `idempotency_conflict`；
- HA restart 后从最近 24 小时 Run Journal 的 `run_started` 重建索引，因此客户端超时重连不会因为进程重启重复执行同一次手动副作用；
- trigger 自动触发不使用客户端 request_id，而以 registration_id + scheduled occurrence identity 做单次 admission 去重。

## 18. Workflow Draft Session 与前台交互状态机

### 18.1 DraftRecordV1

| 字段 | 类型/约束 | 语义 |
|---|---|---|
| draft_id | UUID | 草稿身份 |
| task_session_id | UUID | 一次用户工作任务身份 |
| source_turn_id | string/null | 起始语音 turn |
| origin_endpoint_id | string/null | 需要回问时的原始端点 |
| status | editing / awaiting_user / validating / ready / committed / paused / discarded / failed | 草稿状态 |
| base_workflow_id | string/null | revise 时必填 |
| base_revision | int/null | revise 时必填 |
| current_candidate | WorkflowCandidateV1/null | 当前草稿 |
| pending_selection | PendingSelectionV1/null | 后端权威候选集 |
| pending_confirmation | PendingConfirmationV1/null | 确认状态 |
| reasoning_trace_ids | string[] | 每轮 Deep Reasoner 调用 |
| workspace_id | string/null | Builder workspace 关联 |
| created_at / updated_at | UTC | 时间 |
| expires_at | UTC | 草稿恢复期限 |

### 18.2 Draft 生命周期与 TTL

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C133 | active draft 可跨模型 session | 正确性只依赖 Draft Store，不依赖 Qwen/Reasoner provider history。 | HARD BOUNDARY |
| AW-C134 | editing/awaiting_user 空闲 10 分钟后释放 foreground | Draft 变 paused，不自动丢弃。 | POLICY DEFAULT |
| AW-C135 | paused draft 可恢复 24 小时 | 24 小时内明确点名/唯一 resume 可继续；之后自动 discarded。 | POLICY DEFAULT |
| AW-C136 | pending selection/confirmation 2 分钟过期 | 过期后必须重新查询权威对象，不接受迟到“第一个/确认”。 | POLICY DEFAULT |
| AW-C137 | committed/discarded/failed draft 最多保留 7 天轻量 metadata | 详细过程以 Reasoning Trace 为准；不长期保存重复 candidate 大对象。 | POLICY DEFAULT |
| AW-C138 | 重启 active → paused | HA 重启不自动提交、不自动继续 provider call；旧 pending selection/confirmation 清空失效。 | HARD BOUNDARY |

### 18.2.1 Draft request 幂等性

Draft Store 维护独立的有界 `recent_draft_request_receipts`，避免 Control Center/Voice transport retry 重复创建 Deep Reasoner 任务：

- key=`request_id`，value 至少保存 operation、base_workflow_id/base_revision、input_hash、task_session_id、draft_id、created_at；
- 最多保留 512 条且 24 小时；terminal Draft 仍在此窗口内可返回同一 identity；
- 同 request_id + 相同 operation/base/input_hash 的重试返回原 task_session_id + draft_id，不再次启动 reasoning；
- 同 request_id 对应不同输入返回 `idempotency_conflict`；
- receipt 与 Draft metadata 一起持久化，HA restart 后仍能识别一次已受理但客户端未收到 response 的 create/revise；
- provider 内部 tool retry 不使用该 receipt 作为工具级幂等机制，仍由各 Tool/Connector 自己的合同负责。

### 18.3 ForegroundTaskState

每个 EndpointRegistry endpoint 最多一个 foreground_task_session_id。

| 事件 | 结果 |
|---|---|
| 新明确 workflow create/revise | 新 task 成为该 endpoint foreground |
| 旧后台 reasoning 尚在跑 | 可继续后台，但不再消费省略式短句 |
| clarification/selection/confirmation 发出 | 对应 task 强制成为 origin endpoint foreground |
| 用户回答完成且无需继续问 | foreground 保持到 candidate commit/terminal，再释放 |
| 用户说取消 | 只取消当前 foreground draft/interaction，不猜其他 draft |
| foreground 超时 | 释放绑定，draft paused |
| 明确点名 workflow/draft | 可重新绑定对应 task 为 foreground |

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C139 | 无 foreground 不解析省略式续聊 | “改成十点”“第二个”“取消”不得自动绑定最近 draft。 |
| AW-C140 | 多 endpoint foreground 独立 | 每端点各自一个；不能让卧室端点回答客厅端点 pending selection。 |
| AW-C141 | pending interaction 回 origin | origin endpoint unavailable 时保留 awaiting_user，并记录 VoiceEvent undeliverable；不静默改投别的端点。 |
| AW-C142 | 后台 draft 数量可多于 1 | 不把 Deep Reasoner 全局串行化；只限制语音省略式交互归属。 |

## 19. CandidateResolver、0/1/N 与确认协议

### 19.1 PendingSelectionV1

    selection_id
    purpose
    candidate_set_revision
    candidates[]:
      presentation_id
      stable_ref
      workflow_id/capability_id
      revision
      display_summary
    created_at
    expires_at

模型/Qwen只看 presentation_id + display_summary；stable_ref 映射由后端保存。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C143 | 0 候选不自动新建替代对象 | revise/delete/search 目标不存在时明确 no_match。 |
| AW-C144 | 1 候选可直接绑定 revise | 删除除外；删除唯一候选仍必须确认。 |
| AW-C145 | N>1 必须用户选择 | Deep Reasoner/Qwen/排序算法都无最终选择权。 |
| AW-C146 | “第一个”只映射当前 pending set | 后端按 presentation_id 顺序映射，不重新搜索。 |
| AW-C147 | candidate set 变化不静默替换 | pending 过期或 revision 变化后重新展示。 |

### 19.2 PendingConfirmationV1

    confirmation_id
    operation
    workflow_id
    expected_revision
    candidate_snapshot_summary
    side_effect_class
    created_at
    expires_at

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C148 | 语音 delete 永远二次确认 | 即使唯一候选也先复述名称、trigger 摘要、关键动作。 |
| AW-C149 | confirm 后再次 revision revalidate | 旧确认不能删除/修改新 revision。 |
| AW-C150 | confirmation token 单次消费 | 成功/失败/过期后不能重复触发 mutation。 |
| AW-C151 | destructive/external-write candidate 可要求确认 | Capability policy side_effect_class=destructive 或明确 external write 时，create/revise commit 也可进入 confirmation。 |
| AW-C152 | reversible/read-only 默认不额外确认 | 避免普通开灯/查余额工作流每次机械多问一轮。 |

## 20. Interaction Link Index

Interaction Link 只保存引用，不保存 workflow/run 状态副本。

| 字段 | 语义 |
|---|---|
| turn_id | 用户 turn |
| task_session_id | 工作任务 |
| draft_id | 可空 |
| workflow_id / revision | commit 后可填 |
| run_ids | 相关 run |
| operation | create / revise / delete / run / read |
| endpoint_id | 来源 |
| created_at | 时间 |

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C153 | “刚刚/最近”先查 link 再读权威状态 | Link 只定位对象；最终状态重新读 Registry/Run Journal。 |
| AW-C154 | 多个同等候选不按最近时间硬猜 | 转 pending selection。 |
| AW-C155 | Link Index 可重建 | 持久化可用轻量 JSONL/Store；丢失时可从 mutation metadata、Draft、Run links 恢复部分索引。 |
| AW-C156 | Link Index 不阻塞 workflow runtime | 写入失败只降低指代体验，不改变 Registry/run 业务结果。 |
| AW-C157 | V1 引用窗口 24 小时 | “刚刚/最近”默认只在同 endpoint 最近 24 小时 link 内解析，用户明确名称则走普通 Registry search。 |

## 21. Conversation Router

### 21.1 路由枚举

    LOCAL
    WORKFLOW_READ
    FAST
    WORKFLOW_REASONING
    COMPLEX_REASONING

### 21.2 决策优先级

| 优先级 | 规则 |
|---|---|
| 1 | 存在当前 endpoint pending selection/confirmation/awaiting_user 时，先按 foreground 状态机解释回答 |
| 2 | 已有 HA/MPD 确定性 local intent 明确命中 → LOCAL |
| 3 | 明确查询 workflow/list/run/recent/“刚刚完成了吗” → WORKFLOW_READ |
| 4 | 明确创建 workflow、持久化定时/条件任务、自然语言修改 workflow、需要 capability_build → WORKFLOW_REASONING |
| 5 | 明确非 workflow 深度分析/架构/编程分析 → COMPLEX_REASONING |
| 6 | 其它普通聊天/问答 → FAST |

### 21.3 ComplexityFeatureV1

Router 对剩余模糊请求可记录以下 bool/int 特征，不把长文本当主要指标：

    persistent_intent
    workflow_reference
    action_count
    condition_count
    has_wait_or_timeout
    capability_domain_count
    external_connector_needed
    code_generation_needed
    explicit_deep_reasoning
    active_task_state

V1 不引入额外 routing LLM，也不要求一个复杂数学模型。硬规则已经足够决定绝大多数路径；feature 仅用于可解释的边界判断与后续日志分析。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C158 | natural-language workflow create 永远不进 Qwen 先规划 | Router 直接 WORKFLOW_REASONING。 |
| AW-C159 | committed workflow 的自然语言结构修改不由 Qwen 生成 patch | 进入 WORKFLOW_REASONING；Control Center direct field patch 例外。 |
| AW-C160 | enable/disable/delete/run 可走确定性 workflow admin path | 不需要 Deep Reasoner；删除仍执行 CandidateResolver + confirmation。 |
| AW-C161 | WORKFLOW_READ 不调用 Deep Reasoner | Python 直接读 WorkflowReadService 后把 facts 给 Qwen 表达。 |
| AW-C162 | Router 记录 route、features、duration_ms | 供 Control Center/误路由分析；不写 PCM 热路径。 |
| AW-C163 | Qwen handoff 只做误路由兜底 | handoff_workflow_request 不能直接附带 IR/candidate mutation。 |

## 22. WorkflowReadService 与 Qwen read-only tools

### 22.1 逻辑工具 schema

| Tool | 输入 | 输出上限/语义 |
|---|---|---|
| workflow_search | query 1..300, limit 1..10 | candidate summaries + stable opaque refs |
| workflow_get | workflow_id | 当前 committed summary/detail；不存在明确 not_found |
| workflow_list | enabled?, runtime_status?, limit 1..50 | bounded summary list |
| workflow_recent_runs | workflow_id?, status?, limit 1..20 | RunSummary |
| workflow_run_get | run_id | 单个 run detail + bounded step facts |
| workflow_recent_voice_links | limit 1..10 | 当前 endpoint 相关 link summaries，不返回另一 endpoint 私有 pending state |

### 22.2 Qwen 边界

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C164 | Qwen read tool 无 mutation | schema 中不存在 expected_revision/create/delete/update/enable 参数。 |
| AW-C165 | search 结果不是授权选择 | 多候选时 Qwen只能复述并触发后端 selection flow。 |
| AW-C166 | 工具输出有界 | 单次结构化 tool result 序列化后目标不超过 32 KiB；超出分页/裁剪，不返回完整 Journal/IR 大对象。 |
| AW-C167 | 事实缺失明确 unknown | Qwen 不得用 memory 补 next_run/status/result。 |
| AW-C168 | read service 读当前全局 runtime | 不依赖某个 ConfigEntry 的 control_center first-entry。 |

### 22.3 handoff/delegate

handoff_workflow_request 输入：
    original_user_text
    reason
    source_turn_id

delegate_reasoning 输入：
    original_user_text
    reason
    source_turn_id

两者均只创建 Orchestrator task/request，不携带 Registry mutation 权限。

## 23. Deep Reasoning Gateway

### 23.1 mode

    workflow_create
    workflow_revise
    capability_build
    complex_analysis

### 23.2 ReasoningRequestV1

| 字段 | 必需条件 |
|---|---|
| schema_version=1 | always |
| request_id / turn_id / task_session_id | always；turn_id 可为 Control Center 非语音来源时 null |
| mode | always |
| latest_user_text | always |
| draft_id / current_draft_snapshot | 有 draft 时 |
| base_workflow_id / base_revision | revise committed workflow 时 |
| authoritative_context_refs | 后端已读取的 Registry/Journal/Catalog refs |
| tool_allowlist | 本轮 Tool Broker 允许项 |
| skill_refs | Skill Resolver 实际选中的已资格 skill |
| user_context_facts | 可选且仅来自 qualified bridge |
| output_schema_version | V1 固定 1 |
| policy | side effect / confirmation / max step constraints |

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C169 | Gateway provider-agnostic | provider 可更换 OpenAI-compatible 模型，不改变上层 ReasoningRequest/Result 合同。 |
| AW-C170 | provider session 仅优化 | session/cache 丢失不影响 draft 正确性；每轮请求可从后端重建。 |
| AW-C171 | 模型只看必要 context | 不把整个 HA schema、所有 run history、所有用户记忆一次塞入。 |
| AW-C172 | tool allowlist 后端强制 | 模型请求未授权工具时 Tool Broker 拒绝，不能只靠 prompt。 |
| AW-C173 | 最终输出必须结构化 | 后端不从自由文本猜 create/update/delete 动作。 |

### 23.3 ReasoningResultV1

    schema_version
    status = ready | needs_user_input | needs_user_selection | blocked | failed
    mode
    draft
    patch
    code_assets
    selection_request
    required_inputs
    validation_requests
    result_summary

互斥规则：

| mode/status | 允许主要 payload |
|---|---|
| workflow_create + ready | draft 必填；patch/code_assets 为空，除非明确包含已完成 capability_build 子结果引用 |
| workflow_revise + ready | patch 必填；不得返回“全新另一个 workflow”替代 patch |
| capability_build + ready | code_assets 至少 1 个 candidate artifact；不得直接注册发布 |
| complex_analysis + ready | result_summary/structured analysis；draft/patch/code_assets 为空 |
| needs_user_input | required_inputs 非空 |
| needs_user_selection | selection_request 引用后端 broker-issued candidate set；模型不能自造 stable_ref |
| blocked | 缺失 capability/credential/qualification 等 machine-readable reason |
| failed | stable error category + bounded summary |

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C174 | draft/patch/code_assets 不允许靠 markdown code fence解析 | provider structured output 或严格 JSON schema。 |
| AW-C175 | result_summary 不是执行事实 | 仅供 Control Center/trace；commit/run 成功仍要 read-back。 |
| AW-C176 | candidate refs 必须来自工具结果 | 模型不能凭名字伪造 entity_id/service/connector ID。 |
| AW-C177 | tool failure 不补造值 | 必须 blocked/failed/needs_input。 |
| AW-C178 | voice_payload 不由 Reasoner决定最终事实 | Orchestrator根据 commit/run/read-back 生成。 |

## 24. Reasoning Tool Broker

### 24.1 Canonical Builder Tool IDs

候选逻辑工具固定命名：

    skill_list
    skill_read
    workspace_read
    workspace_write
    workspace_patch
    workspace_exec
    workspace_test
    workspace_git_status
    workspace_git_diff
    workspace_git_commit
    workflow_search
    workflow_get
    workflow_runs
    capability_search
    capability_get_schema
    ha_entity_search
    ha_service_schema
    connector_schema
    credential_availability
    docs_search
    docs_read
    validation_run

实际 Tool Broker 只有 Builder Capability Manifest 中 verified/degraded 且当前 mode 允许的项才可出现在 allowlist。

### 24.2 mode allowlist

| mode | 允许类别 | 明确禁止 |
|---|---|---|
| workflow_create | skill read、workspace read/write/patch、workflow/capability/HA/connector/docs read、validation | Registry mutation、任意 host shell、capability publish |
| workflow_revise | workflow_create + exact base workflow/revision read | 修改其它 workflow、Registry mutation |
| capability_build | 上述 + workspace exec/test/git、依赖构建工具 | host Docker socket、真实 secret、直接 publish/Registry mutation |
| complex_analysis | read-only workflow/capability/docs/必要日志 | workspace write/exec 默认关闭，任何 workflow/code mutation |

systematic_debugging 子流程只对目标 code asset workspace 增加测试/日志权限，不自动扩大其他目录。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C179 | Builder Tool ≠ Runtime Capability | workspace_exec 等绝不能写进 Workflow IR。 |
| AW-C180 | Tool result 先脱敏再回模型/trace | Credential Broker secret、Authorization header、token/file secret 必须在 broker 边界被排除。 |
| AW-C181 | Tool schema 带版本/资格 | 模型看到的 schema 与 Builder Manifest record 可追溯。 |
| AW-C182 | capability_search 先于新代码 | capability_build 前必须有“现有 capability 不满足”的权威 evidence。 |

## 25. Builder Capability Manifest 与 Workflow Builder Container

### 25.1 BuilderCapabilityManifestV1

| 字段 | 语义 |
|---|---|
| manifest_version | manifest schema 版本 |
| environment_id | 当前 Builder 环境身份 |
| builder_image | 实际 image 名称/digest；未探测不得伪造 |
| provider/model capabilities | tool calling、structured output、context 等真实资格结果 |
| workspace_root | 实际受控 task workspace 根 |
| tool_records | shell/python/git/test/network/docs/workflow 等工具资格 |
| skill_records | Skill Qualification 结果 |
| generated_at | 时间 |
| environment_fingerprint | image/tool/provider/skill 关键版本指纹 |

每个 ToolRecord 至少：
    capability_id
    status = verified/degraded/unverified/unavailable
    version
    input_schema/output_schema
    limitations
    evidence_refs
    validated_at

### 25.2 Builder ready gate

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C183 | Builder ready 不能只因容器 Up | 至少 using-superpowers、workspace read/write、必要 discovery/validation tool、provider structured output/tool calling 通过资格。 |
| AW-C184 | 未资格的候选工具不发给模型 | 文档写了 Python/git/pytest 不等于真实可用。 |
| AW-C185 | Manifest 是构建阶段能力权威 | Tool Broker/Skill Resolver 只从 Manifest 派生，不在 prompt 里维护第二份手工清单。 |
| AW-C186 | 环境指纹变化只失效受影响项 | image/provider/tool/skill 变更后重新 qualification；不要求每次用户请求重复 probe。 |

### 25.3 Builder Container 隔离

V1 采用一个常驻低开销 Builder Container + 每个 task_session 独立 workspace。

逻辑目录：
    /workspace/<task_session_id>/
      request.json
      current-draft.json
      plan/
      src/
      tests/
      artifacts/
      logs/
    /skills/      read-only
    /templates/   read-only

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C187 | Builder 与 Runner 分离 | Builder shell/venv 不是生产 runtime executor。 | HARD BOUNDARY |
| AW-C188 | 每 task workspace 隔离 | 不允许普通任务写另一个 task_session 目录。 | HARD BOUNDARY |
| AW-C189 | /skills 与 /templates 只读 | 模型不能在普通 capability_build 中修改已资格 skill。 | HARD BOUNDARY |
| AW-C190 | 不挂 Docker socket | 不直接控制宿主容器/HA。 | HARD BOUNDARY |
| AW-C191 | 不挂整个 HA /config 可写 | 只通过 Tool Broker/发布接口访问需要的权威对象。 | HARD BOUNDARY |
| AW-C192 | secret 不作为普通 env | API token/credential file 不进入 Builder environment。 | HARD BOUNDARY |
| AW-C193 | workspace 可重建 | HA/Builder 重启后从 Draft + published artifacts 重新 materialize；正确性不依赖未发布临时文件。 | HARD BOUNDARY |
| AW-C194 | terminal workspace TTL 24h | committed/discarded/failed 后 24h 可用于诊断，之后惰性删除；长期证据已进入 Trace/Code Asset Store。 | POLICY DEFAULT |

### 25.4 资源数值不得靠本文猜测

CPU、memory、pids、网络模式、package cache、实际 image digest 必须由“真实环境资格基线”测得后写入 Builder Manifest。生产 ready gate 要求这些字段是具体值；本矩阵不在未连接真实 NAS/Builder 的情况下凭经验填一个数字。

网络默认策略合同：
- workflow_create/revise：无任意公网 shell 网络；外部事实通过 Broker/connector/docs tool。
- capability_build：只有 Manifest verified 的构建网络策略；新 code asset 声明 network domains 后再由 validator 审核。
- code asset runtime 与 Builder 网络是两套 policy。

## 26. Skill Resolver / Superpowers 合同

### 26.1 SkillQualificationRecordV1

    skill_ref
    uri/version
    status
    loader_verified
    simulation_verified
    compatible_modes
    limitations
    evidence_refs
    validated_at

### 26.2 基础规则

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C195 | using-superpowers 是 Builder 基础门禁 | 未资格通过时 Deep Reasoner Builder status != ready。 |
| AW-C196 | skill 名称存在不等于可用 | 必须能被实际 Skill Loader 读取，并通过最小模拟任务。 |
| AW-C197 | 每轮记录真实 skill_refs | Reasoning Trace 保存 URI/version/status/selection_reason。 |
| AW-C198 | skill 不改变系统权限 | brainstorming/writing-plans/executing-plans 等都不能越过 Tool Broker/CommandService/用户确认。 |
| AW-C199 | 不为简单确定修改制造多轮 | 用户意图已经明确时 brainstorming 可按资格后的简化流程执行，不机械追问。 |

### 26.3 mode → 候选 Superpowers

| 场景 | 最低候选流程 |
|---|---|
| workflow_create | using-superpowers → brainstorming → verification-before-completion |
| workflow_revise | using-superpowers → brainstorming（明确微改可简化）→ verification-before-completion |
| capability_build 非微小新行为 | using-superpowers → brainstorming → writing-plans → test-driven-development → executing-plans → verification-before-completion |
| capability_build 明显长期复用/非微小 | 上述 + requesting-code-review |
| 测试失败/未知行为 | systematic-debugging |
| reviewer 反馈 | receiving-code-review |
| 实际修改现有 Git repo 且需要隔离 | using-git-worktrees |
| 结束真实 feature branch | finishing-a-development-branch |
| 创建/修改 skill 本身 | writing-skills |

dispatching-parallel-agents / subagent-driven-development 只有 provider/runtime 真实支持独立子代理并完成资格验证后才可选，不作为 V1 ready 前置。

### 26.4 verification-before-completion 的系统解释

Deep Reasoner 的“verification passed”只表示 candidate/code asset 满足本轮验证证据，绝不等于：
- Registry 已 durable commit；
- scheduler 已成功 registered；
- workflow run 已成功；
- announcement 已播放。

这些终态仍分别由 CommandService read-back、Scheduler、Run Journal、Voice Event Journal 证明。

## 27. Code Asset / Capability Build

### 27.1 CodeAssetManifestV1

| 字段 | 语义 |
|---|---|
| code_asset_id | 稳定 UUID |
| revision | 从 1 开始 |
| name/description | 可读信息 |
| entrypoint | 受控 runner entry |
| input_schema / output_schema | 结构化 schema |
| dependencies | 锁定声明 |
| network_domains | 允许域名集合；默认空 |
| credential_refs | 仅逻辑引用；普通 code asset 默认空 |
| side_effect_class | 风险类别 |
| timeout_seconds | 1..300，默认 30 |
| artifact_hash | 发布产物 hash |
| verification_status | verified / degraded / unverified / failed |
| evidence_refs | tests/probe/review |
| created_at | 时间 |

### 27.2 Capability build 生命周期

1. capability_search 证明没有可复用能力。
2. Reasoner 生成 candidate source + manifest + tests。
3. Builder workspace syntax/import/schema test。
4. 可无副作用 probe 时做最小 probe。
5. verification-before-completion。
6. 非微小长期能力按 policy code review。
7. 产物提交给受信任 Capability Publisher。
8. Publisher 独立校验 manifest/artifact hash/policy。
9. 发布 code_asset_id@revision。
10. Runtime Binding Catalog 刷新后 workflow 才可引用。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C200 | Reasoner 无 publish 权限 | ready code asset 仍只是 candidate artifact。 |
| AW-C201 | 旧 revision 保留 | 更新 code asset 不重绑旧 workflow；显式升级才更新 binding。 |
| AW-C202 | 依赖不污染 Builder 全局 Python | 每 asset 使用自己的构建/运行依赖环境或封装产物。 |
| AW-C203 | 无法在线验证明确 unverified/degraded | 不用假结果凑 verified。 |
| AW-C204 | 带 secret 网络调用优先 connector | 普通 code asset 不直接获取 credential secret；认证请求走 Connector Executor。 |
| AW-C205 | 纯计算 asset 默认无网络 | network_domains 为空即 runner 禁止网络。 |
| AW-C206 | code asset stdout/stderr 脱敏且有界 | 不作为 secret 通道；详细错误进入 run/trace 前 redaction。 |

## 28. Connector Executor / Credential Broker

### 28.1 ConnectorOperationV1

    connector_id
    operation
    revision
    input_schema
    output_schema
    allowed_hosts
    allowed_methods
    credential_ref
    side_effect_class
    verification_spec
    timeout_seconds
    status

### 28.2 Secret 边界

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C207 | Secret 只在受信任 request boundary 注入 | Deep Reasoner、Builder workspace、Workflow IR、Run Journal、普通 code asset 都看不到真实值。 |
| AW-C208 | credential_availability 只暴露 ready/missing | capability discovery 不返回 token 长度、文件名、header。 |
| AW-C209 | 新 connector adapter 也不能自动获 secret | 必须先注册 operation/host/method/credential binding，再由 Executor 在 runtime 注入。 |
| AW-C210 | 返回值按 output schema 裁剪 | 原始 HTTP headers/body 中潜在 secret 不直接进入 Runner/Trace。 |
| AW-C211 | 缺 credential 不伪造结果 | workflow degraded/blocked_missing_credential；用户授权后 revalidate。 |
| AW-C212 | 模型 API key 与业务 credential 分离 | Qwen/Reasoning provider token 不自动代表 aliyun_billing 等业务账户权限。 |

## 29. User Context Bridge

user_context_readonly_bridge 是可选资格能力，不是首版正确性依赖。

### 29.1 返回 schema

    available
    facts[]:
      key
      value
      source
      observed_at
    unavailable_reason

只有资格 manifest 明确允许的 fact key 才可返回。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C213 | Bridge 不通过额外 Qwen 生成“回忆” | 必须读取真实结构化只读接口；无接口即 unavailable。 |
| AW-C214 | Bridge 只读 | Deep Reasoner 不能写 Qwen memory/user profile。 |
| AW-C215 | 最小事实原则 | 只给当前 workflow 需要的事实，不复制整套人格 prompt/history。 |
| AW-C216 | unavailable 不阻塞普通工作流 | 需要该事实时向用户问；不猜。 |

## 30. Reasoning Trace Store

### 30.1 TraceRecordV1

| 字段 | 语义 |
|---|---|
| trace_id | 身份 |
| request_id / turn_id / task_session_id / draft_id | 关联 |
| workflow_id / base_revision / committed_revision | 有则记录 |
| mode | Reasoner mode |
| provider / model | 实际 provider |
| skill_refs | 实际加载结果 |
| tool_calls | name/args_ref/timing/status |
| tool_results | 脱敏后的实际结果 |
| provider_output | API 可见文本/reasoning summary/content |
| structured_result | ReasoningResultV1 |
| validator_result | 实际 validator |
| started_at / finished_at / duration_ms | 时间 |
| status | running / completed / blocked / failed / interrupted |
| error | 有界错误 |

不存在/API 不暴露的 hidden chain-of-thought 不记录、不虚构。

### 30.2 Trace 合同

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C217 | provider-visible 内容完整保存 | 语音只说摘要不影响 trace 详细度；大对象可外置 artifact 并以 hash/ref 关联，但不可静默丢失。 |
| AW-C218 | secret redaction 在持久化前 | 已知 credential/token/header 不得先落盘后再 UI 隐藏。 |
| AW-C219 | tool call/result 一一关联 | 每个 tool_call_id 有 status/timing/result/error；不能只有模型总结。 |
| AW-C220 | restart 缺 terminal → interrupted | 不把半次 reasoning 标 completed。 |
| AW-C221 | Trace 不是 Run Journal | 规划成功不等于 workflow 实际运行成功。 |

### 30.3 Trace 保留

- 30 个本地日。
- 总软上限 128 MiB。
- 最多每日一次惰性清理，先删最旧整日文件/artifact group。
- 列表只返回摘要；detail 按 trace_id 懒加载。
- committed workflow 的变更列表只保存 trace 引用，不复制 provider payload。

## 31. EndpointRegistry

### 31.1 EndpointRecordV1

    endpoint_id = Tivoo ConfigEntry entry_id
    available
    qwen_ready
    output_owner_state = idle / conversational / announcement / unavailable
    last_active_at
    registered_at
    display_name

EndpointRegistry 只保存当前运行时对象映射；workflow 定义只存 endpoint policy，不存 endpoint Python 对象。

### 31.2 目标解析

| policy | 规则 |
|---|---|
| origin | 必须使用 task_session 记录的 origin_endpoint_id；不可用则 undeliverable |
| default | 优先显式 default endpoint；否则最近 15 分钟有 user activity 且 available 的 endpoint；仍无则若只有一个 available endpoint 用它；否则 undeliverable |

V1 暂不提供“固定绑定某个设备”的 workflow output policy。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C222 | endpoint 不影响 workflow 执行业务结果 | 无可播报端点只影响 announcement status。 |
| AW-C223 | 任意 entry reload 不删除全局 workflow | EndpointRegistry 只更新该 endpoint availability。 |
| AW-C224 | origin interaction 不跨设备猜用户 | origin 不可用时保留 awaiting_user/failed voice event。 |
| AW-C225 | default fallback 决策可观察 | Voice Event 记录最终 endpoint_id 或 undeliverable reason。 |

## 32. AnnouncementService

### 32.1 AnnouncementRequestV1

    voice_event_id
    event_type = progress | clarification | confirmation | completion | failure | workflow_run_notification
    source_turn_id/task_session_id/draft_id
    workflow_id/revision/run_id
    endpoint_policy
    origin_endpoint_id
    speech_facts
    requested_text
    mode = natural | verbatim
    followup_required
    priority

### 32.2 单一队列与 owner arbitration

优先级从高到低：
1. clarification / confirmation
2. progress（当前用户刚发起的工作）
3. completion / failure（当前用户任务）
4. background workflow_run_notification

普通正在进行的 conversational Qwen owner 不被 AnnouncementService 抢占；公告等 owner retire 后再播放。相同 priority FIFO。

V1 queue 最大 64；满时新的请求直接记录 failed:queue_full，不做复杂驱逐算法，不静默丢弃。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C226 | 所有 system speech 只走 AnnouncementService | Draft/Runner/Scheduler 不直接向 S3 写 PCM。 |
| AW-C227 | progress 与 deep reasoning 可并行启动 | reasoning 不必等“正在处理”音频完成，但最终通知在同 task 的 progress 之后排队。 |
| AW-C228 | Qwen single-owner 作为硬事实处理 | 当前 bridge 未支持并发 owner 时不得创建第二个 Qwen owner。 |
| AW-C229 | announcement_tool_disabled 未资格通过不得用于动作型 payload | 改用 deterministic TTS。 |
| AW-C230 | announcement_verbatim 未资格通过时精确信息走 deterministic TTS | 金额/名称/时间不得让 natural Qwen 擅自改写。 |
| AW-C231 | fallback 不改变业务事实 | provider=qwen 或 deterministic_tts 都只影响 Voice Event。 |
| AW-C232 | 普通 completion 不开启 follow-up | followup_required=false；clarification/confirmation 才可 true。 |

### 32.3 Voice compatibility qualification

必须独立验证：
- announcement_text_to_pcm
- announcement_tool_disabled
- announcement_verbatim
- announcement_owner_arbitration
- user_context_readonly_bridge

每项有 verified/degraded/unverified/unavailable；不能以“async_run_text 存在”推导其余四项。

## 33. Voice Event Journal

### 33.1 VoiceEventV1

    schema_version=1
    voice_event_id
    event_type
    source_turn_id/task_session_id/draft_id
    workflow_id/revision/run_id
    endpoint_id
    requested_text
    speech_facts
    provider
    mode
    requested_at
    playback_started_at
    playback_finished_at
    playback_id
    status = queued | playing | completed | failed | cancelled | interrupted
    error

### 33.2 Voice 事实合同

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C233 | queued 在送入音频链前记录 | 即时 progress 也必须有事实。 |
| AW-C234 | completed 只认真实 playback completion | 生成文本/HTTP EOF/Qwen final transcript 都不能冒充播放完成。 |
| AW-C235 | provider/mode 记录实际路径 | fallback 不伪装 qwen。 |
| AW-C236 | restart 中 playing/queued 无 terminal | 恢复为 interrupted；不能声称已经播过。 |
| AW-C237 | Run Journal 只保存 voice_event_id 链接 | 完整音频生命周期只在 Voice Event Journal。 |
| AW-C238 | 失败也必须留记录 | undeliverable/tool-disable qualification fail/queue_full/playback fail 均可见。 |

### 33.3 Voice Event 保留

- 30 个本地日。
- 总软上限 64 MiB。
- 默认列表 50，最大 100。
- 只在详情按需返回 requested_text/speech_facts；主工作流列表不加载。

## 34. Control Center WebSocket API

### 34.1 鉴权

现有 HA WebSocket 已提供登录态。V1 权限不重建 RBAC：

| 类型 | 权限合同 |
|---|---|
| 工作流 list/get/search/runs/run detail/trace/voice events | 已认证 HA 用户 |
| create/update/delete/enable/run/cancel/draft respond | connection.user 必须为 HA admin |
| credential secret | 任何 WebSocket 都不返回 |

如果当前 HA 版本 admin 判定 API 与预期不同，实现前通过资格探测冻结调用方式；权限语义不变。

### 34.2 Read commands

#### tivoo/control_center/workflows

输入：
    limit 默认 50，1..100
    before 可选 cursor
    search 可选 0..200
    enabled 可选 bool
    lifecycle 可选 active/completed/invalid
    runtime_status 可选 ready/degraded/unavailable/running

输出 WorkflowListItemV1[]。

#### WorkflowListItemV1

    workflow_id
    revision
    name
    enabled
    lifecycle
    runtime_status
    trigger_summary
    registration_status
    next_run_at
    next_run_reason
    active_run_count
    recent_run_summary
    missing_requirement_count
    updated_at

#### tivoo/control_center/workflow

输入 workflow_id。输出 WorkflowDetailV1：

    committed definition summary
    trigger structured values
    user-readable steps + binding refs
    output_policy
    runtime_status
    registration
    active_runs
    recent_runs <= 10
    missing_requirements
    latest mutation metadata
    trace refs
    voice event refs

默认不返回 code source、provider 大输出、secret。

#### tivoo/control_center/workflow_search

输入 query 1..300，limit 1..20。输出 CandidatePresentationV1[]；用于页面搜索，不拥有 mutation 选择权。

#### tivoo/control_center/workflow_runs

输入：
    workflow_id?
    status?
    trigger_source?
    since?
    before?
    search?
    limit 默认 50，最大 100

输出 RunSummaryV1[]。

#### tivoo/control_center/workflow_run_detail

输入 run_id。输出 RunSummary + ordered step facts + linked voice events IDs。

#### tivoo/control_center/workflow_drafts

输入 status?/limit 最大 50；输出 DraftSummary，不返回完整 provider trace。

#### tivoo/control_center/workflow_draft

输入 draft_id + action。

action=get：
    返回 DraftDetailV1。

action=respond：
    admin only；输入 response_text 或 presentation_id/confirmation bool，必须匹配当前 pending state。

action=cancel：
    admin only；只 discard 当前 draft，不删除 committed workflow。

action=resume：
    admin only；仅 paused 且未过期 draft，可重新成为当前页面 task；若 base revision 已变化先 conflict/重新 resolve。

#### tivoo/control_center/reasoning_trace

输入 trace_id。输出一个脱敏 TraceRecord detail；大 artifact 使用分页/ref，不塞进 workflow list。

#### tivoo/control_center/voice_events

输入 workflow_id?/run_id?/task_session_id?/status?/limit 1..100；输出 VoiceEvent summaries。

### 34.3 Mutation commands

#### tivoo/control_center/workflow_create

输入：
    request_id
    text 1..4000

语义：
- 创建 task_session + draft；
- 异步进入 WORKFLOW_REASONING；
- 立即返回 accepted + task_session_id + draft_id；
- 同 request_id 重试按 §18.2.1 返回原 draft identity，不启动第二个 reasoning；
- Deep Reasoner 返回 ready 后先做 validator；若没有 pending input/selection/confirmation 且 policy 不要求确认，Orchestrator 自动调用 WorkflowCommandService durable commit，不要求用户再点一次“保存”；
- 若需要用户输入/选择/确认，Draft 停在 awaiting_user，只有该 pending state 被合法消费后才继续；
- 最终 awaiting_user/failed/committed 由 subscribe 事件 + draft query 获取；短暂 ready/validating 只是过程状态，不等于已创建；
- 不接受浏览器提交 arbitrary Workflow IR。

#### tivoo/control_center/workflow_update

输入：
    request_id
    workflow_id
    expected_revision
    update_mode = direct | natural_language

direct：
    patch 仅允许 AW-C075 白名单；成功直接走 CommandService durable mutation。

natural_language：
    text 1..4000；
    创建 revise draft，base_workflow_id/revision 固定；
    返回 accepted draft identity；
    candidate ready + validation 通过且没有必须确认的 policy 时自动 commit；否则停在 awaiting_user；
    commit 前再次校验 base revision，变化则 conflict，不让 Reasoner patch 覆盖新 revision。

#### tivoo/control_center/workflow_copy

输入：
    request_id
    workflow_id
    expected_revision
    name 1..120

语义：
- 读取并固定源 workflow_id@expected_revision；revision 已变化则 conflict；
- 复制 trigger/steps/output_policy/capability bindings 到新的 workflow_id，revision=1；
- `enabled=false`，避免复制动作立即产生第二套调度；源 lifecycle=completed 时副本也保持 completed，其他正常定义为 active；
- 当前 executor/binding/credential 重新 validation，缺失项如实进入 missing_requirements；不得按友好名称自动换绑；
- 通过 WorkflowCommandService durable create，返回新对象的 committed revision/read-back；
- 不调用 Deep Reasoner，因为这是确定性的结构复制。

#### tivoo/control_center/workflow_delete

输入：
    request_id
    workflow_id
    expected_revision

Control Center UI 本身必须先显示确认界面；后端仍以 expected_revision 做最终保护。Voice delete 使用独立 pending confirmation state 后再调用同一个 CommandService。

#### tivoo/control_center/workflow_enable

输入：
    request_id
    workflow_id
    expected_revision
    enabled bool

返回 committed revision/snapshot + reconcile status。

#### tivoo/control_center/workflow_run

输入：
    request_id
    workflow_id

返回：
    run_id
    admitted
    workflow_revision
    status

同 request_id 的 transport retry 返回同一 run_id，不重复执行。

#### tivoo/control_center/workflow_run_cancel

输入：
    request_id
    run_id

返回 cancel_requested + 当前已知 run status；最终 terminal 仍从 Run Journal/read-back 获取。

### 34.4 Mutation success response

每次 Registry mutation 成功至少：

    workflow_id
    committed_revision
    committed_workflow
    runtime_reconcile_status
    runtime_status
    validation_warnings
    request_id

不得先给前端 success 再异步发现 persistence 失败。

### 34.5 Stable error codes

V1 至少冻结：

    not_loaded
    unauthorized
    invalid_request
    not_found
    conflict
    idempotency_conflict
    validation_failed
    workflow_disabled
    workflow_busy
    qualification_unavailable
    missing_credential
    runtime_unavailable
    draft_expired
    pending_state_mismatch
    internal_error

错误 message 可人类可读；前端逻辑只依赖 stable code，不解析英文/中文文本。

### 34.6 subscribe

tivoo/control_center/subscribe 继续使用 HA subscription lifecycle。新增事件：

    workflow_created
    workflow_updated
    workflow_deleted
    workflow_runtime_changed
    run_started
    run_updated
    run_finished
    draft_created
    draft_updated
    draft_committed
    draft_discarded
    reasoning_trace_started
    reasoning_trace_finished
    voice_event_queued
    voice_event_playing
    voice_event_completed
    voice_event_failed
    workflow_subsystem_status

事件 payload 只带必要 ID/revision/status；详细对象由客户端重新 query。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C239 | subscribe 不是事实恢复机制 | 断线重连必须全量 query 当前 Registry/runtime 与需要的 history。 |
| AW-C240 | mutation UI 不乐观提交 | 按钮可显示 pending，但 committed revision 只有 success response 后进入本地 view。 |
| AW-C241 | WebSocket 不返回 raw secret/code asset env | trace/detail 也先 redaction。 |
| AW-C242 | 大历史必须分页 | 不允许一次把 30 天 runs/traces/voice events 全部推浏览器。 |
| AW-C243 | workflow API 只接全局 runtime | 不从 first ConfigEntry 获取 workflow 事实。 |

## 35. Control Center UI 数据与交互合同

### 35.1 一级导航

    状态 | 日志 | 工作流 | Tivoo

“工作流”新增在现有单一 HA panel 内，不新建第二个 SPA/后端。

### 35.2 工作流列表

360–430 px 为主要验收宽度。默认每项最多三行主要信息：

1. name + 短状态 badge。
2. trigger_summary + next_run。
3. recent_run status + duration + revision。

顶部紧凑摘要：
    运行中数量 / 启用数量 / 停用数量 / 异常数量

列表数据只取 WorkflowListItemV1，禁止前端自行从 trigger 算“已成功调度”。

### 35.3 状态文案映射

| 后端事实 | UI |
|---|---|
| enabled + registered + validation ready | 运行 |
| active run exists | 执行中 |
| enabled=false | 停用 |
| lifecycle=completed | 已完成 |
| registration failed / binding missing / audit degraded | 异常/降级 |
| subsystem unavailable | 工作流不可用 |

next_run_at=null 时必须显示 next_run_reason 对应文案：
- manual → 手动触发
- event_driven → 等待事件
- completed → 已完成
- registration_failed → 未成功调度
- disabled → 已停用

不得统一显示“下次 —”掩盖异常。

### 35.4 工作流详情

固定分区：
- 摘要：enabled、lifecycle、runtime、revision、next run、最近 run、创建/更新时间。
- 触发器：自然语言摘要 + structured values。
- 步骤：序号、alias/type、friendly target + stable binding ref。
- 依赖：executor/binding/credential 状态。
- 运行：最近 runs。
- 深度处理：trace summaries，展开懒加载。
- 变更记录：revision/origin/base revision/trace/commit。
- 主动语音：Voice Event summaries。
- 管理：立即运行、启停、修改、复制、删除。

高级 IR 首版只读；不做完整 DAG editor。

### 35.5 新建/修改

新建默认自然语言输入。
生成中显示真实 Draft status，不伪造“已创建”。
awaiting_user 时显示后端问题/候选。
committed 后才跳入正式 WorkflowDetail。

修改：
- 高频字段 direct patch。
- steps/复杂条件自然语言 revise。
- conflict 时刷新当前 revision 并让用户重新确认，不后台自动 merge。

### 35.6 运行记录

工作流页内部 segmented control：
    工作流 | 运行记录

Run list 默认字段：
    time
    workflow_name_snapshot
    status
    duration
    trigger_source

点击再加载 step facts/voice links。

### 35.7 Reasoning/Voice audit

默认折叠、按需 query，防止手机页面被详细 trace 占满。
主列表绝不加载 provider output/tool results/code asset source。

## 36. Restart / Recovery 顺序

HA 全局 workflow runtime 启动顺序冻结：

1. 初始化 PersistenceAdapter。
2. load registry.json。
3. schema/migration 校验；失败则 subsystem unavailable，停止后续 trigger 恢复。
4. 加载 Runtime Executor Manifest，并根据 environment fingerprint 标记失效资格。
5. 刷新当前 Runtime Binding Catalog。
6. 加载/恢复 Run Journal 索引；run_started 无 terminal 的 run 追加 interrupted。
7. 加载 Draft metadata；非 terminal active draft → paused；清空 pending selection/confirmation/foreground。
8. 加载 Reasoning Trace；无 terminal active trace → interrupted。
9. 加载 Voice Event；queued/playing 无 terminal → interrupted。
10. 初始化 Interaction Link Index；必要时从 durable refs 重建。
11. 对 enabled workflow 逐个 revalidate + compile。
12. 为 ready workflow 注册 trigger；失败单独 degraded，不拖垮其他 workflow。
13. 初始化/刷新 EndpointRegistry；端点可以晚于 workflow runtime ready。
14. 计算真实 registration/next_run。
15. 发布 workflow_subsystem_status ready/degraded/unavailable。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C244 | Registry load 失败不执行旧 workflow | 不从 scheduler callback、memory cache、browser 恢复定义。 |
| AW-C245 | active Script 不跨 HA restart 恢复中间点 | 一律 interrupted。 |
| AW-C246 | draft 不自动提交 | restart 后必须用户明确继续。 |
| AW-C247 | pending confirmation 不跨 restart | 必须重新 resolve/reconfirm。 |
| AW-C248 | endpoint 不阻止后台执行 | 没有 Tivoo output endpoint 时 scheduler/runner 仍可运行，announcement failed/undeliverable。 |
| AW-C249 | 单个 workflow compile/register 失败不阻止其他 workflow | subsystem 可 degraded，但 healthy workflow 继续。 |

## 37. Schema migration

### 37.1 Registry migration

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C250 | migration 先完整读取旧 snapshot | 旧文件不可边读边原地改。 |
| AW-C251 | migration 产出新 snapshot 后完整 validate | 只有全部结构可接受才原子 replace。 |
| AW-C252 | migration 前保存单份 rollback copy | 同目录保存上一 schema snapshot，下一次成功正常 commit 后可惰性清理；不建立版本库。 |
| AW-C253 | 无法迁移对象不静默删除 | 保留 workflow_id 与原定义引用，标 invalid/给出 migration error。 |
| AW-C254 | migration 不改 workflow_id | 允许 schema_version 改，不借机重建身份。 |
| AW-C255 | Run Journal 不回写新 revision | 历史仍指向当时 workflow_revision。 |

### 37.2 Code asset / manifest

manifest schema 各自版本化；升级失败使对应 capability unavailable/degraded，不删除用户 workflow 定义。

## 38. Persistence 目录与文件边界

逻辑目录固定在：
    /config/tivoo/control-center/workflows/

至少包含：
    registry.json
    registry rollback file（仅 migration 需要）
    drafts store
    runs-YYYY-MM-DD.jsonl
    reasoning-YYYY-MM-DD.jsonl
    voice-events-YYYY-MM-DD.jsonl
    interaction links store/index
    capability/code asset metadata refs

这些是同一 HA integration 内的轻量数据文件，不代表引入数据库服务。

| ID | 合同 | 必须满足 |
|---|---|---|
| AW-C256 | 不写 repo 作为运行事实 | repo docs/tests 不是 Registry/Journal。 |
| AW-C257 | conversation TurnHistory 与 workflow store 分离 | 不把不同生命周期硬塞进现有 storage.py。 |
| AW-C258 | 清理低频 | retention 最多每日一次，不在每个 trigger/PCM chunk 扫目录。 |
| AW-C259 | secret 不落这些文件 | 只有 credential_ref。 |

## 39. 性能与故障隔离

| ID | 合同 | 必须满足 | 状态 |
|---|---|---|---|
| AW-C260 | S3 无常驻 workflow 计算 | 不新增 S3 scheduler/IR/model/轮询。 | HARD PERFORMANCE |
| AW-C261 | PCM/STT/audio.delta 热路径零 workflow IO | Registry/Run/Trace/UI 不在 PCM callback 写文件/大 JSON。 | HARD PERFORMANCE |
| AW-C262 | scheduler 事件驱动 | time/state/event callback；不做秒级全局 poll。 | HARD PERFORMANCE |
| AW-C263 | WORKFLOW_READ 本地读取 | 不额外调用 Deep Reasoner。 | HARD PERFORMANCE |
| AW-C264 | Binding discovery 按需/事件驱动 | 不每轮把整个 HA schema送模型。 | HARD PERFORMANCE |
| AW-C265 | Control Center history 分页 | runs/traces/voice/default list bounded。 | HARD PERFORMANCE |
| AW-C266 | workflow subsystem 失败不拖垮现有语音 | Registry/Runner/Reasoner init failure 只使 workflow unavailable；原 Tivoo local/Qwen 路径继续。 | HARD BOUNDARY |
| AW-C267 | Deep Reasoner down 不影响已有 workflow | create/complex revise 失败；Runner/Read path 继续。 | HARD BOUNDARY |
| AW-C268 | Announcement down 不改 run 终态 | VoiceEvent failed，业务结果保留。 | HARD BOUNDARY |
| AW-C269 | Run Journal down 不停止动作链 | audit_degraded + warning；不谎称历史完整。 | HARD BOUNDARY |
| AW-C270 | Connector down 按 step policy 失败 | 不用模型猜返回值。 | HARD BOUNDARY |

## 40. 资格验证权威产物与 Ready Gate

这是合同门禁，不是本次实施计划。后续实现前/实现过程中可以分批生成证据，但生产 ready 必须满足对应项。

### 40.1 必需权威清单

| 清单 | 权威内容 |
|---|---|
| Builder Capability Manifest | Deep Reasoner 构建阶段真实可用 tool/skill/provider/workspace |
| Runtime Executor Manifest | Runner 真正能执行哪些语义、取消与 postcondition |
| Runtime Binding Catalog | 当前真实 entity/service/connector/code asset/workflow binding |
| Voice/Context Qualification | Qwen text-to-PCM/tool-disable/verbatim/owner/context bridge |
| Qualification Evidence | 最小 probe/test 输出与版本指纹 |

### 40.2 Registry/Persistence gate

必须真实证明：
- 正常 temp → close → replace 后 load 出同一 revision。
- 人为 persistence failure 时内存 snapshot/revision 不前进。
- failure 时不发 workflow_created/updated/deleted。
- restart 能 load 当前 Registry。
- 损坏 Registry 会使 subsystem unavailable，不执行旧 trigger。

### 40.3 Script/Runner gate

必须真实证明：
- AW §12.2 的 HA-SCRIPT-01..10。
- stale callback 不启动旧 revision。
- disable 阻止新 run、active run 默认继续。
- delete 阻止新 run并请求 active Script cancel。
- edit 不污染旧 active run。
- verified_success 与 accepted_unverified 能用真实示例区分。
- restart 未完成 run → interrupted。

### 40.4 Builder/Skill gate

必须真实证明：
- Builder image/workspace/tool 列表来自实际环境。
- using-superpowers loader + 最小模拟通过。
- workflow_create/revise 可加载 qualified skill 并输出 structured result。
- capability_build 的 exec/test 仅在 workspace。
- Builder 无 Docker socket/HA全 config write/secret env。
- 未资格 skill/tool 不出现在 allowlist。

### 40.5 Connector/Credential gate

至少证明一个 read-only connector：
- schema discovery。
- credential availability 只显示 ready/missing。
- secret 只在 Executor request boundary 注入。
- Run/Trace/Builder 中查不到 secret。
- API 返回真实值进入 structured output。
- 缺 credential 时 blocked/degraded。

### 40.6 Qwen/Announcement gate

分别证明：
- async text → PCM → matching playback completed。
- tool-disabled 是否真实可保证。
- verbatim 是否满足名称/金额/时间测试。
- single-owner queue/arbitration。
- origin/default endpoint target。
- 不满足项真实降级 deterministic TTS。
- Voice Event lifecycle 与实际 playback 对齐。

### 40.7 User Context Bridge gate

只有真实存在不经过生成模型的结构化 read-only 用户事实接口时才能 verified；否则 Manifest 明确 unavailable，V1 仍可 ready。

### 40.8 Control Center gate

必须证明：
- workflow list 来自 Registry。
- mutation admin-only。
- create/update/delete/enable 返回 committed revision。
- conflict 不覆盖。
- 页面删除后 stale trigger 不能启动。
- WebSocket 断线后重连 query 可恢复真实状态。
- 增加第二 Tivoo entry 时工作流列表仍只有一套全局 Registry。

## 41. 设计要求 → 合同覆盖矩阵

| 上位设计要求 | 本矩阵 |
|---|---|
| Workflow/Trigger/Step schema | §4–§8 |
| Persistence/commit 顺序 | §9 |
| 全局 runtime/ConfigEntry/Endpoint | §2、§31 |
| lock/revision/idempotency | §3、§9、§10 |
| delete/disable/edit active run | §10、§15 |
| stale callback | §5、§11 |
| scheduler/next_run | §11 |
| HA Script compiler/cancel/trace | §12 |
| Executor Manifest/Binding Catalog | §13–§14 |
| Runner/Run Journal/verified status | §15–§17 |
| Router | §21 |
| Qwen read-only/handoff | §22 |
| Draft/foreground/pending state | §18–§19 |
| Interaction Link | §20 |
| Deep Gateway/mode/output | §23–§24 |
| skill_refs/Superpowers | §26 |
| Builder Container/tools | §25–§27 |
| Reasoning Trace | §30 |
| connectors/credential secret | §28 |
| User Context Bridge | §29 |
| Announcement/Endpoint/VoiceEvent | §31–§33 |
| Control Center API/UI | §34–§35 |
| restart/recovery | §36 |
| migration/performance | §37–§39 |
| qualification gate | §40 |

## 42. 后续验收门禁摘要

以下不是任务拆分，仅是合同完成证明类别：

| Gate | 必须证明 |
|---|---|
| AUTHORITY | Registry/Run Journal/Voice Event/Trace 各自权威，不由模型或 UI 猜事实 |
| COMMIT | persistence 失败不发布 revision；success read-back 一致 |
| GLOBAL | 多 ConfigEntry 仍只有一个 workflow runtime |
| REVISION | stale page/confirmation/callback 全部被挡住 |
| SCRIPT | HA Script 承担控制流，Runner 不复制解释器 |
| RUNTIME | executor verified + binding exists 才 ready |
| ROUTER | WORKFLOW_READ 快路径；create/revise 不由 Qwen生成 IR |
| DRAFT | 多后台 draft + 每 endpoint 一个 foreground；TTL/restart 正确 |
| REASONING | mode/tool/skill/structured result/trace 全部可追溯 |
| BUILDER | 真实 Manifest；未资格工具/skill 不可用 |
| SECRET | 模型/Builder/code asset/日志均无真实 credential |
| RUN | postcondition 决定 verified/accepted；旧 run revision 不被改写 |
| VOICE | queue/owner/endpoint/fallback/VoiceEvent 与实际播放一致 |
| CONTROL_CENTER | CRUD/run/history/trace 都从真实后端读取且 admin mutation |
| RECOVERY | restart 不自动提交 draft/恢复半截 run/复用旧 confirmation |
| PERFORMANCE | S3 与音频热路径无新增常驻/逐 chunk 工作 |

## 43. 明确 DEFERRED

V1 不要求：
- 多 trigger OR/AND 图。
- workflow run queued/parallel concurrency policy；V1 固定 single。
- 可视化 DAG 编辑器。
- 固定播报到指定 Tivoo endpoint 的长期策略。
- Node-RED/Temporal/Redis/Kafka。
- 完整 RBAC 系统；V1 mutation admin-only。
- Provider hidden chain-of-thought。
- 自动迁移/接管用户现有 HA Automation/Script。
- 让普通 code asset 持有业务 secret。
- 让 Qwen 生成 Workflow IR。
- 让 Builder shell 变 runtime step。
- 让 subworkflow 自动跟随 latest revision。

## 44. 结论

V1 合同把三条链完全拆开：

    构建链：
    Router → Draft → Deep Reasoner → qualified Builder Tools/Skills
           → candidate/patch/artifact → Validator

    权威写入链：
    Control Center / Voice Orchestrator
           → WorkflowCommandService
           → durable Registry commit
           → runtime reconcile/read-back

    执行事实链：
    Trigger → runnable/revision/binding check
           → Compiler → HA Script
           → Runner → Run Journal
           → AnnouncementService → Voice Event Journal

其中：
- Builder Capability Manifest 决定模型构建时真能用什么。
- Runtime Executor Manifest + Binding Catalog 决定 workflow 真能执行什么。
- WorkflowCommandService 是唯一正式 mutation 入口。
- Registry 是定义权威，Run Journal 是运行权威，Voice Event Journal 是主动语音事实权威，Reasoning Trace 是深度处理审计权威。
- Control Center 的人工操作直接落在这些真实权威层上，因此不存在“页面删了但旧任务还跑”“模型记忆说有但 Registry 没有”“播报生成了文本就当成已经播放”的假状态。
