# Autonomous Workflow B9 Draft / Interaction

- 日期：2026-12-01（Asia/Shanghai）。
- 分支：`feature/tivoo-autonomous-workflows`；基线：`b6e3aae`（B8）。
- 范围：仅 B9，合同 AW-C133–C157 的草稿与交互基础组件；不进入 B10。

## 实现

- `drafts.py` 提供 `DraftRecordV1`、`DraftStore.async_create/get/update/pause/discard/resume/recover/foreground`。草稿与 request receipt 写入同一 `drafts.json`，同目录临时文件关闭后 `os.replace`，IO 在 HA executor 中完成；成功落盘后才发布内存和 foreground。传入/返回对象均脱离内部状态。
- `editing/awaiting_user` 空闲 10 分钟后 paused，paused 24 小时后 discarded，terminal 仅保留最多 7 天轻量 metadata，清除 candidate/workspace/pending。按真实期限计算，长时间不访问也不会延长恢复窗口。重启将所有 active 状态变 paused、清空 selection/confirmation/foreground，不提交、不恢复 provider 调用。
- request receipt 保存 operation、base workflow/revision、input hash、origin endpoint、task/draft identity、created_at；最多 512 条、24 小时。相同请求重放原 identity，冲突返回 `idempotency_conflict`；terminal/restart 不破坏窗口内幂等性。
- `CandidateResolver` 使用 B2 ReadService：0 返回 no_match，1 可绑定 revise，N 必须返回后端持有的 `PendingSelectionV1`。模型 presentation 只含 presentation_id/display_summary；stable ID 与 revision 留在后端。选择要求 selection_id + presentation_id，不重新搜索/排序；消费前校验整个已展示集合的 revision/存在性。删除唯一候选、或多候选选择后的删除，均产生新的 confirmation，摘要包括名称、触发器、最多 8 个动作及稳定 binding 目标，不复制动作参数/完整 IR。
- confirmation/selection 默认 2 分钟有效。消费先持久化；确认成功、失败、过期后均不可再次消费，也不能通过重装相同 token 复活。authority read 返回后，按持久化 interaction revision 再次核对 draft 状态、origin foreground 和期限，阻止等待期间取消、换 task、换 pending 或过期产生有效许可。最终 Registry mutation 仍必须由后续调用方执行 CommandService CAS/read-back；B9 不执行 Registry mutation。
- `ForegroundTaskState` 每 endpoint 独立。新任务、澄清、选择、确认或显式恢复绑定 origin；pause/terminal/超时只释放对应 task，不影响另一个 foreground。没有 foreground 的省略句不绑定“最近草稿”。恢复与新任务的绑定在同一 store lock 内串行化。
- `InteractionLinkIndex` 仅保存 turn/task/draft/workflow/revision/run/endpoint 引用。相同 endpoint 最近 24 小时先定位，再从 ReadService 或注入的 Run Journal adapter 读当前事实；多个不同对象不按时间硬选。轻量 snapshot 可重载，损坏降级为 no_match，`async_rebuild(references)` 接受来自正式 mutation metadata/Draft/Run links 的引用重放。写入/重建失败只标记 degraded，不影响 Registry/run，不输出原始异常内容。
- transport cancellation 不放弃正在进行的持久化事务；写入和内存发布完成前保留串行边界。确认消费写入失败不会授予许可。

## 执行裁决与代价

1. 沿用用户指定 feature checkout 与既有批准设计/计划，不新建设计审批或 worktree。代价：无额外目录隔离。
2. 延续前批的 B 编号执行习惯，使用 `.superpowers/b9/progress.md` 手动记账，不使用只识别 Task 标题的提取脚本。代价：执行记录由本报告、测试与提交承载。
3. B9 只交付独立组件；runtime 装配、语音 origin unavailable 的 VoiceEvent、UI、Router/Reasoner 和完整 recovery sequencing 留给 owning batches。代价：本批没有生产入口或端到端语音能力。
4. TTL 在 store access/write/recovery 时清扫，按实际 inactivity deadline 转态，不新增轮询。代价：无访问时过期记录的物理清理会延后，读取不会把它当成有效交互。
5. request identity 额外校验 origin endpoint。代价：改变来源的请求需要新 request_id。
6. Link Index 在 24 小时内最多保留 4096 条；每 draft 最多消费 512 个 interaction token，达到上限返回 `interaction_limit`，不驱逐旧 token。代价：极高频引用可能需要明确名称查询，极长交互需创建新 task。
7. B8 的固定 Scheduler 时钟与 HA 原生 timer 时钟用测试启动器统一冻结，不修改 B8 代码或测试。代价：常规脚本仍可能触发那两个既有 B8 用例的时间竞争，原始失败保留为限制。
8. 按“本批独立提交后停止”的明确要求保留当前分支，不合并、不推送，不提出分支集成菜单。

## 测试与审查

初始 RED 为 2 个缺失模块错误；基线 ReadService 为 6 passed。首轮 B9 为 17 passed，增加并发确认、IO failure、run 引用与多候选删除后为 21 passed；当时完整 Workflow suite 为 318 passed。

按 `superpowers:requesting-code-review` 派发独立 reviewer。其具体发现包括：pending draft 无法暂停/取消、authority yield 后仍返回旧许可、澄清未绑定 foreground、旧 token 可重装、恢复 IO failure 提前清空 foreground、损坏 link 未降级/缺少重建入口。reviewer 在提供这些发现后因服务 usage limit 中止，未提供最终 verdict；没有宣称第二轮独立复核通过。

执行者对发现逐项补 RED，再修复。安全边界首组 4 failed，独立审查相关复现 8 failed，最终 foreground 并发/动作目标复现 2 failed。修复后单独复读最终 owning code，核对 authority、持久化顺序、令牌/交互版本与范围。最后补充 Link 重建调用方对象隔离用例，先 1 failed，再以 defensive copy 修复；正常时钟下 B9 聚焦测试最终 **37 passed**。无延后 Minor。

收尾前的常规 `./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_workflow_*.py -q` 得到 **331 passed / 2 failed**。两项失败均为未改动的 B8 `test_interval_recovery_only_latest_once_across_restart` 参数用例；只单独运行它们、没有导入 B9 模块时也能复现 2 failed。原因是用例传给 Scheduler 的 `now` 恒为 `2026-12-01T12:00:00Z`，却没有使用其文件已有的 `freezer` fixture；实际机器时间已到 15:11 UTC，HA 原生 point timer 会立即执行已经过去的 12:00:10 等回调，产生额外 run/missed。B9 无生产接线，不影响这条调用链。统一冻结 wall clock 后，未修改的两项用例 **2 passed**。

最终在完整 Workflow suite 启动器内，仅为这两个用例统一 Scheduler/HA 测试时钟；复现启动方式如下（不改系统时间、生产代码或 B8 测试）：

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH="$PWD/homeassistant" .venv/bin/python - <<'PYTEST'
import glob
import sys
import pytest
from freezegun import freeze_time

class B8Clock:
    @pytest.fixture(autouse=True)
    def interval_clock(self, request):
        if getattr(request.node, "originalname", "") == "test_interval_recovery_only_latest_once_across_restart":
            with freeze_time("2026-12-01T12:00:00+00:00", real_asyncio=True):
                yield
        else:
            yield

sys.exit(pytest.main([
    "-p", "pytest_homeassistant.bootstrap",
    "-p", "pytest_asyncio.plugin", "-p", "pytest_socket",
    *sorted(glob.glob("tests/homeassistant/custom_components/tivoo/test_workflow_*.py")), "-q",
], plugins=[B8Clock()]))
PYTEST
```

全局冻结的试跑因影响既有等待超时测试而主动中止；上述启动器只限制两项 B8 用例的时钟，其他用例保持原有时钟/fixture。最终全量 **334 passed / 11 warnings（56.72s）**；B9 正常时钟聚焦 **37 passed / 5 warnings（17.22s）**。warnings 为既有 HA/backoff 弃用及 aiohttp AppKey 提示。Ruff check / format check、两模块 compileall、`git diff --cached --check` 已通过。

## 资格与部署边界

本批不新增依赖 HA/NAS/Qwen/Builder/connector/code runner 的能力，无需重跑外部资格。没有连接 `192.168.3.94`、部署代码、重启 HA 或操作真实设备。本地测试使用项目 HA 测试环境和真实临时目录 IO；fixture 的 validator 不代表生产执行资格。完整 NAS/语音恢复验收仍在后续 owning batches。
