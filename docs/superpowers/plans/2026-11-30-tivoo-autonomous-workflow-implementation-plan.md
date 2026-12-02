# Tivoo Autonomous Workflow Implementation Plan

> **ARCHIVED / SUPERSEDED — 2026-12-02**
> B0-B11.1 已有实现/资格证据，保留作为复用与历史参考；B12-B21 被 HA-native 新设计取代，未执行 checkbox 不再是当前 backlog。
> 当前计划：`docs/superpowers/plans/2026-12-02-tivoo-ha-native-workflow-implementation-plan.md`。
> 归档交接：`docs/superpowers/reports/2026-12-02-autonomous-workflow-redesign-archive.md`。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (- [ ]) syntax for tracking.
>
> **Execution rule:** 按 B0 → B21 顺序执行。每个 Batch 必须在一个独立上下文中完成“读取设计/合同与 owning code → 必要的真实资格探测 → RED → 最小实现 → 聚焦测试 → 必要回归 → diff 复核 → 单独提交”，随后停止；不得在同一上下文顺手进入下一 Batch。
>
> **Qualification rule:** 任何依赖真实 HA、NAS、Qwen、Builder、skill、connector 或 code runner 的能力，都只能引用已经生成的资格记录。发现真实环境与设计候选不同，优先把能力标记 degraded/unavailable 或缩小当前 IR，而不是补造接口、工具或测试结果。
>
> **Authority rule:** Registry、Run Journal、Reasoning Trace、Voice Event Journal 分别只保存各自权威事实。Control Center、Qwen、Deep Reasoner、浏览器缓存和普通日志都不得成为第二份工作流权威。
>
> **Scope rule:** 本计划只实现合同矩阵 V1。合同 §43 的 DEFERRED 项不得在任一 Batch 中顺手加入。

**Goal:** 在现有 Tivoo Home Assistant 集成内实现一套以 Control Center 为权威人工管理面、Workflow Registry 为定义权威、HA Script 为控制流内核、Run Journal 为运行事实权威的自主工作流系统；自然语言创建/复杂修改由受资格约束的 Deep Reasoner + Builder 完成，普通查询保持本地快速，主动语音复用现有 Tivoo/Qwen 输出链且不伪造播放事实。

**Architecture:** 工作流运行时是 HA 进程级单例，Tivoo ConfigEntry 仍只拥有设备、Qwen 与 Control Center conversation endpoint。构建链、权威写入链和执行链分开：Router/Draft/Reasoner 只生成 candidate；WorkflowCommandService 才能 durable mutation；Compiler 把固定 revision 编译成 HA Script，Runner 只执行已资格的 runtime capability 并写 Run Journal。Builder Container、Runtime Executor Manifest、Binding Catalog、Voice qualification 均先真实探测后使用。

**Tech Stack:** Home Assistant 2026.11 custom integration、Python 3.14、HA Script/Template/Service/Event helpers、aiohttp、pytest-homeassistant、现有 QwenRealtimeBridge、现有 Control Center WebSocket + 单页前端、Docker Compose on NAS、独立 Workflow Builder service、独立低权限 Code Asset Runner、OpenAI-compatible Deep Reasoner provider（具体协议/模型由 B0/B11 资格结果冻结）。

**Plan baseline:** feature/tivoo-autonomous-workflows@8b1abb4

**Spec:**
- docs/superpowers/specs/2026-11-30-tivoo-autonomous-workflow-design.md
- docs/superpowers/specs/2026-11-30-tivoo-autonomous-workflow-contract-matrix.md

## Global Constraints

- Workflow Registry 是定义唯一权威；任何正式 create/update/delete/enable/disable/copy 都必须经过 WorkflowCommandService。
- Run Journal 是真实 trigger/run/step/terminal 权威；Reasoning Trace 不是运行事实。
- Control Center 是 Tivoo Autonomous Workflow 域的权威人工管理入口；mutation 不允许乐观假提交。
- Qwen 不生成 Workflow IR，不拥有 Registry mutation 权限；WORKFLOW_READ 不调用 Deep Reasoner。
- Deep Reasoner、Builder shell、skill 和 tool 都只能产 candidate/patch/artifact；不能绕过 CommandService 或 Publisher。
- 工作流 runtime 必须是 HA 全局单例；不得继续用当前 Control Center first-entry 语义读取 workflow。
- 不改变现有 hass.data[DOMAIN][entry_id] entry runtime 形状；全局工作流运行时使用独立 hass.data key，避免破坏现有 next(iter(hass.data[DOMAIN].values())) 调用和测试。
- HA Script 是 choose/repeat/wait/parallel 的控制流内核；禁止 Tivoo 再写一套 Python 控制流解释器。
- 未通过 HA-SCRIPT-01..10 的语义不得暴露为 ready IR；资格失败时缩小 capability。
- Registry mutation 必须 temp → close → os.replace 成功后才 publish in-memory snapshot/revision/event/reconcile。
- Registry/Run/Trace/Voice/Draft 持久化 IO 不进入 PCM/STT/audio.delta 热路径。
- V1 per-workflow single active run；parallel 仅是单 run 内 HA Script parallel。
- 所有 binding 保存稳定 ID/revision/schema hash，不保存友好名作为执行目标，不静默自动换绑。
- Secret 只允许存在于受信任 provider/Connector Executor request boundary；Registry、IR、Builder workspace、Trace、Run Journal、普通 code asset 不保存真实 secret。
- Builder Container 不挂 Docker socket，不可写整个 HA /config；每 task_session 独立 workspace，/skills 和 /templates 只读。
- Builder Tools 与 Runtime Capabilities 严格分离；workspace_exec 等永远不能进入 Workflow IR。
- 主动语音必须经过 AnnouncementService；普通 Draft/Runner/Scheduler 不直接写 S3 PCM。
- Qwen single-owner 是当前真实限制；未资格的 tool-disable/verbatim/owner 能力必须降级 deterministic TTS。
- 任何“成功”必须由对应权威 read-back 证明：commit 看 Registry，run 看 Run Journal，speech 看 Voice Event playback completion。
- 每个 Batch 只修改 owning files。发现上游合同/资格缺口时停止当前 Batch，记录 evidence，回 owning Batch 或规格 addendum，不跨批顺手修。

## File Structure

新增主包固定为 homeassistant/custom_components/tivoo/workflows/，按职责拆分：

- __init__.py：包出口，不持有运行时状态。
- models.py：Workflow/Trigger/Step/Binding/Run/Draft/Trace/Voice/manifest 的 V1 值对象、枚举和 stable error types。
- qualification.py：资格记录、环境指纹、manifest load/invalidate，不执行工作流。
- persistence.py：Registry 原子 snapshot、轻量 JSON/JSONL 文件 IO 公共原语。
- registry.py：immutable Registry snapshot、tombstone、mutation receipt。
- command.py：唯一 Registry mutation API 与 expected_revision/idempotency。
- read_service.py：Registry + Run Journal + runtime 派生只读视图。
- runtime.py：HA 全局 WorkflowRuntime 生命周期和组件装配。
- catalog.py：Runtime Executor Manifest、Binding Catalog、Capability Catalog。
- validation.py：Workflow candidate/schema/template/binding/policy/qualification validation。
- compiler.py：WorkflowDefinition@revision → HA Script sequence + mapping/hash。
- journal.py：Run Journal append/query/recovery/retention。
- runner.py：run admission、HA Script owner、cancel、terminal normalization、postcondition。
- scheduler.py：manual/time/state/event trigger registration、stale guard、next_run。
- drafts.py：Draft Store、TTL、request receipts、pending interaction。
- interaction.py：CandidateResolver、ForegroundTaskState、Interaction Link Index。
- router.py：LOCAL/WORKFLOW_READ/FAST/WORKFLOW_REASONING/COMPLEX_REASONING。
- builder.py：Builder service client、workspace identity、Builder Manifest adapter。
- broker.py：Reasoning Tool Broker + mode allowlist + redaction。
- skills.py：Skill Resolver + qualification-only selection。
- trace.py：Reasoning Trace append/query/recovery/retention。
- reasoning.py：provider adapter、ReasoningRequestV1/ResultV1 structured exchange。
- connectors.py：ConnectorOperation registry、Credential Broker、trusted connector executor。
- assets.py：Code Asset manifest/publisher/client/runtime binding。
- endpoint.py：EndpointRegistry 与 origin/default target resolution。
- voice_journal.py：Voice Event Journal。
- announcement.py：AnnouncementService queue、owner arbitration、Qwen/TTS provider selection。
- orchestrator.py：Draft/Reasoner/CommandService/Announcement 的应用层串联，不成为事实权威。

现有文件只承担适配：
- homeassistant/custom_components/tivoo/__init__.py：创建/复用全局 WorkflowRuntime，注册/注销 endpoint。
- homeassistant/custom_components/tivoo/assist_satellite.py：Sherpa final text 后调用 Router/Orchestrator；保留现有 local/Qwen owner。
- homeassistant/custom_components/tivoo/llm.py：增加 bounded workflow read-only tools/handoff；不增加 mutation tool。
- homeassistant/custom_components/tivoo/control_center/workflow_websocket.py：新增 workflow API；现有 websocket.py 保留 conversation read API。
- homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js：增加工作流视图，不新建第二 SPA。

Builder：
- services/workflow_builder/：受控 workspace/skill/tool HTTP service。
- deploy/nas/compose/workflow-builder.yml：Builder 容器部署。
- tests/services/workflow_builder/：路径隔离、tool allowlist、无 secret/无 host escape。

Code Asset Runner：
- services/workflow_code_runner/：只运行已发布 artifact，默认无网络、无 business secret。
- deploy/nas/compose/workflow-code-runner.yml。
- tests/services/workflow_code_runner/。

测试主目录：
- tests/homeassistant/custom_components/tivoo/test_workflow_*.py
- tests/services/workflow_builder/
- tests/services/workflow_code_runner/

## Review Focus

1. **全局 runtime 误放进 hass.data[DOMAIN] 导致现有 entry 遍历崩溃**：B3 必须证明现有 entry lookup/next(iter(...)) 行为不受影响，并用第二 ConfigEntry 验证只有一套 WorkflowRuntime。
2. **persistence failure 后内存/事件/scheduler 已前进**：B1/B2 必须注入 write/replace failure，证明 generation/revision/event/reconcile 均保持旧世界。
3. **stale callback / stale confirmation / stale UI revision 产生真实副作用**：B2/B8/B9 必须用旧 revision、删除后 callback、过期 confirmation 做负测试。
4. **HA Script 行为凭文档猜测**：B0/B5 只允许使用真实 environment fingerprint 下 verified/degraded 的 Script 语义；HA-SCRIPT-08/09 不通过时不得自写解释器补齐。
5. **模型/Builder 越权**：B11-B13 必须证明未资格 tool/skill 不进入 allowlist，Reasoner 无 mutation/publish，Builder 无 Docker socket、HA /config write、secret env。
6. **运行成功与播报成功混淆**：B7/B19 必须证明 VoiceEvent failed 不修改 Run terminal，Qwen text generation 也不等于 playback completed。
7. **Run Journal/Trace/Voice 日志泄露 secret 或无界输出**：B6/B13/B16/B19 必须覆盖 header/token/redaction、32 KiB tool result、分页、retention。
8. **WORKFLOW_READ 误走 Deep Reasoner**：B10/B20 测量并断言 read 路径只读取本地 Registry/Run facts，普通 FAST 继续现有 Qwen。
9. **active run 被 edit 污染**：B7 必须在 run 启动后提交新 revision，证明旧 run 仍执行 pinned snapshot/hash。
10. **Builder workspace 被当正式事实源**：B11/B17 必须模拟 Builder 重启/目录清理，证明 Draft/Registry/Code Asset Store 足以恢复正式状态。

---

## B0: 真实环境资格基线与 Manifest 骨架

**本批目标：** 只建立资格数据模型、probe harness 和第一份真实环境证据。不得创建 Registry、Runner、Scheduler 或 UI。任何暂时无法安全实测的能力明确 unverified/unavailable。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/__init__.py
- Create: homeassistant/custom_components/tivoo/workflows/models.py
- Create: homeassistant/custom_components/tivoo/workflows/qualification.py
- Create: scripts/probe-autonomous-workflow-baseline.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_qualification.py
- Create on execution: docs/superpowers/reports/2026-11-30-autonomous-workflow-b0-qualification.md
- Create on execution: docs/superpowers/reports/evidence/autonomous-workflow-b0-qualification.json

**Interfaces:**
- QualificationStatus = verified | degraded | unverified | unavailable
- EnvironmentFingerprint.from_hass(hass) -> EnvironmentFingerprint
- QualificationRecord(capability_id, status, version, limitations, evidence_refs, validated_at, environment_fingerprint)
- RuntimeExecutorManifestV1.get(executor_id) -> QualificationRecord | None
- BuilderCapabilityManifestV1.get(capability_id) -> QualificationRecord | None
- async_load_qualification(hass) -> QualificationBundle
- qualification_invalidated(record, current_fingerprint) -> bool

**Steps:**
- [x] Step 1: RED manifest/fingerprint tests: status serialization、fingerprint change 只失效相关 record、unverified 不等于可用。
- [x] Step 2: 实现最小 model/qualification loader；不写运行逻辑。
- [x] Step 3: 在真实 HA/NAS 运行无业务副作用 probe，记录 HA version、Tivoo integration revision、Script 构造/async_run/async_stop/variables/template/condition/delay-wait/repeat/parallel/service error/terminal 的 HA-SCRIPT-01..10 证据。任何需要真实设备动作的项目用测试实体或标 unverified，不碰用户真实设备。
- [x] Step 4: 真实核对 HA admin WebSocket 判定 API；记录调用方式，不从文档猜。
- [x] Step 5: 真实核对当前 Qwen async_run_text、single-owner；tool-disable/verbatim/owner arbitration/user-context 没有证据则保持 unverified，不为过 B0 强行播放或改配置。
- [x] Step 6: 记录当前 Builder Container 不存在/未资格的真实状态；不得写 fabricated image/tool/skill version。
- [x] Step 7: GREEN: ./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_workflow_qualification.py -q
- [x] Step 8: diff/evidence review：报告中的 verified 项必须每项有 evidence_ref；git diff --check。
- [x] Step 9: Commit: git commit -m "test(workflows): establish qualification baseline"

**Stop after this commit.**

### Post-B0 外部前置能力冻结（2026-11-30）

**当前进度：B0 已完成并提交；Post-B0 外部资格与 canonical authority 已在 `b1d4bd4` 冻结；B1、B2、B3 已完成本批实现与验证。下一实现批次是 B4。**

后续 Batch 开始前统一引用 `docs/superpowers/reports/2026-11-30-autonomous-workflow-external-prerequisite-qualification.md`；运行时资格单一权威为 `docs/superpowers/reports/evidence/autonomous-workflow-qualification.json`，部署时原样放入 HA 默认 `/config/tivoo_autonomous_workflow_qualification.json`。B0/Post-B0 原始 evidence 只作为证据来源，不再分别作为 loader 输入。该补充资格已在真实 NAS/HA 环境确认：B1 `/config` 同目录 `os.replace` 可用；B8 使用 HA `async_track_time_change` + `find_next_time_expression_time` 的本地时区/DST 语义；Deep Reasoner 已有可用 DashScope OpenAI-compatible `/chat/completions` 入口，`qwen3.8-flash` 的 function tool calling 与 strict `json_schema` 均实测通过；Qwen Gateway `GET /api/memory` 可作为只读 User Context Bridge；当前 Qwen bridge 不提供单次 tool-disable/verbatim 保证且是 single-owner，因此精确信息冻结为 deterministic TTS fallback。Builder 容器仍由 B11 创建，不把“当前不存在”解释成外部能力不可实现。

---

## B1: Workflow V1 Schema + RegistryPersistenceAdapter

**本批目标：** 冻结可执行 V1 value model 与 Registry 原子持久化。此批不提供 mutation service、不注册 scheduler。

**Files:**
- Modify: homeassistant/custom_components/tivoo/workflows/models.py
- Create: homeassistant/custom_components/tivoo/workflows/persistence.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_models.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_persistence.py

**Interfaces:**
- WorkflowDefinitionV1 / TriggerSpecV1 / StepSpecV1 / OutputPolicyV1 / CapabilityBindingV1 / MutationMetaV1
- RegistrySnapshotV1(registry_schema_version, generation, workflows, tombstones, recent_mutation_receipts, written_at)
- RegistryPersistenceAdapter.async_load() -> RegistrySnapshotV1
- RegistryPersistenceAdapter.async_commit(next_snapshot: RegistrySnapshotV1) -> None
- RegistryPersistenceAdapter.path = hass.config.path("tivoo/control-center/workflows/registry.json")

**Steps:**
- [x] Step 1: RED schema limits：trigger enum、step enum、repeat bound、static node <=256、nesting <=16、reserved vars、UUID/timezone/timestamps。
- [x] Step 2: RED atomic persistence：temp same dir、close before os.replace、load round-trip、malformed JSON fail closed。
- [x] Step 3: RED failure injection：encode/write/close/replace 任一失败向上抛且旧文件仍可 load。
- [x] Step 4: 最小实现 value model + serializer；不引入 Pydantic 若现有标准 dataclass/typing 足够。
- [x] Step 5: 最小实现 async file boundary；文件 IO 通过 hass.async_add_executor_job 或等价 verified boundary。
- [x] Step 6: GREEN focused tests + compileall。
- [x] Step 7: review：registry JSON 不含 secret/raw ConfigEntry/runtime object；git diff --check。
- [x] Step 8: Commit: git commit -m "feat(workflows): add v1 schema and atomic registry persistence"

**Stop after this commit.**

---

## B2: Workflow Registry + CommandService + ReadService

**本批目标：** 完成单一写路径、revision/idempotency/tombstone/read-back。Scheduler/Runner 仍以注入协议 stub 表示，不执行工作流。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/registry.py
- Create: homeassistant/custom_components/tivoo/workflows/command.py
- Create: homeassistant/custom_components/tivoo/workflows/read_service.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_registry.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_command.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_read_service.py

**Interfaces:**
- WorkflowRegistry.snapshot -> RegistrySnapshotV1
- WorkflowRegistry.get(workflow_id) -> WorkflowDefinitionV1 | None
- WorkflowCommandService.async_create(candidate, request_id, origin, ...) -> WorkflowMutationResult
- async_update(workflow_id, expected_revision, patch/candidate, request_id, ...)
- async_set_enabled(workflow_id, expected_revision, enabled, request_id, ...)
- async_copy(workflow_id, expected_revision, name, request_id, ...)
- async_delete(workflow_id, expected_revision, request_id, ...)
- WorkflowReadService.async_list/search/get(...) and runtime-enrichment callback protocol
- WorkflowMutationResult 包含 committed_revision、committed_workflow、reconcile_status、runtime_status、warnings、request_id。

**Steps:**
- [x] Step 1: RED create/update/enable/disable/delete/copy revision tests。
- [x] Step 2: RED expected_revision conflict + idempotency same payload replay + same request_id different payload conflict。
- [x] Step 3: RED persistence failure：内存 snapshot/generation 不前进，event/reconcile callback 不触发。
- [x] Step 4: RED delete tombstone/read-back/30d cleanup；delete 后 get 不返回 active definition。
- [x] Step 5: RED direct patch whitelist，只允许 name/description/common time trigger/output_policy；steps/bindings arbitrary JSON 拒绝。
- [x] Step 6: 实现单 asyncio mutation lock + durable-then-publish 顺序。
- [x] Step 7: GREEN focused tests；验证 create revision=1，后续成功 mutation +1。
- [x] Step 8: review：Deep Reasoner provenance 只能进 trace_id/mutation metadata，不能作为 origin 写主体。
- [x] Step 9: Commit: git commit -m "feat(workflows): add authoritative registry command path"

**B2 记录：** [Registry / Command / Read 验收报告](../reports/2026-12-01-autonomous-workflow-b2-registry-command.md)。mutation 返回持久化的完整提交确认以保证重试一致；实时 reconcile/runtime 状态另由 ReadService 注入源 read-back，未接线的组件不报告 ready。

**Stop after this commit.**

---

## B3: HA 全局 WorkflowRuntime + Endpoint Registry 基座

**本批目标：** 把 Registry/Command/Read 变成 HA 全局单例，同时保持现有 Tivoo entry runtime 完全兼容。只做 endpoint 注册/注销，不做播报。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/runtime.py
- Create: homeassistant/custom_components/tivoo/workflows/endpoint.py
- Modify: homeassistant/custom_components/tivoo/const.py
- Modify: homeassistant/custom_components/tivoo/__init__.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_global_runtime.py
- Modify only if required: tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py

**Interfaces:**
- WORKFLOW_RUNTIME_DATA = "tivoo_workflow_runtime"
- async_get_or_create_workflow_runtime(hass) -> WorkflowRuntime
- async_release_workflow_runtime(hass) -> None
- EndpointRegistry.register(entry_id, qwen_bridge, adapter, display_name)
- EndpointRegistry.unregister(entry_id)
- WorkflowRuntime.ref_count / async_start() / async_close()

**Steps:**
- [x] Step 1: RED single-entry lifecycle：first setup creates one global runtime；last unload closes it。
- [x] Step 2: RED two-entry lifecycle：second entry reuses same object；unload one entry keeps Registry alive。
- [x] Step 3: RED compatibility：hass.data[DOMAIN] 仍只含 entry_id keys；现有 tests that use next(iter(...)) 不看到 workflow runtime。
- [x] Step 4: RED endpoint availability/register/unregister 不修改 WorkflowDefinition。
- [x] Step 5: 实现 global runtime bootstrap，仅装配 B0-B2 已有组件；未实现 scheduler/runner 以 explicit unavailable component status 表示。
- [x] Step 6: GREEN focused + existing config/qwen/control-center lifecycle regressions。
- [x] Step 7: Commit: git commit -m "feat(workflows): add global ha runtime lifecycle"

**B3 记录：** [Global Runtime / Endpoint Registry 验收报告](../reports/2026-12-01-autonomous-workflow-b3-global-runtime.md)。双 ConfigEntry 共用 Registry；卸载重试、closed writer 和在途提交 drain 已由失败测试验证后修复。后续执行/播报能力保持 unavailable。

**Stop after this commit.**

---

## B4: Runtime Executor Manifest + Binding/Capability Catalog + Validator

**本批目标：** 建立“能怎么执行”和“当前实际有什么”两套事实；candidate 只能绑定真实且资格允许的 capability。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/catalog.py
- Create: homeassistant/custom_components/tivoo/workflows/validation.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_catalog.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_validation.py

**Interfaces:**
- RuntimeExecutorManifest.get(executor_id)
- RuntimeBindingCatalog.async_refresh_required(binding_keys)
- RuntimeBindingCatalog.async_search(query, kinds, limit)
- CapabilityCatalog.async_search(query, kinds, limit)
- CapabilityCatalog.async_get_schema(capability_id)
- WorkflowValidator.async_validate(candidate, *, mode) -> ValidationResult
- ValidationResult.status = ready | degraded | blocked | invalid

**Steps:**
- [x] Step 1: RED manifest filtering：unverified/unavailable executor 不能形成 ready capability；degraded limitation 必须 machine-readable。
- [x] Step 2: RED HA entity/service discovery：真实 stable entity_id/service schema；不做每实体有副作用 probe。
- [x] Step 3: RED schema hash drift、binding deletion、credential missing、subworkflow exact revision。
- [x] Step 4: RED template compile、step limits、repeat bounds、unknown type rejection。
- [x] Step 5: 实现按需/事件驱动 refresh hooks；禁止秒级全量轮询。
- [x] Step 6: 实现 validator，先 schema 再 capability/binding 再 executor/policy；不调用 LLM。
- [x] Step 7: GREEN + benchmark smoke：普通 catalog lookup 不读取全 HA schema 到 JSON。
- [x] Step 8: Commit: git commit -m "feat(workflows): qualify runtime bindings and candidates"

**Stop after this commit.**

---

## B5: HA Script Compiler 与 Leaf Action Bridge

**本批目标：** 把已验证 Workflow IR deterministic 编译成 HA Script sequence；B0 未资格的语义不得偷偷 fallback 到 Python 解释器。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/compiler.py
- Modify: homeassistant/custom_components/tivoo/workflows/runtime.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_compiler.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_script_bridge.py

**Interfaces:**
- CompiledWorkflow(sequence, step_mapping, response_mapping, instrumentation_plan, compiled_definition_hash)
- WorkflowScriptCompiler.compile(definition, bindings, executor_manifest) -> CompiledWorkflow
- WorkflowLeafActionExecutor.async_execute(run_context, step_id, capability_binding, args) -> structured result
- 内部 leaf bridge 的具体 HA Script response-variable 机制必须引用 B0 HA-SCRIPT-08 evidence；未通过时对应 leaf capability unavailable。

**Steps:**
- [x] Step 1: RED deterministic hash：相同 definition/binding/manifest revision 得到等价 sequence/hash。
- [x] Step 2: RED mapping：condition/choose/delay/wait/repeat/parallel 只使用 HA Script 支持形态。
- [x] Step 3: RED cancellation-compatible wait/delay structure；不实现自己的 sleep/repeat loop 控制流。
- [x] Step 4: RED leaf response mapping：read_state/connector/code_asset/subworkflow/announce 的 result_var 只在已资格 bridge 上生成。
- [x] Step 5: RED unknown/unverified executor compile fail，错误 code=qualification_unavailable。
- [x] Step 6: 实现 compiler + 最小 internal bridge adapter。
- [x] Step 7: 在真实 HA 用 B0 evidence 对 compiled sample 复测，不触碰真实家庭设备。
- [x] Step 8: GREEN + git diff 检查不存在自写 choose/repeat/wait executor。
- [x] Step 9: Commit: git commit -m "feat(workflows): compile v1 ir to ha script"

**B5 evidence:** [2026-12-01 编译器/Bridge 报告](../reports/2026-12-01-autonomous-workflow-b5-script-compiler.md)。当前对 `continue_on_error`、未支持的通用 action timeout、response-only HA service 明确返回 qualification_unavailable；Runtime 未开放生产 admission。真实 NAS HA 2026.11.0 isolated smoke 7 项 PASS。

**Stop after this commit.**

---

## B6: Run Journal 与真实运行事实模型

**本批目标：** 先实现 append-only 运行事实、查询、恢复和 retention，再接 Runner。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/journal.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_journal.py

**Interfaces:**
- RunJournal.async_append(event: RunJournalEventV1) -> None
- async_recent_runs(filters, limit, before) -> list[RunSummaryV1]
- async_run_detail(run_id) -> RunDetailV1 | None
- async_recover_interrupted(now) -> list[run_id]
- audit_health = healthy | degraded
- day files: /config/tivoo/control-center/workflows/runs-YYYY-MM-DD.jsonl

**Steps:**
- [x] Step 1: RED run_started/step_completed/step_failed/run_terminal/trigger_missed/announcement_linked round-trip。
- [x] Step 2: RED truncated/corrupt single line skip+warning，不毒死其它历史。
- [x] Step 3: RED terminal first-wins；late duplicate 只 technical warning。
- [x] Step 4: RED secret redaction/bounded output；Authorization/token/header 不落盘。
- [x] Step 5: RED restart orphan run_started → interrupted reason=ha_restart。
- [x] Step 6: RED 30-day/64MiB/day cleanup + in-memory 500 summary + page max 100。
- [x] Step 7: 实现 fail-open IO：append failure 标 audit_degraded，调用方可继续业务。
- [x] Step 8: GREEN focused tests。
- [x] Step 9: Commit: git commit -m "feat(workflows): add append-only run journal"

**B6 记录：** [Run Journal 验收报告](../reports/2026-12-01-autonomous-workflow-b6-run-journal.md)。仅实现日志存储与事实查询；Runtime / Runner 接线仍由 B7 负责。

**Stop after this commit.**

---

## B7: Workflow Runner + Postcondition + Cancel

**本批目标：** 完成 run admission、Script owner、single-run、idempotency、terminal normalization 和 postcondition；不注册自动 trigger。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/runner.py
- Modify: homeassistant/custom_components/tivoo/workflows/runtime.py
- Modify: homeassistant/custom_components/tivoo/workflows/read_service.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_runner.py

**Interfaces:**
- WorkflowRunner.async_run_workflow(workflow_id, *, request_id, trigger_snapshot) -> RunAdmissionResult
- async_run_ephemeral(definition, *, task_session_id, request_id) -> RunAdmissionResult
- async_cancel(run_id, request_id) -> CancelResult
- ActiveRunRecordV1
- VerificationExecutor.async_verify(binding, expected, observed) -> VerificationResult

**Steps:**
- [x] Step 1: RED admission 顺序：Registry exists/enabled/revision → single-run → executor/binding/credential revalidate → compile → run_started → Script。
- [x] Step 2: RED request idempotency 24h/2048 + restart rebuild from journal；same request retry 返回原 run_id。
- [x] Step 3: RED edit while active：新 Registry revision 不改变 run pinned definition/hash。
- [x] Step 4: RED terminal 分类：verified_success / accepted_unverified / partial / failed / cancelled / interrupted。
- [x] Step 5: RED service accepted != verified；不可验证动作保持 accepted_unverified。
- [x] Step 6: RED cancel/delete boundary：已发出的 leaf result 如实写，后续 step 不启动。
- [x] Step 7: RED 24h hard lifecycle timeout + subworkflow ancestry depth <=8/cycle reject。
- [x] Step 8: 实现 Script owner lifecycle 和 step instrumentation，最终只由 Runner 写 Run Journal terminal。
- [x] Step 9: GREEN focused + B5 compiler/B6 journal regression。
- [x] Step 10: Commit: git commit -m "feat(workflows): execute pinned revisions through ha script"

**B7 记录：** [Runner / Postcondition / Cancel 验收报告](../reports/2026-12-01-autonomous-workflow-b7-runner.md)。不注册自动 trigger；外部 executor 与 speech playback 仍由 owning batch 实现。

**Stop after this commit.**

---

## B8: Scheduler + Trigger Registration + next_run

**本批目标：** 实现 manual/once/daily/weekly/interval/state/event trigger，保证 stale callback 不产生新 run。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/scheduler.py
- Modify: homeassistant/custom_components/tivoo/workflows/runtime.py
- Modify: homeassistant/custom_components/tivoo/workflows/command.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_scheduler.py

**Interfaces:**
- WorkflowScheduler.async_reconcile(workflow_id) -> ReconcileResult
- async_reconcile_all()
- async_unregister(workflow_id)
- RuntimeRegistrationV1
- callback identity = workflow_id + revision + registration_id + occurrence identity

**Steps:**
- [x] Step 1: RED idempotent reconcile，同 workflow_id@revision 不重复 callback。
- [x] Step 2: RED stale callback after edit/disable/delete → no run_id/no device action。
- [x] Step 3: RED next_run only when enabled + registration success；state/event next_run_at=null with event_driven reason。
- [x] Step 4: RED once_at completion/missed consume occurrence，通过 internal CommandService durable lifecycle=completed。
- [x] Step 5: RED catch_up_window 0/default skip、有界补一次、busy trigger 写 trigger_missed 不写 run_started。
- [x] Step 6: RED registration failure → runtime degraded，不回滚 committed enabled definition。
- [x] Step 7: 实现时间型 trigger 使用 Post-B0 补充资格已验证的 HA `async_track_time_change` + `find_next_time_expression_time`；DST 缺失/重复小时行为直接引用补充资格证据，不自行实现时区算法。
- [x] Step 8: GREEN focused + command/runner regression。
- [x] Step 9: Commit: git commit -m "feat(workflows): schedule revision-fenced triggers"

**B8 记录：** [Scheduler / 触发器 / next_run 验证报告](../reports/2026-12-01-autonomous-workflow-b8-scheduler.md)。包含用户明确授权的 B7 automatic busy `run_id=None` 最小前置修复；不进入 B9。

**Stop after this commit.**

---

## B9: Draft Store + CandidateResolver + Foreground/Interaction Links

**本批目标：** 在没有 Deep Reasoner 的情况下先完成可持久化的多轮 task/draft 状态机、0/1/N selection、confirmation 和“刚刚/最近”引用。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/drafts.py
- Create: homeassistant/custom_components/tivoo/workflows/interaction.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_drafts.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_interaction.py

**Interfaces:**
- DraftStore.async_create/async_get/async_update/async_pause/async_discard/async_recover
- Draft request receipt: request_id + operation + base + input_hash → task_session_id/draft_id
- CandidateResolver.resolve_workflow(query) -> no_match | one | PendingSelectionV1
- ForegroundTaskState.bind(endpoint_id, task_session_id)
- InteractionLinkIndex.record(...) / resolve_recent(endpoint_id, reference, 24h)

**Steps:**
- [x] Step 1: RED Draft TTL：editing/awaiting 10m → paused；paused 24h → discarded；terminal metadata 7d。
- [x] Step 2: RED restart active→paused + clear selection/confirmation/foreground。
- [x] Step 3: RED request retry/idempotency 512/24h。
- [x] Step 4: RED candidate 0/1/N；N>1 不能自动选；delete one 也必须 confirmation。
- [x] Step 5: RED confirmation single-use/2m expiry/revision revalidate。
- [x] Step 6: RED per-endpoint foreground 独立；无 foreground 的“第二个/取消/改十点”不猜最近 draft。
- [x] Step 7: RED Interaction Link 只定位，再由 ReadService 读当前权威状态；link write fail 不阻塞 runtime。
- [x] Step 8: 实现轻量 durable store/index，不复制 Registry/Run 大对象。
- [x] Step 9: GREEN focused tests。
- [x] Step 10: Commit: git commit -m "feat(workflows): add durable draft interaction state"

**Stop after this commit.**

---

**B9 记录：** [Draft / Interaction 实现与验证](../reports/2026-12-01-autonomous-workflow-b9-draft-interaction.md)。仅完成本批，后续从 B10 开始。

## B10: Conversation Router + WORKFLOW_READ + Qwen Read-only Tools

**本批目标：** 把现有“local miss → Qwen”扩展为 LOCAL / WORKFLOW_READ / FAST / WORKFLOW_REASONING / COMPLEX_REASONING；此批 WORKFLOW_REASONING 只产生 task placeholder，不调用云端 Reasoner。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/router.py
- Create: homeassistant/custom_components/tivoo/workflows/orchestrator.py
- Modify: homeassistant/custom_components/tivoo/assist_satellite.py
- Modify: homeassistant/custom_components/tivoo/llm.py
- Modify: deploy/nas/qwen/README.md
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_router.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_qwen_tools.py
- Modify: tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py

**Interfaces:**
- ConversationRouter.route(text, endpoint_state) -> RouteDecision(route, ComplexityFeatureV1, reason)
- WorkflowOrchestrator.async_handle_read(...) -> AuthoritativeSpeechFacts
- workflow_search/get/list/recent_runs/run_get/recent_voice_links LLM tools are read-only and bounded <=32KiB。
- handoff_workflow_request / delegate_reasoning 只创建 Orchestrator request，不携带 IR/mutation。

**Steps:**
- [x] Step 1: RED precedence：pending interaction > existing local intent > WORKFLOW_READ > workflow create/revise > complex analysis > FAST。
- [x] Step 2: RED natural-language create/revise 从不先让 Qwen 生成 IR。
- [x] Step 3: RED WORKFLOW_READ 只调 ReadService，不调 Deep Reasoner；unknown facts 保持 unknown。
- [x] Step 4: RED read-only LLM tool schema 不存在 expected_revision/create/delete/update/enable。
- [x] Step 5: RED tools bounded/paged；多候选只返回 presentation data，不授权 Qwen 自选。
- [x] Step 6: 接入 assist_satellite，在保持现有 local path 和 Qwen owner lifecycle 下替换单一 else 分支。
- [x] Step 7: GREEN local/Qwen regressions + route duration feature record。
- [x] Step 8: Commit: git commit -m "feat(workflows): route authoritative workflow reads locally"

**B10 记录：** [Router / 权威查询 / Qwen 只读工具实现与验证](../reports/2026-12-01-autonomous-workflow-b10-router-read-tools.md)。仅完成本批，后续从 B11 开始。

**Stop after this commit.**

---

## B11: Workflow Builder Container + Builder Capability Manifest 真实资格

**本批目标：** 建立受控 Builder service 和每 task workspace；完成真实 tool/skill/provider qualification。此批不让 Reasoner 创建正式 workflow。

**Files:**
- Create: services/workflow_builder/server.py
- Create: services/workflow_builder/workspace.py
- Create: services/workflow_builder/tools.py
- Create: services/workflow_builder/requirements.txt
- Create: services/workflow_builder/Dockerfile
- Create: deploy/nas/compose/workflow-builder.yml
- Create: tests/services/workflow_builder/test_workspace.py
- Create: tests/services/workflow_builder/test_tools.py
- Modify: homeassistant/custom_components/tivoo/workflows/builder.py
- Modify: homeassistant/custom_components/tivoo/workflows/qualification.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_builder_client.py
- Create on execution: docs/superpowers/reports/2026-11-30-autonomous-workflow-b11-builder-qualification.md

**Interfaces:**
- Builder client operations: workspace_read/write/patch/exec/test/git_status/git_diff/git_commit and skill_list/skill_read。
- 所有 workspace operation 必须带 task_session_id，服务端 canonicalize path 后限定 /workspace/<task_session_id>/。
- /skills /templates read-only。
- BuilderCapabilityManifestV1 记录 image digest、tool versions/schema、skill qualification、provider capability、resource/network facts。

**Steps:**
- [x] Step 1: RED path traversal/symlink escape/other task access 拒绝。
- [x] Step 2: RED exec allowlist + timeout/output cap；默认没有 arbitrary host path。
- [x] Step 3: RED 容器无 Docker socket、无 HA /config write mount、无 business secret env。
- [x] Step 4: RED terminal workspace TTL 24h + recreate from Draft refs。
- [x] Step 5: 构建并在真实 NAS 启动 Builder；记录实际 image digest/CPU/memory/pids/network，不在计划中预设数值。
- [x] Step 6: 真实验证 using-superpowers loader + Builder 最小 RED→GREEN→compile→commit 模拟；B11.1 按实际证据重新裁定逐项 skill 状态，只有确有模拟证据的项目保持 verified，其余保持 unverified/unavailable。
- [x] Step 7: 消费并在 Builder 目标环境复核 Post-B0 provider 资格：已知可用基线为 DashScope OpenAI-compatible `/chat/completions` + `qwen3.8-flash`，function tool calling 与 strict `json_schema` 已实测通过；若生产模型/endpoint 改变则对该精确组合重跑资格，失败时退回该已验证组合。现有 NAS `/volume1/docker/qwen-audio-agent/config/config.env`（0600）已确认包含所需 API key/base URL/model，HA 容器也已用选择性注入完成 HTTP 200 provider probe；部署使用 Compose 1.28.5 `--env-file` 做插值，只映射三个命名值到 trusted Gateway 的 `TIVOO_REASONING_PROVIDER_*`，禁止 shell `source` 该 env file，且不把整份 qwen env 或任何 provider secret 暴露给 Builder。
- [x] Step 8: 生成 Builder Manifest；未资格 tool/skill 不进入 verified/degraded。
- [x] Step 9: GREEN service/client tests + evidence review。
- [x] Step 10: Commit: git commit -m "feat(workflows): add qualified builder workspace"

**B11 记录：** [Builder 容器 / tool-skill-provider 真实资格 / Manifest / NAS 实测](../reports/2026-11-30-autonomous-workflow-b11-builder-qualification.md)。B11.1 已更正原报告中的完整 ready 与 skill 资格过度声明，当前结论以 B11.1 报告为准。

**Stop after this commit.**

---

## B11.1: Builder Qualification Gate 与证据更正

**本批目标：** 不实现 B12 Broker；只纠正 BuilderCapabilityManifestV1 的完整能力权威、ready gate 和 skill 资格证据，使当前真实缺口 fail-closed。

**Steps:**
- [x] Step 1: TDD 证明旧实现会在缺少 canonical discovery/validation tools 时错误 `ready=true`。
- [x] Step 2: Manifest 固定枚举合同 §24.1 的 22 个 canonical Builder Tool；B12 尚未实现的 12 项显式 `unavailable/planned_b12`，不伪造 schema/evidence。
- [x] Step 3: Builder 与 HA client 的 create/revise ready gate 同时要求必要 discovery/validation tool；当前 live Manifest 正确 `ready=false`。
- [x] Step 4: 重新审计 AW-C196；仅 `using-superpowers`、TDD、executing-plans、verification-before-completion 保持 verified，其余无独立模拟证据者降为 unverified，requesting-code-review 继续 unavailable。
- [x] Step 5: 在真实 NAS 对新 image digest 重新构建、部署、资源/网络/egress/secret 探测并更新 evidence。
- [x] Step 6: 修正三个重启型 CommandService 测试没有继承 fixture clock 导致的 24h receipt TTL 日期漂移；仅改测试时钟注入，不改生产 TTL。
- [x] Step 7: focused / workflow regression / lint / compile / diff verification；记录 B8 两个既有固定日期 Scheduler 失败。
- [x] Step 8: Commit `fix(workflows): correct builder qualification gate`。

**B11.1 记录：** [Builder 完整 ready gate / canonical Manifest / skill 证据更正 / NAS 复验](../reports/2026-12-02-autonomous-workflow-b11-1-qualification-correction.md)。当前 Builder 基础设施 healthy，但完整 Deep Reasoner Builder **尚未 ready**；B12 完成并真实资格 canonical discovery/validation tools 后才能重新计算为 ready。

**Stop after this commit.**

---

## B12: Reasoning Tool Broker + Skill Resolver

**本批目标：** 只实现后端强制的 mode allowlist、tool dispatch、redaction 和 skill selection；不调用真实 Deep Reasoner。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/broker.py
- Create: homeassistant/custom_components/tivoo/workflows/skills.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_tool_broker.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_skill_resolver.py

**Interfaces:**
- ReasoningToolBroker.allowed_tools(mode, manifest) -> ToolSpec[]
- async_call(task_session_id, mode, tool_name, args) -> RedactedToolResult
- SkillResolver.resolve(mode, task_shape, manifest) -> SkillRef[]
- Canonical tool IDs exactly follow contract §24.1。

**Steps:**
- [ ] Step 1: RED mode allowlists；complex_analysis 默认无 workspace write/exec。
- [ ] Step 2: RED manifest unverified/unavailable tool 不发给模型，即使代码里有 handler。
- [ ] Step 3: RED Builder Tool 不能返回 Registry mutation/publish handle。
- [ ] Step 4: RED capability_build 前 capability_search evidence required。
- [ ] Step 5: RED tool result redaction：token/header/credential value 在返回模型/trace 前删除。
- [ ] Step 6: RED skill selection：using-superpowers 是 ready gate；其它 skill 只从 qualified records 选择。
- [ ] Step 7: 实现 broker/skill resolver，并接通/资格合同 §24.1 中当前 `planned_b12` 的 workflow/capability/HA/connector/docs/validation read tools；更新 Builder Manifest qualification records，selection_reason 可追溯。
- [ ] Step 8: GREEN focused tests。
- [ ] Step 9: Commit: git commit -m "feat(workflows): enforce builder tool and skill policy"

**Stop after this commit.**

---

## B13: Deep Reasoning Gateway + Structured Result + Reasoning Trace

**本批目标：** 接入 B11 资格通过的真实 OpenAI-compatible provider，实现 provider-agnostic request/result、tool loop、structured output、Trace；仍不自动 commit workflow。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/reasoning.py
- Create: homeassistant/custom_components/tivoo/workflows/trace.py
- Modify: homeassistant/custom_components/tivoo/workflows/orchestrator.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_reasoning.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_trace.py
- Create: tests/integration/test_workflow_reasoning_provider.py

**Interfaces:**
- DeepReasoningGateway.async_reason(request: ReasoningRequestV1) -> ReasoningResultV1
- provider adapter protocol determined by B11 verified provider record。
- ReasoningTraceStore.async_start/append_tool/finish/query。
- structured result status/mode payload mutual exclusion exact per contract §23.3。

**Steps:**
- [ ] Step 1: RED request rebuild：provider session/history absent 仍可从 Draft + authoritative refs 构造完整请求。
- [ ] Step 2: RED tool call loop 只能走 B12 allowlist；unknown tool 拒绝，不转 shell。
- [ ] Step 3: RED strict JSON/structured output；markdown fence/free-text 不被后端猜成 candidate。
- [ ] Step 4: RED mode/result mutual exclusion、candidate refs 必须来自 broker-issued result。
- [ ] Step 5: RED tool failure → blocked/failed/needs_input，不补造值。
- [ ] Step 6: RED Trace 保存 provider-visible output/tool calls/results/validator refs/timing；hidden chain-of-thought 不虚构。
- [ ] Step 7: RED Trace redaction/30d/128MiB/paged detail/restart running→interrupted。
- [ ] Step 8: 对真实 provider 做 workflow_create 与 workflow_revise 最小无副作用 integration probe；证据写入 B11/B13 report。
- [ ] Step 9: GREEN focused/integration tests。
- [ ] Step 10: Commit: git commit -m "feat(workflows): add structured deep reasoning gateway"

**Stop after this commit.**

---

## B14: Draft Reasoning Orchestration + Candidate Commit

**本批目标：** 把 Router → Draft → Reasoner → Validator → pending interaction/CommandService 串起来，实现 create/revise 的真实后台状态机；不做主动语音。

**Files:**
- Modify: homeassistant/custom_components/tivoo/workflows/orchestrator.py
- Modify: homeassistant/custom_components/tivoo/workflows/drafts.py
- Modify: homeassistant/custom_components/tivoo/workflows/interaction.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_orchestrator.py

**Interfaces:**
- WorkflowOrchestrator.async_create_from_text(request_id, text, origin_endpoint_id, source_turn_id) -> accepted draft identity
- async_revise_from_text(...)
- async_respond_draft(draft_id, response/presentation/confirmation)
- async_cancel_draft(draft_id)
- async_resume_draft(draft_id)

**Steps:**
- [ ] Step 1: RED create accepted immediately，Deep Reasoner 后台运行；transport retry 不启动第二次。
- [ ] Step 2: RED ready + validator pass + no confirmation requirement → CommandService auto commit；Draft committed 只在 read-back 后。
- [ ] Step 3: RED needs_user_input/selection/confirmation → awaiting_user；只有合法 pending token 才继续。
- [ ] Step 4: RED revise pin base workflow_id@revision；Reasoner 完成前 base revision 变化 → conflict，不覆盖。
- [ ] Step 5: RED destructive/external-write confirmation policy；read_only/reversible 默认不机械确认。
- [ ] Step 6: RED Reasoner down：Draft failed/paused，但 Registry/Runner/ReadService 继续。
- [ ] Step 7: 实现状态机；foreground 只绑定交互任务，不全局串行所有后台 reasoning。
- [ ] Step 8: GREEN focused tests。
- [ ] Step 9: Commit: git commit -m "feat(workflows): orchestrate drafts into committed revisions"

**Stop after this commit.**

---

## B15: Control Center Workflow WebSocket API

**本批目标：** 先完成真实 backend API、admin mutation、subscription event 和分页；不改前端。

**Files:**
- Create: homeassistant/custom_components/tivoo/control_center/workflow_websocket.py
- Modify: homeassistant/custom_components/tivoo/control_center/websocket.py
- Modify: homeassistant/custom_components/tivoo/__init__.py
- Create: tests/homeassistant/custom_components/tivoo/test_control_center_workflow_websocket.py

**Interfaces:**
- Read commands exact contract §34.2。
- Mutation commands exact contract §34.3。
- workflow API 从 hass.data[WORKFLOW_RUNTIME_DATA] 解析，不使用现有 _runtime() first-entry。
- admin check 使用 B0 真实 HA API。
- subscribe 事件只带 ID/revision/status，客户端收到后 re-query。

**Steps:**
- [ ] Step 1: RED workflow list/detail/search/runs/run_detail/drafts/draft/trace/voice_events bounded query。
- [ ] Step 2: RED admin-only create/update/delete/enable/run/cancel/draft respond；普通 authenticated user 只能 read。
- [ ] Step 3: RED mutation response 必须 committed revision + read-back；persistence fail 不 success。
- [ ] Step 4: RED conflict/idempotency/validation/missing credential/qualification stable error codes。
- [ ] Step 5: RED reconnect：subscribe 丢失事件后全量 query 恢复当前 Registry/runtime。
- [ ] Step 6: RED second Tivoo entry 仍同一 workflow list。
- [ ] Step 7: 实现 workflow_websocket 并在 async_register_commands 统一注册；现有 conversation API 保持兼容。
- [ ] Step 8: GREEN Control Center websocket suite。
- [ ] Step 9: Commit: git commit -m "feat(control-center): expose authoritative workflow api"

**Stop after this commit.**

---

## B16: Control Center 手机工作流管理 UI

**本批目标：** 在现有单页 Control Center 增加“工作流”一级页、详情、运行记录、Draft/Trace/Voice audit 和管理动作；不新增第二 SPA、不做 DAG editor。

**Files:**
- Modify: homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js
- Modify: tests/homeassistant/custom_components/tivoo/test_control_center_frontend.py

**UI contract:**
- 一级导航：状态 | 日志 | 工作流 | Tivoo。
- 360–430px 主要验收。
- 列表每项最多三行主信息：name/status；trigger/next run；recent run/duration/revision。
- 详情按 contract §35.4 固定分区。
- create/revise 显示真实 Draft status；committed 后才进入正式 detail。
- delete 前端先确认；后端 expected_revision 再保护。
- mutation pending 不乐观改 committed revision。

**Steps:**
- [ ] Step 1: RED static/API command assertions：不从 trigger 本地计算 ready/next_run。
- [ ] Step 2: RED 360/390/430px fixture render；一屏可见多条工作流核心字段。
- [ ] Step 3: RED next_run_reason 文案区分 manual/event/completed/registration_failed/disabled。
- [ ] Step 4: RED create/update/delete/enable/run/cancel 请求携带 request_id/expected_revision；失败保留原 committed view。
- [ ] Step 5: RED run/trace/voice 大详情按需加载，主列表不加载 provider output/code source。
- [ ] Step 6: 实现最小 UI 与 subscription re-query。
- [ ] Step 7: node --check + frontend/Control Center suite。
- [ ] Step 8: Commit: git commit -m "feat(control-center): manage autonomous workflows"

**Stop after this commit.**

---

## B17: Connector Executor + Credential Broker + 真实 Read-only Connector Gate

**本批目标：** 建立带凭证外部调用的唯一 trusted boundary，并用一个真实 read-only connector 完成资格验证。没有真实凭证时本批必须停在 missing_credential evidence，不伪造 PASS。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/connectors.py
- Modify: homeassistant/custom_components/tivoo/workflows/catalog.py
- Modify: homeassistant/custom_components/tivoo/workflows/runner.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_connectors.py
- Create on execution: docs/superpowers/reports/2026-11-30-autonomous-workflow-b17-connector-qualification.md

**Interfaces:**
- ConnectorOperationV1 exact contract §28.1。
- CredentialBroker.availability(ref) -> ready | missing
- ConnectorExecutor.async_execute(operation_id, args) -> schema-cropped result
- Runtime/Reasoner/Catalog 只能看到 credential_ref + availability，不能拿 secret。

**Steps:**
- [ ] Step 1: RED operation host/method/schema allowlist；未注册 host/method 拒绝。
- [ ] Step 2: RED credential availability 只返回 ready/missing，不暴露 value/path/length。
- [ ] Step 3: RED secret 注入只发生在 HTTP request boundary；Trace/Run/Builder logs 中搜索不到 secret。
- [ ] Step 4: RED output schema crop；raw response header/body 不直接进入 Runner。
- [ ] Step 5: RED missing credential → blocked_missing_credential/degraded，绝不生成假 result。
- [ ] Step 6: 选取当前真实环境已有的 read-only connector 做最小 probe；若届时没有更贴近业务的已配置 connector，使用 Post-B0 已实测 HTTP 200 的 DashScope `GET /compatible-mode/v1/models` 作为最小 credential-injection/read-only gate。该资格不代表“千问账号余额”等未验证业务 API 可用。
- [ ] Step 7: Runtime Binding Catalog 注册 verified connector operation。
- [ ] Step 8: GREEN tests + real evidence。
- [ ] Step 9: Commit: git commit -m "feat(workflows): add trusted connector execution"

**Stop after this commit.**

---

## B18: Code Asset Build/Publish + Low-Privilege Runtime + Subworkflow

**本批目标：** 实现 capability_search 无现成能力后的 code asset 生命周期；发布后由独立低权限 runner 执行。Builder 不能直接 publish/execute production asset。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/assets.py
- Create: services/workflow_code_runner/server.py
- Create: services/workflow_code_runner/runtime.py
- Create: services/workflow_code_runner/requirements.txt
- Create: services/workflow_code_runner/Dockerfile
- Create: deploy/nas/compose/workflow-code-runner.yml
- Create: tests/services/workflow_code_runner/test_runtime.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_assets.py
- Modify: homeassistant/custom_components/tivoo/workflows/catalog.py
- Modify: homeassistant/custom_components/tivoo/workflows/runner.py

**Interfaces:**
- CodeAssetManifestV1 exact contract §27.1。
- CapabilityPublisher.async_publish(candidate, evidence) -> code_asset_id@revision
- CodeAssetRunnerClient.async_execute(asset_revision, args)
- Subworkflow executor pin exact child revision and creates independent child run with parent_run_id。

**Steps:**
- [ ] Step 1: RED publish requires artifact hash/schema/policy/verification evidence；Reasoner/Builder cannot call publish directly。
- [ ] Step 2: RED old code asset revision remains runnable and old workflow binding does not auto-upgrade。
- [ ] Step 3: RED runner default no network；network_domains explicit allowlist；普通 asset 无 credential secret。
- [ ] Step 4: RED dependency isolation per asset，不安装到 Builder global Python。
- [ ] Step 5: RED stdout/stderr bounded/redacted。
- [ ] Step 6: RED subworkflow exact revision、depth/cycle、child Run Journal link/result。
- [ ] Step 7: 用 Builder 完成一个纯计算 capability_build smoke：search no existing → plan/TDD/test/verify → publish → runtime execute；不接触 business secret。
- [ ] Step 8: GREEN service/integration tests。
- [ ] Step 9: Commit: git commit -m "feat(workflows): publish and run reusable code assets"

**Stop after this commit.**

---

## B19: AnnouncementService + Voice Event Journal + Qwen/TTS Qualification

**本批目标：** 完成所有 system speech 的单一入口、owner queue、真实 playback facts 与 fallback；不改变 workflow business terminal。

**Files:**
- Create: homeassistant/custom_components/tivoo/workflows/voice_journal.py
- Create: homeassistant/custom_components/tivoo/workflows/announcement.py
- Modify: homeassistant/custom_components/tivoo/workflows/endpoint.py
- Modify: homeassistant/custom_components/tivoo/qwen_realtime.py only if a minimal non-breaking announcement adapter is required
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_voice_journal.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_announcement.py
- Create on execution: docs/superpowers/reports/2026-11-30-autonomous-workflow-b19-voice-qualification.md

**Interfaces:**
- AnnouncementRequestV1 exact contract §32.1。
- AnnouncementService.async_enqueue(request) -> voice_event_id
- EndpointRegistry.resolve_origin/default(...)
- VoiceEventJournal queued/playing/completed/failed/cancelled/interrupted。
- provider = qwen | deterministic_tts；选择依据 Post-B0 外部前置资格 + B19 本批 playback 资格。

**Steps:**
- [ ] Step 1: RED queue priority + FIFO + max 64；queue_full 留 failed event。
- [ ] Step 2: RED current conversational Qwen owner 不被抢占；等 retire 后播放。
- [ ] Step 3: RED origin unavailable 不改投其它 endpoint；default 按 explicit default → 15m active → only one available。
- [ ] Step 4: RED completed 只认真实 playback completion；Qwen final transcript/HTTP EOF 不算 completed。
- [ ] Step 5: RED run terminal 与 announcement terminal 分离；voice failed 不把 verified_success 改 failed。
- [ ] Step 6: 复核 Post-B0 已冻结事实：现有 Qwen text→PCM→匹配 playback completion 底层链路已有真实历史证据；bridge 为 single-owner，公告必须排队等 owner retire；当前 `create_turn/async_run_text` 没有单次 tool-disable/verbatim 参数，因此这两项按当前接口直接记 unavailable，不等待模型行为猜测。只对 AnnouncementService 新增的 owner/queue→真实 playback 生命周期做本批端到端资格。
- [ ] Step 7: 使用当前已配置的 `tts.sherpa_onnx_matcha_baker`，按已冻结真实接口 `tts.generate_media_source_id(...)` → `media_source.async_resolve_media(...) -> PlayMedia(/api/tts_proxy/<token>, mime_type)` → `adapter.async_send_tts_play(...)` 做一次 arbitrary text → Tivoo matching playback completed 实测；通过后精确金额/名称/时间固定走 deterministic TTS，natural completion 才可使用 qualified Qwen。该实测失败时精确 proactive speech 保持 unavailable，不回退到 generative Qwen。
- [ ] Step 8: User Context Bridge 使用 Post-B0 已实测的 authenticated Qwen Gateway `GET /api/memory`（返回 `user`/`memory` + revision）作为 structured read-only 接口；若 Qwen Gateway fingerprint/API 改变再重跑资格，不通过时 V1 降级为无 user-context。
- [ ] Step 9: GREEN + real evidence。
- [ ] Step 10: Commit: git commit -m "feat(workflows): add factual proactive announcements"

**Stop after this commit.**

---

## B20: Voice Workflow Orchestration 端到端接线

**本批目标：** 把 B10 Router、B9 Draft interaction、B13/B14 Reasoner、B2 Command、B19 Announcement 接入真实语音会话，实现创建/修改/删除/查询/手动运行的完整用户路径。

**Files:**
- Modify: homeassistant/custom_components/tivoo/workflows/orchestrator.py
- Modify: homeassistant/custom_components/tivoo/assist_satellite.py
- Modify: homeassistant/custom_components/tivoo/workflows/interaction.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_voice_orchestration.py
- Modify: tests/homeassistant/custom_components/tivoo/test_qwen_satellite.py
- Modify: tests/homeassistant/custom_components/tivoo/test_control_center_qwen.py

**Steps:**
- [ ] Step 1: RED create：Sherpa final → WORKFLOW_REASONING；立即 progress voice，后台 reasoning 与 progress 可并行。
- [ ] Step 2: RED completion：commit read-back 后只给 Qwen/TTS 极短 authoritative speech facts，不把 Reasoning Trace 整段送语音。
- [ ] Step 3: RED WORKFLOW_READ：有哪些/最近/刚刚完成了吗只读 Registry/Run Journal/Link，再交 Qwen 表达。
- [ ] Step 4: RED multi-candidate selection：模型不可自选；“第二个”只消费当前 endpoint pending set。
- [ ] Step 5: RED voice delete：唯一候选也确认；confirm 后 revision revalidate + delete read-back 才播报成功。
- [ ] Step 6: RED enable/disable/run 走 deterministic admin path，不调用 Deep Reasoner。
- [ ] Step 7: RED follow-up ownership：clarification/confirmation 才 followup；普通 completion/failure 不自动续聊。
- [ ] Step 8: RED Qwen handoff 只能创建 Orchestrator request，不携带 IR/mutation。
- [ ] Step 9: GREEN full local/Qwen/Guard/Control Center regressions，确认 S3 无新增 workflow 常驻任务。
- [ ] Step 10: Commit: git commit -m "feat(tivoo): connect voice to autonomous workflows"

**Stop after this commit.**

---

## B21: Recovery / Migration / Performance / Real NAS Acceptance

**本批目标：** 只做最后恢复顺序、schema migration、故障隔离、性能门禁和真实端到端验收；不在本批新增功能。

**Files:**
- Modify as owning fixes only: homeassistant/custom_components/tivoo/workflows/runtime.py
- Modify: homeassistant/custom_components/tivoo/workflows/persistence.py
- Modify: homeassistant/custom_components/tivoo/workflows/journal.py
- Modify: homeassistant/custom_components/tivoo/workflows/trace.py
- Modify: homeassistant/custom_components/tivoo/workflows/voice_journal.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_recovery.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_migration.py
- Create: tests/homeassistant/custom_components/tivoo/test_workflow_acceptance.py
- Create: docs/superpowers/reports/2026-11-30-autonomous-workflow-v1-acceptance.md
- Update: docs/README.md only for final active-plan/report index if repository convention requires it。

**Recovery order must match contract §36 exactly.**

**Steps:**
- [ ] Step 1: RED Registry load failure → subsystem unavailable；不从 callback/cache/browser 恢复旧定义。
- [ ] Step 2: RED orphan run/trace/voice → interrupted；active draft → paused；pending confirmation/selection cleared。
- [ ] Step 3: RED schema migration full-read → new snapshot validate → rollback copy → atomic replace；无法迁移 workflow 保留 ID + invalid。
- [ ] Step 4: RED single workflow compile/register failure 不阻塞其它 workflow。
- [ ] Step 5: RED Deep Reasoner down 不影响 existing workflow/read；Announcement down 不改 run；Journal down audit_degraded fail-open。
- [ ] Step 6: 性能：无秒级 global poll；PCM/STT/audio.delta path 无 Registry/Run/Trace IO；WORKFLOW_READ 无 Deep Reasoner request。
- [ ] Step 7: 两个 Tivoo ConfigEntry 实测全局 Registry 唯一、endpoint 独立、任意单 entry reload 不丢 workflow。
- [ ] Step 8: 真实 Control Center：create/direct edit/natural revise/enable/run/delete/conflict/reconnect/history/trace/voice event。
- [ ] Step 9: stale trigger/delete acceptance：页面 durable delete 后人为触发旧 callback，证明 no run/no side effect。
- [ ] Step 10: 真实自然语言复杂 workflow：至少一个多实体/condition/wait；由 Deep Reasoner draft、HA Script 执行、Run Journal 收口。
- [ ] Step 11: 真实 capability reuse：已有 runtime capability 优先复用；一个纯计算 code asset；一个 qualified read-only connector（若 B17 已有）。
- [ ] Step 12: 真实语音：progress → completion/failure；selection/confirmation origin；Qwen 不满足资格的路径实际走 deterministic TTS。
- [ ] Step 13: secret audit：Registry/Draft/Run/Trace/Voice/Builder/code asset logs 全局搜索确认没有真实 credential。
- [ ] Step 14: 完整测试：Workflow suites + Control Center + Qwen/local + relevant existing Tivoo regression；compileall/node --check/git diff --check。
- [ ] Step 15: 写 acceptance，逐项对照合同 §40/§42，明确 PASS/DEGRADED/UNAVAILABLE，不把未做实测写成 PASS。
- [ ] Step 16: Commit: git commit -m "docs(workflows): record autonomous workflow v1 acceptance"

**Stop after this commit.**

---

## Dependency Summary

~~~text
B0 qualification baseline
  |
  +--> B1 schema + persistence
         |
         v
       B2 registry/command/read
         |
         v
       B3 global runtime + endpoint base
         |
         v
       B4 executor/binding catalog + validator
         |
         v
       B5 HA Script compiler
         |
         +--> B6 Run Journal
         |      |
         |      v
         +----> B7 Runner
                  |
                  v
                B8 Scheduler
                  |
                  +-------------------+
                                      |
B9 Draft/selection/link --------------+
  |
  v
B10 Router + WORKFLOW_READ + Qwen read-only
  |
  v
B11 Builder real qualification
  |
  v
B12 Tool Broker + Skill Resolver
  |
  v
B13 Reasoning Gateway + Trace
  |
  v
B14 Draft reasoning orchestration
  |
  v
B15 Control Center API
  |
  v
B16 Control Center UI

B17 Connector/Credential ----+
B18 Code Asset/Subworkflow --+--> Runtime Capability completeness
B19 Announcement/Voice ------+
                              |
                              v
B20 Voice end-to-end orchestration
  |
  v
B21 Recovery + migration + real acceptance
~~~

## Contract Coverage Map

- AW-C001–C012 authority/global ownership: B2-B3, B15, B21。
- AW-C013–C052 IDs/schema/IR/output/bindings: B1, B4-B5。
- AW-C053–C093 persistence/mutation/manual run: B1-B2, B7。
- AW-C094–C115 scheduler/Script/manifest/catalog: B0, B4-B5, B8。
- AW-C116–C132 run/journal/ephemeral: B6-B7。
- AW-C133–C157 draft/selection/links: B9, B14, B20。
- AW-C158–C178 router/read/reasoning: B10, B13-B14。
- AW-C179–C206 broker/builder/skills/code asset: B11-B13, B18。
- AW-C207–C221 connector/context/trace: B13, B17, B19。
- AW-C222–C238 endpoint/announcement/voice facts: B3, B19-B20。
- AW-C239–C243 WebSocket/subscription: B15。
- AW-C244–C270 recovery/migration/performance/failure isolation: B21。
- Contract §35 mobile UI: B16。
- Qualification gates §40: B0, B11, B17, B19, B21。

## Self-Review Notes

- **Spec coverage:** 合同矩阵 AW-C001～C270 均有 owning Batch；DEFERRED 项未进入执行任务。
- **真实代码一致性:** 当前 hass.data[DOMAIN][entry_id] 仍被 assist_satellite、health、services 和多个测试直接读取，因此全局 workflow runtime 使用独立 key，不做大范围 domain-data 重构。
- **Control Center 边界:** 现有 websocket.py 继续处理 conversation observation；workflow API 拆到 workflow_websocket.py，且只读全局 runtime。
- **Qwen 边界:** 当前 QwenRealtimeBridge 是 single-owner；B19 明确以资格结果选择 Qwen 或 deterministic TTS，不假设并发/禁工具/verbatim。
- **HA Script 边界:** B0 先探测，B5 才实现 compiler；任何未资格的 Script 语义直接从 capability ready 集合收缩，不写 Python fallback 解释器。
- **Builder/Runtime 分离:** Builder service 只负责工作区/构建工具；Code Asset Runner 独立；Connector Executor 是 secret trusted boundary；三者互不借权限。
- **单会话可执行性:** persistence、registry、global runtime、catalog、compiler、journal、runner、scheduler、draft、router、builder、broker、reasoner、orchestration、WS、UI、connector、asset、voice、acceptance 分批；没有一个 Batch 同时承担基础架构 + UI + 实机全链。
- **YAGNI:** 不引入数据库、Temporal/Node-RED、Redis/Kafka、第二套 DAG 编辑器、完整 RBAC、多 trigger 图、workflow queue policy。
- **Failure isolation:** B21 明确验证 Reasoner/Announcement/Journal/单 workflow register failure 都不拖垮现有 Tivoo 语音与健康 workflow。
- **Plan proportion:** 计划只冻结文件责任、接口、测试门禁和顺序；具体算法体留给各 Batch，避免把实现代码提前抄进计划。

## Execution Handoff

从下一会话开始应明确指定“仅完成 B0”。B0 的目标不是把所有候选能力都变成 verified，而是把真实环境能证明什么、不能证明什么冻结成可追溯资格基线。后续任何 Batch 如果发现所需资格项仍是 unverified/unavailable，应停在该门禁，不通过猜测补齐。
