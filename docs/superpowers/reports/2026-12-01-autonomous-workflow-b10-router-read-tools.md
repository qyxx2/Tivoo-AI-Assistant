# Autonomous Workflow B10 Router / Read / Qwen Tools

- 日期：2026-12-01（Asia/Shanghai）。
- 分支：`feature/tivoo-autonomous-workflows`；基线：`9873a89`（B9）。
- 范围：仅 B10，对应合同 §21–22 / AW-C158–C168。未进入 B11。

## 实现与合同

`workflows/router.py` 提供不可变 `ComplexityFeatureV1` / `RouteDecision` 及同步 `ConversationRouter.route`。优先级为当前 endpoint pending → 现有 local intent → WORKFLOW_READ → workflow create/revise/capability build → COMPLEX_REASONING → FAST。记录 persistent/reference/action/condition/wait/domain/connector/code/deep/active-state 特征及 `duration_ms`，不以文本长度决定路由，不引入路由模型。常见创建、结构修改、一次性提醒及条件任务直接进入工作流占位；执行状态问句与普通包含“每天”的问答分别保持 read/FAST。

`assist_satellite.py` 在 Sherpa final STT 后读取当前 endpoint foreground（组件存在时），再尝试原 local route；local miss 才应用 Router。route/features/timing 保存在 turn，并以有界技术日志绑定 turn_id。FAST 保留原 Qwen 文本入口、single-owner、parent socket、取消与播放终态；local hit 保留原 ACK/TTS。读取过程中 turn 被替换则禁止后续语音派发。pending state 读取失败或来自已退休 runtime 时 fail closed，不放行潜在本地动作。

`workflows/orchestrator.py` 每次从独立全局 runtime key 获取当前 loaded authority；不会读取 ConfigEntry first-entry。所有 await 后重新核对 runtime identity/lifetime。Registry 事实来自 B2 ReadService，run 事实来自 B6 Journal；没有 Deep Reasoner client 或 mutation service。命名历史先 resolve/search，按 workflow_id 查 Journal，多候选只返回 presentation。完成记录仅使用有界页内 terminal 正证据；没有正证据时 unknown，不把 running 当完成。Journal 或 Link Index degraded 时返回 unavailable，不把其内部降级后的空结果说成“无记录”。

`AuthoritativeSpeechFacts` 携带结构化本地事实及确定性文本；未知 next_run/result 保持未知。因 canonical manifest 中 `announcement_tool_disabled` / `announcement_verbatim` 为 unavailable，本批不让有工具权限的 Qwen 改写权威查询，使用现有 HA 本地 TTS owner 返回当前用户请求的答复。此处没有主动播报、AnnouncementService、VoiceEvent 成功事实，也不声称 `deterministic_tts` 的跨设备播放资格已通过；其完整资格仍属于 B19。

`llm.py` 在现有 Assist MCP surface 增加六个只读工具和两个 handoff/delegate 请求工具。schema 与 direct async_call 双重校验；read schema 无 expected_revision/create/delete/update/enable/IR/candidate。search 先独立检测候选歧义，再应用模型请求的 limit；多候选没有 workflow_id/revision，模型不能用 limit=1 强选。search/list/recent_runs/voice_links 分别限制 10/50/20/10；单次 UTF-8 JSON ≤32 KiB，裁剪显式 truncated。run history 使用真实 run_id/event_id cursor；裁剪后 cursor 跟随最后实际发出的行。run detail 只含摘要及有界 step facts；包括嵌套 recent_run_summary 在内均过滤 output_values 和完整 IR。

工具调用的 endpoint 只来自 HA LLMContext 对应设备的唯一注册 ConfigEntry；没有可信 identity 时 endpoint 私有 link 不可用，不使用默认/第一个 entry，也不接受模型传入 endpoint_id。

## 当前明确边界

- handoff/delegate 只返回带 request_id 的 `unavailable / reasoner_not_connected` 请求占位；Satellite 把占位附着 turn。不创建持久 Draft，不宣称云端任务已受理，不提交/执行 workflow。B14/B20 负责后续串联。
- B9 Draft / Interaction Link 尚未装配到生产 runtime。B10 支持注入真实 B9 组件的状态读取和权威 link 回读；组件缺失时 pending 为空、recent reference/voice link 明确 unavailable。模型 presentation 不是已建立的可消费 selection；完整 pending interaction 交互仍由后续批次负责。
- list/search 沿用 B2 的有界集合，不声称可分页遍历整个 Registry。Journal history 可分页，单个 run detail 显式标记截断。
- 新工具名只是 NAS allowlist 候选。`deploy/nas/qwen/README.md` 已记录 exact names、参数/结果边界、未知事实规则及真实 discovery 前置要求；没有修改 NAS Prompt/allowlist/Token 或伪造生产 tools/list。

## TDD、审查与验证

基线 ReadService + Satellite 为 **39 passed**。初始 Router/Tools **26 RED**、Satellite **5 RED**，实现后 **64 passed**；增加真实 Journal 分页、状态枚举、detail、Link 和 IO 边界后 **72 passed**。补分页裁剪、命名查询与旧工具目录回归后 **82 passed**。

按 `superpowers:requesting-code-review` 派发独立 fresh-context reviewer（`gpt-6.2-astra / high`）。结论为 **6 Important，0 Critical，0 Minor，需修复后提交**。六项分别为路由所有权、limit 隐藏歧义、降级数据源虚假否定、嵌套运行输出泄露、历史查询丢失名称/完成条件、已退休 runtime 的迟到事实。执行者逐项验证并补 RED：路由/limit 4 failed，authority 5 failed，runtime/link lifecycle 3 failed。修复后相关回归 **122 passed**，含真实 HA Assist/Streamable HTTP discovery/call。随后追加“通用完成历史保留成功正证据”测试，先 **1 failed**，修正通用主语被误当工作流名；最终 Router/Tools/Satellite 聚焦 **96 passed**。收尾使用真实 TechnicalLogBuffer 再补路由可观测性回归，先 1 failed（DEBUG 被现有级别白名单丢弃），将路由日志改为 INFO 后 1 passed；此后从最终生产代码重新运行全量。没有第二轮独立审查，也没有宣称 reviewer 再次批准；最终核对由执行者完成。无延后 Minor。

首轮 `./scripts/test-ha.sh` 全 HA 测试得到 **1529 passed / 8 failed（262.51s）**：

- `test_tivoo_assist_api_registers_all_current_tools`
- `test_all_tivoo_mcp_tools_describe_wali_alias`
- `test_p4b4_media_tools_are_registered_for_assist`
- `test_p4b5_assist_mcp_discovers_all_tivoo_tools_for_normal_user`
- `test_b4_mcp_exposes_exactly_one_new_mood_tool`
- `test_tivoo_actions_are_explicit_tools_and_do_not_accept_entity_targets`
- `test_interval_recovery_only_latest_once_across_restart[0-missed]`
- `test_interval_recovery_only_latest_once_across_restart[120-verified_success]`

前六项是新增八个 workflow 工具后，旧 P4 测试仍锁定 28 项目录；已在四个测试文件中把严格集合/数量更新为 36，保留原 service/schema/权限断言，相关回归通过。后两项是 B9 已记录的 B8 固定 Scheduler now 与真实 HA timer 时钟竞争；本批不修改 B8 生产代码或测试。最终完整 HA suite 沿用 B9 的限定启动 fixture，只为这两个参数用例冻结 `2026-12-01T12:00:00+00:00`，其余测试保持原时钟。中间两轮因增加最终完成历史/真实日志缓冲器修复而主动中止（687 / 1139 passed），随后从完整最终树重跑；这些中止结果不计入最终全量通过数。

最终完整 HA suite：**1562 passed / 315 warnings（267.09s）**，退出码 0；包含 B10 最终全部用例及原有 HA 回归。warnings 为既有 HA/backoff 弃用、aiohttp AppKey、受控网络阻断等提示。两个 B8 用例使用下方明确限定的时钟 fixture；不声称未经该 fixture 的原始命令已全绿。

Ruff check / format check（两个新模块、llm.py、两个新测试文件）、四个生产文件 compileall、`git diff --cached --check` 通过。assist_satellite.py 既有两处 BLE001 与 test_qwen_satellite.py 原顶层 import I001 通过 lint HEAD 副本确认属于基线，未顺手改动；本批新增局部 import 已规范。

本机 Router 1000 次调用（普通聊天/查询/持久任务/修改/架构分析交替）的纯路由耗时：median **0.0153 ms**，p95 **0.0208 ms**，max **1.8065 ms**。这是本机 Python 规则计算测量，不代表 NAS 整轮语音延迟或 IO 延迟；每次真实 route 仍附带自身 duration_ms。

## 执行裁决及代价

1. 沿用批准设计/计划及用户指定 feature checkout，不重复设计审批或建立 worktree。代价：没有额外目录隔离。
2. 延续 B9 的 B 编号手动 ledger。代价：执行过程由报告、测试与单独提交承载。
3. 权威查询使用确定性文本及既有本地 TTS owner。代价：Qwen 声音偏好等待后续合格输出能力。
4. 不越批装配 Draft/Link/Reasoner；缺失即 unavailable，占位不声称已受理。代价：完整多轮创建/修改与生产 link 查询等待 owning batches。
5. 为新增工具维护四个旧 P4 工具发现测试的严格期望。代价：比 B10 文件列表多四个必要回归测试文件，没有上游生产改动。
6. degraded Journal/Link 保守返回 unavailable；完成历史只声称有界页内正证据。代价：部分事实存在时仍可能暂时不可读，不声称完整历史。
7. 按用户和计划“一批一提交后停止”，保留分支，不 merge/push、不展开集成菜单。代价：分支集成留待后续决定。

## 资格、设备与部署

使用已有 canonical manifest 与当前源码接口；没有新增需要现场资格的运行能力，没有连接 `192.168.3.94`，没有部署、重启 HA/Qwen、刷写或操作真实设备。测试使用临时目录、内存 transport 和本机 loopback MCP；**未进行有声测试**。

## 最终全量复现入口

以下仅限定两项既有 B8 测试的 fixture 时钟，不改变系统时间、生产代码或 B8 测试文件：

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH="$PWD/homeassistant" .venv/bin/python - <<'PYTEST'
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
    "-p", "pytest_homeassistant.bootstrap", "-p", "pytest_asyncio.plugin",
    "-p", "pytest_socket", "tests/homeassistant", "-q",
], plugins=[B8Clock()]))
PYTEST
```
