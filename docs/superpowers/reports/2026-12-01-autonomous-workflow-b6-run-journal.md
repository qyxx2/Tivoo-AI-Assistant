# Autonomous Workflow B6 Run Journal

- 日期：2026-12-01（Asia/Shanghai）
- 分支：`feature/tivoo-autonomous-workflows`
- 基线：`e25da3f`（B5）
- 范围：仅 B6 的 `journal.py`、聚焦测试、计划勾选及本报告。未接线 Runtime / Runner / Scheduler，未进入 B7。

## 已实现的合同

- 六类 V1 事件及本批局部值对象 `RunJournalEventV1` / `RunSummaryV1` / `RunDetailV1`。校验 envelope、带时区时间、pinned workflow revision、ephemeral identity、必要 payload；按事件字段白名单保留内容，不复制完整 workflow snapshot。
- `RunJournal(hass)` 的 `async_start`、`async_append`、`async_recent_runs(filters, limit, before)`、`async_run_detail`、`async_recover_interrupted`、`async_cleanup_if_due`。`audit_health` 是本 store 生命周期内粘性的 `healthy | degraded`；B7 装配时应把它映射为 runtime `audit_degraded`，并在接收 run 前完成启动恢复。
- JSONL 写入 `/config/tivoo/control-center/workflows/runs-YYYY-MM-DD.jsonl`；文件日取**实际追加时的 HA 本地日**，不取迟到事件的 occurred_at，保证跨日回放按追加日顺序。原始事件时间仍保存。文件 IO、扫描、聚合、清理均经过 HA executor boundary，单 store asyncio lock 串行。
- 坏 JSON、schema、UTF-8、嵌套字段及超长行局部跳过，记录不带原始内容/异常文本的技术 warning，并降级 audit。截断尾行后的追加先补换行，不覆盖原尾行或污染新事件。
- 第一条匹配 run 身份/revision、且在 run_started 之后的合法 terminal 收口；并发或重启后重复 terminal 只 warning。列表与 detail 使用一致的顺序约束；未起始的 terminal 不生成虚假成功摘要。
- 写入失败 fail-open：不向调用方抛 IO 异常，不发布未持久化事实。run_started 丢失后允许继续追加真实 step/terminal，audit 保持 degraded，不能据此构造完整 run 摘要。调用者取消时先排空 in-flight append 再释放写锁；取消不撤回已发生的写入。
- 重启恢复只给无 terminal 的 run 追加 `interrupted` / `error.reason=ha_restart`，保留已完成 step，重复恢复不再追加；不恢复执行任何动作。
- `announcement_linked` 仅保存 voice_event_id/requested policy。摘要状态为 `requested`，不伪造播放 completed，不修改业务 terminal。

## 有界与脱敏

- payload 事件白名单；递归去除 Authorization、token、header、cookie、password、secret、api key、raw body/response 等敏感字段，保留逻辑 `credential_ref`。自由文本里的凭证赋值、嵌入的 credential/header JSON 整段脱敏，Bearer/Basic 与 URL 用户密码也脱敏。trusted executor 仍须在其 owning batch 用 output schema 裁剪，任意无标签的字符串不能自动判断是否 secret。
- 在遍历时限制节点/字节/深度/宽度，而非先完全展开再判断大小，避免重复引用图导致指数展开。单字段字符串最多 1024 字符，容器最多 64 项/8 层；单 payload 上限 16 KiB、单物理行上限 32 KiB。大 optional 输出裁剪并显式标记。
- 内存 recent 最多 500 个摘要，不缓存 step facts。默认页 50、最大 100；支持 workflow_id/status/parent_run_id/ephemeral_definition_id 筛选；before 为上一页最后一个 run_id，missed 项使用 event_id。同时间按 ID 稳定降序；未知 cursor 明确报错。status 筛选会继续扫描旧批次，不局限于最近 500 条。
- detail 摘要聚合整个 retained run，事件 excerpt 最多 32 KiB；超出设置 `truncated=true`，不把截断解释为完整 step 历史。查询页的整体 tool-result 32 KiB 裁剪仍由 B10/B15 消费适配层负责，不能直接把最大 100 项原样交模型。
- 当前本地日 + 前 29 日，runs 总量 64 MiB **软**上限；最多每日一次，先删除最旧整日文件，保留当前日，当前日独占超限时不截断文件。只碰 runs 文件；Registry/Trace/Voice 不受影响。发生实际清理后重建 recent，避免缓存继续展示已清理事实。

## 执行裁决与复核

- 沿用用户指定分支和现有设计/计划执行 B6，不新建工作树或重新发起方案审批；代价是没有额外目录隔离，但初始工作区干净且只提交本批文件。
- 技能 task-start/task-done 脚本仅识别 `Task N`，项目计划使用 `B6`；改用 `.superpowers/b6` 的范围内 ledger 和原始 B6 brief，保留 RED/GREEN/回归记录。不修改项目计划标题以迎合工具。
- 按合同 §16.5 将计划 shorthand “64MiB/day” 解释为总量软上限；当前日可能超过软上限，后续本地日才允许删除它。
- 独立只读 reviewer 报告 0 Critical、3 Important：遍历预算不足、坏嵌套 trigger 污染历史、start 前 terminal 导致 list/detail 分歧；均有 RED→GREEN 回归。
- reviewer 的 recent 保留问题原标 Minor；重新按“已删除历史仍被缓存当事实展示”的影响判为 Important，一并 RED→GREEN 修复。另补充 append 取消排空、起始 IO 失败后继续业务、revision mismatch 和文本/JSON 凭证回归。
- 复核限定 B6；B7 的运行接线、executor verification/admission、24h request index 重建依 owning batch 实现，不在本批提前补齐。完整分支验收仍由 B21 负责。本批没有延后 Minor。

## 验证

- 首轮 RED：修正测试 fixture 的 HA timezone 设置方式后，10 个用例均因 Journal 模块不存在而失败；没有先写 production code。
- 边界 RED：起始 IO 失败后继续业务、plain/quoted 凭证、revision mismatch 共 5 项失败；修复后 16 passed。
- 复核/并发/retention RED：5 failed / 16 passed；修复后 21 passed。嵌入凭证 JSON 后补 2 项 RED，最终 `./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_workflow_journal.py -q`：**23 passed / 5 既有 dependency warnings，3.12 秒**。
- `./scripts/test-ha.sh -q`：**1379 passed / 314 既有 warnings，197.81 秒**。此轮收集时含 B6 的前 21 项；后补的两项文本安全用例由上述最终 23 项聚焦测试验证。
- 最终 Ruff check、workflows compileall、staged diff --check：通过。
- 只新增 executor-backed 文件日志，不引入新的 HA Script / NAS / Qwen / 外部接口资格。本批没有连接 NAS、修改生产 /config、重启 HA 或调用真实设备；沿用 B0/Post-B0 的文件 IO 资格。真实生产接线及端到端验收仍分别属于 B7/B21。

B6 独立提交后停止。
