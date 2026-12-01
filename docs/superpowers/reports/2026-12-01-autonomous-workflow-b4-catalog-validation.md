# Autonomous Workflow B4 Catalog / Validator

- 日期：2026-12-01（Asia/Shanghai）
- 分支：`feature/tivoo-autonomous-workflows`
- 基线：`9e9a184`（B3）
- 范围：仅 B4；未实现 B5 Script compiler、Runner、Scheduler、生产接线或 UI。

## 实现与接口

- `RuntimeExecutorManifest` 保留 B0 qualification 的 status/version/evidence/fingerprint，合成 trusted `ExecutorPolicy`，提供 kind、input/output schema、cancellation、side-effect classes、postcondition modes。unverified/unavailable 一律 blocked；degraded 只有所有 limitation 都被执行器显式 policy 接受时才 ready，并保留机器可读 warning。
- `RuntimeBindingCatalog` 从真实 HA state/service registry 按稳定 ID 读取。服务只读取所需 schema，不调用 handler，不对每个实体做副作用 probe；未知服务风险保守为 destructive，不猜测 reversible。未知 schema validator/marker 关闭能力。
- 查询 key 为 namespaced capability ID（如 `ha_state:light.study`），而 binding_key 保留原始稳定 ID（`light.study`）。search query 最多 256 字符，limit 1..50；结果只对选中对象展开 schema。单项 get 不复制或序列化整个 HA service registry。
- schema hash 不依赖 friendly name/当前状态值，覆盖 schema 约束、函数实现/closure/default 的摘要、Voluptuous marker 类型和互斥/同现分组。闭包与 default 只输出 hash，不输出其值。
- state/service/entity registry 事件使缓存失效；get_schema 每次重新读取所需对象，run mode 重新检查存在、schema、revision、credential。没有后台轮询。
- 外部 connector/code asset/announce 只能由 trusted backend 注入 authority lookup/search adapter；当前未新增任何真实外部 operation 或执行资格。凭证仅传逻辑 ref 与 not_required/ready/missing 状态。非空外部输入 schema 必须有可信纯 input_validator；缺失时 blocked，不凭模型描述放行。
- subworkflow 只接受 Registry 当前实际存在的 `workflow_id@revision`；不支持 latest 或自动升级。历史 revision 执行与 cycle/depth admission 仍归 B18。
- `CapabilityCatalog` 合成 ready/degraded/blocked 及明确 issue；不可用 executor 不会因 binding 存在而升级。
- `WorkflowValidator.async_validate(candidate, mode=...)` 返回 ready/degraded/blocked/invalid。先严格重建 B1 schema、compile HA templates，再检查 binding identity/kind、schema/revision/credential、服务参数、executor/policy/postcondition。静态节点/顶层 steps/嵌套深度/repeat bounds/保留变量/未知类型复用 B1 并补充 validator 测试。未指定 time trigger timezone 时，创建校验复制当前 HA timezone；run mode 不补写 committed definition。
- HA service 参数拒绝绕过 binding 的原始 target selector 与动态顶层 key；原生 schema 校验保留 required/static sibling 检查，只把错误定位到合法模板值的约束延后到 B5 渲染后校验。调用 native schema 前递归 thaw B1 冻结值。
- step 资格精确引用合同：结构化 leaf 回传需 HA-SCRIPT-08，delay/waits 需 02+04，repeat 05，parallel 06。postcondition 必须是 executor 宣告支持的 mode。校验不调用 LLM，不执行服务或工作流。

## 接口决定与边界

1. 继续用户指定的现有 feature checkout，不新建 worktree，与 B1–B3 一致；隔离仍为分支级。
2. B4 owning files 不含 runtime.py。保留 B3 CommandService 的 missing-validator 关闭行为；B4 的 ready 仅表示编译前候选校验通过，B5 必须验证生成的 Script，后续 owning batch 再接线。跳过 compiler/admission 会错误解释此状态，当前生产路径未开放。
3. 外部输入校验采用可信 adapter，未新增 JSON Schema 解释器或依赖。adapter 不能证明参数合法时 blocked；B17/B18 必须同时提供 schema、validator、真实 operation 与资格。
4. 模板 repeat count/items 和 delay 的运行时数值上限仍由 B5 编译与 B7 admission 落实；B4 不执行依赖 run vars 的模板，也不自写控制流解释器。

## 验证

- RED：新增模块不存在时两个 collection errors；首轮 fixture 修正遵循真实 ServiceRegistry slots 与 B1 required written_at。
- 独立复核前：33 passed；补充边界均见到 RED→GREEN。
- 独立只读复核：五项 Important，无 Minor。新增 10 个用例均先失败，再修复资格门禁、服务模板与冻结数据、外部 args、postcondition、marker hash；最终 B4 聚焦 43 passed / 5 既有 dependency warnings。
- 最终 HA 全量：`./scripts/test-ha.sh -q`，1314 passed / 314 既有 dependency/HA/network-guard warnings，200.89 秒，无失败。
- 复核修复前首轮全量：1303 passed / 314 warnings，1 failed：既有 `test_normal_pipeline_completion_closes_all_owned_streams[native]` 的 `task_cancelled is False` 断言；B3 已记录同测试族的间歇失败。原样单独复跑 1 passed / 8 warnings；修复后完整回归通过。未修改 TTS owning code。
- 提交前 B4 聚焦再次运行：43 passed / 5 warnings，2.44 秒。100 次单项 lookup smoke 禁用全量 `async_services()` 复制入口且不调用服务 handler；这是结构与性能 smoke，不是 NAS 延迟指标。
- Ruff、workflows compileall、staged diff --check：通过。

## NAS

未部署、重启 NAS/HA 或执行真实设备动作。B4 使用仓库已冻结 B0 资格作为门禁；新发现与校验只需要真实 HA 测试实例的 state/service registry 与纯 schema/template API，无新增待探测外部接口。真实运行和 NAS 端到端验收保留给 owning batch，不把本次单元/集成测试写成部署成功。

提交后停止，仅完成 B4，下一批为 B5。
