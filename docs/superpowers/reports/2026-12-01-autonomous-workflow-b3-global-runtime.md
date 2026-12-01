# Autonomous Workflow B3 Global Runtime / Endpoint Registry

- 日期：2026-12-01（Asia/Shanghai）
- 分支：`feature/tivoo-autonomous-workflows`
- 基线：`d0ad16a`（B2）
- 范围：仅活动计划 B3。未实现 B4 validator/catalog、Scheduler、Runner、播报、目标解析或工作流 WebSocket。

## 实现

- `WORKFLOW_RUNTIME_DATA = "tivoo_workflow_runtime"`，独立于 entry-only `hass.data[DOMAIN]`。进程级生命周期锁覆盖初始化、引用增减、最后关闭及重新加载。
- runtime 只装配已实现的 Qualification loader、RegistryPersistenceAdapter、WorkflowRegistry、WorkflowCommandService、WorkflowReadService 和 EndpointRegistry。scheduler/runner/journal/draft/reasoning/catalog/announcement/voice/link 组件明确 unavailable，不推测执行 ready。
- 首个成功完成设备 setup 的 entry 获取全局引用并注册端点；后续 entry 复用同一个 runtime。单 entry unload/reload 不销毁另一 entry 的 Registry。最后 unload 关闭 runtime、移除 singleton，保留持久化文件。
- 保持原有 entry runtime 字典形状；全局对象和生命周期锁均不放进 `hass.data[DOMAIN]`。两个真实 `MockConfigEntry` 经 HA setup/unload 测试证明 first-entry lookup 仍只看见设备 runtime。
- EndpointRegistry 只持有当前 entry ID、display name、注册时间、Qwen/transport 对象。availability 查询当前 control channel；注册不代表 Qwen speech readiness/owner 已资格。端点变动不写 WorkflowDefinition。
- Registry 损坏时 subsystem unavailable，不构造空 Registry 冒充权威事实，也不阻断既有设备 setup；资格文件加载失败时保留 Registry 读取，qualification unavailable。无 trusted validator 的 CommandService 继续按 B2 fail closed。
- 设备 teardown 失败保留 endpoint ownership，成功重试后只释放一次引用。release 按 entry ID 在生命周期锁内完成，避免注销和引用计数脱节；caller cancellation 不放弃正在 drain 的 release。
- 最后关闭在 B2 Registry mutation lock 内等待已开始的 shielded mutation，随后撤销该 lifetime 的持久化写权限；重新加载必须等关闭完成。持有旧 CommandService 的调用不能再次提交新定义或删除，避免磁盘与新 Registry 分歧。

## 接口决定与边界

1. **继续现有 checkout**：遵循用户指定的 feature 分支，与 B1/B2 一致。代价是隔离仍为分支级，不另建 worktree。
2. **availability 与播报资格**：available 只表示实时 control channel connected；qwen_ready=false、output_owner_state=unavailable。B19 必须补齐资格和仲裁后才能播报；B3 不声明可播报。
3. **失败关闭与设备隔离**：Registry load failure 不恢复为空；qualification failure 不删除可读取的定义。需要修复损坏存储/资格后才可能进入后续执行 ready。
4. **沿用单一写路径**：runtime-owned PersistenceAdapter 只负责关闭时撤销写权限，CommandService 仍是唯一 mutation 入口。关闭依赖 B2 mutation lock 覆盖 durable commit 与内存 publication，未来修改该边界必须保留约束。关闭后的旧 facade 可以读取旧 snapshot 或重放已有 receipt，但不能提交新 mutation。
5. **复核范围**：独立 reviewer 未评价 B4 validation、B7 execution、B19 output arbitration；这些能力保持 unavailable，由 owning batch 验收。本报告不构成实际执行/语音验收。

## 验证

- 基线 B0–B2：96 passed / 5 dependency warnings。
- RED：8 项新增测试因 runtime 缺失失败；其后修正 HA 测试调用顺序（首次组件加载自动 setup 已有 entries、框架失败卸载不可恢复），未以生产改动绕过 HA 状态机。
- 初次 B3 聚焦：8 passed。Workflow/config/Qwen/Control Center 回归：449 passed / 47 dependency/HA warnings。
- 独立只读复核：两项 Important 均已通过新增失败测试修复：设备 teardown exception/retry 的引用泄漏，以及 closed writer / shielded in-flight mutation 在重新加载时的分歧；无遗留 minor。
- 最终 B3 聚焦：11 passed / 11 dependency/HA warnings。
- 修复前全量回归：1267 passed / 313 warnings，1 failed：`tests/homeassistant/test_assist_pipeline_tts_cancellation.py::test_normal_pipeline_completion_closes_all_owned_streams[minimum-command]` 的 `task_cancelled is False` 断言。该测试单独复跑 1 passed / 8 warnings；未修改 TTS owning code，最终全量结果另列。
- 最终全量 HA 回归：`./scripts/test-ha.sh -q`，1271 passed / 314 warnings，203.01 秒，无失败。此前 TTS 用例在该轮也通过。警告为既有依赖/HA/网络保护类型；其中新增 B3 entry 生命周期测试产生 6 条 HA HTTP NotAppKeyWarning。
- Ruff、workflows compileall、git diff --check：通过；提交前再次确认。

## NAS

未部署、重启 HA/NAS、创建正式 workflow 或执行设备/语音动作。B3 无新增外部 API；复用已冻结的 atomic persistence 资格，用真实 HA 测试框架、隔离 config 目录和两个 ConfigEntry 验证生命周期。真实多设备 NAS acceptance 仍归 B21。

仅提交 B3 后停止，下一批为 B4。
