# Tivoo HA-Native Workflow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **Execution rule:** 按 B0 → B6 顺序执行；每批独立测试、复核、提交后停止，不顺手进入下一批。
>
> **Migration rule:** 先让 HA-native 新路径在真实 HA 上通过，再停旧 WorkflowRuntime。不得为了“架构干净”提前删除已完成的 B1-B11.1 代码。
>
> **Reuse rule:** HA-MCP、HA Agent Skills、OpenAI Agents SDK 必须直接复用上游，不 fork 后自己维护。
>
> **Working-tree note:** 计划创建时分支 HEAD 为 `f6efe5c`，工作区存在与 B11 Builder hardening 相关的未提交改动。执行本计划前必须先单独处理/保存这些改动，或在独立 worktree 中带入当前活动设计、合同与计划并核对版本（仅检出基线提交不包含这些新文档）；不得把它们混入新架构批次。

**Goal:** 把 Tivoo 的工作流能力收敛为“自然语言管理 Home Assistant 原生 Automation/Script”：本地 capability router 决定 LOCAL / FAST / WORKFLOW，OpenAI-compatible Deep Planner 只负责工作流规划，HA-MCP 负责工具/配置/Trace，Home Assistant 负责执行与持久化，Tivoo 负责 Draft/确认、实时语音和 Control Center。

**Architecture:** 新增薄 `workflow_agent` 服务，使用 OpenAI Agents SDK 连接 OpenAI-compatible provider 与 HA-MCP。模型只获得 read-only HA-MCP 工具并产生 `WorkflowProposalV2`；用户确认后由确定性代码调用 HA-MCP write/delete 工具。现有 local HA matcher、Qwen realtime 与 Deep Planner 是并列能力通道，由 Tivoo 本地确定性 router 管理；Qwen 不承担模型升级决策，Planner 通过后台 task 运行，不进入语音首响关键路径。正式工作流只存在于 Home Assistant Automation，Tivoo 通过固定 ownership Label 读取和管理。

**Tech Stack:** Home Assistant 2026.11+（真实版本以 B0 冻结）、上游 `homeassistant-ai/ha-mcp` integration、HA-MCP bundled Agent Skills、OpenAI Agents SDK、OpenAI-compatible Chat Completions/Responses、Python、现有 Tivoo HA integration/Qwen/Sherpa/Control Center、NAS Docker Compose。

**Plan baseline:** `feature/tivoo-autonomous-workflows@f6efe5c`

**Spec:**
- `docs/superpowers/specs/2026-12-02-tivoo-ha-native-workflow-design.md`
- `docs/superpowers/specs/2026-12-02-tivoo-ha-native-workflow-contract-matrix.md`

## Global Constraints

- Home Assistant Automation/Script 是唯一正式定义与执行权威。
- 不再创建第二份 Workflow Registry、Scheduler、Runner、Run Journal。
- Planner 模型永远不获得 HA-MCP write/delete tools。
- create/update/delete 默认需要 Tivoo Draft confirmation。
- enable/disable/run 唯一命中且用户明确表达时走确定性路径，不调用深度模型。
- update 必须使用 HA-MCP `config_hash`；冲突不得静默覆盖。
- Tivoo ownership 由 HA Label 标识；只管理带该 Label 的 Automation。
- Workflow Agent/provider/HA-MCP 故障不得影响已经存在的 HA Automation 执行。
- Provider 通过 `base_url/api_key/model/api_mode` 配置，不能绑定单一厂商。
- WORKFLOW_READ 不调用深度模型。
- Router 按能力归属而不是抽象复杂度评分；明确 WORKFLOW_PLAN 不先调用 Qwen。
- 模糊路由第一版用确定性规则 + 澄清；只有 B3 语料门禁证明必要时才增加本地轻量 classifier，且不得产生外部 API/token 成本。
- create/revise 的 Planner 必须在后台 task 运行；语音首个 ACK 不等待 Planner 完成。
- barge-in 只中断播报，不隐式取消后台 Draft；cancel/discard 与 revise/supersede 必须显式区分。
- 不使用 HA-MCP beta YAML/file tools 建工作流。
- 不实现 Builder、Code Asset、Connector/Credential 平台。
- 不在 PCM/VAD/STT/audio.delta 热路径增加 MCP/Provider IO。
- 每批只修改 owning files；发现上游接口与设计不一致时先更新资格证据/合同，不猜接口。

## Review Focus

1. **模型意外获得写权限**：B1/B2 测试必须证明 planner tool list 中不存在 set/remove/entity-write 工具。
2. **HA 外部修改被 Tivoo 覆盖**：B1/B2 必须用 stale `config_hash` 证明 update 返回 conflict。
3. **创建成功但 ownership Label 失败形成孤儿**：B1 必须注入 Label failure，证明返回失败并执行有界 cleanup/read-back。
4. **旧 WorkflowRuntime 与新 HA-native 路径双重生效**：B6 必须证明切换后旧 scheduler/registry 不再产生动作，且旧真实用户工作流已检查/迁移。
5. **workflow_agent/provider 故障拖垮普通语音或已有自动化**：B4/B6 必须断开 Agent，证明 local/Qwen 与 HA Automation 继续工作。
6. **把慢 Planner 放回语音关键路径**：B3/B4 必须注入数秒 Planner 延迟，证明先返回 planning/短 ACK，普通 local/Qwen turn 仍可继续。
7. **旧 Planner 结果覆盖用户新修改**：B3 必须用 interaction revision/request identity 证明 stale result 被拒绝。
8. **Qwen 重新变成路由权威**：B3 路由测试必须证明明确 WORKFLOW_PLAN 不先调用 Qwen；FAST 不调用 Planner。

---

## File Structure

### 新增 `services/workflow_agent/`

- `models.py`：`WorkflowProposalV2`、请求/响应值对象与稳定错误码。
- `mcp.py`：HA-MCP Streamable HTTP client、read/write allowlist、确定性工具调用包装。
- `agent.py`：OpenAI-compatible model + Agents SDK planner，只生成 proposal。
- `service.py`：list/detail/traces/plan/commit/manage 应用服务。
- `server.py`：薄 HTTP API、auth、health。
- `requirements.txt` / `Dockerfile`：独立依赖环境。
- `deploy/nas/compose/workflow-agent.yml`：NAS 部署。

### Tivoo 侧

- 新增 `homeassistant/custom_components/tivoo/workflows/native_client.py`：调用 workflow_agent。
- 改造 `router.py`：从旧 complexity/通用 deep route 收敛为本地 capability routing；V1 只保留 LOCAL / WORKFLOW_READ-MANAGE / WORKFLOW_PLAN / FAST，并保留可选本地 classifier 插槽而不预设必须部署。
- 改造 `drafts.py` / `interaction.py`：Draft payload 切换到 ProposalV2，不重写交互状态机。
- 改造 `orchestrator.py`：从旧 Runtime/Journal 改为 workflow_agent/HA-native facts。
- 改造 `assist_satellite.py`：接入 create/revise/query/manage flow。
- B5 新增 `control_center/workflow_websocket.py` 并修改现有前端。

### Legacy

- B0-B11.1 的 Registry/Compiler/Runner/Scheduler/Builder 代码先保持不动。
- B6 只有在新路径验收通过后才停止初始化/删除无消费者代码和 Builder 部署。

---

## B0: HA-MCP + Agents SDK + OpenAI-compatible 真实资格

**本批目标：** 只证明外部项目在真实 NAS/HA/provider 上可用并冻结精确接口；不改 Tivoo 业务路径。

**Files:**
- Create: `scripts/probe-ha-native-workflow-stack.py`
- Create: `docs/superpowers/reports/2026-12-02-ha-native-workflow-b0-qualification.md`
- Create: `docs/superpowers/reports/evidence/ha-native-workflow-b0-qualification.json`
- Modify only if needed for navigation: `docs/README.md`

**Interfaces qualified:**
- HA-MCP connection URL/auth and exact installed version.
- `ha_get_skill_guide`
- entity/search read tools.
- `ha_config_get_automation`
- `ha_config_set_automation`
- `ha_config_remove_automation`
- `ha_get_automation_traces`
- `ha_config_get_label`, `ha_config_set_label`, `ha_set_entity`
- OpenAI Agents SDK `MCPServerStreamableHttp` + tool filter.
- `AsyncOpenAI(base_url=..., api_key=...)` + selected provider/model.
- Chat Completions tool calling; Responses only if exact provider/model supports it.

- [ ] **Step 1: Write qualification assertions**

```python
def test_required_probe_keys():
    assert evidence["ha_mcp"]["automation_crud"] == "verified"
    assert evidence["ha_mcp"]["traces"] == "verified"
    assert evidence["ha_mcp"]["labels"] == "verified"
    assert evidence["provider"]["openai_compatible"] == "verified"
    assert evidence["planner"]["read_only_tool_filter"] == "verified"
```

- [ ] **Step 2: Run against empty evidence and verify RED**

Run: `python3 scripts/probe-ha-native-workflow-stack.py --check-existing`

Expected: FAIL/unverified for capabilities not yet probed; no fabricated PASS.

- [ ] **Step 3: Install or verify upstream HA-MCP integration on real HA**

Use upstream integration as-is. Record HA version, HA-MCP version, connection mode, tool names and authentication mode. Do not enable beta file/YAML tools for this feature.

- [ ] **Step 4: Real HA-MCP read probe**

Use non-destructive calls to read skill guide, search test entities, list/create ownership label metadata, read an existing or disposable test Automation, and read traces.

Expected: exact responses captured in evidence.

- [ ] **Step 5: Disposable Automation CRUD probe**

Qualify ordinary run with a false top-level condition: record the exact HA-MCP call/parameters, prove zero Helper actions, then repeat with a true condition. If the dedicated tool cannot enforce conditions, qualify a deterministic HA call that can before B1. Record which response proves acceptance and which trace proves the outcome.

Create a test Automation that only changes a disposable HA Helper/test entity; update it using `config_hash`; prove stale hash conflict; assign ownership Label; run/read trace; delete and prove not found.

Expected: no real household device/audio side effect.

- [ ] **Step 6: Agents SDK + provider probe**

Connect Agents SDK to HA-MCP with read-only tool filter. Run one planner prompt against the configured OpenAI-compatible provider and prove it can call read tools and return structured candidate text/JSON.

Expected: provider/model/base URL fingerprint recorded; no write tool appears in agent-visible catalog.

- [ ] **Step 7: Freeze API mode**

If exact provider supports Responses + MCP/tool requirements, record `responses`; otherwise freeze `chat_completions`. Do not add compatibility code for both beyond configuration switch.

- [ ] **Step 8: Verification**

Run probe twice, verify no leftover disposable Automation, check evidence contains no secret, `git diff --check`.

- [ ] **Step 9: Commit**

```bash
git add scripts/probe-ha-native-workflow-stack.py docs/superpowers/reports
git commit -m "test(workflows): qualify ha-native workflow stack"
```

**Stop after this commit.**

---

## B1: Thin workflow_agent + Deterministic HA-Native Gateway

**本批目标：** 建立最小独立服务，先完成 HA-native list/detail/trace/mutation 与 ownership；不接 Tivoo 语音，不做自然语言 Planner。

**Files:**
- Create: `services/workflow_agent/__init__.py`
- Create: `services/workflow_agent/models.py`
- Create: `services/workflow_agent/mcp.py`
- Create: `services/workflow_agent/service.py`
- Create: `services/workflow_agent/server.py`
- Create: `services/workflow_agent/requirements.txt`
- Create: `services/workflow_agent/Dockerfile`
- Create: `deploy/nas/compose/workflow-agent.yml`
- Create: `tests/services/workflow_agent/test_mcp.py`
- Create: `tests/services/workflow_agent/test_service.py`
- Create: `tests/services/workflow_agent/test_server.py`

**Interfaces:**
- `HaMcpGateway.list_owned() -> list[AutomationSummary]`
- `HaMcpGateway.get(entity_id: str) -> AutomationDetail`
- `HaMcpGateway.traces(entity_id: str, limit: int) -> list[TraceSummary]`
- `HaMcpGateway.create(config: Mapping, request_id: str) -> AutomationDetail`
- `HaMcpGateway.update(entity_id: str, config_hash: str, config: Mapping) -> AutomationDetail`
- `HaMcpGateway.delete(entity_id: str) -> None`
- `HaMcpGateway.set_enabled(entity_id: str, enabled: bool) -> AutomationDetail`
- `HaMcpGateway.run(entity_id: str) -> ManageResult`
- `WorkflowAgentService.commit(proposal: WorkflowProposalV2) -> CommitResult`

- [ ] **Step 1: RED ownership list**

```python
async def test_list_owned_uses_label_related_only():
    rows = await gateway.list_owned()
    assert {row.entity_id for row in rows} == {"automation.tivoo_one"}
```

Fake MCP includes one labeled and one ordinary Automation; ordinary one must never appear.

- [ ] **Step 2: RED planner/write separation at gateway level**

```python
def test_read_tool_allowlist_has_no_write_tools():
    assert "ha_config_set_automation" not in READ_TOOL_ALLOWLIST
    assert "ha_config_remove_automation" not in READ_TOOL_ALLOWLIST
    assert "ha_set_entity" not in READ_TOOL_ALLOWLIST
```

- [ ] **Step 3: Implement HA-MCP client and ownership bootstrap**

Read/create `Tivoo Workflow` Label using qualified B0 APIs. Cache only label_id in process memory; always recover by name/logical key on restart.

- [ ] **Step 4: RED create + Label failure cleanup**

```python
async def test_create_label_failure_deletes_new_automation():
    result = await service.create(TEST_CONFIG)
    assert result.status == "failed"
    assert fake_mcp.deleted == ["automation.new"]
```

- [ ] **Step 5: Implement create/update/delete/enable/disable/run**

Use the B0-qualified deterministic calls. 语音和页面的普通 run 均要求 HA 检查原顶层条件。条件为假时动作次数为零。仅有调用受理事实时反馈“已请求运行”；有本次执行证据才报告条件未满足、完成或失败。 对仅 provider 离线的情形，验证管理网关可启动，查询、启停、run 和确认后的 commit 可用。 Every success path performs read-back where the contract requires it.

- [ ] **Step 6: RED stale update conflict**

```python
async def test_update_rejects_stale_config_hash():
    with pytest.raises(WorkflowConflict):
        await gateway.update("automation.x", "old-hash", UPDATED_CONFIG)
```

- [ ] **Step 7: Implement list/detail/traces HTTP API**

Keep internal bearer auth pattern simple; no user-facing OAuth system in this batch.

- [ ] **Step 8: GREEN tests**

Run: `pytest -q tests/services/workflow_agent`

Expected: PASS.

- [ ] **Step 9: NAS deploy smoke**

Deploy workflow_agent beside HA-MCP, confirm health/list/detail against real HA. Do not create real-device side effects.

- [ ] **Step 10: Commit**

```bash
git add services/workflow_agent deploy/nas/compose/workflow-agent.yml tests/services/workflow_agent
git commit -m "feat(workflows): add ha-native workflow gateway"
```

**Stop after this commit.**

---

## B2: OpenAI-Compatible Planner + ProposalV2 + Existing Draft Reuse

**本批目标：** 自然语言只生成 HA-native Proposal；复用现有 Draft/selection/confirmation，不直接写 HA。

**Files:**
- Create: `services/workflow_agent/agent.py`
- Modify: `services/workflow_agent/models.py`
- Modify: `services/workflow_agent/service.py`
- Create: `tests/services/workflow_agent/test_agent.py`
- Create: `homeassistant/custom_components/tivoo/workflows/native_client.py`
- Modify: `homeassistant/custom_components/tivoo/workflows/drafts.py`
- Modify: `homeassistant/custom_components/tivoo/workflows/interaction.py`
- Modify: `homeassistant/custom_components/tivoo/workflows/orchestrator.py`
- Create/Modify: focused workflow tests under `tests/homeassistant/custom_components/tivoo/`

**Interfaces:**
- `WorkflowProposalV2(operation, target_entity_id, source_config_hash, automation_config, summary, ambiguities, warnings, requires_confirmation)`
- `WorkflowPlanner.plan(text: str, context: PlannerContext) -> WorkflowProposalV2`
- `WorkflowAgentClient.async_plan(text, context) -> WorkflowProposalV2`
- `WorkflowAgentClient.async_commit(proposal) -> CommitResult`

- [ ] **Step 1: RED provider configuration**

```python
def test_provider_uses_configured_openai_endpoint():
    model = build_model(settings)
    assert model.model == settings.model
    assert settings.base_url == "https://provider.example/v1"
```

Use fake client; do not require real internet in unit tests.

- [ ] **Step 2: Implement Agents SDK model selection**

`api_mode=chat_completions` -> `OpenAIChatCompletionsModel`; Responses only through B0-qualified path.

- [ ] **Step 3: RED planner tool exposure**

```python
async def test_planner_only_sees_read_tools():
    names = await planner.visible_tool_names()
    assert "ha_get_skill_guide" in names
    assert all("set_" not in name and "remove_" not in name for name in names)
```

Use explicit allowlist from B0, not string heuristic in production.

- [ ] **Step 4: Implement create/update planning**

Planner must first obtain skill guide and real entity facts. Update additionally reads current config + `config_hash`. Final output is structured `WorkflowProposalV2`.

- [ ] **Step 5: RED ambiguity**

```python
async def test_ambiguous_entity_returns_candidates_not_guess():
    proposal = await planner.plan("回家后打开台灯", context)
    assert proposal.automation_config is None
    assert len(proposal.ambiguities) >= 2
```

- [ ] **Step 6: Adapt existing DraftStore/Interaction**

Keep TTL, foreground ownership, selection and confirmation semantics. Replace old WorkflowDefinitionV1 candidate payload with ProposalV2-compatible payload; do not rewrite stores from scratch.

- [ ] **Step 7: RED confirmation commit**

```python
async def test_confirm_commits_exact_saved_proposal():
    draft = await drafts.async_create(...)
    await drafts.async_confirm(draft.draft_id, ...)
    assert client.committed.proposal_id == draft.proposal_id
```

No second model call after confirmation.

- [ ] **Step 8: GREEN service + HA integration focused tests**

Run workflow_agent tests and Draft/Interaction/Orchestrator focused suites.

- [ ] **Step 9: Real model smoke**

On NAS, use one disposable Helper-only natural-language automation. Plan -> summary -> confirmation -> commit -> read-back -> delete.

- [ ] **Step 10: Commit**

```bash
git add services/workflow_agent homeassistant/custom_components/tivoo/workflows tests
git commit -m "feat(workflows): plan ha automations with openai-compatible agent"
```

**Stop after this commit.**

---

## B3: Capability Router + Background Planner Lifecycle

**本批目标：** 先把“谁来处理请求”和“慢 Planner 如何后台运行”做正确；不碰真实音频播放。证明 Qwen 不是路由权威、Planner 不阻塞前台、旧结果不能覆盖新 Draft。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/workflows/router.py`
- Modify: `homeassistant/custom_components/tivoo/workflows/drafts.py`
- Modify: `homeassistant/custom_components/tivoo/workflows/orchestrator.py`
- Modify: `homeassistant/custom_components/tivoo/workflows/native_client.py`
- Modify/Create focused tests under `tests/homeassistant/custom_components/tivoo/`

**Routing contract:**
- Existing foreground Draft only intercepts explicit workflow-reference/confirmation/selection/cancel/revise utterances; unrelated new topics continue through normal routing.
- `LOCAL`: existing HA local intent already matched; direct execution.
- `WORKFLOW_READ/MANAGE`: list/detail/trace/enable/disable/run/delete-target-resolution; deterministic gateway, no Planner.
- `WORKFLOW_PLAN`: clear create/revise request; direct to background Deep Planner, never via Qwen.
- `FAST`: ordinary conversation; existing Qwen path.
- V1 removes production `capability_build` and generic `COMPLEX_REASONING` routing. Future `DEEP_GENERAL` is a separate feature, not part of this plan.

- [ ] **Step 1: RED capability route matrix**

B3 修改路由前用现有短反馈测量语音结束至 S3 开始播放的基线，记录样本、环境和可复测的 ACK 预算；预算不得超过 5 秒。B4 在相同条件下注入 5 秒 Planner 延迟，逐次验证实际播放首响满足预算且早于规划完成，另记 STT final 至播放的耗时。

在任何会执行设备动作的本地匹配之前，先识别整句中的未来/重复意图与明确的草稿引用；有歧义先澄清。其余即时指令继续交给现有 matcher。 从生产文本入口同时观察路由和动作次数：“打开饮水机”执行一次；“每天七点打开饮水机”确认前零动作；规划期间“现在打开饮水机”执行一次且草稿保留。用替身或 Helper 计数。

Create a focused corpus covering:
- immediate HA commands;
- ordinary chat/knowledge questions, including long/complex wording;
- explicit workflow create/revise/read/manage;
- persistent trigger + future action without the word “workflow”;
- ambiguous phrases such as “晚上把灯关了”.

Assert exact route and that route evaluation itself makes no provider/MCP call.

- [ ] **Step 2: Refactor router semantics**

Replace old complexity-oriented naming with routing features such as:
- persistent/future trigger;
- workflow reference/mutation;
- condition + future action;
- wait/multi-step signal;
- active Draft/interaction state.

Do not route by text length or a single opaque weighted “complexity score”.

- [ ] **Step 3: Ambiguity gate before adding any classifier**

Implement deterministic rules + explicit clarification result for low-confidence workflow ambiguity.

Run the corpus first without a classifier. Only if false-route/over-clarification results fail the documented gate may this batch add a tiny local classifier adapter. If added:
- local inference only;
- output limited to route enum + confidence;
- no external API/token cost;
- no HA write capability;
- exact model/runtime and measured latency recorded.

Do not install a classifier merely because the architecture has a slot for one.

- [ ] **Step 4: Reuse Draft state for background planning**

Do not add a new Job database. Reuse current Draft/ForegroundTaskState.

Use existing `validating` as the in-flight planning/validation state for V1; keep `ready`, `awaiting_user`, terminal states and TTL semantics.

Add only the minimal request/revision identity needed to reject stale planner completion.

- [ ] **Step 5: RED Planner latency is not awaited by foreground orchestration**

Use a fake planner blocked on an event:

```python
async def test_workflow_plan_returns_started_before_planner_finishes():
    result = await orchestrator.start_workflow_plan("每天晚上关灯")
    assert result.status == "planning_started"
    assert planner.finished is False
```

The background task may await `WorkflowAgentClient.async_plan`; the foreground method may not.

- [ ] **Step 6: RED stale result / cancel / supersede**

Prove:
- explicit cancel/discard makes later planner completion a no-op;
- revise while planning starts a newer revision/request;
- older result cannot replace candidate/confirmation from the newer revision.

No “last response wins” behavior.

- [ ] **Step 7: RED Planner does not own the conversation**

While fake Planner is still pending:
- a LOCAL command can complete;
- a FAST turn can be handed to Qwen;
- current Draft remains addressable by explicit “刚才那个任务/取消/改成…” interaction.

Do not hold a global voice/conversation lock for planning.

- [ ] **Step 8: Add bounded timing facts**

Record at least `route_ms` and `planner_ms` on the existing diagnostic/Control Center path without adding hot-path disk IO or polling.

Planner text/tool trace is not copied into normal voice context.

- [ ] **Step 9: GREEN focused suites**

Run router, Draft, Interaction, Orchestrator and native client focused tests.

- [ ] **Step 10: Commit**

```bash
git add homeassistant/custom_components/tivoo/workflows tests/homeassistant/custom_components/tivoo
git commit -m "refactor(workflows): separate capability routing from background planning"
```

**Stop after this commit.**

---

## B4: Tivoo Voice End-to-End + Realtime Latency Semantics

**本批目标：** 把 B3 已证明的本地路由/后台 Planner 接到真实 Tivoo 语音，保证慢 Planner 不制造数秒静默；复用现有 Qwen/TTS/playback owner，不建设新的 Voice Agent 平台。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/assist_satellite.py`
- Modify: `homeassistant/custom_components/tivoo/workflows/orchestrator.py`
- Modify only if needed: `homeassistant/custom_components/tivoo/llm.py`
- Modify/Create focused voice tests under `tests/homeassistant/custom_components/tivoo/`
- Modify existing local-intent/Qwen satellite regression tests

- [ ] **Step 1: RED normal voice bypass**

```python
async def test_non_workflow_turn_never_calls_planner():
    await satellite.handle_text("今天天气怎么样")
    assert planner.calls == []
```

Repeat B3’s three utterances through the satellite text entry with the actual matcher wired and device calls redirected to a test double. Also assert an already-matched LOCAL command does not call Qwen or Planner.

- [ ] **Step 2: RED WORKFLOW_READ/MANAGE bypasses Planner**

List/detail/trace and unique explicit enable/disable/run use deterministic HA facts/gateway.

Delete resolves the exact owned target deterministically and requires confirmation; target resolution itself does not call Planner.

- [ ] **Step 3: Implement immediate workflow ACK**

For create/revise:

```text
Sherpa final text
 -> capability router
 -> create/bind Draft
 -> start background planner task
 -> short ACK through existing Tivoo voice owner
 -> return voice turn
```

ACK wording may only mean “已接收/正在整理”, never “已经创建/已经成功”.

Do not wait for Proposal before ACK.

- [ ] **Step 4: Planner completion -> clarification or confirmation**

When the background result is still current:
- ambiguities -> existing selection/clarification flow;
- valid Proposal -> concise factual summary + confirmation;
- failure -> short failure fact.

Use templates/existing TTS where sufficient; do not require a second Qwen call just to announce state.

- [ ] **Step 5: RED delayed Planner realtime behavior**

Inject a 5s fake Planner delay.

Assert:
- workflow ACK is produced before planner completion;
- a subsequent LOCAL command can complete during the 5s delay;
- a subsequent FAST/Qwen turn can start during the delay;
- no planner tool trace is streamed into Qwen context.

- [ ] **Step 6: RED interruption semantics**

Prove:
- barge-in/stop-current-TTS does not discard the Draft;
- “取消刚才那个任务” explicitly discards it;
- “改成25度” supersedes/replans rather than silently cancelling all workflow state.

Audio interruption and task cancellation are separate signals.

- [ ] **Step 7: Voice response ownership**

Reuse existing Tivoo playback/TTS/Qwen owner and real S3 playback state. Do not add AnnouncementService/Voice Journal.

若新版对话正在播放，保留当前 Draft 的待确认摘要，待播放权空闲且 revision 仍有效再提示一次；期间也可主动查询草稿。已取消、过期或被替换的摘要不得播报。 用重叠播放和取消两种情况验证。

- [ ] **Step 8: Stage latency telemetry**

Expose/record separately:
- route latency;
- workflow ACK measured at actual S3 playback start against the B3 budget and 5s ceiling; record speech end and STT final separately;
- planner latency;
- HA commit latency.

Compare ordinary LOCAL/Qwen path with pre-B4 baseline. Do not merge them into one “workflow total” metric.

- [ ] **Step 9: RED provider/agent outage**

```python
async def test_agent_outage_does_not_break_local_control():
    workflow_agent.fail_all = True
    result = await satellite.handle_text("打开饮水机")
    assert result.local_control_succeeded is True
```

仅规划 provider 不可用时，HA 查询、启停、手动运行和已确认 Proposal 的提交仍可用；workflow_agent 整体或 HA-MCP 不可用时，工作流管理入口明确显示暂不可用。已有 HA 自动化及普通 local/Qwen 对话独立运行。 分别注入规划 provider 和整个网关故障。

- [ ] **Step 10: GREEN regressions**

Run workflow voice tests + current local intent + Qwen satellite regression suites; verify no new S3 polling/task and no provider call on ordinary routing.

- [ ] **Step 11: Real quiet-device acceptance**

Use Helper/test entities where possible:
- natural-language create/query/revise/delete;
- deliberately slow Planner and confirm immediate ACK;
- speak/issue another ordinary command while Planner runs;
- barge-in without cancel;
- explicit cancel and supersede.

No audible household-device side effects are required.

- [ ] **Step 12: Commit**

```bash
git add homeassistant/custom_components/tivoo tests/homeassistant/custom_components/tivoo
git commit -m "feat(tivoo): connect realtime voice to background workflow planner"
```

**Stop after this commit.**

---

## B5: Control Center HA-Native Workflow Management

**本批目标：** 用现有 Control Center 做 Tivoo Automation 的真实管理面；不建设新的工作流数据库、DAG 编辑器或 reasoning trace UI。

**Files:**
- Create: `homeassistant/custom_components/tivoo/control_center/workflow_websocket.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/websocket.py`
- Modify: `homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js`
- Create: `tests/homeassistant/custom_components/tivoo/test_control_center_workflows.py`
- Modify: frontend static tests as repository convention requires

**Interfaces:**
- websocket list/detail/traces call workflow_agent deterministic endpoints.
- enable/disable/run/delete call same deterministic gateway as voice.
- natural-language create and revise create the same Draft/background Planner path as voice.
- UI may show route/planner/commit timing summaries, but not hidden reasoning/tool transcripts.

- [ ] **Step 1: RED list source**

```python
async def test_control_center_lists_only_agent_ha_facts(hass_client):
    rows = await ws_call("tivoo/workflows/list")
    assert rows == workflow_agent.owned_rows
    assert legacy_registry.read_count == 0
```

- [ ] **Step 2: Implement WebSocket read/manage commands**

No optimistic UI state; mutation completes after workflow_agent/HA read-back.

- [ ] **Step 3: RED mobile list fields**

Assert each card shows alias, enabled, trigger summary, validation status and recent trace summary without loading full trace bodies.

- [ ] **Step 4: Implement mobile UI**

手机列表提供“新建”，复用语音的 Draft、澄清与确认；取消后列表不新增条目，提交回读后新条目可见。网关离线显示管理不可用，不能误显示为空列表。一级导航保留“工作流”；详情按需加载 config summary/references/traces。无 DAG editor、Builder/Trace-of-reasoning 页面。

- [ ] **Step 5: RED revise/conflict/delete**

Natural-language revise shows a planning state while background Planner runs. Stale revise displays conflict and keeps current HA version; delete requires UI confirmation and ownership check.

- [ ] **Step 6: GREEN Control Center suites**

Run websocket/frontend focused tests and existing Control Center regressions.

- [ ] **Step 7: Real browser/mobile smoke**

360/390/430px，真实 create/confirm/list/detail/revise/enable/run/delete test Automation；确认页面展示来自 HA 的事实而不是 Draft 猜测。

- [ ] **Step 8: Commit**

```bash
git add homeassistant/custom_components/tivoo/control_center tests/homeassistant/custom_components/tivoo
git commit -m "feat(control-center): manage ha-native tivoo workflows"
```

**Stop after this commit.**

---

## B6: Legacy Runtime Retirement + Migration + Real NAS Acceptance

**本批目标：** 只在新路径稳定后停止旧 WorkflowRuntime/Builder，处理真实旧数据并完成最终验收；不新增功能。

**Files:**
- Modify: `homeassistant/custom_components/tivoo/__init__.py`
- Modify: `homeassistant/custom_components/tivoo/const.py`
- Modify/Remove only after consumer search:
  - legacy workflow runtime files under `homeassistant/custom_components/tivoo/workflows/`
  - `services/workflow_builder/`
  - `deploy/nas/compose/workflow-builder.yml`
- Modify tests to remove legacy-only expectations while retaining reused router/draft/interaction tests.
- Create: `docs/superpowers/reports/2026-12-02-ha-native-workflow-v1-acceptance.md`
- Update: `docs/README.md`, `docs/superpowers/plans/README.md`

- [ ] **Step 1: Inventory legacy production data**

Read real old Registry before shutdown. Record count and IDs. Do not assume it is empty.

- [ ] **Step 2: Pre-cutover real functional acceptance with isolated Helpers**

At minimum:
- time trigger + condition + multiple actions;
- state trigger + choose/wait;
- query/list/detail;
- revise;
- config_hash conflict;
- enable/disable/run;
- delete;
- deterministic route corpus: LOCAL/FAST do not call Planner, WORKFLOW_PLAN does not first call Qwen;
- 5s artificial Planner delay still gives early ACK and allows another local/Qwen turn;
- barge-in vs cancel vs supersede semantics;
- ambiguous routing clarifies instead of silently guessing;
- route/ACK/planner/commit timing facts are separately observable;
- mobile create/confirm/read-back and Control Center real facts/traces.

Keep the legacy runtime recoverable. Pass these functional gates before changing any existing user workflow.

- [ ] **Step 3: Migrate and cut over one workflow at a time**

Record each original enabled state. Stage and verify the HA config and Label without enabling a second trigger path; if staging disabled is unavailable, disable the old definition before creating the replacement. Restore the original enabled state on the new side. On failure disable the replacement before restoring the old side. Record an empty inventory as a no-op.

- [ ] **Step 4: RED double-runtime protection**

```python
async def test_new_mode_does_not_start_legacy_scheduler():
    await async_setup_entry(...)
    assert WORKFLOW_RUNTIME_DATA not in hass.data
```

Only flip this after migration evidence is complete.

- [ ] **Step 5: Stop legacy runtime initialization**

Retain reused router/drafts/interaction. Remove imports/startup of Registry/Compiler/Runner/Scheduler/Run Journal.

- [ ] **Step 6: Post-cutover real acceptance**

Verify the old scheduler stays stopped after HA restart; a single Helper trigger causes one action and originally disabled rules stay disabled. Test provider-only and gateway outages separately against C046/C047, including management UI status, ordinary voice and an existing HA Automation. Resolve failed cutover checks before removing legacy components.

- [ ] **Step 7: Provider portability smoke**

Change only model configuration to a second available OpenAI-compatible endpoint/model if one exists in the environment; otherwise record single-provider qualification without inventing portability evidence.

- [ ] **Step 8: Full relevant regression**

Run workflow_agent, Tivoo workflow/router/Draft, Control Center, local-intent, Qwen/satellite focused suites; compile/lint/diff checks.

- [ ] **Step 9: Remove unused legacy code and retire Builder**

After the preceding checks pass, search production imports and deployment consumers. Remove only unused modules and the unused Builder deployment; preserve migration data. Rerun the focused regressions after cleanup.

- [ ] **Step 10: Write acceptance report**

Explicit PASS/DEGRADED/UNAVAILABLE; record upstream HA-MCP/Agents SDK/provider/HA versions, whether optional local classifier was required, and measured stage latencies.

- [ ] **Step 11: Commit**

```bash
git add homeassistant services deploy tests docs
git commit -m "refactor(workflows): retire custom runtime for ha-native automation"
```

**Stop after this commit.**

---

## Dependency Summary

```text
B0 external stack qualification
 |
 v
B1 workflow_agent deterministic HA-native gateway
 |
 v
B2 OpenAI-compatible planner + Draft reuse
 |
 v
B3 capability router + background planner lifecycle
 |
 v
B4 realtime voice end-to-end
 |
 v
B5 Control Center management
 |
 v
B6 migration + legacy retirement + real acceptance
```

## Old Plan Mapping

| 原批次 | 新处理 |
|---|---|
| B0 qualification | 历史证据保留；新 B0 只资格 HA-MCP/Agents SDK/Provider 组合 |
| B1 Registry schema/persistence | 不再生产使用；HA Automation storage 替代 |
| B2 CommandService | 语义简化为 workflow_agent deterministic commit |
| B3 global runtime | 不再需要自建 workflow runtime |
| B4 catalog/validator | HA-MCP search + HA Skills + HA validation 替代 |
| B5 compiler | 删除职责；直接生成 HA native config |
| B6 Run Journal | HA traces/Recorder 替代 |
| B7 Runner | HA native runtime 替代 |
| B8 Scheduler | HA native scheduler 替代 |
| B9 Draft/interaction | **继续复用** |
| B10 Router/read | **继续复用并改读 HA-native facts** |
| B11/B11.1 Builder | 归档；新 V1 不需要 |
| B12-B18 | **取消，不执行** |
| B19 Announcement | 取消独立子系统，复用现有 Tivoo voice owner |
| B20 Voice E2E | 对应新 B3（后台 orchestration）+ B4（真实语音），并把慢 Planner 移出首响关键路径 |
| B21 Acceptance | 对应新 B6，围绕真实 HA-native 路径与 realtime/planner 分离验收 |

## Self-Review

- **Spec coverage:** HNW-C001-C066 均由 B0-B6 至少一个 owning batch 覆盖；V1 验收 HNW-A01-A15 全部在 B0-B6 有门禁。
- **YAGNI:** 没有 Builder、Code Runner、Connector、第二 Registry、第二 Scheduler、第二 Run Journal、DAG editor。
- **Reuse:** HA 编排/执行/Trace -> HA；AI 工具层 -> HA-MCP；HA domain skills -> bundled skills；MCP loop/provider -> Agents SDK；Tivoo 只保留已有 Router/Draft/Interaction/voice/UI。
- **Migration safety:** 新路径通过前不删旧 runtime；最终停旧前检查真实 Registry。
- **Provider portability:** 只冻结 OpenAI-compatible 接口，不冻结单一模型；实际能力以 B0 精确组合资格为准。
