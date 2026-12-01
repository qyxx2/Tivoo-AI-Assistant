# Autonomous Workflow B2 Registry / Command / Read

- 日期：2026-12-01（Asia/Shanghai）
- 分支：`feature/tivoo-autonomous-workflows`
- 基线：`952f394`（B1）
- 范围：仅活动计划 B2；不实现 B3 全局 runtime 或后续 Scheduler、Runner、Compiler、WebSocket、UI。

## 实现

- `WorkflowRegistry`：不可变 snapshot、active get、revision/enabled/lifecycle 启动前置检查。completed 定义只允许显式 manual 前置检查通过；实际运行仍属于 Runner。
- `WorkflowCommandService`：create/update/enable/disable/copy/delete；同一 Registry 共享一个 asyncio lock，覆盖多 command facade。后端生成新 UUID，create/copy revision=1，其他成功 mutation revision+1；expected_revision 做 CAS。
- 所有写入遵守 persistence commit → memory publish → cancel/event/reconcile。encode/write/replace 失败不发布内存、不消耗 generation/revision、不触发任何运行时回调。transport cancellation 不放弃正在 executor 提交的事务；同 request_id 重试可恢复原提交确认。
- delete 移除 active definition、保存最小 tombstone（30 天），Registry gate 立即拒绝残留旧回调；随后通过注入接口请求 active run cancellation 和 scheduler cleanup，不删除运行/推理/语音历史。
- receipt 同文件持久化，最多 512 条、24 小时；operation/target/revision/payload/origin/provenance hash 防止身份复用。时钟回拨仍保留本次 receipt，按解析后的时间清理旧条目。
- direct patch 仅接受 name/description、现有常见时间型 trigger 的白名单字段、output_policy；不允许任意 steps/bindings 或复杂 trigger JSON。typed revise candidate 仍必须经过注入 validator。
- `WorkflowReadService`：bounded list/search/get，仅读取 Registry 与可选 revision-tagged runtime enrichment；无 runtime 不推测 ready、next-run 或运行结果。定义不可由 enrichment 覆盖，失效 revision 的运行态不采用。
- mutation origin 限定 control_center/voice/migration/internal；Deep Reasoner 只能作为 candidate 来源和 trace 等 provenance，不能作为最终 writer。

## 接口决定与未接线边界

1. **提交确认与实时运行态分开**：持久化 receipt 保存且每次返回同一完整 `WorkflowMutationResult`。有 reconcile 接口时确认的 `reconcile_status=pending_readback`、`runtime_status=unavailable` 并带 `runtime_readback_required`；delete 同样明确 cancellation 需 read-back 或 unavailable。回调执行不把新的运行态写回 Registry。当前 registration/active run/失败状态由 ReadService 的实时注入来源读取，调用方不能把历史 mutation receipt 当成当前调度状态。回调异常仅记不含异常详情的固定 warning，不回滚 durable definition。
2. **默认校验失败关闭**：B2 不伪造 B4/B5 capability/compile/policy validation。create/update/copy/enable 在无 trusted validator 时返回 `qualification_unavailable`；disable/delete 可继续安全执行。测试的 pass-through validator 仅隔离验证命令合同，不代表生产可执行资格。缺条件的 disabled candidate 需显式 `allow_degraded=True`，且仍经过 validator；invalid candidate 拒绝。
3. **旧回执不盲目重做**：B1 value model 允许 generic/partial receipt JSON。B2 使用前校验所需完整字段，缺失时返回稳定 `not_loaded`，不跳过坏 receipt 再执行同一请求；未改写 B1 schema 或引入静默迁移。
4. **继续现有 checkout**：遵循用户明确指定分支，未新增 worktree。隔离在已有 feature 分支层面。
5. 独立复核中未评价的真实 HA singleton、Scheduler/Runner/Compiler、transport 输出预算属于后续 owning batches；B2 仅证明注入接口和 Registry 前置 gate，不声称真实设备/运行验收通过。

## 验证

- RED：实现前缺失模块与 Registry guard 失败；补充 consent、None target、完整回执重放、partial receipt、clock rollback 的失败测试后最小实现。
- 聚焦回归：`./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_workflow*.py -q`，96 passed（包含 B0/B1/B2）。
- 全量 HA 回归：`./scripts/test-ha.sh -q`，1260 passed / 308 warnings，152.84 秒，无失败。308 条为现有依赖/HA/测试网络保护等警告；与修正前全量回归的警告总数一致。
- Ruff（B2 六个源码/测试文件）、workflows compileall、`git diff --cached --check`：均通过。
- 独立只读 review：3 项 Important（回执响应不一致、partial receipt 异常、回拨时新回执被逐出）均已通过 RED→GREEN 修复；None target 的 Minor 在复核期间已用失败测试修复；无遗留 minor。

## NAS

本批未部署、不重启 NAS/HA，不创建实际 workflow 或执行设备动作。所需同目录 atomic replace 资格已由 canonical manifest / Post-B0 报告冻结；B2 对真实 `RegistryPersistenceAdapter` 使用隔离 HA config 目录完成持久化和故障注入验证，没有新增需要真实 NAS 探测的外部接口。
