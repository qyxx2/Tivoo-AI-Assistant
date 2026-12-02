# Tivoo HA-Native Workflow 合同矩阵

> 日期：2026-12-02
> 分支：`feature/tivoo-autonomous-workflows`
> 上位设计：`docs/superpowers/specs/2026-12-02-tivoo-ha-native-workflow-design.md`
> 状态：**当前活动合同**
> 取代：`2026-11-30-tivoo-autonomous-workflow-contract-matrix.md`

本合同只冻结新架构必须满足的边界，不复制 Home Assistant 或 HA-MCP 自己的完整 schema。HA Automation/Script 的字段与行为以当前真实 HA + HA-MCP 资格结果为准。

## 1. 权威与归属

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C001 | HA 是定义权威 | 正式工作流只存在于 Home Assistant Automation/Script；不得再维护第二份 Tivoo Registry 作为生产事实。 |
| HNW-C002 | HA 是执行权威 | 触发、调度、条件、wait/repeat/parallel、恢复由 HA native runtime 执行。 |
| HNW-C003 | HA Trace 是近期运行事实 | Control Center/语音查询最近运行时读取 HA automation traces；不从模型文本推断。 |
| HNW-C004 | Tivoo 只管理自己的 Automation | V1 只管理带固定 Tivoo ownership Label 的 Automation，不批量接管其它 HA Automation。 |
| HNW-C005 | Label ID 不猜测 | logical key 固定为 `tivoo_workflow`，真实 label_id 必须读取/创建并持久使用，不硬编码环境特定 ID。 |
| HNW-C006 | Control Center 非第二权威 | 页面所有 list/detail/state/trace/mutation 结果都来自 HA/HA-MCP read-back。 |

## 2. 外部项目复用

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C007 | HA-MCP 直接依赖 | 不 fork、不复制其 Automation/Script/Trace/Entity/Label 工具实现。 |
| HNW-C008 | HA Skills 直接消费 | 生成 Automation 前必须读取 HA-MCP 提供的 `ha_get_skill_guide` 或等价 bundled skill resource。 |
| HNW-C009 | 不使用 beta YAML/file 工具 | V1 不依赖 `ha_config_set_yaml`、filesystem beta 工具创建工作流。 |
| HNW-C010 | OpenAI Agents SDK 负责 MCP tool loop | Tivoo 不自行实现通用 MCP schema discovery/tool-call loop。 |
| HNW-C011 | 外部版本先资格 | HA-MCP、Agents SDK、HA 版本和 provider 的实际组合必须在 B0 实测后才冻结生产版本。 |

## 3. 模型与 Provider

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C012 | OpenAI-compatible | Provider 配置至少包含 base_url、api_key、model、api_mode；业务代码不绑定单一模型厂商。 |
| HNW-C013 | Chat Completions 是兼容基线 | provider 不支持 Responses 时使用 OpenAI-compatible Chat Completions；不能因 Responses 不可用阻塞 V1。 |
| HNW-C014 | Responses 可选 | 只有精确 provider/model 通过资格时才启用 Responses。 |
| HNW-C015 | Secret 边界 | Provider key 与 HA-MCP auth 只在 workflow_agent trusted environment；Draft/HA config/Control Center/普通日志不得保存。 |
| HNW-C016 | 模型无写权限 | Planner Agent 不暴露 HA-MCP write/delete tools；模型不能直接创建、修改、删除 Automation。 |
| HNW-C017 | 读工具最小化 | Planner 只看到完成当前规划所需的 read/search/skill tools；优先 HA-MCP tool search/过滤，不灌入全部工具。 |

## 4. Proposal 与交互

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C018 | Proposal 非权威 | `WorkflowProposalV2` 只是 Draft payload；未 commit 前不得产生 HA 工作流副作用。 |
| HNW-C019 | 直接使用 HA config | Proposal create/update 保存 HA 原生 Automation config candidate，不再维护第二套 Workflow IR。 |
| HNW-C020 | 不唯一必须澄清 | 实体、Automation 或候选不唯一时，返回候选并等待用户选择；模型不得自行猜测。 |
| HNW-C021 | 配置变更需确认 | create/update/delete 默认进入 Draft confirmation；确认前不得写 HA。 |
| HNW-C022 | 轻量操作可直接执行 | enable/disable/run 在用户明确表达且唯一命中时可确定性执行，不调用深度模型。语音和页面的普通 run 均要求 HA 检查原顶层条件。条件为假时动作次数为零。仅有调用受理事实时反馈“已请求运行”；有本次执行证据才报告条件未满足、完成或失败。 |
| HNW-C023 | Draft 复用现有实现 | 优先改造现有 DraftStore/CandidateResolver/ForegroundTaskState，不重新写会话状态机。 |

## 5. Commit 路径

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C024 | Commit 不调用模型 | `POST /v1/commit` 根据已确认 Proposal 直接调用 HA-MCP；正式 mutation 不再给模型一次决策机会。 |
| HNW-C025 | Create 真实 read-back | create 成功后必须读取实际 Automation config/validation/entity_id，再向 Tivoo 报成功。 |
| HNW-C026 | Ownership 必须落地 | 新建后必须把 Tivoo Label 赋给 Automation，并 read-back 证明归属。 |
| HNW-C027 | Orphan 有界清理 | 本次新建成功而 Label 赋值失败时，必须报告失败并尝试删除本次新建对象；不得伪装成功。 |
| HNW-C028 | Update 乐观锁 | update 使用 `ha_config_get_automation` 返回的 `config_hash`；冲突时拒绝覆盖并重新规划。 |
| HNW-C029 | Delete 双检查 | 删除前确认目标仍带 Tivoo Label 且身份仍匹配；删除后 read-back 证明不存在。 |
| HNW-C030 | 禁止任意写 | workflow_agent 不提供 shell、任意文件、任意 URL 写入接口。 |

## 6. HA 原生能力边界

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C031 | 原生优先 | trigger/condition/if/choose/delay/wait/repeat/parallel/variables/service/script 调用直接使用 HA 原生 schema。 |
| HNW-C032 | 不写 Python workflow interpreter | 遇到 HA 原生不支持的控制流，不在 Tivoo 内补一个解释器。 |
| HNW-C033 | 已有 Script 是扩展点 | 特殊逻辑优先调用现有 HA Script/Service/Integration。 |
| HNW-C034 | V1 无 Code Asset | 不允许模型自动生成 Python 后直接发布/运行。 |
| HNW-C035 | V1 无通用 Connector 平台 | 外部 API 优先通过已有 HA integration/script；只有真实重复需求出现后再单独立项。 |

## 7. 查询与 Control Center

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C036 | List 按 ownership | workflow list 来自 Tivoo Label related Automations，不从旧 Registry 或浏览器缓存列举。 |
| HNW-C037 | Detail 读取 HA config | 详情显示真实 trigger/condition/actions/config_hash/validation/references。 |
| HNW-C038 | Trace 直接来自 HA | 最近执行展示 `ha_get_automation_traces`；没有 trace 就显示没有，不补造 Run Journal。 |
| HNW-C039 | 长期历史不提前建设 | 若 HA trace retention 不够，先使用 Recorder/History；没有真实需求不新增事件日志平台。 |
| HNW-C040 | UI 不做 DAG editor | V1 保持手机信息密度优先，只做 list/detail/create/revise/enable/disable/run/delete/trace。 |

## 8. Voice / Router

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C041 | 普通语音路径不变 | 非 workflow 请求继续现有 local-first/Qwen 路径，不经 workflow_agent。在任何会执行设备动作的本地匹配之前，先识别整句中的未来/重复意图与明确的草稿引用；有歧义先澄清。其余即时指令继续交给现有 matcher。 |
| HNW-C042 | WORKFLOW_READ 不调模型 | “有哪些任务/是否启用/最近执行”优先确定性读取 HA facts。 |
| HNW-C043 | Planner 只处理创建/复杂修改 | 只有需要自然语言生成/重构 Automation config 的请求才调用深度模型；Planner 与 Qwen 是平级 worker，不由 Qwen 二次决定是否调用。 |
| HNW-C044 | 结果播报短事实 | Qwen/TTS 只表达 HA mutation/read-back 的事实，不接收整段 tool trace。 |
| HNW-C045 | 播报失败不改业务事实 | TTS/Qwen 失败不能把已经成功的 HA mutation 变成失败，也不能把失败写成成功。 |

## 9. 故障隔离与性能

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C046 | Agent down 不影响已有 Automation | 仅规划 provider 不可用时，HA 查询、启停、手动运行和已确认 Proposal 的提交仍可用；workflow_agent 整体或 HA-MCP 不可用时，工作流管理入口明确显示暂不可用。已有 HA 自动化及普通 local/Qwen 对话独立运行。 |
| HNW-C047 | HA-MCP down 不影响已有 Automation | 管理/规划不可用时明确失败；HA runtime 不依赖 HA-MCP 持续在线。 |
| HNW-C048 | 无热路径 IO | PCM/VAD/STT/audio.delta 热路径不得增加 MCP/Provider/文件 IO。 |
| HNW-C049 | 无常驻轮询 | 不为 workflow list/trace 增加秒级全局 poll。 |
| HNW-C050 | 无假成功 | 所有 write/delete/enable/disable/run 的成功均以 HA-MCP/HA read-back 或真实响应为依据。 |

## 10. 旧实现迁移

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C051 | 旧 B0-B21 文档归档 | 原设计/合同/计划只作为历史与复用参考，不再是活动 backlog。 |
| HNW-C052 | B12-B21 不继续执行 | 原 Reasoner Broker、Connector、Code Asset、Announcement 等批次全部被本设计取代。 |
| HNW-C053 | 保留可复用交互代码 | router/drafts/interaction 优先复用；不得为了“新架构干净”无意义重写。 |
| HNW-C054 | 旧 Runtime 后停 | 新路径未实机通过前不急删 Registry/Runner/Scheduler；通过后停止初始化，再清理死代码。 |
| HNW-C055 | 真实旧数据先检查 | 停旧 Runtime 前必须检查生产 Registry 是否含用户工作流；非空则逐条迁移、保留原启停状态，同一规则两侧不得同时触发。先用 Helper 验新路径，切换后复验重启、故障隔离和无重复动作，再清理旧部署。 |
| HNW-C056 | Git 历史是最终参考 | 完成迁移后无消费者的 legacy runtime/Builder 可以删除；保留提交历史和归档文档，不长期养两套实现。 |

## 11. 实时路由与后台 Planner 补充合同

| ID | 合同 | 必须满足 |
|---|---|---|
| HNW-C057 | Capability routing，不做通用复杂度评分 | Router 判断 LOCAL / WORKFLOW_READ-MANAGE / WORKFLOW_PLAN / FAST 的能力归属；文本长度、知识问题“难度”不能单独把请求升级到 Planner。 |
| HNW-C058 | Qwen 不是路由权威 | 普通请求不得先调用 Qwen 再由 Qwen 判断是否升级 Deep Planner；明确 workflow intent 由本地 router 直接路由。 |
| HNW-C059 | Router 本地且确定性优先 | 路由主路径只能使用本地状态/规则/特征，不得为每轮路由调用外部模型/API。 |
| HNW-C060 | 模糊区优先澄清 | 规则无法可靠区分 FAST/WORKFLOW 时必须澄清；只有 B3 语料门禁证明有必要时才允许增加本地轻量 classifier，且 classifier 不得产生外部 token/API 成本。 |
| HNW-C061 | Planner 脱离首响关键路径 | create/revise 路由成功后先建立 Draft/foreground task 并启动后台 planning；voice handler 不得 await Planner 完成后才给第一条反馈。 |
| HNW-C062 | ACK 不代表完成 | Planner 尚未完成时的短 ACK 只能表达“已接收/正在整理”，不得表达 Automation 已创建或已验证。 |
| HNW-C063 | 音频中断不等于任务取消 | barge-in 只影响当前播报；只有明确 cancel/discard 才取消工作流 Draft。 |
| HNW-C064 | 修改 supersede 旧规划 | Planner 运行期间用户修改当前 Draft 时，新 revision/request supersede 旧结果；stale Planner result 不得覆盖新 Draft。 |
| HNW-C065 | 后台 Planner 不锁住普通对话 | Planner 运行期间，同一 endpoint 仍可执行普通 local HA 控制/FAST Qwen turn；存在 foreground Draft 不得自动劫持所有后续 utterance，只有明确引用/确认/选择/取消/修改当前 workflow 的 utterance 才受 ForegroundTaskState 约束。若新版对话正在播放，保留当前 Draft 的待确认摘要，待播放权空闲且 revision 仍有效再提示一次；期间也可主动查询草稿。已取消、过期或被替换的摘要不得播报。 |
| HNW-C066 | 分阶段延迟事实 | 至少分别记录 route、workflow ACK 首响、planner、HA commit 阶段耗时；不得用一个总耗时掩盖慢 Planner 对实时对话是否有影响。B3 修改路由前用现有短反馈测量语音结束至 S3 开始播放的基线，记录样本、环境和可复测的 ACK 预算；预算不得超过 5 秒。B4 在相同条件下注入 5 秒 Planner 延迟，逐次验证实际播放首响满足预算且早于规划完成，另记 STT final 至播放的耗时。 |

## 12. V1 验收门禁

| ID | 门禁 |
|---|---|
| HNW-A01 | 实机 HA-MCP 能读实体、skill guide、Automation config、Trace，并能创建/更新/删除测试 Automation。 |
| HNW-A02 | OpenAI-compatible provider 通过 Agents SDK + MCP read-only tool loop。 |
| HNW-A03 | 时间触发 + condition + 多动作自然语言创建成功。 |
| HNW-A04 | state trigger + choose/wait 自然语言创建成功。 |
| HNW-A05 | 手机端和语音均可新建；条件为假的手动 run 不执行动作，反馈与本次证据一致。 create/update/delete 均经过 confirmation；enable/disable/run 唯一命中可直接执行。 |
| HNW-A06 | 并发 update config_hash conflict 不静默覆盖。 |
| HNW-A07 | Control Center list/detail/trace 全来自 HA facts。 |
| HNW-A08 | HA 重启后 Automation 正常恢复，不依赖 Tivoo workflow runtime。 |
| HNW-A09 | 分别验证仅 provider 离线时的管理可用性、网关离线时管理页的不可用状态。 workflow_agent/provider 停止时已有 Automation 正常执行。 |
| HNW-A10 | 旧 Registry/Builder 不再是生产必需依赖，普通 Tivoo 语音回归不受影响。 |
| HNW-A11 | 从真实文本入口断言即时控制执行一次、未来规则确认前零动作、规划中另一条即时控制执行一次。 路由测试证明 LOCAL/FAST 请求不会调用 Planner，明确 WORKFLOW_PLAN 不先调用 Qwen。 |
| HNW-A12 | 以 S3 实际开始播放检查 B3 预算及 5 秒上限；新一轮播放结束后仍可收到有效草稿的确认提示。 注入数秒 Planner 延迟时，工作流请求仍先产生非完成态短 ACK，且期间普通 local/Qwen turn 可继续处理。 |
| HNW-A13 | barge-in 不取消后台 Draft；显式取消会 discard；修改会 supersede，旧 Planner result 被拒绝。 |
| HNW-A14 | 模糊工作流语料不会静默猜测；规则不足时会澄清，若启用本地 classifier 则有独立离线资格结果。 |
| HNW-A15 | 运行事实中可分别观察 route/ACK/planner/commit 延迟，普通语音路径没有新增外部路由调用。 |
