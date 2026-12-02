# Autonomous Workflow 旧路线归档与 HA-Native 重设计交接

日期：2026-12-02
分支：`feature/tivoo-autonomous-workflows`
归档点：`f6efe5c`

## 1. 归档原因

2026-11-30 的 Autonomous Workflow 设计把“一般自然语言家庭自动化”扩大为通用自主 Agent 工作流平台，自建 Registry、Compiler、Scheduler、Runner、Run Journal、Builder、Broker、Connector、Code Asset、Announcement 等。

重新按实际需求审查后，决定不继续 B12-B21。Home Assistant 已经具备成熟 Automation/Script/runtime/trace；上游 HA-MCP 已经提供 Automation CRUD、Trace、Entity/Label、Agent Skills；OpenAI Agents SDK 已经提供 MCP 与 OpenAI-compatible Provider 编排。因此继续自研会产生明显重复建设。

新活动设计：

- `docs/superpowers/specs/2026-12-02-tivoo-ha-native-workflow-design.md`
- `docs/superpowers/specs/2026-12-02-tivoo-ha-native-workflow-contract-matrix.md`
- `docs/superpowers/plans/2026-12-02-tivoo-ha-native-workflow-implementation-plan.md`

## 2. 原 B0-B21 状态

### 已完成并保留为实现/证据参考

| 批次 | 主要提交/状态 |
|---|---|
| B0 | `d8ce06c` qualification baseline；`b1d4bd4` 外部资格权威补充 |
| B1 | `952f394` schema + persistence |
| B2 | `d0ad16a` Registry/Command |
| B3 | `9e9a184` global runtime |
| B4 | `c4cc615` catalog/validation |
| B5 | `e25da3f` HA Script compiler |
| B6 | `5ace9f9` Run Journal |
| B7 | `f9c2c42` Runner |
| B8 | `b6e3aae` Scheduler |
| B9 | `9873a89` Draft/interaction |
| B10 | `f638650` Router/read tools |
| B11 | `7e7faf8` Builder workspace qualification |
| B11.1 | `f6efe5c` Builder qualification gate correction |

这些提交不是“失败工作”。其中 Router、Draft、Interaction 等会直接复用；其它实现保留在 Git 历史并在迁移期间作为行为/测试参考。

### 被新设计取代，不再作为 backlog

- B12 Reasoning Tool Broker + Skill Resolver
- B13 Deep Reasoning Gateway + Reasoning Trace
- B14 大型 Draft reasoning orchestration
- B15 原自建 Registry 权威 Control Center API
- B16 原自建 Workflow UI 数据模型
- B17 Connector/Credential 平台
- B18 Code Asset/Low-Privilege Runner/Subworkflow
- B19 AnnouncementService/Voice Event Journal
- B20 原平台式 Voice E2E
- B21 原平台式 Recovery/Migration/Acceptance

新计划现收敛为 B0-B6：B0-B2 建立 HA-native 工具/Planner，B3 专门解决 capability routing 与后台 Planner 生命周期，B4 再接真实语音，B5 管理面，B6 最终迁移/验收。

## 3. 旧实现复用决策

### 直接复用/改造

- `workflows/router.py`
- `workflows/drafts.py`
- `workflows/interaction.py`
- 部分 `workflows/orchestrator.py` 的 bounded result / speech facts 思路
- 现有 Tivoo Sherpa/local-first/Qwen/播放 owner
- Control Center WebSocket/前端框架

### 仅作为迁移/历史参考，最终退出生产运行时

- Registry/Command/Persistence
- Compiler
- Run Journal
- Runner
- Scheduler
- global WorkflowRuntime
- 自建 capability catalog/validator
- Builder client/service

新路径通过真实验收前不急删；最终停用后 Git 历史仍完整保留。

## 4. 外部项目替代关系

```text
旧自建 Registry/Persistence       -> HA Automation storage
旧 Compiler/Runner/Scheduler      -> HA native Automation runtime
旧 Run Journal                    -> HA Automation Trace + Recorder
旧 capability discovery/skills   -> HA-MCP + bundled HA Agent Skills
旧 Builder/Broker                 -> OpenAI Agents SDK + read-only HA-MCP tools
旧 Deep Reasoner provider wrapper -> OpenAI-compatible AsyncOpenAI model config
旧 Control Center authority DB    -> HA facts surfaced through workflow_agent
```

## 4.1 新路线后续收敛：实时对话与 Deep Planner 分离

在 HA-native 重设计完成后又对成熟 Voice Agent / Agent Router 做法进行了复核，新活动设计进一步冻结以下原则：

- 不再用抽象“复杂度权重”决定是否进入深度模型；改为本地 capability routing：`LOCAL / WORKFLOW_READ-MANAGE / WORKFLOW_PLAN / FAST`。
- Qwen realtime 与 Deep Planner 是平级 worker；Qwen 不承担“这个任务是否够复杂”的路由权威，也不形成 `Qwen -> Deep -> Qwen` 套娃。
- 明确工作流 create/revise 直接进入后台 Deep Planner；普通知识/聊天即使文本较长，也不因此自动升级 Planner。
- 模糊 FAST/WORKFLOW 第一版采用确定性规则 + 澄清。只有语料门禁证明规则不足时才允许增加本地轻量 classifier，避免重新引入每轮模型路由成本。
- Planner 延迟不进入语音首响关键路径：先创建/绑定 Draft 并短 ACK，再由后台 task 等待 Planner；用户仍可继续 local/Qwen 对话。
- barge-in 只中断当前播报；显式 cancel/discard 与 revise/supersede 分开处理，旧 Planner result 不能覆盖新 Draft revision。

管理页新建与语音共用 Draft 确认；B6 先用独立 Helper 验新路径，再切换旧规则，复验后清理。具体门禁以活动合同和计划为准。

因此新计划把原“Voice E2E”进一步拆为：B3 capability router + background planner lifecycle，B4 realtime voice E2E；Control Center 和最终退役顺延为 B5/B6。

## 5. 归档规则

- 原 2026-11-30 设计、合同、B0-B21 计划保留原文件路径，避免历史报告链接失效。
- 三份旧文档顶部标记 `ARCHIVED / SUPERSEDED`。
- 原计划中的未执行 B12-B21 checkbox **不再构成当前 backlog**。
- 当前活动开发只读取 2026-12-02 HA-native 设计/合同/计划。
- 本次归档只修改文档；不会自动删除/覆盖当前工作区的 Builder 代码或其它未提交实现改动。
