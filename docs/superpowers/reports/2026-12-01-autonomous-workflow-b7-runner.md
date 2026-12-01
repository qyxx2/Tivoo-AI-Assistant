# Autonomous Workflow B7 Runner

- 日期：2026-12-01（Asia/Shanghai）
- 分支：`feature/tivoo-autonomous-workflows`；基线：`5ace9f9`（B6）。
- 范围：仅 B7；不注册自动 trigger、不增加 Control Center/语音入口、不实现 B17–B19 外部执行器。

## 实现

- `WorkflowRunner` 顺序执行 committed Registry exists/enabled/revision → single-run → B4 executor/binding/schema/credential revalidate → B5 compile/HA validation → run_started → native Script owner。编译校验会 yield，因此开始前再次确认 Registry definition 未变化。admission shield 防止请求方取消遗留无 owner 的 durable start。
- active record 持有 immutable definition/bindings、revision、compiled hash、trigger snapshot、owner、时间、request 和 parent/task 引用。运行中真实 CommandService durable commit 新动作，不污染旧 Script；旧 run 和下一 run 分别返回旧/新结果及 hash。
- 请求索引独立于 Registry mutation receipts：operation/target/payload hash、24h、最近最多 2048；重启从 Journal run_started 恢复。active run 在最近索引淘汰后仍可重试命中。相同请求不同 payload 返回 idempotency_conflict。
- choose/repeat/wait/parallel 继续完全使用 native HA Script；只消费 B5 的 owner-scoped step hooks/leaf results。condition abort、wait timeout、动态 bounds 失败不会误报成功。步骤事实和唯一 business terminal 都由 Runner 写 Journal。
- accepted HA service 没有 postcondition 时保持 accepted_unverified。已发生副作用后失败/普通取消归 partial；纯取消 cancelled；硬生命周期 timeout 归 failed/category=timeout；runtime close 归 interrupted。Journal IO fail-open，并在 ReadService 显式返回 audit_health。
- 普通 cancel/delete 保留已发出调用的真实完成事实，然后不再开始新步骤；parallel 中最后一个已发出调用收口后停止剩余可取消分支。delete callback 接在 CommandService durable deletion 后；disable 不调用 active cancellation。
- 24h 硬生命周期使用一次性 timer，不增加轮询。硬超时/关闭可中断尚未返回的外部 owner，步骤明确记录 `partial_output={issued:true,outcome:unknown}`，不声称副作用撤回或已完成。硬超时覆盖此前普通取消意图。
- ephemeral 复用同一 admission/validation/Script/Journal 路径，用 ephemeral_definition_id + task_session_id，workflow_id/revision 为空，不进入 Registry list。
- Runtime 接入全局 Journal/Catalog/Runner、Command validator/delete cancellation 和 ReadService enrichment；生命周期资格 01/02/09/10 不足时不创建执行 owner/services。Journal 孤儿恢复独立于资格可用性。最后 entry close 停止 owner 并注销 bridge/catalog listeners；Scheduler 仍 unavailable。

## 执行裁决与边界

1. 沿用用户指定的干净 feature checkout，不创建额外 worktree；按既有批准计划执行，无新方案审批。代价：没有额外目录隔离。技能 Task N 脚本不识别项目 B7，使用 `.superpowers/b7` 原始范围 ledger，代价为手动记账。
2. 静态 subworkflow graph cycle/depth 检查放在 Runner 的 compile 前 validation，admission 另检查 ancestry，深度最多 8；不修改 B5 owning compiler。代价：未来消费者必须继续经过该校验。真实子 run/parent-child 执行协议由 B18 完成，当前不伪造外部 executor。
3. B1 verification 是开放 mapping，本批冻结两个最小内部模式：`state_equals`（稳定 entity_binding_id、可选 attribute、显式 expected）和 `result_equals`（真实 leaf 结构化输出、显式 expected）。missing evidence 与 JSON null 区分。运行时生产 policy 未宣告任何新 postcondition mode；测试中显式注入资格 policy 验证真实 HA state，不能把测试资格解释为生产资格。
4. 索引重建复用 Journal 已校验 fact iterator，在 Journal lock 与 executor IO 边界内单次选出最近 2048 start，避免每个请求全量 detail 扫描。代价：对 Journal 内部读取接口存在耦合，事实仍只有 Journal 一份。若 audit_degraded 导致 run_started 未落盘，进程内仍防重，但重启后不能恢复该缺失 receipt 的幂等保证；这正是 fail-open 审计不完整的边界。
5. 普通取消尽量排空已发出调用；硬超时/关闭优先释放 owner，并记录未知外部终态。代价：外部系统可能在 owner 退休后完成动作；本批不编造完成或撤回事实。

## 独立复核

fresh-context 只读 reviewer 确认 5 项 Important：外部调用拖住硬超时/关闭、parallel 取消遗漏兄弟等待、缺失结果误验证、postcondition 异常漏掉已接受步骤、资格缺失漏做孤儿恢复。均增加 RED 用例并修复。弱 revision pinning 测试原标 Minor，按 B7 必须证明真实新动作提交的要求提升为 Important，补充 durable action replacement + old/new output/hash 回归。无延后 Minor。

复核未评判的 Scheduler/occurrence 属 B8；真实 connector/code/subworkflow 执行属 B17/B18；Voice Event playback、Qwen generation/PCM completion 属 B19。本批只证明 announcement 关联不能改写 business terminal，不声称完成语音资格。

## 验证

- 首轮 RED：10 failed，原因是 Runner 模块不存在。
- 复核 RED：4 项新增复现 + lifecycle/gate/static-cycle 3 项；修复后继续补测 hard timeout precedence、active request index eviction。
- 最终相关回归：`./scripts/test-ha.sh` 指定 runner/compiler/script_bridge/journal/global_runtime/read_service/command 七文件，**160 passed / 11 既有 warnings，23.01 秒**。
- 全量中间轮：**1409 passed / 314 既有 warnings / 1 teardown error，202.58 秒**；该轮在 parallel 取消修复前已完成模块收集，唯一错误为 `test_cancel_parallel_stops_wait_after_issued_service_settles` 的 hook 异常任务，已修复为取消信号，最终聚焦回归通过。
- 最终全量：`./scripts/test-ha.sh -q`，**1413 passed / 314 既有 warnings，211.14 秒**，无失败。
- Ruff check、workflows compileall、diff --check：通过；提交前再次核对。

## NAS / 部署

本批不新增 HA 外部 API 或 Script 控制流语义，沿用 B0/Post-B0/B5 已冻结的真实 HA 2026.11.0 资格；使用本地真实 HA 测试实例运行 native Script、服务、状态、取消、并行和 Journal IO。没有连接 NAS、部署生产集成、重启 HA 或调用家庭真实设备；不存在部署成功声明。生产资格文件/fingerprint 未满足时 runtime 保持 execution unavailable。完整生产端到端验收仍由 B21 负责。

B7 独立提交后停止，不进入 B8。
