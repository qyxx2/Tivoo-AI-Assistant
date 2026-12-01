# Autonomous Workflow B8 Scheduler — Historical Blocker

- 日期：2026-12-01（Asia/Shanghai）。
- 分支：`feature/tivoo-autonomous-workflows`；基线：`f9c2c42`（B7）。
- 原始状态：B8 因上游缺口停止；以下保留当时复现。用户随后明确授权最小 B7 修复，Runner 独立回归已 RED→GREEN，现已解除此阻塞。最终 B8 状态见 [执行报告](2026-12-01-autonomous-workflow-b8-scheduler.md)。

## 上游阻塞

B8 Step 5 要求 busy trigger 写 `trigger_missed`，不能写第二个 `run_started`。真实 B7 `WorkflowRunner._admit_serialized` 的 busy 分支构造 `RunJournalEventV1` 时漏传必填 `run_id`，在写入 Journal 前抛出：

```text
homeassistant/custom_components/tivoo/workflows/runner.py:355
TypeError: RunJournalEventV1.__init__() missing 1 required positional argument: 'run_id'
```

`RunJournalEventV1.run_id` 是 nullable 必填参数；trigger_missed 要求显式 `run_id=None`。现有 B7 busy 回归仅用 manual trigger，没有覆盖自动 trigger 的 journal 分支。`runner.py` 和 `journal.py` 在本次任务中均未修改。

最小上游修复是 busy 分支的事件构造增加 `run_id=None`，并在 B7 owning tests 补充自动 trigger busy 回归。首次停止时这是待审批的修复说明，尚未实施。用户随后授权，该最小修复及回归已完成，详见执行报告；没有通过 Scheduler 提前拦截 busy、吞掉 TypeError 或伪造 missed 事实绕开 Runner admission。

依据项目 implementation plan 的 Global Constraints：

> 每个 Batch 只修改 owning files。发现上游合同/资格缺口时停止当前 Batch，记录 evidence，回 owning Batch 或规格 addendum，不跨批顺手修。

当时据此停止 B8，等待先修复 B7 或明确授权最小跨批修复；后续已取得授权并恢复执行。

## 复现

```bash
./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_workflow_scheduler.py -k busy_once -q
```

结果：**1 failed / 19 deselected / 5 既有 warnings，0.62 秒**。

用例 `test_busy_once_records_missed_without_second_start`：先由真实 Runner 启动一个 manual delay run，再 reconcile 到点的 once_at；Scheduler 调用同一真实 Runner，触发上述异常。断言期望一条真实 active run 与一条 missed summary，并在 missed 后 durable completed；当前上游异常阻止这些事实成立。

原始日志位于 git-ignored `.superpowers/b8/busy-blocker.log`，可用上述命令重新生成。

## 停止时的未提交草稿（历史记录）

- 新增 `workflows/scheduler.py` 与 `test_workflow_scheduler.py`。
- 修改 B8 owning `workflows/runtime.py`、`workflows/command.py`，装配 scheduler 与 internal once consumption。
- 前序 RED：17 failed（Scheduler 模块尚不存在）；runtime wiring 另有独立 RED。
- busy 用例加入前的聚焦结果：**19 passed / 5 既有 warnings，1.92 秒**。
- 这些结果只代表已有用例；**不表示 B8 达标**。state/for_seconds、真实 timer/DST、重启 occurrence 防重、失败恢复、完整回归与独立 review 尚未全部完成。草稿需要继续检查，不能用于生产。
- `.superpowers/b8/progress.md` 保存执行进度；计划 B8 checkbox 保持未完成。

## 环境边界

没有连接 `192.168.3.94`、修改生产配置、重启 HA 或调用家庭真实设备。上游问题可在本地真实 HA 测试实例中复现，不需要 NAS 部署。
