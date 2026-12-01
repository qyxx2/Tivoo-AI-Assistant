# Autonomous Workflow B8 Scheduler

- 日期：2026-12-01（Asia/Shanghai）。
- 分支：`feature/tivoo-autonomous-workflows`；基线：`f9c2c42`（B7）。
- 范围：仅 B8，以及用户明确授权的 B7 最小前置修复。不进入 B9。

## 实现

- 全局 runtime 装配 `WorkflowScheduler`，在 Registry load、Journal recovery、Runner start 后从当前定义重建 registration。CommandService durable commit 后才 reconcile；关闭时先停止注册与 occurrence waiter，再排空 mutation、停止 Runner。
- 覆盖 manual、once_at、time_daily、time_weekly、interval、state、event。时间/状态/事件均使用 HA 原生 callback/timer，无秒级全局 poll，不增加设备端工作流任务。
- registration 捕获 workflow_id/revision/opaque registration_id；同 revision 成功 reconcile 幂等。callback 首先核对 Registry exists/enabled/active/revision 和当前注册实例，Runner admission 在 validation yield 后再次检查 Registry。不依赖 unregister 成功阻止旧回调。
- next_run 只从已成功注册的当前 revision 产生；manual/state/event/disabled/completed/failed 分别提供对应原因。State/event 不生成未来时间；注册失败暴露 degraded/failed，不回滚已提交 enabled 定义。
- once_at 在真实 Runner terminal（含失败、取消、中断）或明确 missed 后，通过 internal CommandService CAS durable commit lifecycle=completed、revision+1。相同 occurrence 经过停用/名称等 revision 变化仍只消费一次；显式改动 once_at 时间后，旧运行 terminal 不消费新 occurrence。
- Journal 是 occurrence/run/missed 的唯一事实源。启动在 Journal lock 与 executor IO 边界做一次可重建投影；仅保留当前定义相关事实。默认 missed skip；显式窗口内最多补最近一次 occurrence。进程内并发重复 callback 先无 yield 预留 occurrence，再调用 Runner；once 另有跨 revision 的共享 admission Future，名称/enable revision 变化不会在 run_started 写入等待期间重复 admission。旧 revision 在 admission 前被拒绝时，只有当前注册 revision 可重试。重启根据 Journal 防重。
- completion commit 失败保留 active 定义并暴露 degraded；reconcile 或重启可根据真实 terminal/missed 重试消费，不再次执行 occurrence。expired/busy 的 Journal append 即使返回也不视为成功，必须 read-back 到对应 missed fact 才能 durable completed；写入失败时保留待记账意图，只重试 missed 记录，不重新执行业务。缺少实际 terminal 的历史 start 保持 degraded，不把 `async_wait` 找不到 owner 当成运行完成。
- 时间型遵循 Post-B0 已冻结的 HA timezone/DST 语义：本地时区相同时用 `async_track_time_change`；独立保存的其他时区用同一 `find_next_time_expression_time` 计算 UTC point timer。HA 默认时区修改后，将受影响的 pattern tracker 转为 pinned point timer，保持定义中的 IANA timezone。
- State trigger 使用稳定 entity binding，支持 attribute/from/to/for_seconds；中途离开目标状态取消 hold，无关属性不重新计时；generation fence 阻止已经派发但被取消的旧 timer 提前消费新 hold。Event 仅做结构化 JSON 子集匹配，支持冻结 IR 中的 mapping/array，不执行模板。可选字段显式 null 使用模型允许的默认语义。

## 已授权的 B7 修复

最初在 B8 busy 用例中发现 B7 automatic admission 构造 `RunJournalEventV1` 时漏传 nullable 必填 `run_id`，按计划上游边界停止并记录 [阻塞报告](2026-12-01-autonomous-workflow-b8-scheduler-blocked.md)。用户随后明确回复“授权”。

修复仅在 Runner 原有 busy 分支补充 `run_id=None`；新增独立 Runner 回归，证明自动 busy 产生一条 reason=busy、run_id=null 的 missed 事实，且没有第二条 run_started。没有把 busy 提前挪到 Scheduler、吞掉异常或伪造 admission。

## 执行裁决

1. 沿用用户指定的 feature checkout 和既有批准设计/合同，不创建新 worktree、不重复设计审批。代价：没有额外目录隔离。
2. 项目计划使用 B8 编号，执行记录沿用 `.superpowers/b8/progress.md`，不运行只识别 Task N 的任务提取脚本。代价：手动记账；正式证据在本报告、测试与提交内。
3. `async_track_time_change` 跟随 HA 全局时区；针对已保存的其他时区和全局时区变更，使用相同 HA wall-time calculation + point timer。代价：该分支自行装配下一次 timer，但不实现另一套 DST/cron 算法。
4. once consumption 对相同 ID + scheduled_at 跨名称/enable revision 保存；completion 使用当前定义的 expected_revision，不能覆盖 changed at 或 deleted workflow。代价：真实 terminal 后可能新增一个 lifecycle revision，但保留用户提交的 enabled 值。
5. HA pattern helper 自带小于一秒的随机 dispatch jitter；live timer 最多容忍 1 秒，超过后按 catch_up_window 处理。代价：catch_up_window=0 仍允许正常 subsecond timer jitter，不把框架调度抖动记为 missed。
6. Journal audit_degraded 下不补造缺失 start/terminal；重启缺少终结证据时保留 once degraded。代价：需要恢复事实或人工处理；缺失事实的重启防重保证不能等同于正常审计。

## 验证

- 初始 RED：17 failed（Scheduler 尚不存在）；runtime wiring 另有独立 RED。
- B7 独立 RED：automatic busy `TypeError`；补参数后 Runner + 当时的 Scheduler suite **53 passed**。
- 恢复/边界补测先观察 RED，再实现修复：completion write failure、duplicate once timer、运行中停用、late timer、missing terminal、immutable JSON array。
- 最终相关回归：Scheduler / Command / Runner / global runtime，**135 passed / 11 既有 warnings，23.40 秒**。
- 本批修改文件的 Ruff / workflows compileall / diff --check：通过。额外扩大 Ruff 到整个 workflows 包时，发现未修改的 models.py 23 项、qualification.py 2 项既有 lint 问题，按 B8 边界保留；不能将局部 lint 通过解释为全包 lint 通过。
- 完整中间轮：1452 passed / 314 既有 warnings / 215.11 秒；加入 hold-generation 测试后 1453 passed / 314 既有 warnings / 217.05 秒。这两轮早于复核修复，不代替最终完整验证。
- 最终完整验证：`./scripts/test-ha.sh -q`，**1461 passed / 314 既有 warnings，214.23 秒**，无失败。独立 review 的四组 Important 已逐项 RED→GREEN，详见下节。

## 独立复核与修复

fresh-context reviewer 在原始 diff 中确认四组 Important；无 Critical/Minor、无 B8 内未评判项：

1. once_at 在 Runner 已放入 active、但 run_started append 尚未返回的窗口发生同 at 改名，新的 revision 缺少共享 admission 预留，可能错误 busy/提前完成，甚至重复运行。增加阻塞真实 Journal append 的 RED；共享 Future 在 Runner 首次 yield 前预留该 occurrence，新 registration 加入同一次 admission/terminal。另有旧 revision 在 compile/admission 前被拒绝后的当前 revision 重试回归。
2. recurring point timer rearm 和时区变更替换失败，仍发布 registered/next_run，且可能丢掉已经到期的触发。增加两个 RED；先处理已注册到期 occurrence，只在 helper 成功后发布后继 next_run；后继/替换失败标记 failed/degraded/null。
3. 模型允许显式 null 的可选 event/state 字段，但原 Scheduler 没有按默认值处理。两个 RED 覆盖 event_data_match=null 与 from/for_seconds=null；修复仅在 Scheduler 规范化默认值。

4. Journal 对 OSError fail-open，但 Scheduler 原本将未记录的 busy/expired missed 当成事实并消费 once。增加两条 RED；通过 Journal 对应 workflow/revision/scheduled_at 的 read-back 确认 missed，失败保留 active/degraded；恢复后只补 missed 记录，不再次 admission。没有修改 B6 Journal 的 fail-open 协议。

复核修复 RED 共 7 failed（前 3 组 5 项、最后一组 2 项）；修复后 Scheduler 47 passed。追加 admission 之前旧 revision 被拒绝的保护测试，覆盖共享 Future 不会丢掉当前 revision 的合法 occurrence。没有扩大到 B9+ 功能。

独立 reviewer 的原始 verdict 是 changes required；本执行者逐项确认并以 RED→GREEN 与最终完整回归关闭四组问题。没有宣称 reviewer 做了第二轮复核；没有延后 Minor。

## 资格与部署边界

复用 [Post-B0 外部资格](2026-11-30-autonomous-workflow-external-prerequisite-qualification.md) 及 canonical `evidence/autonomous-workflow-qualification.json`，其 HA 2026.11.0 DST 证据为：Europe/Berlin 春季缺失 02:30 跳至下一有效匹配日；秋季从 fold=0 的 02:45 起可得到 fold=1 的 02:30。对应调度计算有本地真实 HA 库回归。

没有连接 `192.168.3.94`、部署生产代码、重启 HA 或调用真实家庭设备。本批使用本地与资格版本一致的 HA 测试环境执行 timer、state、event、native Script、Journal 与 Registry IO；不把测试 fixture 的资格状态解释为生产资格。真实完整 NAS 端到端验收仍属于 B21。

B8 按计划独立提交后停止，保留当前 feature 分支，不进入 B9、不推送或合并。
